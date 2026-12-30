"""Calculate a single bank snapshot independently of the comparison workspace."""
import csv
import json
from collections import defaultdict
from decimal import Decimal, localcontext
from datetime import date
from pathlib import Path
import os
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

from .integration import NORMALIZER, ROOT, core_path, curves_url
from . import bank_store
from normalizer.discounting import bucket_for

EXPORTS = ("deal_summary.csv", "cashflows.csv", "discounted_deal_summary.csv", "discounted_cashflows.csv")


# Bound the response even if every row in a multi-megabyte upload is invalid.
MAX_ISSUES = 50
REASONS = {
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
        count = 0
        for row in records(path):
            self.counts[row["stage"]] += 1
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


MAX_UPLOAD = 1024 ** 3


def calculate(text, data, *, flows_only=False, progress=lambda *_: None):
    if not isinstance(text, str) or not text.strip() or len(text.encode()) > MAX_UPLOAD:
        raise ValueError("Выберите непустой CSV в UTF-8 до 1 ГиБ.")
    with TemporaryDirectory(dir=data) as tmp:
        source = Path(tmp) / "portfolio.csv"
        source.write_text(text, encoding="utf-8")
        return calculate_file(source, data, flows_only=flows_only, progress=progress)


def calculate_file(source, data, *, flows_only, progress=lambda *_: None):
    with TemporaryDirectory(dir=data) as tmp:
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
        if threads := os.environ.get("SPECTRUM_CFCORE_THREADS"):
            args.extend(["--threads", threads])
        accelerated = bool(features.get("portfolio"))
        if accelerated:
            args.extend(["--native-portfolio", str(bank_store.GROUP)])
        if native:
            args += ["--parquet-compression", "zstd"]
        if not flows_only:
            args += ["--curves-url", curves_url(), "--curve-scenario", "all", "--curves-wait", "70",
                     "--defer-discounting"]
        env = {**os.environ, "PYTHONPATH": str(NORMALIZER)}
        env.pop("CURVES_API_URL", None)
        progress(0, 1, "Проверяем договоры и рассчитываем платежи")
        with subprocess.Popen(args, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                              start_new_session=True) as proc:
            try:
                _, error = proc.communicate(timeout=7200)
            except subprocess.TimeoutExpired:
                if os.name == "nt":
                    proc.kill()
                else:
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.communicate()
                raise ValueError("Расчёт превысил два часа. Проверьте кривые или уменьшите файл.") from None
        errors = out / "errors.csv"
        rejection = PortfolioRejected(errors) if errors.exists() else None
        manifest_path = out / "core/run_manifest.json"
        manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else None
        if rejection and rejection.issues and (
                (manifest and not manifest["deals_ok"]) or not (out / "input_count.txt").exists()):
            raise rejection
        if proc.returncode:
            detail = next((line for line in error.splitlines() if line.startswith("Ошибка:")), "")
            raise ValueError(detail.replace(tmp, "CSV")[:350] or "Проверьте формат сделок и доступность кривых на дату отчёта.")
        if not manifest or not manifest["deals_ok"] or rejection is None:
            raise ValueError("Нет рассчитанных договоров или отсутствует отчёт ядра.")
        rejected = sum(rejection.counts.values())
        total = int((out / "input_count.txt").read_text())
        if (rejection.counts["calculation"] != manifest["deals_failed"] or
                total != manifest["deals_ok"] + rejected):
            raise ValueError("Не совпадает количество рассчитанных и отклонённых договоров.")
        result = folder / "result"
        result.mkdir()
        progress(0, manifest["deals_ok"], "Собираем сводку и индексируем платежи")
        bank_store.create(out, result, manifest, flows_only, progress, accelerated=accelerated)
        if rejected:
            with (result / "errors.csv").open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(("deal_id", "stage", "error_code"))
                for row in records(errors):
                    key = row["deal_id"]
                    if key.lstrip().startswith(("=", "+", "-", "@")) and not key.removeprefix("-").isdigit():
                        key = "'" + key
                    writer.writerow((key, row["stage"], row["error_code"]))
        meta = bank_store.read_meta(result)
        meta.update(totalDeals=total, rejectedDeals=rejected, issues=rejection.issues,
                    calculationStatus="partial_success" if rejected else "success")
        (result / "portfolio.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        token = uuid4().hex
        result.rename(data / ("portfolio-" + token))
        return {"id": token, "flowsOnly": flows_only, "count": manifest["deals_ok"], "totalDeals": total, "rejectedDeals": rejected,
                "calculationStatus": meta["calculationStatus"]}


def records(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        yield from csv.DictReader(stream)


def preview(folder, query):
    if (folder / "portfolio.json").is_file():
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
