import csv
from io import BytesIO, StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import pyarrow as pa
import pyarrow.parquet as pq

from examples.cf_demo.generate import examples, write
from service import bank_archive as archive, bank_export as export, bank_store, single_date


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.token = "a" * 32
        self.folder = self.root / ("portfolio-" + self.token)
        self.folder.mkdir()
        (self.folder / "portfolio.json").write_text("{}")

    def test_removal_rejects_traversal_links_and_active_reads(self):
        with self.assertRaises(ValueError):
            archive.remove(self.root, "../")
        other = self.root / "other"
        other.write_text("safe")
        link = self.folder / "alias"
        link.symlink_to(other)
        with self.assertRaises(ValueError):
            archive.remove(self.root, self.token)
        link.unlink()
        with archive.reading(self.root, self.token, export=True):
            with self.assertRaises(archive.Busy):
                archive.remove(self.root, self.token)
        self.assertEqual(archive.remove(self.root, self.token), 2)
        with self.assertRaises(FileNotFoundError):
            archive.remove(self.root, self.token)
        self.assertEqual(other.read_text(), "safe")

    def test_reserve_and_filter_contract(self):
        with patch.object(archive, "MIN_FREE", 10**20), self.assertRaises(ValueError):
            archive.check_space(self.root, 1)
        for args in ({"deal":["1","2"]}, {"deal":["9223372036854775808"]}, {"bucket":["bad"]},
                     {"scenario":["base"]}, {"rows":["1"]}):
            with self.assertRaises(ValueError):
                export.options("cashflows", "csv", args)

    def test_zip_record_boundaries_and_formula_protection(self):
        for size in (0, 1, 3, 4, 6, 8):
            with self.subTest(size=size), patch.object(bank_store, "BATCH", 2):
                source = pa.table({"deal_id": pa.array(["001", "=x", "a,\nb", "-2", " +1+2", "6", "7", "8"][:size],
                                                        type=pa.string())})
                pq.write_table(source, self.folder / "source.parquet")
                raw, packed = BytesIO(), BytesIO()
                export.write(self.folder, "source", "csv", raw, {})
                export.write(self.folder, "source", "zip", packed, {"rows":3})
                def rows(data):
                    self.assertTrue(data.startswith(b"\xef\xbb\xbf"))
                    return list(csv.reader(StringIO(data.decode("utf-8-sig"))))
                full = rows(raw.getvalue())
                self.assertEqual(full[0], ["deal_id"])
                with ZipFile(packed) as parts:
                    manifest = json.loads(parts.read("manifest.json"))
                    self.assertEqual(manifest["total"],size)
                    self.assertEqual(manifest["parts"],(size+2)//3)
                    merged = []
                    for i,count in enumerate(manifest["rowsPerPart"],1):
                        part = rows(parts.read(f"source_part_{i:03d}.csv"))
                        self.assertEqual(part[0],full[0])
                        self.assertEqual(len(part)-1,count)
                        merged.extend(part[1:])
                    self.assertEqual(merged,full[1:])
                    if size >= 3:
                        self.assertEqual(merged[:3], [["001"], ["'=x"], ["a,\nb"]])

    def test_rejected_snapshot_has_no_financial_results(self):
        source = self.root / "input.csv"
        write(source, examples()["rejected"])
        with self.assertRaises(single_date.PortfolioRejected) as caught:
            single_date.calculate_file(source, self.root, flows_only=True, retain_failure=True)
        folder = self.root / ("portfolio-" + caught.exception.archive)
        meta = single_date.preview(folder, {})
        self.assertEqual((meta["count"],meta["rejectedDeals"]), (0,6))
        self.assertFalse((folder / "cashflows.parquet").exists())
        recovered = BytesIO()
        export.write(folder, "rejected", "parquet", recovered, {})
        self.assertEqual(pq.ParquetFile(recovered).read()["deal_id"].to_pylist(),
                         ["8","9","10","11","011",None])
        self.assertEqual(pq.read_table(folder / "errors.parquet")["record"].to_pylist(), list(range(1,7)))
