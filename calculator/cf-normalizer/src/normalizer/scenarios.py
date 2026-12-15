"""Run scenario valuations against a single normalized portfolio."""

from collections import defaultdict
import csv
from datetime import datetime, timezone
from decimal import Decimal, DecimalException, localcontext
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

import polars as pl
import pyarrow as pa

from normalizer.curves import CODES, CurvesClient, save_curves, validate_result
from normalizer.discounting import LABELS, discount_flows
from normalizer.forwards import prepare_projection
from normalizer.scenario_config import iso_date, load_config, read_json, validate_projection
from normalizer.writer import write_arrow, write_csv, write_parquet, write_quarantine

CONTRACT = "cf-scenarios-v1"
ZERO = Decimal(0)
# Published market midpoint grid in curves-module/backend/src/web/calculations/market_grid.py.
MIDPOINTS = tuple(map(Decimal, (
    "0.0028", "0.0417", "0.1667", "0.375", "0.625", "0.875", "1.25", "1.75", "2.5",
    "3.5", "4.5", "5.5", "6.5", "7.5", "8.5", "9.5", "12.5", "17.5", "25", "32.5",
    "37.5", "42.5", "47.5",
)))
PRODUCT = ("portfolio_key", "side")
BREAKDOWN = ("side", "cash_flow_type", "bucket_label")


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def json_file(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        yield from csv.DictReader(stream)


def copy_native(source, destination, details, kind):
    destination.mkdir()
    for path in source.iterdir():
        if (not path.is_file() or path.name == "run_manifest.json" or path.name.startswith("discounted_")
                or (not details and path.name == f"cashflows.{kind}")):
            continue
        target = destination / path.name
        try:
            os.link(path, target)
        except OSError:
            shutil.copyfile(path, target)


def adjust_prepayments(source, target, settings):
    """Apply input parameters only. Kernel retains event and settlement rules."""
    product = {(rule.key, rule.model): rule for rule in settings.rules if rule.selector == "portfolio_key"}
    deal = {rule.key: rule for rule in settings.rules if rule.selector == "deal_id"}
    matched = set()
    with source.open(encoding="utf-8", newline="") as inp, target.open("w", encoding="utf-8", newline="") as out:
        reader = csv.DictReader(inp, delimiter=";")
        writer = csv.DictWriter(out, reader.fieldnames, delimiter=";", lineterminator="\n")
        writer.writeheader()
        for row in reader:
            model, key = row["prepayment_model"], row["deal_id"]
            product_rule = product.get((row["portfolio_key"], model))
            individual = deal.get(key)
            if individual is not None and model != individual.model:
                raise ValueError(f"Модель досрочки правила сделки {key} не совпадает с договором.")
            matched.update(rule for rule in (individual, product_rule) if rule is not None)
            rule = individual or product_rule
            if model:
                multiplier = rule.multiplier if rule else settings.multiplier
                rate = rule.rate if rule else None

                def scaled(value):
                    result = Decimal(value) * multiplier
                    if not 0 <= result <= 1:
                        raise ValueError(f"Сделка {key}: сценарная доля досрочки вне диапазона [0, 1].")
                    return str(result)

                if row["prepayment_rates"]:
                    if rate is not None:
                        raise ValueError(f"Сделка {key}: для помесячных досрочек задайте multiplier.")
                    row["prepayment_rates"] = " ".join(
                        f"{day},{scaled(value)}"
                        for day, value in (pair.split(",") for pair in row["prepayment_rates"].split())
                    )
                else:
                    row["prepayment_rate"] = str(rate) if rate is not None else scaled(row["prepayment_rate"])
            writer.writerow(row)
    for rule in settings.rules:
        if rule not in matched:
            raise ValueError(f"Правило {rule.selector}={rule.key}, {rule.model} не нашло сделок.")


def select_projection(setting, day, deals, folder, client):
    policy = setting.policy
    if policy == "existing_base":
        path, reference = prepare_projection(deals.lazy(), folder, client)
        if path is None:
            return None, {"policy": policy, "source": "not_needed"}
        return path, {"policy": policy, "file": path.name, **reference}
    if setting.projection is None:
        return None, {"policy": policy}
    raw = setting.projection.read_bytes()
    validate_projection(raw, day)
    path = folder / "projection.csv"
    path.write_bytes(raw)
    return path, {"policy": policy, "file": path.name, "sha256": sha256(raw).hexdigest(),
                  "index": "CBKEY1M", "units": "fraction"}


def relative_config(config, root, source_codes):
    settings = {}
    for code in source_codes:
        entry = config["scenarios"][code]
        value = {"projection_policy": entry["projection"]["policy"]}
        if "file" in entry["projection"]:
            value.update(projection_policy="file", projection_units="fraction",
                         projection=f"scenarios/{code}/{entry['projection']['file']}")
        elif value["projection_policy"] == "existing_base":
            value["projection_policy"] = "required" if config["mode"] == "full_scenario" else "flat"
        params = entry["prepayment"]
        value["prepayment_multiplier"] = Decimal(params["multiplier"])
        value["prepayment_rules"] = [
            {rule["selector"]: int(rule["key"]), "model": rule["model"],
             rule["parameter"]: Decimal(rule["value"])}
            for rule in params["rules"]
        ]
        settings[code] = value
    # Preserve decimal tokens in the machine-readable replay configuration.
    def encode(value):
        if isinstance(value, Decimal):
            return str(value)
        if isinstance(value, dict):
            return "{" + ",".join(json.dumps(k) + ":" + encode(v) for k, v in value.items()) + "}"
        if isinstance(value, list):
            return "[" + ",".join(map(encode, value)) + "]"
        return json.dumps(value, ensure_ascii=False)

    (root / "scenario_replay.json").write_text(encode({
        "mode": config["mode"], "report_date": config["report_date"], "scenarios": settings,
    }) + "\n", encoding="utf-8")


def write_summary(path, keys, codes, values):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow((*keys, "scenario", "pv_base", "pv_scenario", "dnpv"))
        base = values["base"]
        for code in codes:
            current = values[code]
            for key in sorted(base.keys() | current.keys()):
                reference, stressed = base.get(key, ZERO), current.get(key, ZERO)
                writer.writerow((*key, code, reference, stressed, stressed - reference))


def run_scenarios(args, result, field_sources, *, flows_format, write_errors):
    output = args.output_dir.resolve()
    if output.exists():
        raise ValueError("Укажите новый выходной каталог для сценарной оценки.")
    output.parent.mkdir(parents=True, exist_ok=True)
    codes = CODES if args.curve_scenario == "all" else tuple(dict.fromkeys(("base", args.curve_scenario)))
    started = perf_counter()
    config = {
        "contract": CONTRACT, "status": "failed", "calculation_id": str(uuid4()),
        "started_at": datetime.now(timezone.utc).isoformat(),
        "mode": args.scenario_mode, "flows_format": flows_format,
        "details": not args.scenario_aggregate_only,
        "deals": result.deals.height, "deals_input": result.deals.height + result.quarantine.height,
        "errors": 0, "scenario_codes": codes,
        "scenarios": {code: {"status": "pending"} for code in codes},
        "legacy_factor_attribution": False,
    }
    with TemporaryDirectory(prefix=".cf-scenarios-", dir=output.parent) as temp:
        staging = Path(temp) / "result"
        staging.mkdir()
        errors_path, warnings_path = staging / "errors.csv", staging / "warnings.csv"
        write_errors(staging, result.quarantine)
        result.warnings.write_csv(warnings_path)
        try:
            with localcontext() as precision:
                precision.prec = 34
                evaluate(args, result, field_sources, staging, config, codes, flows_format)
            config["status"] = "ready"
        except (OSError, ValueError, KeyError, csv.Error, DecimalException, subprocess.SubprocessError,
                pl.exceptions.PolarsError, pa.ArrowException) as exc:
            config["failure"] = str(exc)
            active = next((code for code, info in config["scenarios"].items() if info["status"] == "running"), None)
            if active is not None:
                config["scenarios"][active]["status"] = "failed"
            with errors_path.open("a", encoding="utf-8", newline="") as stream:
                csv.writer(stream).writerow(("", active or "scenario_engine", str(exc)))
            config["errors"] = sum(1 for _ in rows(errors_path))
            config["elapsed_seconds"] = perf_counter() - started
            failure = Path(temp) / "failure"
            failure.mkdir()
            errors_path.replace(failure / errors_path.name)
            warnings_path.replace(failure / warnings_path.name)
            json_file(failure / "scenario_manifest.json", config)
            failure.rename(output)
            raise
        config["elapsed_seconds"] = perf_counter() - started
        json_file(staging / "scenario_manifest.json", config)
        staging.rename(output)
    print(f"Сценарная оценка: {output / 'scenario_portfolio_summary.csv'}")
    return 0


def evaluate(args, result, field_sources, root, manifest, codes, flows_format):
    deals = result.deals
    days = deals["report_dttm"].unique().to_list()
    if result.quarantine.height or len(days) != 1:
        raise ValueError("Нужен непустой портфель без карантина и с одной отчётной датой.")
    day = iso_date(days[0])
    manifest["report_date"] = str(day)
    raw_config, settings = load_config(args.scenario_config, args.scenario_mode, day,
                                       online=not args.curves_result)
    if raw_config is not None:
        (root / "scenario_config.json").write_bytes(raw_config)
    normalized = write_csv(deals, root / "normalized_deals.csv")
    write_quarantine(result.quarantine, root / "quarantine.csv")
    if field_sources is not None:
        field_sources.write_csv(root / "field_sources.csv")
    inputs = {key: getattr(args, key) for key in ("input", "deal_base", "product_rules", "cfcore")
              if getattr(args, key) is not None}
    manifest["input_sha256"] = {key: digest(path) for key, path in inputs.items()}
    manifest["input_sha256"]["normalized"] = digest(normalized)
    if raw_config is not None:
        manifest["input_sha256"]["scenario_config"] = sha256(raw_config).hexdigest()
    core_input = normalized
    if args.format in ("parquet", "both"):
        path = write_parquet(deals, root / "normalized_deals.parquet")
        if args.format == "parquet":
            core_input = path
    if args.format == "arrow":
        core_input = write_arrow(deals, root / "normalized_deals.arrow")
    client = None
    if args.curves_result:
        raw = args.curves_result.read_bytes()
        curve_result = validate_result(read_json(raw), day)
        source = "saved_result"
    else:
        client = CurvesClient(args.curves_url, wait_seconds=args.curves_wait)
        curve_result, raw = (client.result_by_id(day, args.curves_run_id) if args.curves_run_id
                             else client.result(day))
        source = "pinned_api_run" if args.curves_run_id else "standard_api"
    grid = tuple(zip(LABELS, MIDPOINTS, strict=True))
    if any(tuple((p["bucketLabel"], p["tenorYears"]) for p in curve["points"]) != grid
           for curve in curve_result["curves"]):
        raise ValueError("Комплект кривых не соответствует 23 бакетам calendar-bucket-v1.")
    manifest["curves"] = dict(save_curves(root / "curves", curve_result, raw, args.curve_scenario),
                              source=source, resultFile="curves/standard-result.json")
    positions = deals.select("deal_id", "side", "report_dttm", "currency_id")
    metadata = {key: (side, product) for key, side, product in
                deals.select("deal_id", "side", "portfolio_key").iter_rows()}
    product_values, bucket_values, portfolio = {}, {}, {}
    base_kernel = None
    base_signature = None
    base_stats = None
    base_summary = None
    details = manifest["details"]
    core_options = ["--flows-format", flows_format]
    history = None
    for option in ("fixings", "fallback_fixings"):
        original = getattr(args, option)
        if original is not None:
            history = root / "index_history.csv"
            shutil.copyfile(original, history)
            manifest["input_sha256"][option] = digest(history)
            manifest["index_history"] = {"option": "--" + option.replace("_", "-"), "file": history.name}
            core_options.extend((manifest["index_history"]["option"], str(history)))
    for option in ("threads", "trace_deal", "parquet_compression"):
        value = getattr(args, option)
        if value is not None:
            core_options.extend(("--" + option.replace("_", "-"), str(value)))
    if args.events or args.manual:
        core_options.append("--events")
    fixed_portfolio = not deals.select(
        ((pl.col("rate_type_cd") == "FLOAT") | (pl.col("sub_rate_type_cd") == "FLOAT")).any()
    ).item()
    source_codes = ("base",) if args.scenario_mode == "discount_only" else codes
    with (root / "scenario_deal_summary.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("instrument_id", "portfolio_key", "side", "scenario", "pv_base", "pv_scenario", "dnpv"))
        for code in codes:
            scenario_started = perf_counter()
            status = manifest["scenarios"][code]
            status["status"] = "running"
            folder = root / "scenarios" / code
            folder.mkdir(parents=True)
            kernel = folder / "core"
            setting = settings[code if code in source_codes else "base"]
            reference = manifest["scenarios"]["base"] if code not in source_codes else None
            if reference is None:
                projection, projection_info = select_projection(setting, day, deals, folder, client)
                status["projection"] = projection_info
                status["prepayment"] = {"multiplier": str(setting.multiplier), "rules": [
                    {"selector": rule.selector, "key": rule.key, "model": rule.model,
                     "parameter": "rate" if rule.rate is not None else "multiplier",
                     "value": str(rule.rate if rule.rate is not None else rule.multiplier)}
                    for rule in setting.rules]}
                signature = (
                    None if fixed_portfolio else (setting.policy == "flat", projection_info.get("sha256")),
                    setting.multiplier, setting.rules,
                )
            else:
                status.update(projection=reference["projection"], prepayment=reference["prepayment"])
                signature = base_signature
            reuse = base_kernel is not None and signature == base_signature
            strict = setting.policy != "flat" and (args.scenario_mode == "full_scenario"
                                                    or setting.policy == "required")
            modified = bool(setting.multiplier != 1 or setting.rules)
            if reuse:
                stats = base_stats.copy()
                status["cashflows_from"] = "base"
                copy_native(base_kernel, kernel, details, flows_format)
                if not details:
                    # Discount the original temporary base stream without duplicating it.
                    flow_source = base_kernel
                else:
                    flow_source = kernel
            else:
                flow_source = kernel
                scenario_input = core_input
                if modified:
                    scenario_input = folder / "scenario_input.csv"
                    adjust_prepayments(normalized, scenario_input, setting)
                command = [str(args.cfcore.resolve()), "--input", str(scenario_input), "--output-dir", str(kernel),
                           *core_options]
                if projection is not None:
                    command.extend(("--projection", str(projection)))
                if strict:
                    command.append("--require-projection")
                completed = subprocess.run(command, check=False)
                core_errors = kernel / "errors.csv"
                missing_projection = False
                if core_errors.is_file():
                    with (root / "errors.csv").open("a", encoding="utf-8", newline="") as target:
                        log = csv.writer(target)
                        for row in rows(core_errors):
                            reason = row["error_code"]
                            log.writerow((row["instrument_id"], code, reason))
                            missing_projection |= reason == "MISSING_SCENARIO_PROJECTION"
                if completed.returncode:
                    raise ValueError(f"{code}: cfcore завершился с кодом {completed.returncode}.")
                stats = json.loads((kernel / "run_manifest.json").read_bytes())
                if stats["deals_failed"] or stats["deals_ok"] != deals.height:
                    if missing_projection:
                        raise ValueError(f"{code}: для будущих фиксаций нужен прогноз CBKEY1M или projection_policy=flat.")
                    raise ValueError(f"{code}: состав рассчитанных сделок отличается от входного портфеля.")
                if modified:
                    scenario_input.unlink()
                with (root / "warnings.csv").open("a", encoding="utf-8", newline="") as target:
                    log = csv.writer(target)
                    log.writerows((row["deal_id"], f"{code}/{row['field']}", row["warning_code"])
                                  for row in rows(kernel / "warnings.csv"))
                if code == "base":
                    base_kernel, base_signature, base_stats = kernel, signature, stats.copy()

            stats["input"] = f"../../../{(normalized if modified else core_input).name}"
            stats["scenario_prepayment_overrides"] = modified
            if history is not None:
                stats["fixings"] = dict(stats["fixings"], path=f"../../../{history.name}")
            if "file" in status["projection"]:
                origin = "../" if reference is None else "../../base/"
                stats["future_index"] = origin + status["projection"]["file"]
            else:
                stats["future_index"] = "projection_required" if strict else "flat"
            json_file(kernel / "run_manifest.json", stats)
            status.update(deals=stats["deals_ok"], flows=stats["flows"])

            buckets = defaultdict(Decimal)

            def observe(side, kind, bucket, pv):
                buckets[side, kind, bucket] += pv

            discount_flows(flow_source, positions.iter_rows(named=True), curve_result, code, flows_format=flows_format,
                           output_dir=kernel, details=details, observe=observe)
            summary = kernel / "discounted_deal_summary.csv"
            current = defaultdict(Decimal)
            base_rows = rows(summary if code == "base" else base_summary)
            for reference_row, row in zip(base_rows, rows(summary), strict=True):
                key = row["instrument_id"]
                side, product = metadata[key]
                if reference_row["instrument_id"] != key:
                    raise ValueError(f"{code}: сделки в сводке PV отличаются от базового сценария.")
                reference_pv, stressed_pv = Decimal(reference_row["present_value"]), Decimal(row["present_value"])
                current[product, side] += stressed_pv
                writer.writerow((key, product, side, code, reference_pv, stressed_pv, stressed_pv - reference_pv))
            if code == "base":
                base_summary = summary
            product_values[code], bucket_values[code] = current, buckets
            assets = sum((pv for (_, side), pv in current.items() if side == "ASSET"), ZERO)
            liabilities = sum((pv for (_, side), pv in current.items() if side == "LIABILITY"), ZERO)
            portfolio[code] = assets, liabilities, assets + liabilities
            if not details and not reuse and code != "base":
                (kernel / f"cashflows.{flows_format}").unlink()
            status.update(status="ready", elapsed_seconds=perf_counter() - scenario_started)

    if not details:
        (base_kernel / f"cashflows.{flows_format}").unlink()
    write_summary(root / "scenario_product_summary.csv", PRODUCT, codes, product_values)
    write_summary(root / "scenario_flow_bucket_summary.csv", BREAKDOWN, codes, bucket_values)
    with (root / "scenario_portfolio_summary.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("report_date", "scenario", "assets_pv", "liabilities_pv", "portfolio_pv", "dnpv"))
        for code in codes:
            assets, liabilities, total = portfolio[code]
            writer.writerow((str(day), code, assets, liabilities, total, total - portfolio["base"][2]))
    stresses = [code for code in codes if code != "base"]
    worst = min(stresses, key=lambda code: portfolio[code][2]) if stresses else None
    manifest["worst_scenario"] = worst
    manifest["worst_dnpv"] = str(portfolio[worst][2] - portfolio["base"][2]) if worst else None
    relative_config(manifest, root, source_codes)
