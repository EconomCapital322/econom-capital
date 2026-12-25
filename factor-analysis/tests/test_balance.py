"""Independent examples for the two-endpoint balance and the structural learning sample."""

from datetime import date, timedelta
from decimal import Decimal as D
import random
import unittest
from unittest.mock import patch

import numpy as np

from service.balance import Position, compare, contract_rate, measures, position
from service.attribution import Fit, SEED, choose
from service.structure_ml import correction_row, fit_candidates, local_estimate, principal_change, study
from service.structure_sample import (LABELS, PRIMARY, STRUCTURE, history_sample, observation, snapshot_observation,
                                      synthetic_sample)
from service.valuation import BUCKETS, Snapshot

START = date(2024, 2, 1)
END = date(2024, 3, 1)
PAR = dict.fromkeys(BUCKETS, D(1))


def deal(side, balance, rate, days, day=START, opened=START):
    return Position(side, D(balance) if balance is not None else None, D(rate) if rate is not None else None,
                    days, opened, day + timedelta(days=days) if days is not None else None)


class BalanceTest(unittest.TestCase):
    def test_opposite_books_no_longer_have_identical_features(self):
        def snapshot(day, assets, liabilities, remaining):
            positions = {'a': deal('ASSET', assets, 0, remaining, day),
                         'l': deal('LIABILITY', liabilities, 0, remaining, day)}
            flows = {'a': {('6m', 'PRINCIPAL'): D(assets)}, 'l': {('6m', 'PRINCIPAL'): D(-liabilities)}}
            return Snapshot(day.isoformat(), {'a': 'ASSET', 'l': 'LIABILITY'}, flows,
                            {'base': PAR}, {}, {}, positions)

        rows = []
        for assets, liabilities, expected in [(80, 20, -6_000_000), (20, 80, 6_000_000)]:
            first = snapshot(START, assets * 1_000_000, liabilities * 1_000_000, 180)
            last = snapshot(END, assets * 900_000, liabilities * 900_000, 151)
            row, prices = snapshot_observation(first, last)
            self.assertEqual(prices['fixedChange'], expected)
            self.assertEqual(prices['repricing'], 0)
            self.assertEqual(row['observed'], expected / 100)
            self.assertEqual(principal_change(row), expected / 100)
            self.assertEqual(correction_row(row)['observed'], 0)
            self.assertEqual(D(row['values']['coupon_term']), 0)
            self.assertEqual(D(row['values']['maturity_discount']), 0)
            self.assertEqual(D(row['values']['asset_share']), assets)
            self.assertEqual(D(row['values']['asset_common']), -assets // 10)
            self.assertEqual(D(row['values']['liability_common']), -liabilities // 10)
            rows.append(row)
        former = (*PRIMARY, 'asset_term', 'liability_term')
        self.assertEqual(len(PRIMARY), 8)
        self.assertTrue(all(rows[0]['values'][k] == rows[1]['values'][k] for k in former))
        self.assertNotEqual(rows[0]['values'], rows[1]['values'])

        # Fit only on other opening mixes and repayments. No 80/20, 20/80 or 10% examples.
        groups = {}
        for i in range(6):
            start = START - timedelta(days=30 * (6 - i))
            end = start + timedelta(days=29)
            block = []
            for a in (25, 35, 45, 55, 65, 75):
                for runoff in (4, 8, 12, 16):
                    p = 100 - a
                    left = (100 - runoff) * 10_000
                    item, _ = snapshot_observation(snapshot(start, a * 1_000_000, p * 1_000_000, 180),
                                                   snapshot(end, a * left, p * left, 151))
                    block.append(item)
            groups[end.isoformat()] = block
        encoder, fits, quality, _, _ = fit_candidates(groups, sorted(groups), STRUCTURE)
        predictions = fits[choose(quality)].predict(encoder.transform(rows))
        self.assertLess(predictions[0], 0)
        self.assertGreater(predictions[1], 0)

    def test_movement_normalization_excludes_entries_and_exits_from_common_principal(self):
        first = {'a': deal('ASSET', 50, 8, 100), 'x': deal('ASSET', 20, 15, 10),
                 'l': deal('LIABILITY', 30, 6, 89)}
        last = {'a': deal('ASSET', 39, 9, 71, END), 'y': deal('LIABILITY', 13, 7, 160, END),
                'l': deal('LIABILITY', 28, 6, 60, END)}
        row = observation(first, last, START, END, D('999'), 'portfolio', PAR)
        x = row['values']
        self.assertEqual((D(x['asset_removed']), D(x['liability_added'])), (20, 13))
        self.assertEqual((D(x['asset_common']), D(x['liability_common'])), (-11, -2))
        self.assertEqual(D(x['asset_rate']), -1)
        self.assertEqual(principal_change(row), -420000)
        self.assertEqual(x, observation(first, last, START, END, D(-3), 'other', PAR)['values'])
        self.assertEqual(set(x), set(LABELS))

    def test_coupon_and_discount_proxies_are_signed_and_use_relative_maturities(self):
        first = {'a': deal('ASSET', 60, 10, 365), 'p': deal('LIABILITY', 40, 5, 365)}
        last = {'a': deal('ASSET', 50, 12, 730, END), 'p': deal('LIABILITY', 30, 4, 365, END)}
        curve = {'1y': D('.9'), '2y': D('.8')}
        row = observation(first, last, START, END, D('12345'), 'book', curve)
        # Signed coupon goes from 6 - 2 to 12 - 1.2. Maturity discount from -6 + 4 to -10 + 3.
        self.assertEqual(D(row['values']['coupon_term']), 68000)
        self.assertEqual(D(row['values']['maturity_discount']), -50000)
        self.assertEqual(len(row['values']), 15)
        for incomplete in ({'1y': D('.9')}, {'1y': D('.9'), '2y': D(0)}):
            self.assertIsNone(observation(first, last, START, END, D(0), 'book', incomplete))
        last['a'] = deal('ASSET', 50, 12, 0, END)
        self.assertEqual(D(observation(first, last, START, END, D(0), 'book', curve)
                           ['values']['maturity_discount']), 50000)
        last['a'] = deal('ASSET', 50, 12, 20000, END)
        self.assertIsNone(observation(first, last, START, END, D(0), 'book', curve))

    def test_joint_coupon_and_term_exposure_distinguishes_identical_means(self):
        before = {'a': deal('ASSET', 30, 4, 365), 'b': deal('ASSET', 30, 12, 730),
                  'p': deal('LIABILITY', 40, 5, 365)}
        end = {k: deal(v.side, v.balance, v.rate, v.days, END) for k, v in before.items()}
        swapped = {**end, 'a': deal('ASSET', 30, 12, 365, END), 'b': deal('ASSET', 30, 4, 730, END)}
        x, y = [observation(before, last, START, END, D(0), 'book', PAR)['values'] for last in (end, swapped)]
        self.assertTrue(all(x[key] == y[key] for key in STRUCTURE))
        self.assertEqual(D(y['coupon_term']) - D(x['coupon_term']), -24000)

    def test_synthetic_labels_use_selected_opening_curve_for_every_period(self):
        transitions = []
        for n in (90, 180):
            start, end = START - timedelta(days=n), END - timedelta(days=n)
            first = {'a': deal('ASSET', 80, 10, 60, start), 'p': deal('LIABILITY', 20, 5, 60, start)}
            last = {'a': deal('ASSET', 80, 10, 150, end), 'p': deal('LIABILITY', 20, 5, 60, end)}
            transitions.append((first, last, start, end, str(n), {('3m', 'P'): D(80)}, {('6m', 'P'): D(100)}))
        with patch('service.structure_sample.synthetic_transitions', return_value=transitions):
            rows = synthetic_sample(START, END, 'x', None, {'3m': D('.95'), '6m': D('.7')})
            other = synthetic_sample(START, END, 'x', None, PAR)
        self.assertEqual([r['observed'] for r in rows], [-60000, -60000])
        self.assertEqual([r['observed'] for r in other], [200000, 200000])
        for row, flat in zip(rows, other):
            self.assertEqual(D(row['values']['maturity_discount']), -200000)
            self.assertEqual(D(flat['values']['maturity_discount']), 0)
            self.assertTrue(all(row['values'][k] == flat['values'][k] for k in LABELS if k != 'maturity_discount'))

    def test_weights_ignore_sign_and_issue_date_in_leap_year(self):
        row = dict(side='LIABILITY', current_principal_amt='-300', rate_type_cd='FIXED',
                   interest_rate='.08', maturity_dttm='2024-03-01', deal_dttm='2018-04-30')
        p = position(row, START)
        self.assertEqual((p.balance, p.days, p.rate), (300, 29, 8))
        summary = measures([p, deal('LIABILITY', 100, 12, 89)])
        self.assertEqual((summary['balance'], summary['rate'], summary['days']), (400, 9, 44))
        self.assertEqual(position(row, END).days, 0)
        self.assertIsNone(position(row, END + timedelta(days=1)).days)

    def test_coupon_is_not_spread_and_unknown_is_not_zero(self):
        base = dict(rate_type_cd='FLOAT', interest_rate='-.01', base_indicator_rate='.135')
        self.assertEqual(contract_rate(base), D('12.5'))
        self.assertEqual(contract_rate(dict(base, cap_limit_interest_rate='.10')), 10)
        self.assertEqual(contract_rate(dict(base, floor_limit_interest_rate='.14')), 14)
        self.assertEqual(contract_rate(dict(base, cap_limit_interest_rate=0)), 0)
        for invalid in ({'base_indicator_rate': ''}, {'interest_rate': 'NaN'}, {'rate_type_cd': ''},
                        {'repricing_dttm_rate_schedule_fixed': 'custom'}, {'cap_limit_interest_rate': 'inf'}):
            self.assertIsNone(contract_rate({**base, **invalid}))

    def test_independent_sides_new_removed_and_survivors(self):
        first = {'a': deal('ASSET', 300, 10, 129), 'b': deal('ASSET', 100, 18, 229),
                 'x': deal('ASSET', 100, 20, 20), 'p': deal('LIABILITY', 100, 5, 109),
                 'q': deal('LIABILITY', 100, 9, 40)}
        last = {'a': deal('ASSET', 100, 12, 110, END), 'b': deal('ASSET', 100, 18, 200, END),
                'y': deal('ASSET', 200, 9, 55, END, END), 'p': deal('LIABILITY', 50, 5, 80, END),
                'r': deal('LIABILITY', 150, 13, 120, END)}
        data = compare(first, last, START, END)
        a, p = data['ASSET'], data['LIABILITY']
        self.assertEqual(a['metrics']['balance'], dict(start=500, end=400, change=-100, relative=-20))
        self.assertEqual(a['metrics']['rate']['start'], D('13.6'))
        self.assertEqual(a['metrics']['rate']['end'], 12)
        self.assertEqual(a['metrics']['days']['start'], D('127.2'))
        self.assertEqual(a['metrics']['days']['end'], 105)
        self.assertEqual(a['decomposition']['rate'],
                         dict(removed=D('-1.6'), weights=D('1.75'), calendar=0, terms=D('1.25'), added=-3))
        self.assertEqual(a['decomposition']['days']['calendar'], -29)
        self.assertEqual(a['decomposition']['days']['terms'], D('6.25'))
        self.assertEqual(p['metrics']['rate']['change'], 4)
        self.assertEqual(p['metrics']['days']['end'], 110)
        self.assertEqual(p['common']['days']['change'], -29)
        self.assertEqual((a['added']['opened'], p['added']['opened']), (1, 0))
        self.assertEqual((a['removed']['matured'], p['removed']['beforeMaturity']), (1, 1))
        for item in data.values():
            self.assertEqual((item['added']['count'], item['removed']['count']), (1, 1))
            for field in ('rate', 'days'):
                self.assertEqual(sum(item['decomposition'][field].values()), item['metrics'][field]['change'])
        with self.assertRaises(ValueError):
            compare(first, {'a': last['p']}, START, END)

    def test_zero_missing_and_complete_replacement(self):
        zero = deal('ASSET', 0, None, None)
        known = deal('ASSET', 10, 0, 60)
        self.assertIsNone(measures([zero])['rate'])
        self.assertEqual(measures([zero, known])['rate'], 0)
        self.assertEqual(measures([zero, known])['days'], 60)
        self.assertIsNone(measures([known, deal('ASSET', None, 1, 20)])['balance'])
        for field, bad in [('rate', deal('ASSET', 1, None, 20)), ('days', deal('ASSET', 1, 5, None))]:
            self.assertIsNone(measures([known, bad])[field])
            self.assertEqual(measures([known, bad])[field + 'Missing'], 1)
        data = compare({'a': known}, {'b': deal('ASSET', 10, 10, 25)}, START, END)
        self.assertIsNone(data['LIABILITY']['metrics']['days']['end'])
        self.assertEqual(data['LIABILITY']['metrics']['balance']['end'], 0)
        self.assertIsNone(data['ASSET']['metrics']['rate']['relative'])
        self.assertIsNone(data['ASSET']['decomposition']['rate'])
        self.assertEqual(data['ASSET']['metrics']['rate']['change'], 10)

    def test_fixed_curve_target_changes_only_with_flows(self):
        def snapshot(day, df, flow):
            positions = {'a': deal('ASSET', 80, 10, 90, day), 'p': deal('LIABILITY', 20, 4, 100, day)}
            return Snapshot(day.isoformat(), {k: p.side for k, p in positions.items()},
                            {'a': {('3m', 'P'): D(flow)}, 'p': {('6m', 'P'): D(-20)}},
                            {'base': dict.fromkeys(BUCKETS, D(df))}, {}, {}, positions)
        opening = snapshot(START, '.95', 100)
        closing = snapshot(END, '.90', 120)
        row, result = snapshot_observation(opening, closing)
        self.assertEqual(result, dict(fixedChange=19, repricing=-5, actualChange=14))
        self.assertEqual(row['observed'], 190000)
        self.assertEqual(set(row['values']), set(LABELS))
        self.assertEqual(row, snapshot_observation(opening, snapshot(END, '.50', 120))[0])
        del closing.positions['p']
        self.assertIsNone(snapshot_observation(opening, closing)[0])


class StructuralModelTest(unittest.TestCase):
    def test_near_zero_target_keeps_nominal_and_residual_but_hides_percentage(self):
        model = Fit('median', np.array([[0.], [1.]]), np.array([4., 6.]), SEED)
        values = dict.fromkeys(LABELS, '0')
        values['asset_added'] = '1'
        row = {'values': values, 'gross': 2_000_000, 'observed': 0}
        local = local_estimate(model, np.zeros((1, 1)), ['asset_added'], row, [model])
        self.assertEqual(local['principal'], 20000)
        self.assertEqual(local['correction'], 10)
        self.assertEqual(local['prediction'], 20010)
        self.assertEqual(local['residual'], -20010)
        self.assertIsNone(local['residualPercent'])

    def test_unavailable_history_and_duplicate_protection(self):
        row = dict(date='2024-01-05', before='2024-01-01', id='a')
        selected = dict(before='2024-02-01')
        self.assertEqual(study([row, None], selected, False)['status'], 'insufficient')
        with self.assertRaises(ValueError):
            study([row, row], selected, True)
        with self.assertRaises(ValueError):
            study([row, dict(row, date='2024-01-07')], selected, False)

    def test_history_pairs_do_not_share_dates_or_use_the_future(self):
        sources = {(START + timedelta(days=i)).isoformat(): {} for i in range(0, 300, 10)}
        with patch('service.structure_sample.load_snapshot', side_effect=lambda _, day: Snapshot(day, {}, {}, {}, {}, {})), \
                patch('service.structure_sample.verify_snapshot_source') as checked, \
                patch('service.structure_sample.snapshot_observation', side_effect=lambda a, b: ((a.day, b.day), {})):
            rows = history_sample(None, sources, START + timedelta(days=200), START + timedelta(days=230))
        self.assertEqual(len(rows), 5)
        self.assertEqual(checked.call_count, 10)
        self.assertEqual(len(set(day for row in rows for day in row)), 10)
        self.assertTrue(all(b < (START + timedelta(days=200)).isoformat() for _, b in rows))
        self.assertTrue(all((date.fromisoformat(b) - date.fromisoformat(a)).days == 30 for a, b in rows))

    def test_reproducibility_and_no_holdout_target_leakage(self):
        rng = random.Random(91)
        rows = []
        for i in range(9):
            start = START + timedelta(days=i * 10)
            for j in range(12):
                values = {name: str(rng.uniform(-2, 2)) for name in LABELS}
                observed = 4 * float(values['asset_removed']) + float(values['asset_rate']) ** 2
                values['closing_pv'] = str(observed)
                rows.append(dict(before=start.isoformat(), date=(start + timedelta(days=9)).isoformat(),
                                 id=str(j), values=values, observed=observed, gross=2000000))
        selected = rows[-1]
        result = study(rows, selected, True)
        self.assertEqual(result['status'], 'exploratory')
        self.assertEqual((result['trainingRows'], result['controlRows'], result['excluded']), (72, 24, 12))
        self.assertLess(result['trainedThrough'], result['controlStart'])
        self.assertLess(result['controlThrough'], selected['before'])
        self.assertEqual([row['key'] for row in result['scores']], ['median', 'linear', 'extra'])
        self.assertEqual(len(result['benchmarks']), 2)

        # Reconstruct the chronological split and recompute signed control effects
        # without the size multiplier applied to the selected portfolio.
        groups = {}
        for row in sorted(rows[:-12], key=lambda item: (item['date'], item['id'])):
            groups.setdefault(row['date'], []).append(correction_row(row))
        days = sorted(groups)
        encoder, fits, folds, _, _ = fit_candidates(groups, days[:-2], LABELS)
        chosen = choose(folds)
        controls = [row for day in days[-2:] for row in groups[day]]
        x = encoder.transform(controls)
        expected = fits[chosen].contributions(x)
        swarm = result['controlShap']
        self.assertEqual(swarm['model'], chosen)
        self.assertEqual([p['through'] for p in swarm['periods']], days[-2:])
        self.assertEqual([p['rows'] for p in swarm['periods']], [12, 12])
        self.assertEqual(set(swarm['features']), set(PRIMARY))
        importance = {r['key']: r['meanAbsShap'] for r in result['importance']}
        for key, series in swarm['features'].items():
            np.testing.assert_allclose(series['inputs'], [float(row['values'][key]) for row in controls])
            np.testing.assert_allclose(series['values'], expected[:, encoder.indices[key][0]])
            self.assertAlmostEqual(np.mean(np.abs(series['values'])), importance[key])
        self.assertLess(expected.min(), 0)
        self.assertGreater(expected.max(), 0)
        self.assertEqual(result['primaryKeys'], list(PRIMARY))
        from service.reporting import significant_pairs
        visible = significant_pairs(result)
        self.assertLessEqual(len(visible), 3)
        for pair in visible:
            self.assertTrue({pair['a'], pair['b']} <= set(result['primaryKeys']))
            self.assertTrue(pair['stable'])
            self.assertGreater(min(pair['blockGains']), 0)
        self.assertTrue(all(len(p['blockGains']) == 2 for p in result['interactions']))
        self.assertEqual({r['key'] for r in result['importance']}, set(LABELS))
        local = result['local']
        self.assertEqual(result['modelTarget'], 'fixedChangeMinusPrincipal')
        self.assertEqual(local['principal'], result['benchmarks']['principal']['prediction'])
        self.assertAlmostEqual(local['correctionBaseline'] + sum(item['value'] for item in local['factors']),
                               local['correction'], places=6)
        self.assertAlmostEqual(local['principal'] + local['correction'], local['prediction'], places=6)
        self.assertAlmostEqual(local['residualPercent'], 100 * abs(local['residual'] / (selected['observed'] * 2)))
        for score in result['scores']:
            for block in score['tests']:
                actual = [r['observed'] for r in rows if r['date'] == block['through']]
                self.assertAlmostEqual(block['observedTotal'], sum(actual))
        self.assertAlmostEqual(result['benchmarks']['zero']['tests'][0]['mae'],
                               sum(abs(r['observed']) for r in rows if r['date'] == result['scores'][0]['tests'][0]['through']) / 12)
        self.assertAlmostEqual(local['baseline'] + sum(item['value'] for item in local['factors']) + local['residual'],
                               selected['observed'] * 2, places=6)
        altered = [dict(row, observed=1e6, values={**row['values'], 'asset_removed': '0'})
                   if row['date'] >= result['controlStart'] else row for row in rows]
        other = study(list(reversed(altered)), dict(selected, observed=-1e6), True)
        self.assertEqual(result['selection'], other['selection'])
        self.assertEqual(result['model'], other['model'])
        self.assertEqual(local['prediction'], other['local']['prediction'])
        self.assertEqual(local['factors'], other['local']['factors'])
        self.assertNotEqual(result['scores'][0]['tests'], other['scores'][0]['tests'])
        self.assertNotEqual(local['residual'], other['local']['residual'])
        self.assertTrue(any('нет вариации' in warning for warning in other['warnings']))
        self.assertTrue(all(pair['holdoutGain'] is None for pair in other['interactions']
                            if 'asset_removed' in (pair['a'], pair['b'])))
