"""Explicit calendar-bucket-v1 policy; supplied DF is never recomputed."""

import calendar
import csv
from bisect import bisect_left
from contextlib import nullcontext
from datetime import date, timedelta
from decimal import Decimal, localcontext
from pathlib import Path

from normalizer.curves import CurvesError

MONTHS = (
    1,
    3,
    6,
    9,
    12,
    18,
    24,
    36,
    48,
    60,
    72,
    84,
    96,
    108,
    120,
    180,
    240,
    360,
    420,
    480,
    540,
    600,
)
LABELS = (
    "1d",
    "1m",
    "3m",
    "6m",
    "9m",
    "1y",
    "1,5y",
    "2y",
    "3y",
    "4y",
    "5y",
    "6y",
    "7y",
    "8y",
    "9y",
    "10y",
    "15y",
    "20y",
    "30y",
    "35y",
    "40y",
    "45y",
    "50y",
)


def boundaries(report_date):
    result = [report_date + timedelta(days=1)]
    for months in MONTHS:
        value = report_date.year * 12 + report_date.month - 1 + months
        year, month = divmod(value, 12)
        month += 1
        result.append(
            date(year, month, min(report_date.day, calendar.monthrange(year, month)[1]))
        )
    return result


def bucket_for(payment, report_date):
    if payment <= report_date:
        raise CurvesError(
            "Для дисконтирования поддерживаются только платежи после отчётной даты."
        )
    return _bucket_with_limits(payment, boundaries(report_date))


def _bucket_with_limits(payment, limits):
    if payment < limits[0]:
        raise CurvesError("Для дисконтирования поддерживаются только платежи после отчётной даты.")
    index = bisect_left(limits, payment)
    if index == len(limits):
        raise CurvesError("Платёж за пределами сетки 50 лет. Требуется расширение согласованной сетки.")
    return LABELS[index]


def _deals(source):
    if isinstance(source, Path):
        with source.open(encoding="utf-8-sig", newline="") as stream:
            yield from csv.DictReader(stream, delimiter=";")
    else:
        yield from source


def _flows(directory, kind):
    path = directory / f"cashflows.{kind}"
    if kind == "csv":
        with path.open(encoding="utf-8-sig", newline="") as stream:
            yield from csv.DictReader(stream)
        return

    # Spectrum's CSV-only installation does not require PyArrow.
    import pyarrow as pa
    import pyarrow.parquet as pq

    with pa.memory_map(str(path), "r") as stream:
        if kind == "parquet":
            batches = pq.ParquetFile(stream).iter_batches()
        else:
            reader = pa.ipc.open_file(stream)
            batches = (reader.get_batch(i) for i in range(reader.num_record_batches))
        for batch in batches:
            for row in batch.to_pylist():
                # Match cfcore's CSV precision before applying the common DF.
                yield {
                    "instrument_id": str(row["instrument_id"]),
                    "payment_date": row["payment_date"].isoformat(),
                    "amount": format(row["amount"], ".10f"),
                    "cash_flow_type": row["cash_flow_type"],
                }


def validate_discount_amount(amount, kind):
    if not amount.is_finite() or (amount < 0 and kind not in {"CAPITALIZATION", "SUBSIDY"}):
        raise CurvesError("Некорректная сумма платежа.")


def discount_flows(core_dir: Path, normalized, result, scenario, *, flows_format="csv",
                   output_dir=None, details=True, observe=None):
    output_dir = core_dir if output_dir is None else output_dir
    report_date = date.fromisoformat(result["reportDate"])
    curves = {
        c["curveCode"]: {p["bucketLabel"]: p for p in c["points"]}
        for c in result["curves"]
    }
    if any(tuple(p) != LABELS for p in curves.values()):
        raise CurvesError("Сетка API не соответствует правилу calendar-bucket-v1.")
    deals = {}
    for row in _deals(normalized):
        if (
            row["report_dttm"] != report_date.isoformat()
            or row["currency_id"] != "RUB"
        ):
            raise CurvesError("Дата или валюта сделки не соответствует кривым.")
        if row["deal_id"] in deals or row["side"] not in ("ASSET", "LIABILITY"):
            raise CurvesError("Неоднозначный идентификатор или сторона сделки.")
        deals[row["deal_id"]] = row["side"]
    temp = output_dir / "discounted_cashflows.csv.tmp"
    target = output_dir / "discounted_cashflows.csv"
    limits = boundaries(report_date)
    bucket_cache = {}
    codes = tuple(curves) if scenario == "all" else (scenario,)
    totals = {}
    try:
        with localcontext() as context:
            context.prec = 34
            stream = temp.open("w", encoding="utf-8-sig", newline="") if details else nullcontext()
            with stream as dest:
                writer = csv.writer(dest) if dest else None
                if writer:
                    writer.writerow((
                        "instrument_id", "payment_date", "cash_flow_type", "side", "curveCode",
                        "bucketLabel", "tenorYears", "ratePercent", "discountFactor", "amount",
                        "present_value",
                    ))
                for row in _flows(core_dir, flows_format):
                    side = deals.get(row["instrument_id"])
                    if side is None:
                        raise CurvesError("Платёж не связан с нормализованной сделкой.")
                    amount = Decimal(row["amount"])
                    validate_discount_amount(amount, row["cash_flow_type"])
                    payment = row["payment_date"]
                    if payment not in bucket_cache:
                        bucket_cache[payment] = _bucket_with_limits(date.fromisoformat(payment), limits)
                    label = bucket_cache[payment]
                    for code in codes:
                        p = curves[code][label]
                        pv = (
                            amount
                            * p["discountFactor"]
                            * (1 if side == "ASSET" else -1)
                        )
                        key = (row["instrument_id"], side, code)
                        totals[key] = totals.get(key, Decimal(0)) + pv
                        if observe:
                            observe(side, row["cash_flow_type"], label, pv)
                        if writer:
                            writer.writerow((
                                row["instrument_id"], payment, row["cash_flow_type"], side, code,
                                label, p["tenorYears"], p["ratePercent"], p["discountFactor"], amount, pv,
                            ))
        if {key[0] for key in totals} != deals.keys():
            raise CurvesError("Не для всех сделок найдены денежные потоки.")
        if details:
            temp.replace(target)
    except Exception:
        temp.unlink(missing_ok=True)
        raise
    with (output_dir / "discounted_deal_summary.csv").open(
        "w", encoding="utf-8-sig", newline=""
    ) as f:
        writer = csv.writer(f)
        writer.writerow(["instrument_id", "side", "curveCode", "present_value"])
        for key, value in sorted(totals.items()):
            writer.writerow([*key, value])
    return len(totals)
