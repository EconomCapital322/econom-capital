"""Build dated portfolios with the shared calculator and public curves API."""

from __future__ import annotations

import csv
import io
import math
import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections import defaultdict
from datetime import date
from decimal import Decimal, localcontext
from pathlib import Path
from uuid import UUID, uuid4

from .balance import position
from .fixtures import FIXTURE_METHOD, curve_fixture

ROOT = Path(__file__).resolve().parents[1]
VALUATION_PRECISION = 44
NORMALIZER = ROOT.parent / "calculator" / "cf-normalizer" / "src"
sys.path.insert(0, str(NORMALIZER))

from normalizer.curves import CODES, CurvesClient, save_curves, validate_result  # noqa: E402
from normalizer.forwards import daily_forwards  # noqa: E402
from normalizer.discounting import LABELS as BUCKET_LABELS, discount_flows  # noqa: E402

SCENARIOS = dict(zip(CODES, (
    "Базовая кривая", "Общий рост ставок", "Общее снижение ставок",
    "Увеличение наклона кривой", "Уменьшение наклона кривой", "Рост краткосрочных ставок",
    "Снижение краткосрочных ставок",
), strict=True))
LABELS = {
    "npv": "NPV базы", "stress_delta": "ΔPV выбранного сценария к базе",
    "interest12": "Процентные потоки за 12 месяцев", "cash12": "Платежи за 12 месяцев",
    "principal": "Остаток долга", "contract_rate": "Ставка сделки",
    "term_years": "Оставшийся срок, лет", "age_years": "Возраст сделки, лет",
    "payment_type": "График платежей", "rate_type": "Тип ставки",
    "market_1y": "Ставка бакета 1 год", "market_5y": "Ставка бакета 5 лет",
    "market_short": "Ставка 1 месяц", "market_long": "Ставка 10 лет",
    "market_level": "Средний уровень кривой", "market_slope": "Наклон 10 лет − 1 год",
    "market_curvature": "Кривизна между 1 и 10 годами", "side": "Сторона сделки",
    "cash_effect": "Денежные потоки", "discount_effect": "Коэффициенты дисконтирования",
}
TARGETS = ("npv", "stress_delta", "interest12", "cash12")
FEATURES = ("principal", "contract_rate", "term_years", "age_years", "payment_type", "rate_type", "side",
            "market_short", "market_long", "market_level", "market_slope", "market_curvature", "market_1y", "market_5y")
DIRECTIONS = {"ANN": "Аннуитет", "RGM": "Равномерное погашение", "SIMPLE": "Тело в конце"}
RATE_TYPES = {"FIXED": "Фиксированная", "FLOAT": "Плавающая"}


def read_rows(path, delimiter=","):
    with path.open(encoding="utf-8-sig", newline="") as source:
        return list(csv.DictReader(source, delimiter=delimiter))


def write_rows(path, rows, fields, delimiter=","):
    with path.open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=fields, delimiter=delimiter)
        writer.writeheader()
        writer.writerows(rows)


def run(command, *, data=None, timeout=120):
    result = subprocess.run(
        command, input=data, text=True, capture_output=True, timeout=timeout, encoding="utf-8"
    )
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()[-800:]
        raise ValueError(detail or "Локальный расчёт завершился с ошибкой.")
    return result.stdout


def core_path():
    location = os.environ.get("SPECTRUM_CFCORE")
    exe = "cfcore.exe" if os.name == "nt" else "cfcore"
    candidates = [Path(location).expanduser()] if location else [
        ROOT.parent / "calculator" / "build" / "core" / exe,
        ROOT.parent / "calculator" / "build" / "core" / "Release" / exe,
        ROOT / ".local" / "bin" / exe,
    ]
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate.resolve()
    raise ValueError("Калькулятор не найден. Запустите start.command или задайте SPECTRUM_CFCORE.")


