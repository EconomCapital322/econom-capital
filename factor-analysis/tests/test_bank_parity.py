"""Compare both normalizers with identical native cashflow and discounting settings."""
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock, patch
from zipfile import ZipFile

import pyarrow.parquet as pq

from service import single_date as bank


class BankParity(unittest.TestCase):
    def test_progress_and_absolute_deadline(self):
        timeout = bank.subprocess.TimeoutExpired("test", 1)
        proc = Mock()
        proc.communicate.side_effect = [timeout, timeout, (None, "")]
        progress = Mock()
        with tempfile.TemporaryDirectory() as tmp, patch.object(bank.time, "monotonic", side_effect=[0, 1, 7201]), \
                patch.object(bank.subprocess, "Popen") as launch, patch.object(bank.os, "killpg", create=True) as kill:
            launch.return_value.__enter__.return_value = proc
            with self.assertRaisesRegex(ValueError, "два часа"):
                bank._run_normalizer(["test"], {}, Path(tmp), True, progress, ())
            if os.name == "nt":
                proc.kill.assert_called_once()
            else:
                kill.assert_called_once_with(proc.pid, bank.signal.SIGKILL)
            self.assertEqual(proc.communicate.call_count, 3)

    def test_same_snapshot_and_contracts(self):
        try:
            binary = bank.core_path()
        except ValueError:
            if os.environ.get("SPECTRUM_REQUIRE_CORE_IN_TESTS"):
                raise
            self.skipTest("missing cfcore")
        if not json.loads(bank.subprocess.check_output([str(binary), "--features"])).get("bank_v3"):
            self.skipTest("requires bank_v3")
        examples = Path(__file__).resolve().parents[1] / "examples"
        with ZipFile(examples / "demo-market.zip") as archive:
            snapshot = archive.read("2026-09-30.json")

        class Snapshot(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                if "/input-rates?" in self.path:
                    # Deterministic synthetic forward inputs for the CBKEY1M branch.
                    self.wfile.write(json.dumps(dict(reportDate="2026-09-30", source="moex",
                        dataProvenance="market", available=True, points=[
                            dict(tenorYears=0.1, ratePercent=11),
                            dict(tenorYears=5, ratePercent=12)])).encode())
                else:
                    self.wfile.write(snapshot)

        with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), Snapshot) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                for name in ("mixed", "extended"):
                    folders = []
                    for mode in ("python", "cpp"):
                        with patch.dict(os.environ, SPECTRUM_NORMALIZER=mode, SPECTRUM_NORMALIZER_BATCH="3",
                                        SPECTRUM_CURVES_URL=f"http://127.0.0.1:{server.server_port}"):
                            result = bank.calculate_file(examples / "cf_demo" / f"{name}.csv",
                                                         Path(tmp), flows_only=False)
                            folders.append(Path(tmp) / ("portfolio-" + result["id"]))
                    left, right = folders
                    for table in left.glob("*.parquet"):
                        self.assertTrue(pq.read_table(table).equals(pq.read_table(right / table.name)), table.name)
                    for query in ({"tab": "overview"}, {"tab": "gap"}, {"deal": "1"}, {"scenario": "parallel_up"}):
                        a, b = [bank.preview(folder, query) for folder in folders]
                        for item in (a, b):
                            item.pop("elapsedSeconds", None)
                        self.assertEqual(a, b)
            finally:
                server.shutdown()
