"""One physical flow set per snapshot. Only expand the seven scenarios on export."""
from collections import Counter, defaultdict
from contextlib import closing, ExitStack
import csv
from datetime import date
from bisect import bisect_left
from heapq import heappush, heapreplace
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


def successful_contracts(output, failed):
    """Match only explicitly rejected kernel IDs. Never realign by position alone."""
    if not failed:
        yield from contracts(output)
        return
    with closing(sqlite3.connect(output / 'rejected.db')) as db:
        db.execute("CREATE TABLE rejected(id TEXT PRIMARY KEY)")
        db.executemany("INSERT INTO rejected VALUES (?)",
                       ((row["instrument_id"],) for row in records(output / "core/errors.csv")))
        if db.total_changes != failed:
            raise ValueError("Неполный реестр отказов ядра.")
        for item in contracts(output):
            if not db.execute("DELETE FROM rejected WHERE id=?", (item[0],)).rowcount:
                yield item
        if db.execute("SELECT 1 FROM rejected LIMIT 1").fetchone():
            raise ValueError("Неизвестный ID в отказах ядра.")


def grouped_csv(path, schema, size):
    """Preserve exact Parquet group boundaries used by deal_rows, including the last page."""
    options = arrow_csv.ConvertOptions(column_types=schema, include_columns=schema.names)
    with arrow_csv.open_csv(path, convert_options=options) as stream:
        parts, used = [], 0
        for batch in stream:
            pos = 0
            while pos < len(batch):
                take = min(size - used, len(batch) - pos)
                parts.append(batch.slice(pos, take))
                pos += take
                used += take
                if used == size:
                    yield pa.Table.from_batches(parts)
                    parts, used = [], 0
        if parts:
            yield pa.Table.from_batches(parts)


