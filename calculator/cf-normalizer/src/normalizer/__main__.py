"""CLI: банковский CSV или ручная сделка -> нормализованные файлы -> cfcore."""

import argparse
import csv
from decimal import Decimal, DecimalException, localcontext
from datetime import date
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
from time import perf_counter

import polars as pl
import pyarrow as pa

from normalizer.assumptions import read_assumptions
from normalizer.curves import CODES, CurvesClient, save_curves
from normalizer.discounting import discount_flows, LABELS, boundaries
from normalizer.forwards import prepare_projection, record_projection
from normalizer.manual import read_manual_deal_with_policy
from normalizer.processor import normalize_deals
from normalizer.product_rules import parse_product_rules
from normalizer.reader import read_csv
from normalizer.reference import complete_from_reference
from normalizer.writer import write_csv, write_parquet, write_arrow, stream_arrow, write_quarantine


POLICIES = ("base", "legacy-excel", "contractual-v2")


def write_errors(output_dir, quarantine, kernel=None):
    """Единый список отказов, исходные файлы оставляем для совместимости."""
    path = output_dir / "errors.csv"
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("deal_id", "stage", "error_code"))
        if isinstance(quarantine, Path):
            with quarantine.open(encoding="utf-8", newline="") as inp:
                rows = csv.reader(inp)
                next(rows)
                writer.writerows((key, "normalization", code) for key, code in rows)
        else:
            writer.writerows((key, "normalization", code) for key, code in quarantine.iter_rows())
        if kernel is not None:
            with kernel.open(encoding="utf-8", newline="") as inp:
                writer.writerows((r["instrument_id"], "calculation", r["error_code"])
                                 for r in csv.DictReader(inp))


