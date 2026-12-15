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
