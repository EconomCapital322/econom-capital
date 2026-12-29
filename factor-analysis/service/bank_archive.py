"""Store original values once. Diagnostic positions are one-based data records, not file lines."""
from collections import Counter
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import threading
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

if os.name == "posix":
    import fcntl

import pyarrow as pa
import pyarrow.parquet as pq

from . import bank_store

_guard = threading.Lock()
_readers = Counter()
_exports = threading.BoundedSemaphore(2)


class Busy(ValueError):
    pass


MIN_FREE = int(os.environ.get("SPECTRUM_MIN_FREE_BYTES", 5 * 1024**3))
if MIN_FREE < 0:
    raise ValueError("SPECTRUM_MIN_FREE_BYTES должен быть неотрицательным.")


def check_space(root, incoming=0):
    # Reserve space for indexes, intermediate files and the other services.
    if shutil.disk_usage(root).free < MIN_FREE + 2 * incoming:
        raise ValueError("Недостаточно места. Удалите ненужные расчёты или уменьшите CSV.")


@contextmanager
def staging(root):
    # Only the temporary directory holds the lease. Publication moves its result
    # to a separate portfolio-* directory on the same filesystem.
    with TemporaryDirectory(prefix=f".cf-import-{uuid4().hex}-", dir=root) as tmp:
        folder = Path(tmp)
        if os.name != "posix":
            yield folder, ()
            return
        with (folder / ".lease").open("xb") as lease:
            fcntl.flock(lease, fcntl.LOCK_EX)
            (folder / ".active").touch()
            yield folder, (lease.fileno(),)


def clean_interrupted(root):
    if os.name != "posix":
        return
    for folder in root.glob(".cf-import-*"):
        if not re.fullmatch(r"[.]cf-import-[0-9a-f]{32}-[a-z0-9_]{8}", folder.name):
            continue
        if folder.is_symlink() or not (folder / ".active").is_file() or (folder / ".lease").is_symlink():
            continue
        try:
            with (folder / ".lease").open("rb") as lease:
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                shutil.rmtree(folder)
        except (FileNotFoundError, BlockingIOError):
            continue


def checked_folder(root, token):
    if not re.fullmatch("[a-f0-9]{32}", token):
        raise ValueError("Неверный номер расчёта.")
    folder = root / ("portfolio-" + token)
    if folder.is_symlink() or not folder.is_dir():
        raise FileNotFoundError
    if any(p.is_symlink() or not p.is_file() for p in folder.iterdir()):
        raise ValueError("Небезопасная структура каталога расчёта.")
    if not ((folder / "portfolio.json").is_file() or (folder / "deal_summary.csv").is_file()):
        raise FileNotFoundError
    return folder


@contextmanager
def reading(root, token, *, export=False):
    with _guard:
        folder = checked_folder(root, token)
        if export and not _exports.acquire(blocking=False):
            raise Busy("Уже идут две выгрузки. Повторите позже.")
        _readers[token] += 1
    try:
        yield folder
    finally:
        with _guard:
            if export:
                _exports.release()
            _readers[token] -= 1
            if not _readers[token]:
                del _readers[token]


def remove(root, token):
    with _guard:
        if _readers[token]:
            raise Busy("Идёт просмотр или выгрузка. Повторите удаление позже.")
        folder = checked_folder(root, token)
        size = folder_size(folder)
        # Withdraw the snapshot atomically before unlinking its files.
        pending = folder.with_name(".deleting-" + token)
        folder.rename(pending)
    shutil.rmtree(pending)
    return size


def folder_size(folder):
    return sum(path.stat().st_size for path in folder.iterdir() if path.is_file() and not path.is_symlink())


def history(root, ids):
    if not isinstance(ids, list) or len(ids) > 100:
        raise ValueError("Запрашивайте до 100 расчётов.")
    items = []
    with _guard:
        for token in ids:
            if not isinstance(token, str):
                raise ValueError("Неверный номер расчёта.")
            try:
                folder = checked_folder(root, token)
                meta = bank_store.read_meta(folder) if (folder / "portfolio.json").exists() else {}
                items.append(dict(id=token, size=folder_size(folder), created=folder.stat().st_mtime,
                                  status=meta.get("calculationStatus"), report=meta.get("report"),
                                  count=meta.get("count"), rejected=meta.get("rejectedDeals", 0)))
            except FileNotFoundError:
                continue
        total = sum(folder_size(p) for p in root.glob("portfolio-*")
                    if not p.is_symlink() and p.is_dir() and re.fullmatch("portfolio-[a-f0-9]{32}", p.name))
    return dict(items=items, total=total, free=shutil.disk_usage(root).free)


def positions(path):
    with pq.ParquetFile(path) as source:
        for batch in source.iter_batches(bank_store.BATCH, columns=["position"]):
            yield from batch.column(0).to_pylist()


def archive_errors(out, folder, records, reasons, expected):
    # Normalizer positions disambiguate blank and duplicate IDs. Core IDs are unique.
    by_id = {int(r["deal_id"]): r["error_code"] for r in records(out / "errors.csv")
             if r["stage"] == "calculation"}
    rejected = (positions(out / "positions.parquet") if (out / "positions.parquet").exists() else iter(()))
    normal = (r for r in records(out / "errors.csv") if r["stage"] == "normalization")
    next_bad = next(rejected, None)
    schema = pa.schema([("deal_id", pa.string()), ("stage", pa.string()), ("error_code", pa.string()),
                        ("record", pa.int64()), ("field", pa.string()), ("reason", pa.string())])
    count = 0
    with pq.ParquetFile(folder / "source.parquet") as source, pq.ParquetWriter(
            folder / "errors.parquet", schema, compression="zstd") as target:
        offset = 0
        for batch in source.iter_batches(bank_store.BATCH, columns=["deal_id"]):
            rows = []
            for pos, key in enumerate(batch.column(0).to_pylist(), offset):
                if pos == next_bad:
                    code = next(normal)["error_code"]
                    stage = "normalization"
                    next_bad = next(rejected, None)
                elif by_id and (code := by_id.pop(int(key), None)):
                    stage = "calculation"
                else:
                    continue
                field, reason = reasons.get(code, ("", "Проверьте условия сделки по коду ошибки."))
                rows.append(dict(deal_id=key, stage=stage, error_code=code, record=pos+1,
                                 field=field, reason=reason))
            if rows:
                target.write_table(pa.Table.from_pylist(rows, schema=schema))
                count += len(rows)
            offset += batch.num_rows
    if count != expected or by_id or next_bad is not None:
        raise ValueError("Не удалось сопоставить отклонения с исходными записями.")


def publish(out, result, destination, meta, rejection, records, reasons, start):
    (out / "source.parquet").rename(result / "source.parquet")
    if meta["rejectedDeals"]:
        archive_errors(out, result, records, reasons, meta["rejectedDeals"])
    meta.update(hasSource=True, errorCounts=dict(rejection.counts), reasonCounts=dict(rejection.codes),
                elapsedSeconds=round(monotonic()-start, 3))
    (result / "portfolio.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    result.rename(destination)
