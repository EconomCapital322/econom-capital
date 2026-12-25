"""Check the offline generator against the curves team's saved workbook values."""

from datetime import date
from decimal import Decimal, localcontext
import json
from pathlib import Path
import unittest
from uuid import NAMESPACE_URL, uuid5

from service.fixtures import FIXTURE_METHOD, curve_fixture
from service.integration import BUCKET_LABELS, CODES, curve_metadata, validated_snapshot_curves


DAY = date(2026, 9, 30)
EXCEL = Path(__file__).resolve().parents[2] / 'curves-module/stress/internal/stress/testdata/excel.json'


class CurveFixtureTest(unittest.TestCase):
    def test_grid_stresses_and_discount_factors(self):
        oracle = json.loads(EXCEL.read_bytes(), parse_float=Decimal)
        with localcontext(prec=10):
            value, raw = curve_fixture(DAY, CODES, BUCKET_LABELS)
        self.assertEqual(value, validated_snapshot_curves(json.loads(raw, parse_float=Decimal), DAY))
        self.assertEqual(value['usedParameters'], {'mode': 'standard', **oracle['parameters']})
        self.assertEqual(value['dataProvenance'], 'synthetic')
        self.assertEqual(curve_metadata(value)['fixtureMethod'], FIXTURE_METHOD)
        grid = [(p['bucket_label'], p['tenor_years']) for p in oracle['base']]
        curves = {c['curveCode']: c['points'] for c in value['curves']}
        self.assertEqual(tuple(curves), CODES)
        self.assertEqual(len(grid), 23)
        for code, points in curves.items():
            self.assertEqual([(p['bucketLabel'], p['tenorYears']) for p in points], grid)
            with localcontext(prec=34):
                for p in points:
                    expected = (-p['ratePercent'] * p['tenorYears'] / 100).exp()
                    self.assertEqual(p['discountFactor'], expected, (code, p['bucketLabel']))

        # The levels are synthetic. Compare shocks, which are independent of the starting rates.
        for scenario in oracle['expected_curves']:
            code = scenario['code']
            for base, stress, ref, rate in zip(curves['base'], curves[code], oracle['base'], scenario['rates'], strict=True):
                self.assertAlmostEqual(stress['ratePercent'] - base['ratePercent'], rate - ref['rate_percent'],
                                       delta=oracle['numeric_policy']['absolute_tolerance'],
                                       msg=(code, base['bucketLabel']))

    def test_stable_new_identity_and_unchanged_synthetic_levels(self):
        result, raw = curve_fixture(DAY, CODES, BUCKET_LABELS)
        self.assertEqual(raw, curve_fixture(DAY, CODES, BUCKET_LABELS)[1])
        old_id = str(uuid5(NAMESPACE_URL, 'spectrum-offline-example-' + DAY.isoformat()))
        self.assertNotEqual(result['runId'], old_id)
        for i, point in enumerate(result['curves'][0]['points']):
            self.assertEqual(point['ratePercent'], Decimal(str(round(11 + (DAY.month % 7) / 3 + i / 9, 8))))
        legacy = {**result, 'runId': old_id}
        del legacy['fixtureMethod']
        self.assertNotIn('fixtureMethod', curve_metadata(validated_snapshot_curves(legacy, DAY)))
        with self.assertRaisesRegex(ValueError, 'сеткой'):
            curve_fixture(DAY, CODES, BUCKET_LABELS[::-1])
