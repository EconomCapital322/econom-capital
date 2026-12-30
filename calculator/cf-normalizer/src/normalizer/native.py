"""Bounded v3 bank import. Keep manual, legacy and custom product policies on the reference path."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
from time import perf_counter

import polars as pl
import pyarrow.parquet as pq

from normalizer.processor import OUTPUT_COLUMNS_V3, REQUIRED_SOURCE_COLUMNS
from normalizer.reader import csv_options
from normalizer.writer import parquet_schema


def selected(args, rules):
    if not args.web_portfolio:
        return False
    mode = os.getenv("SPECTRUM_NORMALIZER", "python")
    if mode not in ("python", "cpp"):
        raise ValueError("SPECTRUM_NORMALIZER: python | cpp")
    if mode == "python":
        return False
    if (args.format != "parquet" or args.manual or args.deal_base or args.fixings or
            not args.fallback_fixings or args.policy not in (None, "base") or args.excel_etalon
            or args.risk_buckets or args.prepayment_model == "bvdpk" or args.arrow_stream
            or rules and rules != {("profile", "INDEPENDENT_SUBSIDY"): ("FIXED", "", "")}):
        raise ValueError("Для этого режима требуется SPECTRUM_NORMALIZER=python")
    return True


@dataclass
class BankResult:
    path: Path
    deals: pl.LazyFrame
    count: int
    rejected: int
    metrics: dict


def run(source, folder, binary, profile, threads=None, batch=None):
    threads = int(threads or os.getenv("SPECTRUM_NORMALIZER_THREADS") or
                  os.getenv("SPECTRUM_CFCORE_THREADS") or 4)
    batch = int(batch or os.getenv("SPECTRUM_NORMALIZER_BATCH") or 8192)
    if not 1 <= threads <= 64 or not 1 <= batch <= 65536:
        raise ValueError("Проверьте число потоков (1–64) и пакет нормализатора (1–65536).")
    start = perf_counter()
    options = csv_options(source)
    missing = [k for k in REQUIRED_SOURCE_COLUMNS if k not in options["new_columns"]]
    if missing:
        raise ValueError(f"Отсутствуют обязательные колонки CSV: {', '.join(missing)}")
    folder.mkdir(parents=True, exist_ok=True)
    raw = folder / "source.parquet"
    # This is the permanent string archive used by quarantine/export, not an extra input copy.
    temporary = raw.with_suffix(".partial")
    try:
        pl.scan_csv(source, **options).sink_parquet(temporary, compression="zstd", row_group_size=16384,
                                                   maintain_order=True, engine="streaming")
        temporary.replace(raw)
    finally:
        temporary.unlink(missing_ok=True)
    parsed = perf_counter()
    total = pq.read_metadata(raw).num_rows
    if not total:
        raise ValueError("CSV не содержит сделок. Добавьте строки после заголовка.")
    command = [str(binary.resolve()), "--normalize-bank", str(folder.resolve()),
               str(threads), str(batch), str(int(profile))]
    if os.getenv("SPECTRUM_JOB_PROGRESS") == "1":
        print(f"SPECTRUM_VALIDATE 0 {total}", flush=True)
    # Forward completed batches while the worker is running. Its final line is JSON.
    summary = b""
    with subprocess.Popen(command, stdout=subprocess.PIPE) as process:
        for line in process.stdout:
            if line.startswith(b"SPECTRUM_VALIDATED "):
                done = int(line.split()[1])
                print(f"SPECTRUM_VALIDATE {done} {total}", flush=True)
            else:
                summary = line
        if process.wait():
            raise subprocess.CalledProcessError(process.returncode, command)
    metrics = json.loads(summary)
    normalized = folder / "normalized_deals.parquet"
    schema = parquet_schema(OUTPUT_COLUMNS_V3)
    metadata = pq.read_metadata(normalized)
    count = metadata.num_rows
    rejected = metrics["rejected"]
    if (total != count + rejected or total != metrics["rows"] or
            not schema.equals(metadata.schema.to_arrow_schema()) or
            (rejected and pq.read_metadata(folder / "positions.parquet").num_rows != rejected)):
        raise ValueError("Нарушена схема или число строк после нормализации.")
    metrics.update(csv_archive=parsed-start, seconds=perf_counter()-start, threads=threads, batch=batch)
    print("bank_v3", json.dumps(metrics), flush=True)
    deals = pl.scan_parquet(normalized).with_columns(pl.col("report_dttm", "maturity_dttm").cast(pl.String))
    return BankResult(folder / "quarantine.csv", deals, count, rejected, metrics)
