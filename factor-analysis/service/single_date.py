"""Calculate a single bank snapshot independently of the comparison workspace."""
import csv
import json
from collections import defaultdict
from decimal import Decimal, localcontext
from datetime import date
from pathlib import Path
import os
import signal
import time
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

import pyarrow.parquet as pq

from .integration import NORMALIZER, ROOT, core_path, curves_url
from . import bank_store, bank_archive
from normalizer.discounting import bucket_for

EXPORTS = ("deal_summary.csv", "cashflows.csv", "discounted_deal_summary.csv", "discounted_cashflows.csv")


# Bound the response even if every row in a multi-megabyte upload is invalid.
MAX_ISSUES = 50
REASONS = {
    "INVALID_ENUM": ("", "Проверьте тип погашения, ставки и базис начисления."),
    "UNSUPPORTED_BASE_INDICATOR": ("base_indicator", "Индекс не поддерживается. Проверьте код индекса."),
    "NOT_YET_OPEN": ("deal_dttm", "Дата открытия позже отчётной даты."),
    "UNSUPPORTED_CURRENCY": ("currency_id", "Поддерживаются только сделки в рублях (RUB)."),
    "SCHEDULE_SUM_MISMATCH": ("principal_payment", "Сумма погашений не совпадает с остатком основного долга."),
    "MISSING_RATE": ("base_indicator_rate", "Проверьте значение индекса и историю ставок на дату фиксации."),
    "MISSING_BASE_INDICATOR": ("base_indicator", "Укажите индекс плавающей ставки."),
    "INVALID_SIDE": ("side", "Укажите ASSET для актива или LIABILITY для обязательства."),
    "INVALID_ID": ("deal_id", "Проверьте формат и уникальность номера сделки."),
    "INVALID_DATE": ("", "Проверьте даты договора и отчётную дату."),
    "INVALID_NUMBER": ("", "Проверьте формат числовых полей."),
    "MISSING_REQUIRED": ("", "Заполните обязательные поля сделки."),
    "INVALID_SCHEDULE": ("", "Проверьте даты и суммы платежей."),
    "INVALID_RULE": ("", "Проверьте правила построения графика."),
}


class PortfolioRejected(ValueError):
    def __init__(self, path):
        self.issues = []
        self.counts = defaultdict(int)
        self.codes = defaultdict(int)
        self.archive = None
        count = 0
        for row in records(path):
            self.counts[row["stage"]] += 1
            self.codes[row["error_code"]] += 1
            count += 1
            if count <= MAX_ISSUES:
                code = row["error_code"]
                field, reason = REASONS.get(code, ("", "Проверьте условия сделки по коду ошибки."))
                self.issues.append({"dealId": row["deal_id"][:64], "stage": row["stage"],
                                    "code": code, "field": field, "reason": reason})
        message = f"Портфель не рассчитан. Ошибок в сделках: {count}."
        if count > MAX_ISSUES:
            message += f" Показаны первые {MAX_ISSUES}."
        super().__init__(message)


MAX_UPLOAD = int(os.environ.get("SPECTRUM_MAX_UPLOAD_BYTES", 1024**3))
if MAX_UPLOAD <= 0:
    raise ValueError("SPECTRUM_MAX_UPLOAD_BYTES должен быть положительным.")
UPLOAD_MESSAGE = f"Выберите непустой CSV в UTF-8 размером до {MAX_UPLOAD:,} байт."


def calculate(text, data, *, flows_only=False, progress=lambda *_: None):
    if not isinstance(text, str) or not text.strip() or len(text.encode()) > MAX_UPLOAD:
        raise ValueError(UPLOAD_MESSAGE)
    with TemporaryDirectory(dir=data) as tmp:
        source = Path(tmp) / "portfolio.csv"
        source.write_text(text, encoding="utf-8")
        return calculate_file(source, data, flows_only=flows_only, progress=progress)


def _run_normalizer(args, env, folder, flows_only, progress, leases):
    # Both processes flush count-only markers to stdout. Tail a separate file
    # descriptor so a slow observer cannot fill a pipe and stall the calculator.
    trace = folder / "progress.log"
    count = 0
    compute = "Рассчитываем платежи" if flows_only else "Рассчитываем платежи и PV по 7 кривым"

    def drain(reader):
        nonlocal count
        while True:
            pos = reader.tell()
            line = reader.readline()
            if not line.endswith(b"\n"):
                reader.seek(pos)
                return
            match line.split():
                case [b"SPECTRUM_VALIDATE", done, total] if done.isdigit() and total.isdigit():
                    progress(int(done), int(total), "Проверяем и нормализуем сделки", "validate")
                case [b"SPECTRUM_CURVES"]:
                    progress(0, 0, "Загружаем кривые и готовим ставки", "curves")
                case [b"SPECTRUM_COMPUTE", total] if total.isdigit():
                    count = int(total)
                    progress(0, count, compute, "compute")
                case [b"SPECTRUM_BATCH", done] if count and done.isdigit() and int(done) <= count:
                    progress(int(done), count, compute if int(done) < count else "Завершаем запись платежей", "compute")

    env["SPECTRUM_JOB_PROGRESS"] = "1"
    with trace.open("wb") as writer, trace.open("rb") as reader, subprocess.Popen(
            args, env=env, stdout=writer, stderr=subprocess.PIPE, text=True, start_new_session=True, pass_fds=leases) as proc:
        deadline = time.monotonic() + 7200
        while True:
            try:
                _, error = proc.communicate(timeout=0.4)
            except subprocess.TimeoutExpired:
                if time.monotonic() >= deadline:
                    if os.name == "nt":
                        proc.kill()
                    else:
                        os.killpg(proc.pid, signal.SIGKILL)
                    proc.communicate()
                    raise ValueError("Расчёт превысил два часа. Проверьте кривые или уменьшите файл.") from None
                drain(reader)
            else:
                drain(reader)
                return proc.returncode, error


