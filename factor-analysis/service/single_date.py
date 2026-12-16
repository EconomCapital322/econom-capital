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
from normalizer.discounting import bucket_for

EXPORTS = ("deal_summary.csv", "cashflows.csv", "discounted_deal_summary.csv", "discounted_cashflows.csv")


def calculate(text, data, *, flows_only=False):
    if not isinstance(text, str) or not text.strip() or len(text.encode()) > 6_000_000:
        raise ValueError("Выберите непустой CSV в UTF-8 до 6 МБ.")
    with TemporaryDirectory(dir=data) as tmp:
        folder = Path(tmp)
        source = folder / "portfolio.csv"
        source.write_text(text, encoding="utf-8")
        out = folder / "output"
        args = [sys.executable, "-m", "normalizer", str(source), "--output-dir", str(out),
                "--cfcore", str(core_path()), "--format", "csv", "--flows-format", "csv",
                "--fallback-fixings", str(ROOT.parent / "calculator/data/input/key_rate.csv")]
        if not flows_only:
            args += ["--curves-url", curves_url(), "--curve-scenario", "all", "--curves-wait", "70"]
        with subprocess.Popen(args, env={**os.environ, "PYTHONPATH": str(NORMALIZER)},
                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                              start_new_session=True) as proc:
            try:
                _, error = proc.communicate(timeout=105)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.communicate()
                raise ValueError("Расчёт превысил 105 секунд. Проверьте кривые или уменьшите файл.") from None
        quarantine = out / "quarantine.csv"
        if flows_only and quarantine.exists():
            with quarantine.open(encoding="utf-8-sig") as stream:
                if next(csv.DictReader(stream), None):
                    raise ValueError("Есть отклонённые сделки. Проверьте поля и ставки в CSV.")
        if proc.returncode:
            status = out / "integration-status.json"
            rejected = json.loads(status.read_text()).get("rejected") if status.exists() else None
            if rejected:
                raise ValueError(f"Отклонено сделок: {rejected}. Проверьте обязательные поля и ставки. Портфель не рассчитан.")
            detail = next((line for line in error.splitlines() if line.startswith("Ошибка:")), "")
            raise ValueError(detail.replace(tmp, "CSV")[:350] or "Проверьте формат сделок и доступность кривых на дату отчёта.")
        core = out / "core"
        manifest = json.loads((core / "run_manifest.json").read_text())
        result = folder / "result"
        result.mkdir()
        if not manifest["deals_ok"] or manifest["deals_failed"]:
            raise ValueError("Не все сделки удалось рассчитать. Проверьте условия и ставки.")
        for name in (EXPORTS[:2] if flows_only else EXPORTS):
            (core / name).rename(result / name)
        if flows_only:
            with (out / "normalized_deals.csv").open(encoding="utf-8-sig", newline="") as stream:
                dates = {row["deal_id"]: row["report_dttm"] for row in csv.DictReader(stream, delimiter=";")}
            (result / "dates.json").write_text(json.dumps(dates))
        token = uuid4().hex
        result.rename(data / ("portfolio-" + token))
        return {"id": token, "flowsOnly": flows_only, "count": manifest["deals_ok"]}


def records(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        yield from csv.DictReader(stream)


def preview(folder, query):
    flows_only = not (folder / EXPORTS[2]).exists()
    deal = query.get("deal", "")
    scenario = query.get("scenario", "base")
    summaries = list(records(folder / EXPORTS[0]))
    ids = [row["instrument_id"] for row in summaries]
    if deal and deal not in ids:
        raise ValueError("Сделка не найдена.")
    dates_path = folder / "dates.json"
    dates = json.loads(dates_path.read_text()) if dates_path.exists() else {}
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
            amount = Decimal(row["amount"]) * (-1 if row.get("side") == "LIABILITY" else 1)
            pv = Decimal(row.get("present_value", "0"))
            monthly[day[:7]][0] += amount
            monthly[day[:7]][1] += pv
            if deal:
                label = row.get("bucketLabel")
                if not label and deal in dates:
                    report = date.fromisoformat(dates[deal])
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
            "calendarMonths": flows_only and not dates, "comparison": comparison,
            "months": [[k, str(v[0]), str(v[1])] for k, v in sorted(monthly.items())]}