def curves_url():
    return os.environ.get("SPECTRUM_CURVES_URL", "http://127.0.0.1:8000")


def validated_snapshot_curves(value, day):
    if isinstance(value, dict) and value.get("source") == "synthetic_fixture" and value.get("dataProvenance") == "synthetic":
        validate_result({**value, "source": "moex", "dataProvenance": "market"}, day)
        return value
    return validate_result(value, day)


def selected_curve_ref(value):
    try:
        day = date.fromisoformat(value["reportDate"])
        run_id = str(UUID(value["runId"]))
        if day.isoformat() != value["reportDate"] or run_id != value["runId"]:
            raise ValueError()
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise ValueError("Выберите корректную дату и Run ID кривых.") from error
    return day, run_id


def market_curve_run(client, day, run_id):
    route = "/curve-runs/" + run_id
    state, _ = client.request(route)
    if (not isinstance(state, dict) or state.get("reportDate") != day.isoformat()
            or state.get("runId") != run_id or state.get("status") != "ready"):
        raise ValueError("Выбранный запуск кривых недоступен или ещё не готов.")
    if state.get("dataProvenance") != "market" or (state.get("usedParameters") or {}).get("mode") != "standard":
        raise ValueError("Для оценки доступны рыночные кривые со стандартными P = 4, K = 5, D = 3.")
    result, raw = client.request(route + "/result")
    validate_result(result, day)
    if result["runId"] != run_id or result["usedParameters"] != state["usedParameters"]:
        raise ValueError("Результат кривых не соответствует выбранному запуску.")
    if {p["bucketLabel"] for p in result["curves"][0]["points"]} != set(BUCKET_LABELS):
        raise ValueError("В выбранном запуске нужны все 23 календарных бакета.")
    return result, raw


def curve_metadata(result):
    parameters = result["usedParameters"]
    metadata = {
        "source": result["source"], "curveProvenance": result.get("dataProvenance", "market"),
        "curveCompletedAt": result["completedAt"],
        "curveParameters": {"mode": parameters["mode"], **{k: float(parameters[k]) for k in ("p", "k", "d")}},
    }
    if result["source"] == "synthetic_fixture" and result.get("fixtureMethod") == FIXTURE_METHOD:
        metadata["fixtureMethod"] = FIXTURE_METHOD
    return metadata


def roll_positions(positions, schedule, day):
    for instrument, contract in list(positions.items()):
        original = Decimal(contract["current_principal_amt"])
        paid = sum((amount for payment_day, amount in schedule[instrument] if payment_day <= day), Decimal(0))
        remaining = max(Decimal(0), (original - paid).quantize(Decimal("0.01")))
        if remaining == 0 or date.fromisoformat(contract["maturity_dttm"]) <= day:
            del positions[instrument]
            continue
        positions[instrument] = {**contract, "report_dttm": day.isoformat(),
                                 "current_principal_amt": str(remaining)}


def principal_schedule(flows):
    schedule = defaultdict(list)
    for flow in flows:
        if flow["cash_flow_type"] in {"PRINCIPAL", "CLOSE", "PREPAYMENT", "CAPITALIZATION"}:
            schedule[flow["instrument_id"]].append(
                (date.fromisoformat(flow["payment_date"]), Decimal(flow["amount"]))
            )
    return schedule