def calculate_file(source, data, *, flows_only, progress=lambda *_: None, retain_failure=False,
                   staging=None, leases=()):
    start = monotonic()
    bank_archive.check_space(data, source.stat().st_size)
    with TemporaryDirectory(dir=staging or data) as tmp:
        folder = Path(tmp)
        out = folder / "output"
        binary = core_path()
        features = json.loads(subprocess.check_output([str(binary), "--features"], text=True, timeout=15))
        native = features.get("parquet", False)
        fmt = "parquet" if native else "csv"
        args = [sys.executable, "-m", "normalizer", str(source), "--output-dir", str(out),
                "--cfcore", str(binary), "--format", fmt, "--flows-format", fmt,
                "--product-rules", str(ROOT.parent / "calculator/examples/independent-subsidy.csv"),
                "--fallback-fixings", str(ROOT.parent / "calculator/data/input/key_rate.csv")]
        args.append("--web-portfolio")
        mode = os.getenv("SPECTRUM_NORMALIZER", "cpp") if features.get("bank_v3") else "python"
        threads = os.getenv("SPECTRUM_CFCORE_THREADS") or ("4" if mode == "cpp" else None)
        available_cpus = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else (os.cpu_count() or 1)
        if threads == "auto":
            threads = str(available_cpus)
        if threads:
            args.extend(["--threads", threads])
        accelerated = bool(features.get("portfolio"))
        if accelerated:
            args.extend(["--native-portfolio", str(bank_store.GROUP)])
        if native:
            args += ["--parquet-compression", "zstd"]
        if not flows_only:
            args += ["--curves-url", curves_url(), "--curve-scenario", "all", "--curves-wait", "70",
                     "--defer-discounting"]
        env = {**os.environ, "PYTHONPATH": str(NORMALIZER), "SPECTRUM_NORMALIZER": mode}
        if mode == "cpp":
            normalizer_threads = env.get("SPECTRUM_NORMALIZER_THREADS") or threads
            workers = min(64, available_cpus) if normalizer_threads == "auto" else int(normalizer_threads)
            env["SPECTRUM_NORMALIZER_THREADS"] = str(workers)
            if not 1 <= workers <= 64:
                raise ValueError("Укажите от 1 до 64 потоков нормализации.")
            env.setdefault("POLARS_MAX_THREADS", str(workers))
        env.pop("CURVES_API_URL", None)
        progress(0, 0, "Читаем CSV и проверяем столбцы", "validate")
        returncode, error = _run_normalizer(args, env, folder, flows_only, progress, leases)
        errors = out / "errors.csv"
        rejection = PortfolioRejected(errors) if errors.exists() else None
        manifest_path = out / "core/run_manifest.json"
        manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else None
        token = uuid4().hex
        destination = data / ("portfolio-" + token)
        if rejection and rejection.issues and (not manifest or not manifest["deals_ok"]):
            raw = out / "source.parquet"
            rejected = sum(rejection.counts.values())
            if raw.exists() and pq.read_metadata(raw).num_rows == rejected:
                if retain_failure:
                    result = folder / "result"
                    result.mkdir()
                    meta = dict(count=0, flows=0, totalDeals=rejected, rejectedDeals=rejected,
                                flowsOnly=flows_only, calculationStatus="rejected", issues=rejection.issues)
                    bank_archive.publish(out, result, destination, meta, rejection, records, REASONS, start)
                    rejection.archive = token
                raise rejection
        if returncode:
            detail = next((line for line in error.splitlines() if line.startswith("Ошибка:")), "")
            if "No space left" in error:
                raise ValueError("Недостаточно места для расчёта. Удалите ненужные результаты.")
            if detail.startswith(("Ошибка: Отсутствуют обязательные", "Ошибка: В CSV повторяются",
                                  "Ошибка: Нужна единая", "Ошибка: CSV не содержит")):
                raise ValueError(detail[8:350])
            if not (out / "source.parquet").exists():
                raise ValueError("Не удалось прочитать CSV. Проверьте UTF-8, разделитель, кавычки и число столбцов.")
            raise ValueError("Проверьте параметры сделок и доступность кривых. Попробуйте режим без PV.")
        if not manifest or not manifest["deals_ok"] or rejection is None:
            raise ValueError("Нет рассчитанных договоров или отсутствует отчёт ядра.")
        rejected = sum(rejection.counts.values())
        total = int((out / "input_count.txt").read_text())
        if (rejection.counts["calculation"] != manifest["deals_failed"] or
                total != manifest["deals_ok"] + rejected):
            raise ValueError("Не совпадает количество рассчитанных и отклонённых договоров.")
        result = folder / "result"
        result.mkdir()

        def index_progress(done, total, _message=None):
            progress(done, total, "Собираем сводку и индексируем сделки", "index")

        index_progress(0, manifest["deals_ok"])
        bank_archive.check_space(data)
        bank_store.create(out, result, manifest, flows_only, index_progress, accelerated=accelerated)
        bank_archive.check_space(data)
        meta = bank_store.read_meta(result)
        meta.update(totalDeals=total, rejectedDeals=rejected, issues=rejection.issues,
                    calculationStatus="partial_success" if rejected else "success")
        bank_archive.publish(out, result, destination, meta, rejection, records, REASONS, start)
        return {"id": token, "flowsOnly": flows_only, "count": manifest["deals_ok"], "totalDeals": total, "rejectedDeals": rejected,
                "calculationStatus": meta["calculationStatus"]}


