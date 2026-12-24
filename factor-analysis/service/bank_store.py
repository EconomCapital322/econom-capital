"""One physical flow set per snapshot. Only expand the seven scenarios on export."""
from collections import Counter, defaultdict
from contextlib import closing, ExitStack
import csv
from datetime import date
from decimal import Context, Decimal, localcontext
from functools import lru_cache
from itertools import zip_longest
import json
import re
import sqlite3

import pyarrow as pa
import pyarrow.csv as arrow_csv
import pyarrow.parquet as pq

from .integration import validate_result
from normalizer.discounting import LABELS, boundaries, bucket_for, validate_discount_amount


PAGE = 50
PAYMENTS = 100
GROUP = 2048
BATCH = 16384
FILES = ("deal_summary", "cashflows", "discounted_deal_summary", "discounted_cashflows")
FLOW = pa.schema([("instrument_id", pa.int64()), ("payment_date", pa.date32()),
                  ("cash_flow_type", pa.string()), ("amount", pa.float64()),
                  ("rate_used", pa.float64()), ("year_fraction", pa.float64())])
MONEY = pa.decimal128(38, 10)
SUMMARY = pa.schema([("instrument_id", pa.int64()), ("opening_principal", MONEY), ("total_principal", MONEY),
                     ("total_interest", MONEY), ("closing_balance", MONEY), ("flow_count", pa.int64()),
                     ("current_interest", MONEY), ("current_interest_source", pa.string()), ("total_subsidy", MONEY)])
# Decimal strings preserve the variable scale (up to 34 significant digits) of the API.
PRICES = pa.schema([("instrument_id", pa.int64()), ("side", pa.string()), ("curveCode", pa.string()),
                    ("present_value", pa.string())])
DISCOUNTED = pa.schema([("instrument_id", pa.int64()), ("payment_date", pa.date32()), ("cash_flow_type", pa.string()),
                        ("side", pa.string()), ("curveCode", pa.string()), ("bucketLabel", pa.string()),
                        ("tenorYears", pa.string()), ("ratePercent", pa.string()), ("discountFactor", pa.string()),
                        ("amount", MONEY), ("present_value", pa.string())])


def records(path, delimiter=","):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        yield from csv.DictReader(stream, delimiter=delimiter)


def contracts(output):
    path = output / "normalized_deals.parquet"
    if path.exists():
        with pq.ParquetFile(path) as reader:
            for batch in reader.iter_batches(BATCH, columns=["deal_id", "report_dttm", "side"]):
                for key, day, side in zip(*(column.to_pylist() for column in batch.columns)):
                    yield str(key), day.isoformat(), side
    else:
        for row in records(output / "normalized_deals.csv", ";"):
            yield row["deal_id"], row["report_dttm"], row["side"]


def store_flows(core, target):
    native = core / "cashflows.parquet"
    if native.exists():
        native.rename(target)
        return
    # CSV-only binaries (e.g. Windows without Arrow C++). Never load the CSV into RAM.
    with arrow_csv.open_csv(core / "cashflows.csv", convert_options=arrow_csv.ConvertOptions(
            column_types=FLOW)) as reader, pq.ParquetWriter(target, FLOW, compression="zstd") as writer:
        for batch in reader:
            writer.write_batch(batch)


def slice_rows(path, start, count, columns=None):
    """Use footer offsets, including when a deal crosses a row group boundary."""
    with pq.ParquetFile(path) as reader:
        for group in range(reader.num_row_groups):
            size = reader.metadata.row_group(group).num_rows
            if start >= size:
                start -= size
                continue
            take = min(count, size - start)
            yield from reader.read_row_group(group, columns=columns).slice(start, take).to_pylist()
            count -= take
            if not count:
                return
            start = 0
    if count:
        raise ValueError("Неполная таблица расчёта.")


def grid(folder, day):
    path = folder / "curves.json"
    raw = validate_result(json.loads(path.read_bytes(), parse_float=Decimal), date.fromisoformat(day))
    result = {c["curveCode"]: {p["bucketLabel"]: p for p in c["points"]} for c in raw["curves"]}
    if any(tuple(points) != LABELS for points in result.values()):
        raise ValueError("Сетка API не соответствует правилу calendar-bucket-v1.")
    return result


def classifier(report, with_pv):
    day = date.fromisoformat(report)
    last = boundaries(day)[-1]

    @lru_cache(maxsize=32768)
    def classify(payment):
        if not with_pv and payment <= day:
            return payment.isoformat()[:7], "На дату отчёта"
        if not with_pv and payment > last:
            return payment.isoformat()[:7], "Более 50 лет"
        return payment.isoformat()[:7], bucket_for(payment, day)
    return classify


