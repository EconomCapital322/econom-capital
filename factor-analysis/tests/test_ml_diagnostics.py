import csv
from datetime import date
from io import StringIO
import math
import os
import unittest
from unittest.mock import patch

import numpy as np

from service.attribution import analyze, diagnostic_refit_count
from service.effects import form
from service.panel import extract_csv
from examples.benchmark import SETTINGS as BENCHMARK_SETTINGS, build_panel

FIELDS = {'dateColumn': 't', 'idColumn': 'k', 'target': 'y', 'unit': 'шт.'}


def fixture(kind, *, leading=0, altered=False):
    rng = np.random.default_rng(7304)
    buffer = StringIO()
    writer = csv.writer(buffer)
    writer.writerow(['t', 'k', 'y', *[f'random_{n:02d}' for n in range(leading)], 'size', 'rate', 'group',
                     'copy_metric', 'next_target', 'corr_proxy'])
    for month in range(1, 9):
        for i in range(120):
            x, z = rng.uniform(0, 10, 2)
            category = i % 3
            value = {
                'linear': 100 + 5 * x - 3 * z,
                'u': 100 + 4 * (x - 3)**2 + z * .3,
                'inverted_u': 100 - 4 * (x - 5)**2 + z * .3,
                'threshold': 100 + 20 * max(0, x - 5) + .05 * z,
                'saturation': 100 + 50 * (1 - math.exp(-x)) + .1 * z,
                'cross': 100 + 5 * x + 8 * x * z,
                'mixed': 100 + 5 * x - 3 * z + 8 * x * category + 4 * (x - 3)**2 + rng.normal(),
                'categorical': 100 + 40 * category + x + z,
                'drift': 100 + 5 * x + z,
                'null': 60.,
            }[kind]
            if kind == 'drift' and month >= 7:
                x += 20
            if altered and month >= 7:
                value = -1000 * value - 15 * x
            noise = rng.normal(size=leading)
            writer.writerow([f'2026-{month:02d}-15', i, value, *noise, x, z, f'group-{category}', 2 * value + 7,
                             value / 3, x + rng.normal(scale=.04)])
    return extract_csv(buffer.getvalue())