def records(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        yield from csv.DictReader(stream)


def preview(folder, query):
    if (folder / "portfolio.json").is_file():
        meta = bank_store.read_meta(folder)
        if meta.get("calculationStatus") == "rejected":
            return meta
        return bank_store.preview(folder, query)
    return legacy_preview(folder, query)


def legacy_preview(folder, query):
    flows_only = not (folder / EXPORTS[2]).exists()
    deal = query.get("deal", "")
    scenario = query.get("scenario", "base")
    summaries = list(records(folder / EXPORTS[0]))
    ids = [row["instrument_id"] for row in summaries]
    if deal and deal not in ids:
        raise ValueError("Сделка не найдена.")
    contracts = {}
    if flows_only:
        metadata = folder / "contracts.json"
        if not metadata.is_file():
            raise ValueError("В старом расчёте нет сторон сделок. Загрузите CSV повторно для расчёта чистых потоков.")
        contracts = json.loads(metadata.read_text(encoding="utf-8"))
        if set(contracts) != set(ids) or any(row["side"] not in ("ASSET", "LIABILITY") for row in contracts.values()):
            raise ValueError("Не удалось определить стороны сделок. Загрузите CSV повторно.")
    totals = defaultdict(Decimal)
    monthly = defaultdict(lambda: [Decimal(0), Decimal(0)])
    groups = {}
    values = {}
    with localcontext() as ctx:
        ctx.prec = 60
        if not flows_only:
            for row in records(folder / EXPORTS[2]):
                key = row["instrument_id"]
                if row["curveCode"] == scenario:
                    values[key] = row["present_value"]
                if not deal or key == deal:
                    totals[row["curveCode"]] += Decimal(row["present_value"])
            if not values:
                raise ValueError("Сценарий не найден.")
        for row in records(folder / EXPORTS[1 if flows_only else 3]):
            if deal and row["instrument_id"] != deal:
                continue
            if not flows_only and row["curveCode"] != scenario:
                continue
            day = row["payment_date"]
            side = contracts[row["instrument_id"]]["side"] if flows_only else row["side"]
            amount = Decimal(row["amount"]) * (-1 if side == "LIABILITY" else 1)
            pv = Decimal(row.get("present_value", "0"))
            monthly[day[:7]][0] += amount
            monthly[day[:7]][1] += pv
            if deal:
                label = row.get("bucketLabel")
                if flows_only:
                    report = date.fromisoformat(contracts[deal]["date"])
                    payment = date.fromisoformat(day)
                    label = bucket_for(payment, report) if payment > report else "На дату отчёта"
                group = groups.setdefault(label or day[:7], [Decimal(0), Decimal(0), []])
                group[0] += amount
                group[1] += pv
                group[2].append([day, row["cash_flow_type"], str(amount), str(pv)])
        comparison = [[key, str(value), str(value - totals["base"])] for key, value in totals.items()]
    buckets = []
    for label, (cf, pv, payments) in groups.items():
        buckets.append([label, str(cf), str(pv), sorted(payments)])
    buckets.sort(key=lambda item: item[3][0][0])
    deals = [[r["instrument_id"], r["opening_principal"], r["total_interest"], r["flow_count"],
              values.get(r["instrument_id"])] for r in summaries]
    return {"deals": deals, "ids": ids, "flowsOnly": flows_only, "buckets": buckets,
            "comparison": comparison, "scenarioMode": None if flows_only else "discount_only",
            "months": [[k, str(v[0]), str(v[1])] for k, v in sorted(monthly.items())]}