def flow_rows(path):
    names = ["instrument_id", "payment_date", "amount", "cash_flow_type"]
    with pq.ParquetFile(path) as reader:
        for batch in reader.iter_batches(BATCH, columns=names):
            yield from zip(*(batch.column(name).to_pylist() for name in names))


def cash_amount(value):
    # Same ten decimal places as cfcore CSV and normalizer.discounting._flows.
    return Decimal(format(value, ".10f"))


def summary_values(row):
    # Read the decimal spelling directly, without a second trip through float.
    values = {}
    for field in SUMMARY:
        value = row[field.name]
        if pa.types.is_integer(field.type):
            values[field.name] = int(value)
        elif pa.types.is_decimal(field.type):
            values[field.name] = Decimal(value) if value else None
        else:
            values[field.name] = value
    return values


def write_group(writer, schema, rows):
    if rows:
        writer.write_table(pa.Table.from_pylist(rows, schema=schema))
        rows.clear()


def create(output, folder, manifest, flows_only, progress):
    core = output / "core"
    store_flows(core, folder / "cashflows.parquet")
    if not flows_only:
        (output / "curves/standard-result.json").rename(folder / "curves.json")
    count = manifest["deals_ok"]
    offset = 0
    summaries, prices = [], []
    monthly = defaultdict(Decimal)
    monthly_pv = defaultdict(Decimal)
    valuation = Context(prec=34)
    portfolio = defaultdict(Decimal)
    # Row counts from the ordered core stream let us index a deal without one index entry per payment.
    with ExitStack() as stack:
        index = stack.enter_context(closing(sqlite3.connect(folder / "lookup.db")))
        index.execute("CREATE TABLE deals (pos INTEGER PRIMARY KEY, id TEXT UNIQUE, first_flow INTEGER, n INTEGER, side TEXT)")
        summary = stack.enter_context(pq.ParquetWriter(folder / "deal_summary.parquet", SUMMARY, compression="zstd"))
        if not flows_only:
            discounted = stack.enter_context(pq.ParquetWriter(folder / "discounted_deal_summary.parquet", PRICES,
                                                              compression="zstd"))
        flows = stack.enter_context(closing(flow_rows(folder / "cashflows.parquet")))
        source = stack.enter_context(closing(contracts(output)))
        deals = stack.enter_context(closing(records(core / "deal_summary.csv")))
        ctx = stack.enter_context(localcontext())
        ctx.prec = 60
        processed = 0
        for pos, (contract, row) in enumerate(zip_longest(source, deals)):
            if not contract or not row or contract[0] != row["instrument_id"]:
                raise ValueError("Состав и порядок сделок не совпадают с расчётом ядра.")
            key, day, side = contract
            if not pos:
                report = day
                curves = {} if flows_only else grid(folder, day)
                classify = classifier(day, bool(curves))
            if day != report or side not in ("ASSET", "LIABILITY"):
                raise ValueError("Проверьте стороны сделок и единую отчётную дату портфеля.")
            length = int(row["flow_count"])
            index.execute("INSERT INTO deals VALUES (?,?,?,?,?)", (pos, key, offset, length, side))
            offset += length
            ident = int(key)
            sign = 1 if side == "ASSET" else -1
            totals = dict.fromkeys(curves, Decimal(0))
            for _ in range(length):
                item = next(flows, None)
                if item is None or item[0] != ident:
                    raise ValueError("Потоки не соответствуют сводке сделок.")
                _, payment, amount, kind = item
                month, label = classify(payment)
                value = cash_amount(amount)
                if curves:
                    validate_discount_amount(value, kind)
                cf = value * sign
                monthly[month] += cf
                # Match the CLI's amount precision, per-payment DF and order of addition.
                # Only monthly and portfolio presentation totals use the wider accumulator.
                for code, points in curves.items():
                    pv = valuation.multiply(cf, points[label]["discountFactor"])
                    totals[code] = valuation.add(totals[code], pv)
                    monthly_pv[code, month] += pv
            if curves and not length:
                raise ValueError("Не для всех сделок найдены денежные потоки.")
            summaries.append(summary_values(row))
            for code, pv in totals.items():
                prices.append(dict(instrument_id=ident, side=side, curveCode=code, present_value=str(pv)))
                portfolio[code] += pv
            processed += 1
            if len(summaries) == GROUP or processed == count:
                write_group(summary, SUMMARY, summaries)
                if curves:
                    write_group(discounted, PRICES, prices)
                progress(processed, count, f"Обработано сделок {processed} из {count}")
        if processed != count or offset != manifest["flows"] or next(flows, None) is not None:
            raise ValueError("Количество платежей не совпадает с манифестом.")
        index.commit()
        months = {code: [[month, str(monthly[month]), str(monthly_pv[code, month])] for month in sorted(monthly)]
                  for code in curves or ["base"]}
        meta = dict(count=count, report=report, flows=offset, months=months, comparison=comparison(portfolio),
                    groupSize=GROUP,
                    flowsOnly=flows_only, scenarioMode=None if flows_only else "discount_only")
    warnings = Counter()
    samples = defaultdict(list)
    for row in records(output / "warnings.csv"):
        code = row["warning_code"]
        warnings[code] += 1
        if len(samples[code]) < 10:
            samples[code].append(row["deal_id"])
    forecast = manifest.get("cbkey1m") or {}
    meta.update(warnings=warnings, warningSamples=samples,
                forecast={k: forecast[k] for k in ("source", "status", "beyondLastTenor") if k in forecast})
    (folder / "portfolio.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")