class MLDiagnosticsTest(unittest.TestCase):
    def test_a_good_date_cannot_mask_losing_to_the_baseline_on_another_date(self):
        rng = np.random.default_rng(8143)
        raw = StringIO()
        writer = csv.writer(raw)
        writer.writerow(['date', 'id', 'y', 'x'])
        for month in range(1, 9):
            for i, x in enumerate(rng.uniform(-5 if month < 8 else -2, 5 if month < 8 else 2, 120)):
                y = (10 if month < 8 else -1) * x + rng.normal(0, .1)
                writer.writerow([f'2026-{month:02d}-25', i, y, x])
        report = analyze(extract_csv(raw.getvalue()), {'dateColumn': 'date', 'idColumn': 'id', 'target': 'y'}, diagnostics=False)
        first, last = report['validation']
        self.assertLess(first['mae'], first['median']['mae'])
        self.assertGreater(last['mae'], last['median']['mae'])
        self.assertLess(first['mae'] + last['mae'], first['median']['mae'] + last['median']['mae'])
        self.assertFalse(report['criteria']['beatsMedianOnComparisonDates'])
        self.assertEqual(report['status'], 'caution')

    def test_nonlinear_target_copy_is_excluded_and_training_is_reproducible(self):
        panel, _ = build_panel('leakage', 100, 9421)
        first = analyze(panel, BENCHMARK_SETTINGS, diagnostics=False)
        second = analyze(panel, BENCHMARK_SETTINGS, diagnostics=False)
        self.assertEqual(first, second)
        audit = {row['name']: row for row in first['featureAudit']}
        self.assertIn('монотонное преобразование цели', audit['Архивная метка']['reason'])
        self.assertIn('из будущего', audit['Следующее значение']['reason'])
        self.assertTrue(all(len(item['variants']['extra']) == 2 for item in first['quality']))

    def test_interaction_confirmation_requires_heldout_gain(self):
        for kind in ('pair', 'threshold', 'u'):
            panel, _ = build_panel(kind, 180, 9421)
            report = analyze(panel, BENCHMARK_SETTINGS)
            pair = next(row for row in report['interactions'] if {row['a'], row['b']} == {'x', 'z'})
            with self.subTest(kind=kind):
                self.assertEqual(pair['stable'], kind == 'pair', pair)
                if kind == 'u':
                    self.assertFalse(pair['checks']['beatsAdditive'], pair)
                else:
                    self.assertEqual(pair['checks']['predictiveSignal'], kind == 'pair', pair)
                self.assertEqual(len(pair['refits']), diagnostic_refit_count())

    def test_refit_budget_and_seed_sequence(self):
        panel, _ = build_panel('linear', 30, 9421)
        with patch.dict(os.environ, {'SPECTRUM_DIAGNOSTIC_REFITS': '3'}):
            quick = analyze(panel, BENCHMARK_SETTINGS, diagnostics=False)
            deep = analyze(panel, BENCHMARK_SETTINGS)
        self.assertEqual(quick['stability']['seeds'], [173, 941])
        self.assertEqual(deep['stability']['seeds'], [173, 941, 2053])
        self.assertTrue(all('refitMagnitudeDeviation' in item for item in deep['factors']))

    def test_third_order_gain_is_separate_from_a_strong_pair(self):
        for case in ('three_way', 'pair'):
            panel, _ = build_panel(case, 160, 9421)
            report = analyze(panel, BENCHMARK_SETTINGS)
            findings = report['higherOrder']['triples']
            with self.subTest(case=case):
                self.assertEqual(report['higherOrder']['validationDates'], ['2026-07-25', '2026-08-25'])
                if case == 'three_way':
                    real = next(item for item in findings if set(item['keys']) == {'x', 'z', 'w'})
                    self.assertTrue(real['confirmed'], real)
                    self.assertTrue(all(row['interval'][0] > 0 for row in real['validation']))
                else:
                    self.assertTrue(findings)
                    self.assertFalse(any(item['confirmed'] for item in findings), findings)

    def test_ale_excludes_extreme_tail_and_detects_regimes(self):
        dirty, _ = build_panel('dirty', 180, 9421)
        report = analyze(dirty, BENCHMARK_SETTINGS)
        effect = next(item for item in report['effects'] if item['key'] == 'x')
        self.assertGreater(effect['outsideTrainingRows'], 0)
        self.assertLess(effect['range'][1], 27)
        self.assertNotEqual(effect['shape'], 'inverted_u')
        regimes, _ = build_panel('regimes', 180, 9421)
        effect = next(item for item in analyze(regimes, BENCHMARK_SETTINGS)['effects'] if item['key'] == 'x')
        self.assertEqual(effect['shape'], 'regimes')

    def test_malformed_csv_is_rejected_with_row_context(self):
        with self.assertRaisesRegex(ValueError, 'около строки'):
            extract_csv('date,id,y\n2026-01-31,A,"1\n2026-02-28,A,2\n')

    def test_profile_keeps_quartiles_and_missing_markers_and_excludes_camel_case_ids(self):
        panel = extract_csv('date,id,y,customerID,value,sector\n2026-01-31,A,1,7,2,SME\n'
                            '2026-02-28,A,2,8,н/д,SME\n2026-03-31,A,3,9,4,Retail\n')
        self.assertEqual(panel.column('value').quartiles, (2.5, 3.0, 3.5))
        self.assertEqual(panel.column('value').missing, 1)
        self.assertEqual(panel.column('sector').top_levels[0], ('SME', 2))
        report = analyze(panel, {'dateColumn': 'date', 'idColumn': 'id', 'target': 'y'})
        self.assertIn('идентификатор', next(row['reason'] for row in report['featureAudit'] if row['name'] == 'customerID'))

    def test_shapes_grid_and_insufficient_support(self):
        x = np.linspace(0, 10, 11)
        support = np.arange(10, 21)
        cases = {'linear': 4*x, 'u': (x-3)**2, 'inverted_u': -(x-5)**2,
                 'threshold': np.maximum(0, x-5), 'saturation': 1-np.exp(-x)}
        for expected, y in cases.items():
            with self.subTest(expected=expected):
                self.assertEqual(form(x, y, support, 1)[0], expected)
        self.assertEqual(form(x[:4], x[:4], support[:4], 1)[0], 'unconfirmed')
        self.assertEqual(form(x, 0*x, support, 1)[0], 'unconfirmed')

    def test_ale_detects_supported_curves_in_real_fitted_models(self):
        for expected in ('u', 'inverted_u', 'threshold', 'saturation'):
            with self.subTest(expected=expected):
                report = analyze(fixture(expected), {**FIELDS, 'features': ['size', 'rate']})
                effect = next(row for row in report['effects'] if row['key'] == 'size')
                self.assertEqual(effect['shape'], expected, effect)
                self.assertGreaterEqual(effect['stability'], .7)
                self.assertGreaterEqual(effect['support'], 100)

    def test_temporal_training_excludes_both_comparison_dates_and_future_proxies(self):
        report = analyze(fixture('linear', leading=18), FIELDS, diagnostics=False)
        altered = analyze(fixture('linear', leading=18, altered=True), FIELDS, diagnostics=False)
        self.assertEqual(report['model'], altered['model'])
        self.assertEqual(report['selectedFeatures'], altered['selectedFeatures'])
        self.assertEqual(report['quality'], altered['quality'])
        self.assertNotEqual(report['validation'], altered['validation'])
        self.assertIn('size', report['selectedFeatures'])
        audit = {row['name']: row for row in report['featureAudit']}
        self.assertFalse(audit['copy_metric']['eligible'])
        self.assertFalse(audit['next_target']['eligible'])
        self.assertTrue(any('Вне первых' in (row['reason'] or '') for row in audit.values()))
        self.assertEqual({row['date'] for row in report['validation']}, {report['before'], report['after']})
        self.assertLess(max(row['date'] for row in report['quality']), report['before'])
        self.assertAlmostEqual(report['modelChange'], sum(item['value'] for item in report['factors']), places=6)
        self.assertEqual(report['unit'], 'шт.')

    def test_pair_and_category_and_correlation(self):
        cross = analyze(fixture('cross'), {**FIELDS, 'features': ['size', 'rate', 'group']})
        self.assertEqual({cross['interactions'][0][key] for key in ('a', 'b')}, {'size', 'rate'})
        self.assertIsNotNone(cross['interactions'][0]['portfolioChange'])
        mixed = analyze(fixture('mixed'), FIELDS)
        self.assertTrue(any({'size', 'corr_proxy'} <= set(group) for group in mixed['correlated']))
        category = analyze(fixture('categorical'), FIELDS)
        self.assertEqual(max(category['importance'], key=lambda row: row['meanAbsShap'])['key'], 'group')
        self.assertEqual(next(item for item in category['effects'] if item['key'] == 'group')['kind'], 'category')

    def test_response_plots_and_refits_respect_support_and_dependencies(self):
        report = analyze(fixture('u'), {**FIELDS, 'features': ['size', 'rate', 'group']})
        size = next(item for item in report['effects'] if item['key'] == 'size')
        plots = size['plots']
        self.assertFalse(plots['dependencies'])
        self.assertEqual(len(plots['shap']), 120)
        self.assertEqual(len(plots['ice']), 12)
        self.assertTrue(all(line[0]['value'] == 0 and len(line) == len(plots['pdp']) for line in plots['ice']))
        self.assertTrue(all(point['support'] == 120 for point in plots['pdp']))
        self.assertEqual([item['seed'] for item in size['refitShapes']], report['stability']['seeds'])
        self.assertEqual(set(report['stability']['importanceAcrossDates']['features']), {'size', 'rate', 'group'})
        self.assertTrue(all('slope' in point for point in size['points']))
        with patch.dict(os.environ, {'SPECTRUM_RESIDUAL_LIMIT': '.21', 'SPECTRUM_RANK_LIMIT': '.82', 'SPECTRUM_SIGN_LIMIT': '.86'}):
            revised = analyze(fixture('u'), {**FIELDS, 'features': ['size', 'rate', 'group']}, diagnostics=False)
        self.assertEqual(revised['reliabilityThresholds'],
                         {'residualAndAggregate': .21, 'rank': .82, 'sign': .86, 'magnitude': .5,
                          'absoluteResolution': 8 * math.ulp(max(abs(revised['start']), abs(revised['end'])))})
        self.assertEqual(revised['model'], report['model'])
        report = analyze(fixture('mixed'), {**FIELDS, 'features': ['size', 'rate', 'corr_proxy']})
        plots = next(item['plots'] for item in report['effects'] if item['key'] == 'size')
        self.assertIn('corr_proxy', plots['dependencies'])
        self.assertTrue(plots['shap'])
        self.assertFalse(plots['ice'] or plots['pdp'])

    def test_drift_and_no_signal_and_manual_exclusions(self):
        result = analyze(fixture('drift'), {**FIELDS, 'forbidden': ['corr_proxy']}, diagnostics=False)
        self.assertIn('size', [row['key'] for row in result['drift']])
        self.assertNotIn('corr_proxy', result['selectedFeatures'])
        null = analyze(fixture('null'), FIELDS, diagnostics=False)
        self.assertEqual(null['model']['key'], 'median')
        self.assertEqual(null['modelChange'], 0)
        self.assertIn(null['status'], ('caution', 'insufficient'))
        with self.assertRaisesRegex(ValueError, 'отдельную числовую колонку'):
            analyze(fixture('linear'), {**FIELDS, 'aggregation': 'weighted_mean'})

    def test_sign_can_be_unstable_even_when_the_bootstrap_agrees(self):
        def invert_one_refit(training, first, last, features, kinds, name, reference, *, keep_models=False):
            return ({key: [value, -value] for key, value in reference.items()},
                    {'rankCorrelations': [1., 1.], 'refits': 2}, [])

        panel = fixture('threshold')
        settings = {**FIELDS, 'features': ['size', 'rate']}
        with patch.dict(os.environ, {'SPECTRUM_SIGN_LIMIT': '.7'}), \
                patch('service.attribution.stability_checks', side_effect=invert_one_refit):
            report = analyze(panel, settings, diagnostics=False)
        lead = report['factors'][0]
        self.assertGreater(lead['signStability'], .7)
        self.assertEqual(lead['refitSignMatches'], 1)
        self.assertTrue(report['criteria']['stableRank'])
        self.assertFalse(report['criteria']['stableSign'])
        self.assertEqual(report['status'], 'caution')

    def test_date_shared_features_are_checked_as_blocks(self):
        history = StringIO()
        rows = csv.writer(history)
        rng = np.random.default_rng(17)
        rows.writerow(['t', 'k', 'y', 'common_level', 'individual'])
        for month, level in enumerate(rng.uniform(2, 9, 14)):
            day = date(2025 + month // 12, month % 12 + 1, 15)
            for i, value in enumerate(rng.normal(size=45)):
                rows.writerow([day, i, 500 + 50 * level + 4 * value, level, value])
        report = analyze(extract_csv(history.getvalue()), FIELDS)
        grouped = report['marketImportance']
        self.assertEqual(grouped['keys'], ['common_level'])
        self.assertEqual(len(grouped['dates']), 8)
        self.assertLess(grouped['trainedThrough'], min(grouped['dates']))
        self.assertLess(max(grouped['dates']), report['before'])
        self.assertGreater(grouped['value'], 0)
        self.assertIsNone(next(item['value'] for item in report['importance'] if item['key'] == 'common_level'))
        plots = next(item['plots'] for item in report['effects'] if item['key'] == 'common_level')
        self.assertFalse(plots['pdp'])
        self.assertIn('общий для даты', plots['reason'])


if __name__ == '__main__':
    unittest.main()