def projection_for_snapshot(folder, day, contracts, snapshot, client, cache, saved, digest):
    """Reuse the CLI forward calculation. Keep market nodes tied to the exact snapshot."""
    maturities = [date.fromisoformat(c["maturity_dttm"]) for c in contracts
                  if c["rate_type_cd"] == "FLOAT"]
    if not maturities:
        return None, None
    if snapshot["reportDate"] != day.isoformat():
        raise ValueError("Дата кривой не совпадает с датой прогноза.")
    nodes = cache / f"{day}-{digest}.nodes.json"
    if snapshot.get("dataProvenance") == "market":
        source = "moex"
        if saved:
            if not nodes.is_file():
                nodes = cache / "demo" / f"{day}-{digest}.json"
                if not nodes.is_file():
                    raise ValueError("Нет исходных точек MOEX для этого снимка. Повторите расчёт через API.")
                source = "demo_reconstructed"
            points = json.loads(nodes.read_text(encoding="utf-8"))
        else:
            points = client.input_rates(day)
    elif snapshot.get("source") == "synthetic_fixture":
        source = "synthetic_fixture"
        base = next(c for c in snapshot["curves"] if c["curveCode"] == "base")
        points = []
        for point in base["points"]:
            years = float(point["tenorYears"])
            df = float(point["discountFactor"])
            if years <= 0 or df <= 0:
                raise ValueError("Некорректная точка базовой кривой.")
            points.append((years, -100 * math.log(df) / years))
    else:
        raise ValueError("Не подтверждён источник ставок для прогноза CBKEY1M.")
    path = folder / "curves" / "cbkey1m.csv"
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(("date", "value"))
        writer.writerows((d, f"{rate:.12f}") for d, rate in daily_forwards(day, max(maturities), sorted(points)))
    if source == "moex" and not saved:
        cache.mkdir(parents=True, exist_ok=True)
        temp = nodes.with_suffix(f".{uuid4()}.tmp")
        temp.write_text(json.dumps(points), encoding="utf-8")
        temp.replace(nodes)
    return path, {"indicator": "CBKEY1M", "source": source, "runId": snapshot["runId"],
                  "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def portfolio_history(settings, destination, progress):
    scenario = settings.get("scenario", "parallel_up")
    if scenario not in SCENARIOS or scenario == "base":
        raise ValueError("Выберите стрессовый сценарий.")
    node = shutil.which("node")
    if not node:
        raise ValueError("Для генератора сделок нужен Node.js.")
    generated = json.loads(run([node, str(ROOT / "generate.mjs")], data=json.dumps(settings)))
    core = core_path()
    curves = CurvesClient(curves_url())
    cache_mode = settings.get("useSavedCurves") is True
    fixture_mode = settings.get("demoCurves") is True
    cache = Path(os.environ.get("SPECTRUM_CURVES_DIR", ROOT / ".local" / "curves"))
    if cache_mode and fixture_mode:
        raise ValueError("Выберите один источник кривых на весь расчёт.")
    batches = generated["batches"]
    pinned = settings.get("curveSelection")
    if pinned is not None:
        selected_day, run_id = selected_curve_ref(pinned)
        if cache_mode or fixture_mode:
            raise ValueError("Выбранный Run ID можно применить только при расчёте через API.")
        if not any(batch["date"] == selected_day.isoformat() for batch in batches):
            raise ValueError("Дата выбранных кривых должна входить в период расчёта портфеля.")
    positions, schedule = {}, defaultdict(list)
    panel, periods = [], []

    for index, batch in enumerate(batches, 1):
        day = date.fromisoformat(batch["date"])
        folder = destination / day.isoformat()
        folder.mkdir()
        progress(index - 1, len(batches), f"{day:%d.%m.%Y} · подготовка кривых команды 2")
        if fixture_mode:
            curve_result, raw = curve_fixture(day, CODES, BUCKET_LABELS)
        elif cache_mode:
            saved = cache / f"{day}.json"
            if not saved.is_file():
                raise ValueError(f"Нет сохранённых рыночных кривых на {day:%d.%m.%Y}. Включите расчёт через API.")
            raw = saved.read_bytes()
            curve_result = validate_result(json.loads(raw, parse_float=Decimal), day)
        elif pinned is not None and day == selected_day:
            curve_result, raw = market_curve_run(curves, day, run_id)
        else:
            try:
                curve_result, raw = curves.result(day)
            except ValueError as error:
                raise ValueError(f"{day:%d.%m.%Y}. {error}") from error
            cache.mkdir(parents=True, exist_ok=True)

        link = save_curves(folder / "curves", curve_result, raw, "all")

        roll_positions(positions, schedule, day)

        source = csv.DictReader(io.StringIO(batch["newDeals"]), delimiter=";")
        for contract in source:
            positions[contract["deal_id"]] = contract
        if not positions:
            raise ValueError(f"К {day:%d.%m.%Y} все сделки погашены. Увеличьте срок или добавьте новые сделки.")
        input_path = folder / "calculator_input.csv"
        projection, projection_info = projection_for_snapshot(
            folder, day, positions.values(), curve_result, curves, cache, cache_mode, link["sha256"])
        if not fixture_mode and not cache_mode and not (pinned and day == selected_day):
            temporary = cache / f"{day}-{uuid4()}.tmp"
            temporary.write_bytes(raw)
            temporary.replace(cache / f"{day}.json")
        # Every generated snapshot uses v3, regardless of the mix of fixed/floating loans.
        # Generated deals have no bank-supplied accrued interest. A literal zero would
        # discard the days since the previous coupon on a rolling report date.
        fields = [*source.fieldnames, "v3_terms", "base_indicator"]
        for contract in positions.values():
            contract["v3_terms"] = "1"
            contract["accrued_interest"] = ""
            contract["base_indicator"] = "CBKEY1M" if contract["rate_type_cd"] == "FLOAT" else ""
        write_rows(input_path, positions.values(), fields,
                   delimiter=";")
        core_dir = folder / "core"
        progress(index - 1, len(batches), f"{day:%d.%m.%Y} · калькулятор команды 1, {len(positions)} сделок")
        command = [str(core), "--input", str(input_path), "--output-dir", str(core_dir), "--threads", "2"]
        if projection:
            command.extend(["--projection", str(projection), "--events"])
        run(command)
        errors = read_rows(core_dir / "errors.csv")
        summary = read_rows(core_dir / "deal_summary.csv")
        if errors or {item["instrument_id"] for item in summary} != set(positions):
            message = next(iter(errors), {})
            raise ValueError(f"{day:%d.%m.%Y}: калькулятор обработал {len(summary)} из {len(positions)} сделок. {message}")
        flow_rows = read_rows(core_dir / "cashflows.csv")
        schedule = principal_schedule(flow_rows)
        progress(index - 1, len(batches), f"{day:%d.%m.%Y} · дисконтирование платежей по семи кривым")
        discount_flows(core_dir, input_path, curve_result, "all")
        rows, metrics = summarize(day, positions, curve_result, core_dir, flow_rows, scenario)
        panel.extend(rows)
        periods.append({
            **metrics, "date": day.isoformat(), "deals": len(positions), "flowRows": len(flow_rows),
            "runId": curve_result["runId"], "sha256": link["sha256"],
            "curveSource": "fixture" if fixture_mode else "saved" if cache_mode else
            "pinned" if pinned is not None and day == selected_day else "api",
            "projection": projection_info,
            **curve_metadata(curve_result),
        })
        progress(index, len(batches), f"{day:%d.%m.%Y} · рассчитано {len(positions)} сделок во всех 7 сценариях")

    write_rows(destination / "dataset.csv", panel, panel[0].keys())
    return {
        "source": "integrated", "portfolioSource": "synthetic", "periods": periods, "scenario": scenario,
        "settings": {**generated["settings"], "monthly": settings["monthly"], "periods": settings["periods"]},
        "uniqueDeals": generated["uniqueDeals"],
        "snapshotCount": len(panel), "method": "calendar-bucket-v1",
    }


def summarize(day, positions, curve_result, core_dir, flows, stress_code):
    # Keep gross levels in the same precision as the valuation bridge. A small
    # stress delta can disappear if either operand is converted to float first.
    with localcontext(prec=VALUATION_PRECISION):
        return _summarize(day, positions, curve_result, core_dir, flows, stress_code)


def _summarize(day, positions, curve_result, core_dir, flows, stress_code):
    prices = defaultdict(dict)
    for record in read_rows(core_dir / "discounted_deal_summary.csv"):
        prices[record["instrument_id"]][record["curveCode"]] = Decimal(record["present_value"])
    if set(prices) != set(positions) or any(set(p) != set(CODES) for p in prices.values()):
        raise ValueError("Оценка калькулятора должна содержать все 7 сценариев для каждой сделки.")
    curves = {
        c["curveCode"]: [{"label": x["bucketLabel"], "years": float(x["tenorYears"]),
                         "rate": float(x["ratePercent"])} for x in c["points"]]
        for c in curve_result["curves"]
    }
    base_rates = {p["label"]: p["rate"] for p in curves["base"]}
    short, one, middle, long = (base_rates[key] for key in ("1m", "1y", "5y", "10y"))
    curve_features = {"market_short": short, "market_long": long, "market_level": (one + middle + long) / 3,
                      "market_slope": long - one, "market_curvature": 2 * middle - one - long}
    one_year = day.replace(year=day.year + 1) if (day.month, day.day) != (2, 29) else day.replace(year=day.year + 1, day=28)
    totals = defaultdict(Decimal)
    interest = defaultdict(Decimal)
    for flow in flows:
        ident = flow["instrument_id"]
        if date.fromisoformat(flow["payment_date"]) <= one_year:
            sign = 1 if positions[ident]["side"] == "ASSET" else -1
            amount = sign * Decimal(flow["amount"])
            totals[ident] += amount
            if flow["cash_flow_type"] == "INTEREST":
                interest[ident] += amount
    weighted_days = Decimal(0)
    by_bucket = defaultdict(lambda: defaultdict(Decimal))
    with (core_dir / "discounted_cashflows.csv").open(encoding="utf-8-sig", newline="") as file:
        for flow in csv.DictReader(file):
            value = Decimal(flow["present_value"])
            by_bucket[flow["curveCode"]][flow["bucketLabel"]] += value
            if flow["curveCode"] == "base":
                days = (date.fromisoformat(flow["payment_date"]) - day).days
                weighted_days += days * value

    rows = []
    for deal_id, contract in positions.items():
        estimates = prices[deal_id]
        terms = position(contract, day)
        rows.append({
            "date": day.isoformat(), "deal_id": deal_id, "npv": estimates["base"],
            "stress_delta": estimates[stress_code] - estimates["base"],
            "interest12": interest[deal_id], "cash12": totals[deal_id],
            "principal": float(terms.balance) if terms.balance is not None else None,
            "contract_rate": float(terms.rate) if terms.rate is not None else None,
            "term_years": terms.days / 365 if terms.days is not None else None,
            "age_years": (day - terms.opened).days / 365 if terms.opened else None,
            "payment_type": DIRECTIONS.get(contract["discriminator"], contract["discriminator"]),
            "rate_type": RATE_TYPES.get(contract.get("rate_type_cd"), contract.get("rate_type_cd")),
            "side": contract["side"],
            **curve_features,
        })
    totals_by_scenario = {code: sum(p[code] for p in prices.values()) for code in CODES}
    base = totals_by_scenario["base"]
    return rows, {
        "scenarios": [{"code": code, "name": SCENARIOS[code], "pv": float(value), "delta": float(value - base)}
                      for code, value in totals_by_scenario.items()],
        "cash12": float(sum(totals.values())), "interest12": float(sum(interest.values())),
        "duration": float(weighted_days / 365 / base) if base else None,
        "curves": curves,
        "bucketDeltas": {code: [
            {"label": point["label"], "value": float(by_bucket[code][point["label"]] - by_bucket["base"][point["label"]])}
            for point in curves["base"]
        ] for code in CODES if code != "base"},
    }
