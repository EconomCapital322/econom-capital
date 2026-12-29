from decimal import Decimal
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pyarrow.parquet as pq

from examples.cf_demo.generate import contract, write
from service import single_date


class ContractBoundaryTests(unittest.TestCase):
    def test_calendar_rates_and_closure(self):
        rows = [
            contract(1, maturity_dttm="2026-10-01", interest_rate="0.0000001"),
            contract(2, maturity_dttm="2026-09-30"),
            contract(3, maturity_dttm="2028-02-29", day_convention_cd="ACT/ACT"),
            contract(4, maturity_dttm="2076-09-30", interest_rate="0.99"),
            contract(5, prepayment_schedule="2026-10-10,36500"),
            contract(6, prepayment_schedule="2026-10-10,500 2026-11-10,3500"),
            contract(7, current_principal_amt="0.01"),
            contract(8, current_principal_amt="1000000000000"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "edges.csv"
            write(path, rows)
            run = single_date.calculate_file(path, root, flows_only=True)
            folder = root / ("portfolio-" + run["id"])
            self.assertEqual([(i["dealId"],i["code"]) for i in single_date.preview(folder,{})["issues"]],
                             [("2","INVALID_DATE")])
            summary = pq.read_table(folder / "deal_summary.parquet").to_pylist()
            self.assertEqual(len(summary),7)
            for item in summary:
                self.assertEqual(item["closing_balance"],Decimal(0))
                self.assertEqual(item["opening_principal"],item["total_principal"])
            payments = pq.read_table(folder / "cashflows.parquet").to_pylist()
            # SIMPLE retains the contractual interest date. Only the ten days
            # before full repayment earn interest, with no second principal.
            actual = [(str(row["payment_date"]), row["cash_flow_type"], round(row["amount"], 10))
                      for row in payments if row["instrument_id"] == 5]
            self.assertEqual(actual, [("2026-10-10", "PREPAYMENT", 36500),
                                      ("2027-01-30", "INTEREST", 100)])

    def test_outage_and_retry_without_pv(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"SPECTRUM_CURVES_URL":"http://127.0.0.1:1"}):
            root = Path(tmp)
            path = root / "input.csv"
            write(path,[contract(1)])
            with self.assertRaisesRegex(ValueError, "кривых"):
                single_date.calculate_file(path,root,flows_only=False)
            self.assertEqual(list(root.iterdir()),[path])
            result = single_date.calculate_file(path,root,flows_only=True)
            self.assertEqual(result["count"],1)
