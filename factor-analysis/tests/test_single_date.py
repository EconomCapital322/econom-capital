import os
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from service import single_date as bank


HEADER = ("deal_id;currency_id;report_dttm;deal_dttm;maturity_dttm;current_principal_amt;"
          "discriminator;rate_type_cd;interest_rate;day_convention_cd;accrued_interest;side;principal_payment\n")
FIXED = "RUB;2023-12-31;2023-12-01;2024-02-01;36500;SIMPLE;FIXED;.1;ACT/365;0;"
PAIR = HEADER + f"1;{FIXED}ASSET;\n2;{FIXED}LIABILITY;\n"


class SingleDateTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_no_pv_cancels_opposite_sides_and_signs_detail(self):
        with patch.dict(os.environ, {"CURVES_API_URL": "http://127.0.0.1:1"}):
            result = bank.calculate(PAIR, self.root, flows_only=True)
        folder = self.root / ("portfolio-" + result["id"])
        view = bank.preview(folder, {})
        metrics = bank.preview(folder, {"tab": "overview"})["indicators"]
        self.assertIsNone(metrics["pv01"])
        self.assertAlmostEqual(float(metrics["wal"]), 32 / 365)
        self.assertEqual(Decimal(metrics["rates"]["ASSET"]), 10)
        gaps = bank.preview(folder, {"tab": "gap"})["liquidity"]
        self.assertEqual(len(gaps), 6)
        self.assertEqual(Decimal(gaps[1]["incoming"]), 36820)
        self.assertEqual(Decimal(gaps[1]["outgoing"]), -36820)
        self.assertEqual(Decimal(gaps[-1]["cumulative"]), 0)
        self.assertEqual({key for key, _ in gaps[1]["leaders"]}, {"1", "2"})
        self.assertEqual(Decimal(view['months'][0][1]), 0)
        self.assertEqual(view['comparison'], [])
        self.assertEqual(view['sides'], {'ASSET': 1, 'LIABILITY': 1})
        self.assertEqual(Decimal(view['components']['2024-02']['CLOSE']), 0)
        self.assertEqual(bank.preview(folder, {'side': 'LIABILITY'})['ids'], ['2'])
        self.assertEqual(bank.preview(folder, {'side': 'ASSET', 'search': '2'})['total'], 0)
        with self.assertRaises(ValueError):
            bank.preview(folder, {'side': 'UNKNOWN'})
        for deal, sign in [('1', 1), ('2', -1)]:
            detail = bank.preview(folder, {'deal': deal})
            self.assertEqual(Decimal(detail['months'][0][1]), sign * 36820)
            self.assertEqual([Decimal(v) for _,v in detail['balances']], [36500, 0])
            label, amount, _, rows = detail['buckets'][0]
            self.assertEqual(label, '3m')
            self.assertEqual(Decimal(amount), sign * 36820)
            self.assertEqual({row[1]: Decimal(row[2]) for row in rows},
                             {'INTEREST': sign * 320, 'CLOSE': sign * 36500})

    def test_progress_counts_input_then_valid_contracts_then_index(self):
        updates = []
        text = HEADER + ''.join(f"{i};{FIXED}ASSET;\n" for i in range(1, 16386))
        text += f"16386;{FIXED.replace('RUB', 'USD')}ASSET;\n"
        result = bank.calculate(text, self.root, flows_only=True,
                                progress=lambda done, total, msg, phase: updates.append((phase, done, total)))
        self.assertEqual(result["rejectedDeals"], 1)
        self.assertEqual(list(dict.fromkeys(u[0] for u in updates)), ["validate", "compute", "index"])
        self.assertIn(("validate", 8192, 16386), updates)
        self.assertIn(("validate", 16386, 16386), updates)
        self.assertIn(("compute", 16384, 16385), updates)
        self.assertIn(("compute", 16385, 16385), updates)
        self.assertEqual(updates[-1], ("index", 16385, 16385))
        self.assertFalse(list(self.root.rglob("progress.log")))

    def test_legacy_unsided_snapshot_requires_recalculation(self):
        (self.root / 'deal_summary.csv').write_text('instrument_id\n1\n')
        (self.root / 'dates.json').write_text('{"1":"2023-12-31"}')
        with self.assertRaisesRegex(ValueError, 'Загрузите CSV повторно'):
            bank.preview(self.root, {})

    def test_quarantine_and_core_errors_are_visible_without_partial_results(self):
        text = HEADER + f"20;{FIXED}ASSET;2024-02-01,40000\n32;{FIXED.replace('RUB', 'USD')}ASSET;\n"
        with self.assertRaises(bank.PortfolioRejected) as caught:
            bank.calculate(text, self.root, flows_only=True)
        self.assertEqual({(r['dealId'], r['stage'], r['code']) for r in caught.exception.issues},
                         {('32', 'normalization', 'UNSUPPORTED_CURRENCY'),
                          ('20', 'calculation', 'SCHEDULE_SUM_MISMATCH')})
        self.assertFalse(list(self.root.iterdir()))

    def test_pv_rejection_before_curve_fetch(self):
        with self.assertRaises(bank.PortfolioRejected) as caught:
            bank.calculate(HEADER + f"2;{FIXED.replace('RUB', 'USD')}ASSET;\n", self.root)
        issue = caught.exception.issues[0]
        self.assertEqual((issue['dealId'], issue['code'], issue['field']), ('2', 'UNSUPPORTED_CURRENCY', 'currency_id'))
        self.assertFalse(list(self.root.iterdir()))

    def test_paged_parquet_and_streaming_csv(self):
        import csv
        import io
        import pyarrow.parquet as pq
        from service import bank_store as store

        count = store.GROUP + 7
        text = HEADER + ''.join(f"{i};{FIXED}ASSET;\n" for i in range(1, count + 1))
        result = bank.calculate(text, self.root, flows_only=True)
        folder = self.root / ("portfolio-" + result["id"])
        self.assertFalse(list(folder.glob('*.csv')))
        self.assertEqual(pq.read_metadata(folder / 'cashflows.parquet').num_rows, count * 2)
        first = bank.preview(folder, {})
        self.assertEqual(first["total"], count)
        self.assertEqual(len(first["ids"]), store.PAGE)
        last = bank.preview(folder, {"page": first["pages"]})
        self.assertEqual(last["ids"][-1], str(count))
        self.assertEqual(last["months"], first["months"])
        self.assertEqual(Decimal(first["months"][0][1]), count * 36820)
        self.assertEqual(bank.preview(folder, {"search": str(count)})["ids"], [str(count)])
        self.assertEqual(bank.preview(folder, {"search": "999999"})["ids"], [])
        self.assertEqual(bank.preview(folder, {"deal": str(count)})["ids"], [str(count)])
        for query in ({"deal": "123456789"}, {"page": -1}, {"page": True}, {"scenario": "fake"}, {"search": "%"}):
            with self.assertRaises(ValueError):
                bank.preview(folder, query)

        # A tiny batch catches duplicated headers and lost rows at boundaries.
        with patch.object(store, "BATCH", 111):
            out = io.BytesIO()
            store.write_csv(folder, "cashflows", out)
            rows = list(csv.DictReader(io.StringIO(out.getvalue().decode('utf-8-sig'))))
            self.assertEqual(len(rows), count * 2)
            self.assertEqual(rows[-1]['instrument_id'], str(count))
            self.assertEqual(Decimal(rows[-1]['amount']), 36500)

    def test_payment_pages_and_fallback_for_csv_only_binary(self):
        from service import bank_store as store

        with patch.object(bank.subprocess, "check_output", return_value='{"parquet": false}'):
            result = bank.calculate(PAIR, self.root, flows_only=True)
        folder = self.root / ("portfolio-" + result["id"])
        with patch.object(store, "PAYMENTS", 1):
            first = bank.preview(folder, {"deal": "2"})
            second = bank.preview(folder, {"deal": "2", "paymentPage": 2})
            self.assertEqual(first['paymentPages'], 2)
            self.assertEqual(first['months'], second['months'])
            self.assertEqual(first['buckets'][0][3][0][1], "INTEREST")
            self.assertEqual(second['buckets'][0][3][0][1], "CLOSE")
            with patch.object(store, "slice_rows", wraps=store.slice_rows) as read:
                page = bank.preview(folder, {"deal": "2", "paymentPage": 2, "paymentsOnly": True})
                self.assertEqual(read.call_args.args[1:3], (3, 1))
                self.assertEqual(page["buckets"], second["buckets"])
                self.assertNotIn("months", page)

    def test_independent_subsidy_is_automatic_and_visible(self):
        # Deliberately different ID and coupon. No external API or forecast is needed for this test.
        text = (HEADER.strip() + ';base_indicator;interest_payment;sub_rate_type_cd;sub_interest_rate;'
                'sub_float_indicator;sub_base_indicator_rate;sub_payment_rule_period_cd;'
                'sub_repricing_rule_start_dttm;sub_repricing_rule_period_cd\n'
                '810;RUB;2023-12-31;2023-12-01;2024-02-01;36500;SIMPLE;FLOAT;.12;ACT/365;0;ASSET;;'
                'CBKEY1M;2024-01-11;FLOAT;.03;CBKEY1M;.04;ENDDATE;2023-12-01;1M\n')
        with patch.dict(os.environ, {"https_proxy": "http://127.0.0.1:1", "no_proxy": ""}):
            result = bank.calculate(text, self.root, flows_only=True)
        view = bank.preview(self.root / ("portfolio-" + result["id"]), {"deal": "810"})
        self.assertEqual(view["warnings"]["INDEPENDENT_SUBSIDY_PROFILE"], 1)
        self.assertEqual(view["forecast"]["status"], "flat")
        self.assertEqual(Decimal(view['deals'][0][2]), 384)
        self.assertTrue(any(r[1] == "SUBSIDY" for group in view["buckets"] for r in group[3]))

    def test_mixed_dates_do_not_publish(self):
        text = PAIR.replace("2;RUB;2023-12-31", "2;RUB;2023-12-30")
        with self.assertRaises(ValueError):
            bank.calculate(text, self.root, flows_only=True)
        self.assertFalse(list(self.root.iterdir()))

    def test_pv_matches_cli_with_precision_and_scenario_signs(self):
        import csv
        from io import BytesIO, StringIO
        import json
        import pyarrow.parquet as pq
        from service import bank_store as store
        from normalizer.discounting import discount_flows
        from normalizer.curves import validate_result
        from datetime import date
        from zipfile import ZipFile
        from examples.serve_demo import BUNDLE

        day = "2026-09-30"
        with ZipFile(BUNDLE) as archive:
            raw = archive.read(day + ".json")
        curves = validate_result(json.loads(raw, parse_float=Decimal), date.fromisoformat(day))
        text = PAIR.replace("2023-12-31", day).replace("2024-02-01", "2027-01-30").replace("36500", "71375.29")
        baseline = bank.calculate(text, self.root, flows_only=True)
        reference = self.root / ("portfolio-" + baseline["id"])
        normalized = [dict(deal_id=str(i), report_dttm=day, currency_id="RUB", side=side)
                      for i, side in [(1, "ASSET"), (2, "LIABILITY")]]
        discount_flows(reference, normalized, curves, "all", flows_format="parquet")

        # Use the same calculated core rows, changing only the output transport.
        source = self.root / "source"
        (source / "core").mkdir(parents=True)
        (source / "curves").mkdir()
        (source / "curves/standard-result.json").write_bytes(raw)
        (source / "normalized_deals.csv").write_text(
            "deal_id;report_dttm;side\n1;2026-09-30;ASSET\n2;2026-09-30;LIABILITY\n")
        (source / "warnings.csv").write_text("deal_id,field,warning_code\n")
        stream = BytesIO()
        store.write_csv(reference, 'deal_summary', stream)
        (source / 'core/deal_summary.csv').write_bytes(stream.getvalue())
        (reference / 'cashflows.parquet').rename(source / 'core/cashflows.parquet')
        result = self.root / 'pv'
        result.mkdir()
        with patch.object(store, "GROUP", 1), patch.object(store, "BATCH", 3):
            store.create(source, result, {"deals_ok": 2, "flows": 4}, False, lambda *_: None)
            overview = bank.preview(result, {"tab": "overview"})
            self.assertAlmostEqual(float(overview["indicators"]["pv01"]), 0)
            for key, side in (("1", "ASSET"), ("2", "LIABILITY")):
                ranked = overview["concentration"][side]
                self.assertEqual(ranked["rows"][0][0], key)
                self.assertEqual(Decimal(ranked["rows"][0][1]).copy_abs(), Decimal(ranked["total"]))
            panel = bank.preview(result, {"scenario": "parallel_up"})
            self.assertTrue(all(Decimal(row[1]) == 0 for row in panel['comparison']))
            self.assertEqual(len(panel['comparison']), 7)
            expected = {(r['instrument_id'], r['curveCode']): Decimal(r['present_value'])
                        for r in bank.records(reference / "discounted_deal_summary.csv")}
            for row in panel['deals']:
                self.assertEqual(Decimal(row[-1]), expected[row[0], "parallel_up"])
            self.assertLess(Decimal(panel['deals'][1][-1]), 0)
            view = bank.preview(result, {"deal": "2"})
            self.assertEqual(Decimal(view['comparison'][0][1]), expected["2", "base"])
            from decimal import localcontext
            with localcontext(prec=60):
                cash = sum(Decimal(r['present_value']) for r in bank.records(reference / 'discounted_cashflows.csv')
                           if r['instrument_id'] == "2" and r['curveCode'] == "base")
                self.assertEqual(Decimal(view['months'][0][2]), cash)
            csv_out, parquet = BytesIO(), BytesIO()
            store.write_csv(result, "discounted_cashflows", csv_out)
            store.write_discounted_parquet(result, parquet)
            streamed = list(csv.DictReader(StringIO(csv_out.getvalue().decode('utf-8-sig'))))
            self.assertEqual(streamed, list(bank.records(reference / 'discounted_cashflows.csv')))
            from service import bank_export
            selected = BytesIO()
            bucket = streamed[0]["bucketLabel"]
            bank_export.write(result, "discounted_cashflows", "csv", selected,
                              dict(deal=1, scenario="base", bucket=bucket))
            subset = list(csv.DictReader(StringIO(selected.getvalue().decode("utf-8-sig"))))
            self.assertTrue(subset)
            self.assertEqual(subset, [r for r in streamed if r["instrument_id"] == "1"
                                      and r["curveCode"] == "base" and r["bucketLabel"] == bucket])
            self.assertEqual([str(row['present_value']) for row in pq.ParquetFile(parquet).read().to_pylist()],
                             [row['present_value'] for row in streamed])
        self.assertEqual(bank.preview(result, {"scenario": "parallel_up"})["deals"], panel["deals"])
        (result / "curves.json").rename(self.root / "missing.json")
        with self.assertRaises(FileNotFoundError):
            bank.preview(result, {})

    def test_partial_with_grid_matches_clean_reference_and_skips_payment_scan(self):
        import json
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from zipfile import ZipFile
        import pyarrow.parquet as pq
        from examples.serve_demo import BUNDLE
        from service import bank_store as store

        with ZipFile(BUNDLE) as archive:
            raw = archive.read("2026-09-30.json")

        class Snapshot(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(raw)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Snapshot)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        day = FIXED.replace("2023-12-31", "2026-09-30").replace("2024-02-01", "2027-01-30")
        clean = [f"{i};{day.replace('36500', str(35000+i))}{'ASSET' if i%3 else 'LIABILITY'};\n"
                 for i in range(1, 1031)]
        mixed = clean.copy()
        mixed.insert(0, f"1500;{day}ASSET;2027-01-30,40000\n")
        mixed.insert(1024, f"1501;{day}ASSET;2027-01-30,40000\n")
        mixed.extend(f"{i};{day.replace('RUB', 'USD')}ASSET;\n" for i in range(2000, 2055))
        flags = json.loads(bank.subprocess.check_output([str(bank.core_path()), "--features"]))
        with patch.dict(os.environ, {"SPECTRUM_CURVES_URL": f"http://127.0.0.1:{server.server_port}"}):
            with patch.dict(os.environ, {"SPECTRUM_NORMALIZER": "cpp" if flags.get("bank_v3") else "python"}):
                result = bank.calculate(HEADER + ''.join(mixed), self.root)
            with patch.dict(os.environ, {"SPECTRUM_NORMALIZER": "python"}), \
                    patch.object(bank.subprocess, "check_output", return_value=json.dumps(dict(flags, portfolio=False))):
                ref = bank.calculate(HEADER + ''.join(clean), self.root)
        self.assertEqual((result["totalDeals"], result["count"], result["rejectedDeals"]), (1087, 1030, 57))
        self.assertEqual(result["calculationStatus"], "partial_success")
        folder, baseline = [self.root / ("portfolio-" + run["id"]) for run in (result, ref)]
        import io
        import csv
        diagnostic = io.BytesIO()
        store.write_csv(folder, "errors", diagnostic)
        errors = list(csv.DictReader(io.StringIO(diagnostic.getvalue().decode("utf-8-sig"))))
        self.assertEqual(len({r["record"] for r in errors}), 57)
        self.assertEqual(len(errors), 57)
        self.assertEqual({row["deal_id"] for row in errors if row["stage"] == "calculation"}, {"1500", "1501"})
        if flags.get("portfolio"):
            with patch.object(store, "portfolio_analytics", side_effect=AssertionError("repeated payment scan")), \
                    patch.object(store, "concentration", side_effect=AssertionError("repeated PV scan")):
                overview = bank.preview(folder, {"tab": "overview"})
                bank.preview(folder, {"tab": "gap"})
                self.assertEqual(overview["engine"], "cfcore")
        for table in ("cashflows", "deal_summary", "discounted_deal_summary"):
            left, right = [pq.read_table(d / (table + ".parquet")) for d in (folder, baseline)]
            if table == "discounted_deal_summary":
                self.assertEqual([Decimal(x) for x in left["present_value"].to_pylist()],
                                 [Decimal(x) for x in right["present_value"].to_pylist()])
                left, right = [t.drop(["present_value"]) for t in (left, right)]
            self.assertTrue(left.equals(right), table)
        view, expected = [bank.preview(d, {"tab": "overview"}) for d in (folder, baseline)]
        self.assertEqual(len(view["issues"]), 50)
        self.assertEqual(view["comparison"], expected["comparison"])
        self.assertEqual(view["months"], expected["months"])
        self.assertEqual(view["concentration"], expected["concentration"])
        for name in ("wal", "pv01"):
            self.assertLess(abs(Decimal(view["indicators"][name]) - Decimal(expected["indicators"][name])),
                            Decimal("1e-25"))
        self.assertEqual(bank.preview(folder, {"tab": "gap"})["liquidity"],
                         bank.preview(baseline, {"tab": "gap"})["liquidity"])
        self.assertEqual(bank.preview(folder, {"deal": "1025"})["buckets"],
                         bank.preview(baseline, {"deal": "1025"})["buckets"])
