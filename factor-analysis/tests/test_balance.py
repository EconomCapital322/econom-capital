"""Independent examples for the two-endpoint balance and the structural learning sample."""

from datetime import date, timedelta
from decimal import Decimal as D
import random
import unittest
from unittest.mock import patch

from service.balance import Position, compare, contract_rate, measures, position
from service.structure_ml import study
from service.structure_sample import LABELS, history_sample, snapshot_observation
from service.valuation import Snapshot

START = date(2024, 2, 1)
END = date(2024, 3, 1)


def deal(side, balance, rate, days, day=START, opened=START):
    return Position(side, D(balance) if balance is not None else None, D(rate) if rate is not None else None,
                    days, opened, day + timedelta(days=days) if days is not None else None)


class BalanceTest(unittest.TestCase):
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
                            {'a': {('m', 'P'): D(flow)}, 'p': {('m', 'P'): D(-20)}},
                            {'base': {'m': D(df)}}, {}, {}, positions)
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
        self.assertEqual(len(result['scores']), 4)
        self.assertEqual(sum(p['priority'] for p in result['interactions']), 4)
        self.assertEqual({r['key'] for r in result['importance']}, set(LABELS))
        local = result['local']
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
