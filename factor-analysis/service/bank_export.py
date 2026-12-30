"""Streaming downloads for immutable bank snapshots."""
from contextlib import closing, ExitStack
import csv
import io
import json
import re
import zipfile

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as arrow_csv
import pyarrow.parquet as pq

from . import bank_store as store
from .integration import CODES


def options(name, fmt, query):
    allowed = set()
    if name in store.FILES:
        allowed.add("deal")
    if name.startswith("discounted_"):
        allowed.add("scenario")
    if name.endswith("cashflows"):
        allowed.add("bucket")
    if fmt == "zip":
        allowed.add("rows")
    if set(query) - allowed or any(len(values) != 1 for values in query.values()):
        raise ValueError("Проверьте фильтры выгрузки.")
    params = {k: v[0] for k, v in query.items()}
    if fmt == "zip" and params.get("rows") not in {"100000", "500000", "1000000"}:
        raise ValueError("Выберите размер части CSV.")
    if "scenario" in params and params["scenario"] not in CODES:
        raise ValueError("Неизвестный сценарий.")
    if "bucket" in params and params["bucket"] not in (*store.LABELS, "На дату отчёта", "Более 50 лет"):
        raise ValueError("Неизвестный бакет.")
    if "deal" in params:
        key = params["deal"]
        if not re.fullmatch(r"-?[0-9]{1,19}", key) or not -(2**63) <= int(key) < 2**63:
            raise ValueError("Неверный ID сделки.")
        params["deal"] = int(key)
    return params


def rejected_batches(folder):
    with pq.ParquetFile(folder / "errors.parquet") as errors, pq.ParquetFile(folder / "source.parquet") as source:
        records = (v for part in errors.iter_batches(store.BATCH, columns=["record"])
                   for v in part.column(0).to_pylist())
        current = next(records, None)
        offset = 1
        for batch in source.iter_batches(store.BATCH):
            indices = []
            while current is not None and current < offset + len(batch):
                indices.append(current - offset)
                current = next(records, None)
            if indices:
                yield batch.take(pa.array(indices))
            if current is None:
                return
            offset += len(batch)


def indexed_batches(folder, name, entry):
    _, pos, start, size, _ = entry
    if name != "cashflows":
        size = len(CODES) if name == "discounted_deal_summary" else 1
        start = pos * size
    path = folder / (name + ".parquet")
    schema = pq.read_schema(path)
    while size:
        take = min(store.BATCH, size)
        yield pa.RecordBatch.from_pylist(list(store.slice_rows(path, start, take)), schema=schema)
        start += take
        size -= take


def batches(folder, name, params):
    if name == "rejected":
        yield from rejected_batches(folder)
        return
    classify = None
    if "bucket" in params and name == "cashflows":
        meta = store.read_meta(folder)
        classify = store.classifier(meta["report"], not meta["flowsOnly"])
    entry = None
    if "deal" in params and name in store.FILES:
        with closing(store.lookup(folder)) as index:
            entry = index.execute("SELECT id, pos, first_flow, n, side FROM deals WHERE id=?", (str(params["deal"]),)).fetchone()
        if not entry:
            return
    if name == "discounted_cashflows":
        yield from store.discounted_batches(folder, entry=entry, scenario=params.get("scenario"),
                                             bucket=params.get("bucket"))
        return
    source = indexed_batches(folder, name, entry) if entry else store.export_batches(folder, name)
    for batch in source:
        if "scenario" in params:
            batch = batch.filter(pc.equal(batch["curveCode"], params["scenario"]))
        if "bucket" in params and len(batch):
            labels = (pa.array([classify(d)[1] for d in batch["payment_date"].to_pylist()])
                      if classify else batch["bucketLabel"])
            batch = batch.filter(pc.equal(labels, params["bucket"]))
        if len(batch):
            yield batch


def safe_cell(value):
    if value and value.lstrip().startswith(("=", "+", "-", "@")) and not re.fullmatch(
            r"[+-]?[0-9]+(?:[.,][0-9]+)?(?:[Ee][+-]?[0-9]+)?", value):
        return "'" + value
    return value


def csv_chunk(name, batch, stream, header):
    if header:
        stream.write(b"\xef\xbb\xbf")
    if name == "cashflows":
        batch = pa.record_batch([col if i < 3 else pa.array([format(v, ".10f") for v in col.to_pylist()],
                                                            type=pa.string())
                                 for i, col in enumerate(batch.columns)], names=batch.schema.names)
    if name in ("source", "errors", "rejected"):
        columns = [pa.array([safe_cell(v) for v in col.to_pylist()], type=col.type)
                   if pa.types.is_string(col.type) or pa.types.is_large_string(col.type) else col
                   for col in batch.columns]
        batch = pa.record_batch(columns, names=[safe_cell(v) for v in batch.schema.names])
    if name == "errors":
        # Preserve the traditional minimally quoted diagnostic CSV.
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        if header:
            writer.writerow(batch.schema.names)
        writer.writerows(zip(*(col.to_pylist() for col in batch.columns)))
        stream.write(output.getvalue().encode("utf-8"))
        return
    buffer = pa.BufferOutputStream()
    arrow_csv.write_csv(batch, buffer, write_options=arrow_csv.WriteOptions(include_header=header))
    stream.write(buffer.getvalue().to_pybytes())


def write(folder, name, fmt, stream, params):
    physical = "source" if name == "rejected" else name
    schema = store.DISCOUNTED if name == "discounted_cashflows" else pq.read_schema(folder / (physical + ".parquet"))
    chunks = batches(folder, name, params)
    if fmt == "parquet":
        with pq.ParquetWriter(stream, schema, compression="zstd") as writer:
            for batch in chunks:
                writer.write_batch(batch)
        return
    if fmt == "csv":
        header = True
        for batch in chunks:
            csv_chunk(name, batch, stream, header)
            header = False
        if header:
            csv_chunk(name, pa.RecordBatch.from_pylist([], schema=schema), stream, True)
        return
    counts = []
    limit = int(params["rows"])
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        with ExitStack() as parts:
            for batch in chunks:
                while len(batch):
                    if not counts or counts[-1] == limit:
                        parts.close()
                        counts.append(0)
                        filename = f"{name}_part_{len(counts):03d}.csv"
                        part = parts.enter_context(archive.open(filename, "w", force_zip64=True))
                    take = min(limit-counts[-1], len(batch))
                    csv_chunk(name, batch.slice(0, take), part, counts[-1] == 0)
                    counts[-1] += take
                    batch = batch.slice(take)
        manifest = dict(version=1, table=name, id=folder.name.removeprefix("portfolio-"),
                        parameters=params, parts=len(counts), rowsPerPart=counts, total=sum(counts))
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