def native_store(output, folder, manifest, flows_only, progress):
    """Only deal-sized metadata crosses Python. Payment rows stay in cfcore."""
    core = output / "core"
    count = manifest["deals_ok"]
    offset = pos = 0
    sides = Counter()
    with ExitStack() as stack:
        index = stack.enter_context(closing(sqlite3.connect(folder / "lookup.db")))
        index.execute("CREATE TABLE deals (pos INTEGER PRIMARY KEY, id TEXT UNIQUE, first_flow INTEGER, n INTEGER, side TEXT)")
        summary = stack.enter_context(pq.ParquetWriter(folder / "deal_summary.parquet", SUMMARY, compression="zstd"))
        source = stack.enter_context(closing(successful_contracts(output, manifest["deals_failed"])))
        prices = None
        for batch in grouped_csv(core / "deal_summary.csv", SUMMARY, GROUP):
            entries = []
            for ident, length in zip(batch["instrument_id"].to_pylist(), batch["flow_count"].to_pylist()):
                key, day, side = next(source, (None, None, None))
                if key != str(ident) or side not in ("ASSET", "LIABILITY") or length < 0:
                    raise ValueError("Состав и порядок сделок не совпадают с расчётом ядра.")
                if not pos:
                    report = day
                    curves = {} if flows_only else grid(folder, report)
                    if curves:
                        path = folder / "discounted_deal_summary.parquet"
                        (core / path.name).rename(path)
                        prices = pq.read_metadata(path)
                        if (prices.num_rows != count * len(curves) or
                                prices.num_row_groups != (count + GROUP - 1) // GROUP):
                            raise ValueError("Неполная таблица PV.")
                if day != report:
                    raise ValueError("Проверьте отчётную дату портфеля.")
                entries.append((pos, key, offset, length, side))
                sides[side] += 1
                offset += length
                pos += 1
            index.executemany("INSERT INTO deals VALUES (?,?,?,?,?)", entries)
            summary.write_table(batch)
            if prices and prices.row_group((pos - 1) // GROUP).num_rows != len(batch) * len(curves):
                raise ValueError("Нарушена группировка PV.")
            progress(pos, count, f"Индексируем сделки {pos} из {count}")
        if (pos != count or next(source, None) or offset != manifest["flows"] or
                offset != pq.read_metadata(folder / "cashflows.parquet").num_rows):
            raise ValueError("Количество платежей или сделок не совпадает с манифестом.")
        index.commit()
    with localcontext() as ctx:
        ctx.prec = 60
        meta = native_totals(core / "analytics.tsv", curves)
    meta.update(count=count, report=report, flows=offset, sides=sides, groupSize=GROUP,
                flowsOnly=flows_only, scenarioMode=None if flows_only else "discount_only", engine="cfcore")
    save_meta(output, folder, manifest, meta)


GAP_LABELS = ["До 1 мес.", "1–3 мес.", "3–6 мес.", "6–12 мес.", "1–3 года", "Свыше 3 лет"]


def native_totals(path, curves):
    def month(key):
        return key[:-2].zfill(4) + "-" + key[-2:]

    months = {key: [] for key in curves or ["base"]}
    components = defaultdict(dict)
    portfolio, rates = {}, {}
    exposure = defaultdict(dict)
    series = [dict() for _ in GAP_LABELS]
    leaders = [[] for _ in GAP_LABELS]
    indicators = None
    with path.open(encoding="ascii") as stream:
        for tag, *r in csv.reader(stream, delimiter="\t"):
            if tag == "M":
                for code, v in zip(months, r[2:] or ["0"], strict=True):
                    months[code].append([month(r[0]), r[1], v])
            elif tag == "C":
                components[month(r[0])][r[1]] = r[2]
            elif tag == "G":
                series[int(r[0])][month(r[1])] = [Decimal(r[2]), Decimal(r[3])]
            elif tag == "L":
                _ranking(leaders[int(r[0])], r[1], Decimal(r[2]))
            elif tag == "P":
                portfolio[r[0]] = Decimal(r[1])
            elif tag == "E":
                exposure[r[0]][r[1]] = dict(total=r[2], rows=[])
            elif tag == "T":
                exposure[r[0]][r[1]]["rows"].insert(0, r[2:])
            elif tag == "R":
                with localcontext() as ctx:
                    ctx.prec = 50
                    rates[r[0]] = str(100 * Decimal(r[2]) / Decimal(r[1]))
            elif tag == "A":
                with localcontext() as ctx:
                    ctx.prec = 50
                    indicators = finish_analytics(series, leaders, rates, int(r[3]), Decimal(r[0]),
                                                  Decimal(r[1]), Decimal(r[2]), not curves)
            else:
                raise ValueError("Неизвестный показатель ядра.")
    if not indicators or list(portfolio) != list(curves):
        raise ValueError("Неполная аналитика портфеля.")
    return dict(months=months, components=components, comparison=comparison(portfolio),
                analytics=indicators, exposures=exposure)


def create(output, folder, manifest, flows_only, progress, *, accelerated=False):
    core = output / "core"
    store_flows(core, folder / "cashflows.parquet")
    if not flows_only:
        (output / "curves/standard-result.json").rename(folder / "curves.json")
    if accelerated:
        return native_store(output, folder, manifest, flows_only, progress)
    count = manifest["deals_ok"]
    offset = 0
    summaries, prices = [], []
    sides = Counter()
    components = defaultdict(lambda: defaultdict(Decimal))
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
        source = stack.enter_context(closing(successful_contracts(output, manifest.get("deals_failed", 0))))
        deals = stack.enter_context(closing(records(core / "deal_summary.csv")))
        ctx = stack.enter_context(localcontext())
        ctx.prec = 60
        processed = 0
        for pos, (contract, row) in enumerate(zip_longest(source, deals)):
            if not contract or not row or contract[0] != row["instrument_id"]:
                raise ValueError("Состав и порядок сделок не совпадают с расчётом ядра.")
            key, day, side = contract
            sides[side] += 1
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
                components[month][kind] += cf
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
                    sides=sides, components={m: {k: str(v) for k, v in parts.items()}
                                              for m, parts in components.items()},
                    groupSize=GROUP,
                    flowsOnly=flows_only, scenarioMode=None if flows_only else "discount_only")
    save_meta(output, folder, manifest, meta)


def save_meta(output, folder, manifest, meta):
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
    reductions = defaultdict(Decimal)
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
                if row["cash_flow_type"] in ("CLOSE", "PRINCIPAL", "PREPAYMENT", "CAPITALIZATION"):
                    reductions[month] += cash_amount(row["amount"])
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
            summary = next(slice_rows(folder / "deal_summary.parquet", entry[0], 1))
            balance = summary["opening_principal"]
            balances = [[meta["report"], str(balance)]]
            for month in sorted(series):
                balance -= reductions[month]
                balances.append([month, str(balance)])
            result.update(months=month_rows(series), comparison=comparison(totals), side=side,
                          subsidy=str(summary["total_subsidy"] or 0), balances=balances)
        return result


@lru_cache(maxsize=4)
def legacy_components(folder, report, mtime_ns):
    """Recover the breakdown for immutable runs saved before component summaries."""
    totals = defaultdict(lambda: defaultdict(Decimal))
    classify = classifier(report, False)
    with closing(lookup(folder)) as index, localcontext() as ctx:
        ctx.prec = 34
        counts = dict(index.execute("SELECT side, count(*) FROM deals GROUP BY side"))
        sides = iter(index.execute("SELECT id, side FROM deals WHERE n > 0 ORDER BY pos"))
        previous = None
        for ident, day, value, kind in flow_rows(folder / "cashflows.parquet"):
            if ident != previous:
                key, side = next(sides)
                if key != str(ident):
                    raise ValueError("Повреждён индекс платежей.")
                previous = ident
            month, _ = classify(day)
            totals[month][kind] += cash_amount(value) * (-1 if side == "LIABILITY" else 1)
    return counts, {m: {k: str(v) for k, v in parts.items()} for m, parts in totals.items()}


def _ranking(heap, key, amount):
    item = (abs(amount), key, amount)
    if len(heap) < 10:
        heappush(heap, item)
    elif item > heap[0]:
        heapreplace(heap, item)


def _leaders(heap):
    return [[key, str(amount)] for _, key, amount in sorted(heap, reverse=True)]


@lru_cache(maxsize=8)
def concentration(folder, scenario, stamp):
    totals = defaultdict(Decimal)
    leaders = defaultdict(list)
    with pq.ParquetFile(folder / "discounted_deal_summary.parquet") as reader, localcontext() as ctx:
        ctx.prec = 50
        for batch in reader.iter_batches(BATCH):
            for row in batch.to_pylist():
                if row["curveCode"] != scenario:
                    continue
                side, pv = row["side"], Decimal(row["present_value"])
                totals[side] += abs(pv)
                _ranking(leaders[side], str(row["instrument_id"]), pv)
    return {side: dict(total=str(total), rows=_leaders(leaders[side])) for side, total in totals.items()}


def _columns(path, columns):
    with pq.ParquetFile(path) as reader:
        for batch in reader.iter_batches(BATCH, columns=columns):
            yield from zip(*(batch.column(name).to_pylist() for name in columns))


@lru_cache(maxsize=4)
def portfolio_analytics(folder, report, flows_only, stamp):
    """Run once per immutable snapshot. Keep only monthly totals and top ten IDs per bucket."""
    start = date.fromisoformat(report)
    limits = boundaries(start)
    ends = [limits[i] for i in (1, 2, 3, 5, 8)]
    labels = GAP_LABELS
    months = [defaultdict(lambda: [Decimal(0), Decimal(0)]) for _ in labels]
    leaders = [[] for _ in labels]
    weighted = defaultdict(Decimal)
    weights = defaultdict(Decimal)
    missing = Counter()
    principal = days = delta = Decimal(0)
    with localcontext() as ctx, closing(lookup(folder)) as index, ExitStack() as stack:
        ctx.prec = 50
        shifts = {}
        if not flows_only:
            for label, point in grid(folder, report)["base"].items():
                df = point["discountFactor"]
                shifts[label] = df * ((-Decimal(str(point["tenorYears"])) / 10000).exp() - 1)
        flows = stack.enter_context(closing(_columns(folder / "cashflows.parquet",
            ["instrument_id", "payment_date", "amount", "cash_flow_type", "rate_used"])))
        summaries = stack.enter_context(closing(_columns(folder / "deal_summary.parquet",
            ["instrument_id", "opening_principal"])))
        deals = index.execute("SELECT id, side, n FROM deals ORDER BY pos")
        for (key, side, length), (ident, balance) in zip(deals, summaries, strict=True):
            if str(ident) != key:
                raise ValueError("Повреждён индекс сделок.")
            sign = 1 if side == "ASSET" else -1
            by_bucket = defaultdict(Decimal)
            first = None
            for _ in range(length):
                current, day, value, kind, rate = next(flows)
                if current != ident:
                    raise ValueError("Повреждён индекс платежей.")
                amount = cash_amount(value)
                cf = sign * amount
                if shifts:
                    delta += cf * shifts[LABELS[bisect_left(limits, day)]]
                if kind == "INTEREST" and rate is not None and (first is None or day < first[0]):
                    first = day, Decimal(str(rate))
                if kind in ("PRINCIPAL", "PREPAYMENT", "CLOSE") and amount > 0:
                    principal += amount
                    days += amount * (day - start).days
                bucket = bisect_left(ends, day)
                months[bucket][day.isoformat()[:7]][int(cf < 0)] += cf
                by_bucket[bucket] += cf
            if balance and balance > 0:
                if first is None:
                    missing[side] += 1
                else:
                    weights[side] += balance
                    weighted[side] += balance * first[1]
            for bucket, net in by_bucket.items():
                if net:
                    _ranking(leaders[bucket], key, net)
        rates = {side: str(100 * weighted[side] / weight) for side, weight in weights.items() if weight}
        return finish_analytics(months, leaders, rates, sum(missing.values()), delta, days, principal, flows_only)


def finish_analytics(months, leaders, rates, missing, delta, days, principal, flows_only):
    buckets = []
    cumulative = Decimal(0)
    for label, series, heap in zip(GAP_LABELS, months, leaders):
        incoming = sum(v[0] for v in series.values())
        outgoing = sum(v[1] for v in series.values())
        net = incoming + outgoing
        cumulative += net
        buckets.append(dict(label=label, incoming=str(incoming), outgoing=str(outgoing),
                            net=str(net), cumulative=str(cumulative), leaders=_leaders(heap),
                            months=[[m, str(a), str(b)] for m, (a, b) in sorted(series.items())]))
    return dict(pv01=None if flows_only else str(delta), wal=str(days / (365 * principal)) if principal else None,
                rates=rates, missingRates=missing, buckets=buckets)


def preview(folder, query):
    meta = read_meta(folder)
    cached = meta.pop("analytics", None)
    exposures = meta.pop("exposures", None)
    scenario = query.get("scenario", "base")
    deal, search = query.get("deal", ""), query.get("search", "")
    if not isinstance(scenario, str) or scenario not in meta["months"]:
        raise ValueError("Сценарий не найден.")
    if not all(isinstance(s, str) and re.fullmatch(r"-?\d{0,19}", s) for s in (deal, search)):
        raise ValueError("Укажите числовой ID сделки.")
    curves = {} if meta["flowsOnly"] else grid(folder, meta["report"])
    if curves:
        meta["rates"] = {code: [[label, str(pt["tenorYears"]), str(pt["ratePercent"]),
                                 str(pt["discountFactor"])] for label, pt in points.items()]
                         for code, points in curves.items()}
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
            if "components" not in meta and query.get("tab", "overview") == "overview":
                meta["sides"], meta["components"] = legacy_components(
                    folder, meta["report"], (folder / "cashflows.parquet").stat().st_mtime_ns)
            side = query.get("side", "")
            if side not in ("", "ASSET", "LIABILITY"):
                raise ValueError("Неизвестная сторона сделки.")
            where, params = [], []
            if side:
                where.append("side = ?")
                params.append(side)
            total = meta["count"]
            if search:
                where.append("instr(id, ?)")
                params.append(search)
            if where:
                clause = " WHERE " + " AND ".join(where)
                total = index.execute("SELECT count(*) FROM deals" + clause, params).fetchone()[0]
            page, pages = page_number(query.get("page", 1), total, PAGE)
            first = (page - 1) * PAGE
            positions = range(first, min(first + PAGE, total))
            if where:
                positions = [r[0] for r in index.execute(
                    "SELECT pos FROM deals" + clause + " ORDER BY pos LIMIT ? OFFSET ?", (*params, PAGE, first))]
            meta.update(months=meta["months"][scenario], buckets=[])
    if not deal and query.get("tab") in ("overview", "gap"):
        stamp = (folder / "cashflows.parquet").stat().st_mtime_ns
        analytics = cached or portfolio_analytics(folder, meta["report"], meta["flowsOnly"], stamp)
        if query["tab"] == "gap":
            meta["liquidity"] = analytics["buckets"]
        else:
            meta["indicators"] = {k: v for k, v in analytics.items() if k != "buckets"}
            if curves:
                meta["concentration"] = exposures[scenario] if exposures is not None else concentration(folder, scenario, stamp)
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