def write_grid(path, day, result, group):
    """Transmit the validated snapshot, in its original scenario order."""
    curves = result["curves"] if result else []
    if any(tuple(point["bucketLabel"] for point in c["points"]) != LABELS for c in curves):
        raise ValueError("Сетка API не соответствует правилу calendar-bucket-v1.")
    epoch = date(1970, 1, 1)
    with path.open("w", encoding="ascii") as f, localcontext() as ctx:
        ctx.prec = 50
        print((day - epoch).days, len(curves), group, *(c["curveCode"] for c in curves), file=f)
        base = next((c for c in curves if c["curveCode"] == "base"), None)
        for i, limit in enumerate(boundaries(day)):
            shift = 0
            if base:
                pt = base["points"][i]
                shift = Decimal(pt["discountFactor"]) * ((-Decimal(pt["tenorYears"]) / 10000).exp() - 1)
            print((limit - epoch).days, shift, *(c["points"][i]["discountFactor"] for c in curves), file=f)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Нормализация входных сделок CF")
    parser.add_argument("input", type=Path, help="банковский CSV или JSON при --manual")
    parser.add_argument("--manual", action="store_true", help="рассчитать одну сделку из JSON через cfcore")
    parser.add_argument("--output-dir", type=Path, required=True, help="папка результатов")
    parser.add_argument("--format", choices=("csv", "parquet", "arrow", "both"), default=None)
    parser.add_argument("--arrow-stream", action="store_true", help="передать Arrow IPC напрямую в stdin ядра")
    parser.add_argument("--flows-format", choices=("csv", "parquet", "arrow"), help="формат денежных потоков ядра")
    parser.add_argument("--web-portfolio", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--native-portfolio", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--defer-discounting", action="store_true",
                        help="Сохранить кривые для последующей оценки по бакетам без развёртки сценариев в CSV")
    parser.add_argument("--parquet-compression", choices=("none", "snappy", "zstd"), help="сжатие потоков Parquet")
    parser.add_argument("--cfcore", type=Path, help="путь к собранному C++-исполняемому файлу cfcore")
    parser.add_argument("--deal-base", type=Path, help="Excel с допущениями или CSV базы сделок")
    parser.add_argument("--product-rules", type=Path, help="CSV явных правил клиентской ставки и досрочек по продукту")
    parser.add_argument("--strict-deal-match", action="store_true", help=argparse.SUPPRESS)
    fixings = parser.add_mutually_exclusive_group()
    fixings.add_argument("--fixings", type=Path, help="история индикатора в формате date,value")
    fixings.add_argument("--fallback-fixings", type=Path, help="история CBKEY1M для сделок без значения индекса")
    parser.add_argument("--threads", type=int, help="число потоков для cfcore")
    parser.add_argument("--events", action="store_true", help="вывести events.csv с пересмотрами ставки")
    parser.add_argument("--trace-deal", type=int, help="вывести deal_trace.csv по instrument_id")
    parser.add_argument("--no-flows", action="store_true", help="не записывать cashflows.csv")
    parser.add_argument("--excel-etalon", action="store_true", help="использовать правила ядра для Excel-эталона")
    parser.add_argument("--projection", type=Path, help="Сценарий CBKEY1M для расширенных договоров")
    parser.add_argument("--policy", choices=POLICIES, help="расчётная политика, по умолчанию base")
    parser.add_argument("--risk-buckets", choices=("8mr",), help="регуляторные бакеты отдельно от договорных")
    parser.add_argument("--risk-coupons", type=Path, help="CSV с определённостью FLOAT-купонов")
    parser.add_argument("--prepayment-model", choices=("none", "bvdpk"))
    parser.add_argument("--prepayment-eligible", type=Path)
    parser.add_argument("--prepayment-scenario")
    parser.add_argument("--bvdpk")
    parser.add_argument("--bvdpk-file", type=Path)
    parser.add_argument("--bvdpk-source", choices=("demonstration", "bank"))
    parser.add_argument('--curves-url', default=os.getenv('CURVES_API_URL'), help='адрес публичного API кривых')
    parser.add_argument('--curve-scenario', choices=(*CODES,'all'), default='base')
    parser.add_argument('--curves-wait', type=float, default=120, help='ожидание подготовки даты, секунд')
    parser.add_argument("--scenario-mode", choices=("discount_only", "full_scenario"),
                        help="версионированная оценка PV и dNPV")
    parser.add_argument("--scenario-config", type=Path)
    parser.add_argument("--scenario-aggregate-only", action="store_true", help="без файлов отдельных платежей")
    curve_input = parser.add_mutually_exclusive_group()
    curve_input.add_argument("--curves-result", type=Path, help="сохранённый JSON комплекта кривых")
    curve_input.add_argument("--curves-run-id", help="UUID готового расчёта кривых")
    args = parser.parse_args(argv)
    if args.scenario_mode:
        if not args.cfcore or not (args.curves_result or args.curves_url):
            parser.error("--scenario-mode требует --cfcore и API кривых или --curves-result")
        if args.no_flows or args.arrow_stream or args.projection:
            parser.error("В сценарном режиме используйте --scenario-aggregate-only, --format и --scenario-config")
        args.format = args.format or "csv"
    elif args.scenario_config or args.scenario_aggregate_only or args.curves_result or args.curves_run_id:
        parser.error("Новые параметры оценки требуют --scenario-mode")
    if args.native_portfolio and not args.web_portfolio:
        parser.error("--native-portfolio requires --web-portfolio")
    if args.web_portfolio and (not args.cfcore or args.manual or args.scenario_mode or
                               (args.curves_url and not args.defer_discounting)):
        parser.error("Invalid web portfolio options")
    if args.defer_discounting and (not args.curves_url or args.scenario_mode or args.curve_scenario != "all"):
        parser.error("--defer-discounting требует --curves-url и --curve-scenario all без --scenario-mode")
    if args.curves_url and (args.cfcore is None or args.no_flows):
        parser.error('--curves-url требует --cfcore и запись денежных потоков')
    if args.curves_url and not args.format and not args.arrow_stream:
        args.format = "csv"
    if args.arrow_stream and args.cfcore is None:
        parser.error("--arrow-stream требует --cfcore")
    if not args.format and args.cfcore and not args.arrow_stream:
        try:
            features = subprocess.check_output([str(args.cfcore.resolve()), "--features"], text=True)
            args.format = "parquet" if json.loads(features)["parquet"] else "csv"
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            parser.error(f"Не удалось определить форматы cfcore: {exc}")
    args.format = args.format or ("none" if args.arrow_stream else "both")
    if args.cfcore is None and (args.flows_format or args.parquet_compression):
        parser.error("параметры вывода ядра требуют --cfcore")
    flows_format = args.flows_format or ("csv" if args.format in ("csv", "both") and not args.arrow_stream else "parquet")
    prepayment_options = (
        ("--prepayment-model", args.prepayment_model),
        ("--prepayment-eligible", args.prepayment_eligible),
        ("--prepayment-scenario", args.prepayment_scenario),
        ("--bvdpk", args.bvdpk),
        ("--bvdpk-file", args.bvdpk_file),
        ("--bvdpk-source", args.bvdpk_source),
    )

    if args.excel_etalon and args.policy not in (None, "legacy-excel"):
        parser.error("--excel-etalon несовместим с выбранной политикой")

    if args.manual and args.cfcore is None:
        parser.error("--manual требует --cfcore")
    if args.deal_base and args.manual:
        parser.error("--deal-base используется с банковским CSV")
    if args.product_rules and args.manual:
        parser.error("--product-rules используется с банковским CSV")
    if args.cfcore is None and (args.events or args.trace_deal is not None or args.no_flows or args.excel_etalon
                               or args.risk_buckets or args.risk_coupons
                               or any(value is not None for _, value in prepayment_options)):
        parser.error("параметры вывода и режима ядра требуют --cfcore")

    if args.threads is not None and args.threads <= 0:
        parser.error("--threads должно быть положительным числом")
    if args.fixings is not None and not args.fixings.is_file():
        parser.error(f"файл истории ставки не найден: {args.fixings}")
    if args.fallback_fixings is not None:
        if args.cfcore is None:
            parser.error("--fallback-fixings требует --cfcore")
        if not args.fallback_fixings.is_file():
            parser.error(f"файл истории ставки не найден: {args.fallback_fixings}")
    if args.cfcore is not None and not args.cfcore.is_file():
        parser.error(f"исполняемый файл cfcore не найден: {args.cfcore}")

    report_progress = args.web_portfolio and os.getenv("SPECTRUM_JOB_PROGRESS") == "1"

    def validation_progress(done, total):
        print(f"SPECTRUM_VALIDATE {done} {total}", flush=True)

    integration_status = None

    def set_integration_status(status, **fields):
        if integration_status is not None:
            temporary = integration_status.with_suffix('.tmp')
            temporary.write_text(json.dumps({'status': status, **fields}, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            temporary.replace(integration_status)

    try:
        if args.curves_url and not args.scenario_mode:
            args.output_dir.mkdir(parents=True, exist_ok=True)
            integration_status = args.output_dir / 'integration-status.json'
            set_integration_status('preparing')
        from normalizer import native

        started = perf_counter()
        metrics = {}
        rules = parse_product_rules(read_csv(args.product_rules)) if args.product_rules else None
        output_dir = args.output_dir
        if native.selected(args, rules):
            bank = native.run(args.input, output_dir, args.cfcore, bool(rules))
            metrics = bank.metrics
            accepted, rejected = bank.count, bank.rejected
            quarantine = bank.path
            write_errors(output_dir, quarantine)
            if not accepted:
                return 2
            dates = bank.deals.select(pl.col("report_dttm").unique().head(2)).collect().to_series().to_list()
            if len(dates) != 1:
                raise ValueError("Нужна единая отчётная дата портфеля.")
            report_date = date.fromisoformat(dates[0])
            (output_dir / "input_count.txt").write_text(str(accepted + rejected), encoding="ascii")
            projection_input = bank.deals
            extended, policy = True, args.policy
        else:
            source, manual_policy = read_manual_deal_with_policy(args.input) if args.manual else (read_csv(args.input), None)
            metrics["csv"] = perf_counter() - started
            field_sources = None
            if args.deal_base is not None:
                reference_path = args.deal_base.resolve()
                if reference_path.suffix.lower() == ".xlsx":
                    reference, locations = read_assumptions(reference_path)
                else:
                    reference, locations = read_csv(reference_path), None
                source, field_sources = complete_from_reference(
                    source, reference, reference_path, strict_match=args.strict_deal_match, locations=locations
                )
            cli_policy = "legacy-excel" if args.excel_etalon else args.policy
            if manual_policy is not None and manual_policy not in POLICIES:
                raise ValueError(f"Неизвестная расчётная политика: {manual_policy}")
            if cli_policy is not None and manual_policy is not None and cli_policy != manual_policy:
                raise ValueError("Политики в JSON и CLI должны совпадать")
            policy = cli_policy or manual_policy
            if args.projection and (policy not in (None, "base") or not args.cfcore or not args.projection.is_file()):
                parser.error("--projection требует файл, --cfcore и базовую политику")
            if args.fixings and "base_indicator" in source.columns:
                indices = {str(r["base_indicator"]).strip().upper() for r in source.iter_rows(named=True)
                           if str(r.get("rate_type_cd")).strip().upper() == "FLOAT" and r["base_indicator"]}
                if len(indices - {""}) > 1:
                    raise ValueError("Для --fixings разделите сделки по базовым индикаторам")
            separate_report = args.risk_buckets or args.prepayment_model == "bvdpk"
            extended = policy in (None, "base") and not separate_report
            if args.projection and separate_report:
                parser.error("--projection несовместим с отдельными отчётами 8-МР и БВДПК")
            if args.product_rules and not extended:
                parser.error("--product-rules требует расширенного расчёта v3")
            if args.scenario_mode and (not extended or args.risk_coupons or
                                       any(value is not None for _, value in prepayment_options)):
                parser.error("--scenario-mode требует v3 и несовместим с отдельными расчётами 8-МР и БВДПК")
            rejected_positions = [] if args.web_portfolio else None
            if report_progress:
                validation_progress(0, source.height)
            validating = perf_counter()
            result = normalize_deals(source, use_external_fixings=args.fixings is not None,
                                     rejected_positions=rejected_positions,
                                     contractual_v2=policy == "contractual-v2",
                                     contractual_v3=extended,
                                     use_default_key_rate=args.fallback_fixings is not None,
                                     product_rules=rules,
                                     progress=validation_progress if report_progress else None)
            metrics["validate"] = perf_counter() - validating
            if args.scenario_mode:
                from normalizer.scenarios import run_scenarios

                if args.manual and not result.deals.is_empty():
                    instrument_id = int(result.deals["deal_id"][0])
                    if args.trace_deal is not None and args.trace_deal != instrument_id:
                        raise ValueError("--trace-deal должен совпадать с instrument_id ручной сделки")
                    args.trace_deal = instrument_id
                return run_scenarios(args, result, field_sources, flows_format=flows_format, write_errors=write_errors)
            output_dir.mkdir(parents=True, exist_ok=True)

            if args.format in {"csv", "both"}:
                path = write_csv(result.deals, output_dir / "normalized_deals.csv")
                print(f"CSV: {path}")
            if args.format in {"parquet", "both"}:
                path = write_parquet(result.deals, output_dir / "normalized_deals.parquet")
                print(f"Parquet: {path}")

            if args.format == "arrow":
                path = write_arrow(result.deals, output_dir / "normalized_deals.arrow")
                print(f"Arrow IPC: {path}")

            quarantine_path = write_quarantine(result.quarantine, output_dir / "quarantine.csv")
            result.warnings.write_csv(output_dir / "warnings.csv")
            if result.warnings.height:
                print(f"Предупреждения: {result.warnings.height}. См. {output_dir / 'warnings.csv'}", file=sys.stderr)
            write_errors(output_dir, result.quarantine)
            if field_sources is not None:
                field_sources_path = output_dir / "field_sources.csv"
                field_sources.write_csv(field_sources_path)
                print(f"Поля из базы: {field_sources.height}. Источники: {field_sources_path}")
            print(f"Карантин: {quarantine_path}")
            print(f"Обработано: {source.height}; принято: {result.deals.height}; отклонено: {result.quarantine.height}")

            if args.web_portfolio:
                if source.is_empty():
                    raise ValueError("CSV не содержит сделок. Добавьте строки после заголовка.")
                source.write_parquet(output_dir / "source.parquet", compression="zstd", row_group_size=16384)
                if rejected_positions:
                    pl.DataFrame({"position": rejected_positions}).write_parquet(output_dir / "positions.parquet")
                if source.height != result.deals.height + result.quarantine.height:
                    raise ValueError("Не совпадает количество договоров после нормализации.")
                if not result.deals.height:
                    return 2
                dates = result.deals["report_dttm"].unique().to_list()
                if len(dates) != 1:
                    raise ValueError("Нужна единая отчётная дата портфеля.")
                report_date = date.fromisoformat(str(dates[0]))
                (output_dir / "input_count.txt").write_text(str(source.height), encoding="ascii")
            accepted, rejected = result.deals.height, result.quarantine.height
            quarantine = result.quarantine
            projection_input = result.deals.lazy()
        if args.web_portfolio and os.getenv("SPECTRUM_PROFILE_NORMALIZER") == "1":
            metrics["normalize"] = perf_counter() - started
            (output_dir / "timings.json").write_text(json.dumps(metrics), encoding="utf-8")
        client = None
        curve_result = None
        curve_reference = None
        if args.curves_url:
            if rejected and not args.web_portfolio:
                set_integration_status('failed', reason='NORMALIZER_QUARANTINE', rejected=rejected)
                print(f"Для оценки нужен полный портфель. См. {quarantine_path}", file=sys.stderr)
                return 2
            if not args.web_portfolio:
                dates = result.deals['report_dttm'].unique().to_list()
                if len(dates) != 1:
                    raise ValueError('Для получения кривых нужен непустой набор сделок с одной отчётной датой.')
                report_date = date.fromisoformat(str(dates[0]))
            if report_progress:
                print("SPECTRUM_CURVES", flush=True)
            client = CurvesClient(args.curves_url, wait_seconds=args.curves_wait)
            curve_result, raw = client.result(report_date)
            curve_reference = save_curves(output_dir / 'curves', curve_result, raw, args.curve_scenario)
            set_integration_status('calculating', **curve_reference)

        trace_deal = args.trace_deal
        if args.manual:
            if result.deals.is_empty():
                reason = result.quarantine["reason_code"][0]
                print(f"Ручная сделка отклонена: {reason}. См. {quarantine_path}", file=sys.stderr)
                return 2
            instrument_id = int(result.deals["deal_id"][0])
            if trace_deal is not None and trace_deal != instrument_id:
                raise ValueError("--trace-deal должен совпадать с instrument_id ручной сделки")
            trace_deal = instrument_id

        if (args.risk_buckets or args.prepayment_model == "bvdpk") and rejected:
            raise ValueError("Для расчёта риск-бакетов или БВДПК вход должен быть без карантина")
        if args.cfcore is not None:
            core_dir = output_dir / "core"
            extension = "csv" if args.format == "both" else args.format
            core_input = "-" if args.arrow_stream else str((output_dir / f"normalized_deals.{extension}").resolve())
            command = [str(args.cfcore.resolve()), "--input", core_input, "--output-dir", str(core_dir.resolve())]
            if args.native_portfolio:
                grid_path = output_dir / "grid.txt"
                write_grid(grid_path, report_date, curve_result, args.native_portfolio)
                command.extend(["--portfolio-grid", str(grid_path.resolve())])
            if args.arrow_stream:
                command.extend(["--input-format", "arrow-stream"])
            if flows_format != "csv" or args.flows_format is not None:
                command.extend(["--flows-format", flows_format])
            if args.parquet_compression:
                command.extend(["--parquet-compression", args.parquet_compression])
            projection, forecast = args.projection, None
            if extended and projection is None:
                projection, forecast = prepare_projection(projection_input, output_dir / "curves", client)
            if projection:
                command.extend(["--projection", str(projection.resolve())])
            if args.fixings is not None:
                command.extend(["--fixings", str(args.fixings.resolve())])
            if args.fallback_fixings is not None:
                command.extend(["--fallback-fixings", str(args.fallback_fixings.resolve())])
            if args.threads is not None:
                command.extend(["--threads", str(args.threads)])
            if args.events or args.manual:
                command.append("--events")
            if trace_deal is not None:
                command.extend(["--trace-deal", str(trace_deal)])
            if args.no_flows:
                command.append("--no-flows")
            if args.risk_buckets:
                command.extend(["--risk-buckets", args.risk_buckets])
            if args.risk_coupons:
                command.extend(["--risk-coupons", str(args.risk_coupons.resolve())])
            for name, value in prepayment_options:
                if value is not None:
                    command.extend([name, str(value.resolve() if isinstance(value, Path) else value)])
            if policy is not None:
                command.extend(["--policy", policy])
            if report_progress:
                print(f"SPECTRUM_COMPUTE {accepted}", flush=True)
            print(f"Запуск cfcore; результаты: {core_dir}", flush=True)
            if args.arrow_stream:
                process = subprocess.Popen(command, stdin=subprocess.PIPE)
                try:
                    with process.stdin as sink:
                        stream_arrow(result.deals, sink)
                    returncode = process.wait()
                except BaseException:
                    if process.poll() is None:
                        process.terminate()
                    process.wait()
                    raise
            else:
                returncode = subprocess.run(command, check=False).returncode
            if not returncode and forecast is not None:
                record_projection(core_dir, forecast)
            if not returncode and (core_dir / "errors.csv").is_file():
                write_errors(output_dir, quarantine, core_dir / "errors.csv")
            kernel_warnings = core_dir / "warnings.csv"
            if extended and not returncode and kernel_warnings.is_file():
                with kernel_warnings.open("rb") as src:
                    next(src, None)
                    if src.peek(1):
                        with (output_dir / "warnings.csv").open("ab") as dst:
                            shutil.copyfileobj(src, dst)
                        print(f"Допущения по будущим ставкам: {output_dir / 'warnings.csv'}", file=sys.stderr)
            if args.curves_url and returncode:
                set_integration_status('failed', reason='CFCORE_FAILED')
            if curve_result is not None and not returncode:
                manifest_path = core_dir / 'run_manifest.json'
                manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
                if not manifest['deals_ok']:
                    set_integration_status('failed', reason='CFCORE_NO_VALID_DEALS')
                    return 2
                if (manifest['deals_failed'] and not args.web_portfolio) or (
                        manifest['deals_ok'] + manifest['deals_failed'] != accepted):
                    set_integration_status('failed', reason='CFCORE_INCOMPLETE', rejected=manifest['deals_failed'])
                    print(f"Оценка отменена. См. {core_dir / 'errors.csv'}", file=sys.stderr)
                    return 2
                if args.defer_discounting:
                    set_integration_status('curves_ready', **curve_reference)
                    return 0
                discount_flows(core_dir, result.deals.iter_rows(named=True), curve_result,
                               args.curve_scenario, flows_format=flows_format)
                manifest['curves'] = curve_reference
                manifest['discounting_applied'] = True
                temporary = manifest_path.with_suffix('.tmp')
                temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
                temporary.replace(manifest_path)
                set_integration_status('ready', **curve_reference)
                print(f'Дисконтирование: {core_dir / "discounted_cashflows.csv"}', flush=True)
            if returncode or not args.manual:
                return returncode
            manifest = json.loads((core_dir / "run_manifest.json").read_text(encoding="utf-8"))
            if manifest["deals_ok"] != 1:
                print(f"Ручная сделка не рассчитана. См. {core_dir / 'errors.csv'}", file=sys.stderr)
                return 2
    except (OSError, ValueError, KeyError, csv.Error, DecimalException, subprocess.SubprocessError,
            pl.exceptions.PolarsError, pa.ArrowException) as exc:
        set_integration_status('failed', reason='INTEGRATION_FAILED')
        parser.exit(2, f"Ошибка: {exc}\n")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
