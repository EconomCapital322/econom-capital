import csv
from io import StringIO
from math import fsum
import unittest

import numpy as np

from service.attribution import analyze
from service.panel import extract_csv

SETTINGS = {'dateColumn': 'date', 'idColumn': 'id', 'target': 'y'}


def panel(*snapshots):
    rows = StringIO()
    writer = csv.writer(rows)
    writer.writerow(['date', 'id', 'y', 'w', 'x'])
    for month, snapshot in enumerate(snapshots, 1):
        for key, value, weight in snapshot:
            writer.writerow([f'2026-{month:02d}-25', key, value, weight, 0])
    return extract_csv(rows.getvalue())


class AggregationTest(unittest.TestCase):
    def assert_reconciles(self, report):
        explainable = [report['additions'], report['exclusions'], report['residual'], report['modelChange'] or 0,
                       *(effect['value'] for effect in report.get('structuralEffects', []))]
        self.assertAlmostEqual(fsum(explainable), report['change'], places=9)

    def test_mean_separates_composition_and_count_effects(self):
        data = panel([('A', 10, 1), ('B', 30, 1)], [('A', 20, 1), ('C', 40, 1), ('D', 60, 1)])
        report = analyze(data, {**SETTINGS, 'aggregation': 'mean'})
        self.assertEqual((report['start'], report['end'], report['change']), (20, 40, 20))
        self.assertEqual((report['matched'], report['added'], report['removed']), (1, 2, 1))
        self.assertAlmostEqual(report['additions'], 15)
        self.assertAlmostEqual(report['exclusions'], 5/6)
        self.assertAlmostEqual(report['residual'], 25/6)
        self.assert_reconciles(report)

    def test_weight_changes_book_numerator_and_denominator_separately(self):
        data = panel([('A', 10, 1), ('B', 30, 3)], [('A', 20, 3), ('B', 30, 1)])
        report = analyze(data, {**SETTINGS, 'aggregation': 'weighted_mean', 'weightColumn': 'w'})
        self.assertEqual((report['start'], report['end'], report['change']), (25, 22.5, -2.5))
        self.assertEqual([(item['key'], item['value']) for item in report['structuralEffects']],
                         [('weights_numerator', -7.5), ('weights_denominator', 0)])
        self.assertEqual(report['residual'], 5)
        self.assert_reconciles(report)

    def test_signed_ratio_with_denominator_sign_change(self):
        data = panel([('A', 5, 4), ('B', -2, -2)], [('A', 6, 1), ('C', 4, -3)])
        report = analyze(data, {**SETTINGS, 'aggregation': 'ratio', 'denominatorColumn': 'w'})
        self.assertEqual((report['start'], report['end'], report['change']), (1.5, -5, -6.5))
        self.assertTrue(report['aggregationDetail']['denominatorSignChanged'])
        self.assertEqual(report['residual'], 0)
        self.assertEqual(report['structuralEffects'][0]['value'], -4.875)
        self.assert_reconciles(report)

    def test_share_converts_to_percent_and_rejects_invalid_rows(self):
        settings = {**SETTINGS, 'aggregation': 'share', 'denominatorColumn': 'w'}
        report = analyze(panel([('A', 2, 8)], [('A', 3, 5)]), settings)
        self.assertEqual((report['unit'], report['modelUnit'], report['start'], report['end']), ('%', '', 25, 60))
        self.assert_reconciles(report)
        with self.assertRaisesRegex(ValueError, 'числитель не больше'):
            analyze(panel([('A', 9, 8)], [('A', 3, 5)]), settings)

    def test_zero_endpoint_rejects_but_undefined_intermediate_stays_a_gap(self):
        settings = {**SETTINGS, 'aggregation': 'ratio', 'denominatorColumn': 'w'}
        data = panel([('A', 1, 1)], [('A', 2, 1), ('B', 2, '-0.9999999999999')], [('A', 2, 2)])
        with self.assertRaisesRegex(ValueError, 'знаменатель'):
            analyze(data, {**settings, 'before': '2026-02-25'})
        report = analyze(data, {**settings, 'before': '2026-01-25'})
        self.assertIsNone(report['timeline'][1]['value'])
        self.assertEqual(report['change'], 0)
        self.assert_reconciles(report)

    def test_weights_require_complete_values_and_nonnegative_exposures(self):
        settings = {**SETTINGS, 'aggregation': 'weighted_mean', 'weightColumn': 'w'}
        with self.assertRaisesRegex(ValueError, 'Заполните'):
            analyze(panel([('A', 1, 'н/д')], [('A', 2, 2)]), settings)
        with self.assertRaisesRegex(ValueError, 'неотрицательными'):
            analyze(panel([('A', 1, -3)], [('A', 2, 2)]), settings)

    def test_denominator_crossing_inside_the_window_is_reported(self):
        data = panel([('A', 2, 5)], [('A', 1, -10)], [('A', 3, 5)])
        report = analyze(data, {**SETTINGS, 'aggregation': 'ratio',
                                'denominatorColumn': 'w', 'before': '2026-01-25'})
        self.assertTrue(report['aggregationDetail']['denominatorSignChanged'])
        self.assertAlmostEqual(report['change'], .2)
        self.assert_reconciles(report)

    def test_weighted_ml_projects_shap_and_holdout_errors_into_the_aggregate(self):
        rng = np.random.default_rng(8143)
        raw = StringIO()
        writer = csv.writer(raw)
        writer.writerow(['date', 'id', 'y', 'w', 'x'])
        for month in range(1, 9):
            for i, x in enumerate(rng.uniform(0, 10, 80)):
                y = 10 + 3*x + rng.normal(0, .1)
                writer.writerow([f'2026-{month:02d}-25', i, y, 1 + i % 3 + month/4, x])
        report = analyze(extract_csv(raw.getvalue()),
                         {**SETTINGS, 'aggregation': 'weighted_mean', 'weightColumn': 'w'}, diagnostics=False)
        self.assertEqual(report['selectedFeatures'], ['x'])
        self.assertAlmostEqual(report['modelChange'], fsum(item['value'] for item in report['factors']), places=9)
        self.assertAlmostEqual(report['validation'][-1]['observedTotal'], report['end'], places=9)
        self.assert_reconciles(report)
