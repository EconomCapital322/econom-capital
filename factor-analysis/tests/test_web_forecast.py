from pathlib import Path
from tempfile import TemporaryDirectory
import json
import os
import unittest
from unittest.mock import patch

from service import integration as app


class ForecastTest(unittest.TestCase):
    def test_api_forecast_changes_cash_and_saved_run_replays_it(self):
        settings = dict(valuationDate="2026-10-30", periods=4, count=24, monthly=4, seed="4317", liabilityShare=30)

        def market(day):
            value, _ = app.curve_fixture(day, app.CODES, app.BUCKET_LABELS)
            value.update(source="moex", dataProvenance="market")
            return value, json.dumps(value, default=float).encode()

        with TemporaryDirectory() as tmp, patch.dict(os.environ, {"SPECTRUM_CURVES_DIR": tmp}), \
                patch.object(app.CurvesClient, "result", side_effect=market), \
                patch.object(app.CurvesClient, "input_rates") as rates:
            def calculate(name, saved=False):
                folder = Path(tmp) / name
                folder.mkdir()
                run = app.portfolio_history(dict(settings, useSavedCurves=saved), folder, lambda *args: None)
                period = run["periods"][0]
                self.assertEqual(period["projection"]["source"], "moex")
                core = folder / period["date"] / "core"
                self.assertIn("PROJECTION", (core / "events.csv").read_text())
                return [row["amount"] for row in app.read_rows(core / "cashflows.csv")
                        if row["cash_flow_type"] == "INTEREST"]

            rates.return_value = [(0.25, 7), (10, 7)]
            first = calculate("first")
            self.assertEqual(first, calculate("saved", True))
            self.assertEqual(rates.call_count, 4)
            rates.return_value = [(0.25, 10), (10, 10)]
            self.assertNotEqual(first, calculate("second"))

    def test_demo_recovers_only_checked_snapshots_and_preserves_projection_in_zip(self):
        from examples.serve_demo import restore_market
        from service import history, server

        settings = dict(valuationDate="2026-10-30", periods=4, count=24, monthly=4,
                        seed="4317", liabilityShare=30, useSavedCurves=True)
        with TemporaryDirectory() as tmp, patch.dict(os.environ, {"SPECTRUM_CURVES_DIR": tmp}), \
                patch.object(app.CurvesClient, 'input_rates', side_effect=AssertionError('offline')):
            root = Path(tmp)
            restore_market(root, server.atomic_write)
            folder = root / 'first'
            folder.mkdir()
            work = app.portfolio_history(settings, folder, lambda *args: None)
            for item in work['periods']:
                self.assertEqual(item['projection']['source'], 'demo_reconstructed')
                self.assertIn('PROJECTION', (folder / item['date'] / 'core/events.csv').read_text())
            self.assertFalse(list(root.glob("*.nodes.json")))
            archive = history.pack(folder, work['periods'], 'synthetic')
            copy = root / 'copy'
            copy.mkdir()
            restored = history.unpack(archive, copy, lambda *args: None)
            self.assertEqual([p['projection']['sha256'] for p in restored['periods']],
                             [p['projection']['sha256'] for p in work['periods']])
            # Ordinary cached runs with no matching demo input must still fail closed.
            (root / 'demo').rename(root / 'unused')
            empty = root / 'empty'
            empty.mkdir()
            with self.assertRaisesRegex(ValueError, 'Нет исходных точек'):
                app.portfolio_history(settings, empty, lambda *args: None)

    def test_existing_fixed_deals_do_not_depend_on_float_issuance(self):
        settings = dict(count=20, monthly=1, periods=4, valuationDate='2026-09-30',
                        fixed=100, floating=0, demoCurves=True, annuity=100, linear=0, bullet=0)
        with TemporaryDirectory() as tmp:
            fixed, mixed = Path(tmp) / 'fixed', Path(tmp) / 'mixed'
            fixed.mkdir()
            mixed.mkdir()
            app.portfolio_history(settings, fixed, lambda *_: None)
            app.portfolio_history({**settings, 'regimes': [
                {'from': '2026-07-31', 'fixed': 0, 'floating': 100}]}, mixed, lambda *_: None)

            def initial(period, name):
                return [r for r in app.read_rows(period / 'core' / name)
                        if int(r['instrument_id']) <= settings['count']]

            for period in sorted(fixed.glob('20*')):
                for name in ('cashflows.csv', 'discounted_deal_summary.csv'):
                    baseline = initial(period, name)
                    self.assertTrue(baseline)
                    self.assertEqual(baseline, initial(mixed / period.name, name))
            rows = initial(mixed / '2026-07-31', 'cashflows.csv')
            self.assertAlmostEqual(float(rows[0]['year_fraction']), 31 / 365)
