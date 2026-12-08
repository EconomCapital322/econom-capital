import csv
from decimal import Decimal
from io import StringIO
from math import fsum
import unittest

import numpy as np

from service.aggregation import Aggregation
from service.assistant_context import analysis_evidence
from service.attribution import analyze, validate_periods
from service.explanations import fact_library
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

    def test_sum_preserves_small_delta_when_large_changes_cancel(self):
        data = panel([('A', '999999999999999.99', 1), ('B', '-999999999999999.99', 1)],
                     [('A', '0.01', 1), ('B', 0, 1)])
        report = analyze(data, SETTINGS)
        self.assertEqual((report['start'], report['end'], report['change'], report['residual']), (0, .01, .01, .01))
        self.assertEqual(Decimal(report['decimal']['observedMatchedChange']), Decimal('.01'))
        self.assert_reconciles(report)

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

    def test_weighted_mae_rejects_an_apparent_win_over_median(self):
        class Encoder:
            def transform(self, rows):
                return np.array([row['prediction'] for row in rows])

        class FixedFit:
            def predict(self, encoded):
                return encoded

        aggregation = Aggregation('weighted_mean', 'w')
        day = '2026-03-25'
        cohort = [{'observed': 0, 'prediction': 10 if index < 10 else 0, 'numeratorValue': Decimal(0),
                   'denominatorValue': Decimal(100 if index < 10 else 1)} for index in range(30)]
        reports, _ = validate_periods(FixedFit(), Encoder(), {day: cohort}, [day], 5, (), aggregation,
                                      {day: aggregation.totals(cohort)})
        row = reports[0]
        self.assertAlmostEqual(row['mae'], 10000 / 1020)
        self.assertEqual(row['median']['mae'], 5)
        self.assertIs(row['beatsMedian'], False)

    def test_tiny_positive_share_denominator_preserves_units_and_reconciliation(self):
        data = panel([('A', '1e-100', '2e-100')], [('A', '2e-100', '2e-100')])
        report = analyze(data, {**SETTINGS, 'aggregation': 'share', 'denominatorColumn': 'w'})
        self.assertEqual((report['start'], report['end'], report['change']), (50, 100, 50))
        self.assertEqual((report['unit'], report['changeUnit']), ('%', 'п. п.'))
        self.assert_reconciles(report)

    def test_percent_metric_exposes_levels_and_differences_in_distinct_units(self):
        data = panel([('A', 20, 1), ('B', 40, 1)], [('A', 30, 2), ('B', 60, 2)])
        report = analyze(data, {**SETTINGS, 'unit': '%', 'aggregation': 'weighted_mean', 'weightColumn': 'w'})
        self.assertEqual((report['start'], report['end'], report['change']), (30, 45, 15))
        self.assertEqual((report['unit'], report['modelLevelUnit']), ('%', '%'))
        self.assertEqual((report['changeUnit'], report['modelUnit']), ('п. п.', 'п. п.'))
        overview = fact_library(report, {}, ' %')['overview']['text']
        self.assertIn('30,00 %', overview)
        self.assertIn('15,00 п. п.', overview)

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

    def test_zero_weight_and_concentrated_controls_are_flagged_without_masking_scores(self):
        raw = StringIO()
        writer = csv.writer(raw)
        writer.writerow(['date', 'id', 'y', 'w', 'x'])
        for month in range(1, 9):
            for index in range(28):
                weight = (0 if month == 7 else (1e15 if index == 0 else 0)) if month in (7, 8) else index + 1
                x = (index * 7 + month * 3) % 29
                writer.writerow([f'2026-{month:02d}-25', index, 10 + 3*x + (index % 5) / 10, weight, x])
        report = analyze(extract_csv(raw.getvalue()), {**SETTINGS, 'aggregation': 'weighted_mean', 'weightColumn': 'w',
                         'before': '2026-06-25'}, diagnostics=False)
        middle, last = report['validationPeriods'][1:]
        self.assertEqual(middle['effectiveRows'], 0)
        self.assertIsNone(middle['mae'])
        self.assertIsNone(middle['aggregateError'])
        self.assertEqual(last['effectiveRows'], 1)
        self.assertIsNotNone(last['mae'])
        self.assertFalse(last['controlSupported'])
        self.assertFalse(report['criteria']['sufficientControlSupport'])
        self.assertFalse(report['criteria']['aggregationPrecision'])
        self.assertFalse(report['reliable'])
        self.assertEqual(report['validationLoss'], 'weighted_mae')
        rounding = next(item for item in report['structuralEffects'] if item['key'] == 'representation_gap')
        self.assertEqual(rounding['value'], -report['aggregationDetail']['representationGap'])
        evidence = analysis_evidence(report, fact_library(report, {}, ''), {}, '')
        fact = next(item for item in evidence.values() if item['detail'] == 'structure:representation_gap')
        self.assertEqual(fact['group'], 'reconciliation')
        self.assert_reconciles(report)

    def test_intermediate_date_without_control_support_limits_all_aggregation_modes(self):
        raw = StringIO()
        writer = csv.writer(raw)
        writer.writerow(['date', 'id', 'y', 'w', 'x'])
        for month in range(1, 9):
            for index in range(3 if month == 7 else 32):
                x = (index * 7 + month * 3) % 29
                writer.writerow([f'2026-{month:02d}-25', index, 10 + 3*x + (index % 5) / 10, 100 + index, x])
        data = extract_csv(raw.getvalue())
        for kind, columns in (
            ('sum', {}), ('mean', {}), ('weighted_mean', {'weightColumn': 'w'}),
            ('ratio', {'denominatorColumn': 'w'}), ('share', {'denominatorColumn': 'w'}),
        ):
            with self.subTest(aggregation=kind):
                report = analyze(data, {**SETTINGS, **columns, 'aggregation': kind, 'before': '2026-06-25'}, diagnostics=False)
                self.assertEqual([row['controlSupported'] for row in report['validationPeriods']], [True, False, True])
                self.assertFalse(report['criteria']['sufficientControlSupport'])
                self.assertFalse(report['reliable'])
                self.assert_reconciles(report)