def month_rows(series):
    return [[month, str(cf), str(pv)] for month, (cf, pv) in sorted(series.items())]


def comparison(values):
    return [[code, str(pv), str(pv - values["base"])] for code, pv in values.items()]


def read_meta(folder):
    return json.loads((folder / "portfolio.json").read_bytes())


def page_number(value, count, page_size):
    if type(value) is not int or value < 1:
        raise ValueError("Некорректная страница.")
    pages = max(1, (count + page_size - 1) // page_size)
    return min(value, pages), pages


def lookup(folder):
    return sqlite3.connect((folder / "lookup.db").resolve().as_uri() + "?mode=ro", uri=True)


def deal_rows(folder, positions, scenario, curves, group_size):
    rows = []
    # Load each requested group at most once even for a sparse ID search.
    with ExitStack() as stack:
        source = stack.enter_context(pq.ParquetFile(folder / "deal_summary.parquet"))
        if curves:
            pv = stack.enter_context(pq.ParquetFile(folder / "discounted_deal_summary.parquet"))
            column = list(curves).index(scenario)
        current = None
        for pos in positions:
            group, inner = divmod(pos, group_size)
            if group != current:
                current = group
                summary = source.read_row_group(group)
                if curves:
                    prices = pv.read_row_group(group, columns=["present_value"]).column(0)
            r = summary.slice(inner, 1).to_pylist()[0]
            rows.append([str(r["instrument_id"]), str(r["opening_principal"]), str(r["total_interest"]),
                         r["flow_count"], prices[inner * len(curves) + column].as_py() if curves else None])
    return rows


def detail(folder, entry, meta, scenario, curves, query):
    _, start, size, side = entry
    page, pages = page_number(query.get("paymentPage", 1), size, PAYMENTS)
    first = (page - 1) * PAYMENTS
    page_only = query.get("paymentsOnly") is True
    if page_only:
        start, size = start + first, min(size - first, PAYMENTS)
    classify = classifier(meta["report"], bool(curves))
    series = defaultdict(lambda: [Decimal(0), Decimal(0)])
    groups = {}
    totals = defaultdict(Decimal)
    valuation = Context(prec=34)
    with localcontext() as ctx:
        ctx.prec = 60
        columns = ["payment_date", "cash_flow_type", "amount"]
        rows = slice_rows(folder / "cashflows.parquet", start, size, columns)
        for i, row in enumerate(rows):
            month, label = classify(row["payment_date"])
            cf = cash_amount(row["amount"]) * (-1 if side == "LIABILITY" else 1)
            pv = valuation.multiply(cf, curves[scenario][label]["discountFactor"]) if curves else Decimal(0)
            if not page_only:
                series[month][0] += cf
                series[month][1] += pv
                for code, points in curves.items():
                    totals[code] = valuation.add(totals[code], valuation.multiply(cf, points[label]["discountFactor"]))
            if page_only or first <= i < first + PAYMENTS:
                group = groups.setdefault(label, [Decimal(0), Decimal(0), []])
                group[0] += cf
                group[1] += pv
                group[2].append([row["payment_date"].isoformat(), row["cash_flow_type"], str(cf), str(pv)])
        result = dict(paymentPage=page, paymentPages=pages,
                      buckets=[[label, str(cf), str(pv), rows] for label, (cf, pv, rows) in groups.items()])
        if not page_only:
            result.update(months=month_rows(series), comparison=comparison(totals))
        return result


def preview(folder, query):
    meta = read_meta(folder)
    scenario = query.get("scenario", "base")
    deal, search = query.get("deal", ""), query.get("search", "")
    if not isinstance(scenario, str) or scenario not in meta["months"]:
        raise ValueError("Сценарий не найден.")
    if not all(isinstance(s, str) and re.fullmatch(r"-?\d{0,19}", s) for s in (deal, search)):
        raise ValueError("Укажите числовой ID сделки.")
    curves = {} if meta["flowsOnly"] else grid(folder, meta["report"])
    with closing(lookup(folder)) as index:
        if deal:
            entry = index.execute("SELECT pos, first_flow, n, side FROM deals WHERE id=?", (deal,)).fetchone()
            if entry is None:
                raise ValueError("Сделка не найдена.")
            payments = detail(folder, entry, meta, scenario, curves, query)
            if query.get("paymentsOnly") is True:
                return dict(payments, flowsOnly=meta["flowsOnly"])
            meta.update(payments)
            positions = [entry[0]]
            total = page = pages = 1
        else:
            total = meta["count"]
            if search:
                total = index.execute("SELECT count(*) FROM deals WHERE instr(id, ?)", (search,)).fetchone()[0]
            page, pages = page_number(query.get("page", 1), total, PAGE)
            first = (page - 1) * PAGE
            positions = range(first, min(first + PAGE, total))
            if search:
                positions = [r[0] for r in index.execute(
                    "SELECT pos FROM deals WHERE instr(id, ?) ORDER BY pos LIMIT ? OFFSET ?", (search, PAGE, first))]
            meta.update(months=meta["months"][scenario], buckets=[])
    rows = deal_rows(folder, positions, scenario, curves, meta.pop("groupSize"))
    return dict(meta, deals=rows, ids=[r[0] for r in rows], total=total, page=page, pages=pages)


def discount_batch(rows):
    return pa.RecordBatch.from_arrays([pa.array(col, type=f.type) for col, f in
                                       zip(zip(*rows), DISCOUNTED)], schema=DISCOUNTED)


def discounted_batches(folder):
    """Expand immutable DF and signed amounts only while a download is being consumed."""
    meta = read_meta(folder)
    curves = grid(folder, meta["report"])
    classify = classifier(meta["report"], True)
    batch = []
    with closing(lookup(folder)) as index, localcontext() as ctx:
        ctx.prec = 34
        sides = iter(index.execute("SELECT id, side FROM deals WHERE n > 0 ORDER BY pos"))
        previous = None
        for ident, day, value, kind in flow_rows(folder / "cashflows.parquet"):
            if ident != previous:
                key, side = next(sides)
                if key != str(ident):
                    raise ValueError("Повреждён индекс платежей.")
                previous = ident
            amount = cash_amount(value)
            cf = -amount if side == "LIABILITY" else amount
            _, label = classify(day)
            for code, points in curves.items():
                p = points[label]
                batch.append((ident, day, kind, side, code, label, str(p["tenorYears"]), str(p["ratePercent"]),
                              str(p["discountFactor"]), amount, str(cf * p["discountFactor"])))
                if len(batch) == BATCH:
                    yield discount_batch(batch)
                    batch.clear()
    if batch:
        yield discount_batch(batch)


def export_batches(folder, name):
    if name == "discounted_cashflows":
        yield from discounted_batches(folder)
    else:
        with pq.ParquetFile(folder / (name + ".parquet")) as source:
            yield from source.iter_batches(BATCH)


def write_csv(folder, name, stream):
    """Only numeric, enum and date columns from the validated core are exported."""
    stream.write(b"\xef\xbb\xbf")
    header = True
    for batch in export_batches(folder, name):
        if name == "cashflows":
            # Use cfcore's fixed precision in CSV, including for tiny fractional amounts.
            batch = pa.record_batch([batch.column(i) if i < 3 else
                                     pa.array([format(v, ".10f") for v in batch.column(i).to_pylist()])
                                     for i in range(batch.num_columns)], names=batch.schema.names)
        buffer = pa.BufferOutputStream()
        arrow_csv.write_csv(batch, buffer, write_options=arrow_csv.WriteOptions(include_header=header))
        stream.write(buffer.getvalue().to_pybytes())
        header = False


def write_discounted_parquet(folder, stream):
    with pq.ParquetWriter(stream, DISCOUNTED, compression="zstd") as writer:
        for batch in discounted_batches(folder):
            writer.write_batch(batch)
