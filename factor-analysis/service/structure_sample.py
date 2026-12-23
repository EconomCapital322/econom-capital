"""One structural observation per portfolio and closed interval, priced with opening DF."""

from collections import defaultdict
import csv
from datetime import timedelta
from decimal import Decimal, localcontext
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .balance import SIDES, compare, position
from .cash_details import dated_flows
from .integration import (ROOT, VALUATION_PRECISION, core_path, principal_schedule,
                          read_rows, roll_positions, run, write_rows)
from .valuation import aggregate, bucket_for, load_snapshot, pv, report_date, verify_snapshot_source
from normalizer.curves import CurvesError

BLOCKS = 8
BOOKS = 24
MILLION = Decimal(1_000_000)
PRIMARY = {
    'asset_added': 'Новые активы, % остатка',
    'asset_removed': 'Выбывшие активы, % остатка',
    'asset_rate': 'Изменение ставки активов, п. п.',
    'asset_days': 'Изменение срока активов, дни',
    'liability_added': 'Новые пассивы, % остатка',
    'liability_removed': 'Выбывшие пассивы, % остатка',
    'liability_rate': 'Изменение ставки пассивов, п. п.',
    'liability_days': 'Изменение срока пассивов, дни',
}
STRUCTURE = {
    **PRIMARY,
    'asset_term': 'Срок активов в конце, дни',
    'liability_term': 'Срок пассивов в конце, дни',
    'asset_share': 'Доля активов на начало, %',
    'asset_common': 'Изменение остатка общих активов, % начального объёма',
    'liability_common': 'Изменение остатка общих пассивов, % начального объёма',
}
LABELS = {
    **STRUCTURE,
    'coupon_term': 'Проценты до погашения при постоянном остатке, Δ ₽/млн',
    'maturity_discount': 'Дисконт при возврате долга в конце срока, Δ ₽/млн',
}
PRIORITY_PAIRS = (('asset_added', 'asset_rate'), ('asset_removed', 'asset_days'),
                  ('asset_term', 'liability_term'), ('asset_rate', 'liability_rate'))


def exposures(positions, day, opening_df):
    """Contract proxies only. No scheduled payments, calculated PV or closing curve."""
    coupon = discount = Decimal(0)
    for p in positions.values():
        if p.balance == 0:
            continue
        if None in (p.balance, p.days, p.rate, p.maturity):
            return None
        signed = p.balance if p.side == 'ASSET' else -p.balance
        coupon += signed * p.rate * p.days / 36500
        if p.days:
            try:
                bucket = bucket_for(p.maturity, day)
            except CurvesError:
                return None
            df = opening_df.get(bucket)
            if df is None or not df.is_finite() or df <= 0:
                return None
            discount += signed * (df - 1)
    return coupon, discount


def observation(first, last, before, after, fixed_change, ident, opening_df):
    sides = compare(first, last, before, after)
    balances = [item['metrics']['balance']['start'] for item in sides.values()]
    if None in balances or not sum(balances):
        return None
    gross = sum(balances)
    # The opening liability share is exactly 100 minus the asset share.
    values = {'asset_share': sides['ASSET']['metrics']['balance']['start'] * 100 / gross}
    for side in SIDES:
        data = sides[side]
        prefix = side.lower() + '_'
        for event in ('added', 'removed'):
            amount = data[event]['balance']
            if amount is None:
                return None
            values[prefix + event] = amount * 100 / gross
        for field in ('rate', 'days'):
            values[prefix + field] = data['metrics'][field]['change']
        values[prefix + 'term'] = data['metrics']['days']['end']
        common = data['common']['balance']['change']
        if common is None:
            return None
        values[prefix + 'common'] = common * 100 / gross
    # A missing side, weight or contract field cannot become a synthetic zero change.
    if None in values.values():
        return None
    start = exposures(first, before, opening_df)
    end = exposures(last, after, opening_df)
    if start is None or end is None:
        return None
    values['coupon_term'] = (end[0] - start[0]) * MILLION / gross
    values['maturity_discount'] = (end[1] - start[1]) * MILLION / gross
    return {'before': before.isoformat(), 'date': after.isoformat(), 'id': ident,
            'values': {k: str(v) for k, v in values.items()},
            'observed': float(fixed_change * MILLION / gross), 'gross': float(gross)}


def snapshot_observation(first, last):
    with localcontext(prec=VALUATION_PRECISION):
        opening_df = first.dfs['base']
        opening = pv(aggregate(first, first.sides), opening_df)
        closing = aggregate(last, last.sides)
        fixed = pv(closing, opening_df)
        final = pv(closing, last.dfs['base'])
        row = observation(first.positions, last.positions, report_date(first.day), report_date(last.day),
                          fixed - opening, 'portfolio', opening_df)
        return row, {'fixedChange': float(fixed - opening), 'repricing': float(final - fixed),
                     'actualChange': float(final - opening)}


def history_sample(folder, sources, before, after, reference_df=None):
    """Use comparable horizons and disjoint time windows, even on irregular grids."""
    horizon = (after - before).days
    tolerance = min(5, horizon // 5)
    days = sorted(report_date(day) for day in sources if report_date(day) < before)
    rows = []
    while len(days) >= 2:
        end = days.pop()
        candidates = [day for day in days if abs((end - day).days - horizon) <= tolerance]
        if not candidates:
            continue
        start = min(reversed(candidates), key=lambda day: abs((end - day).days - horizon))
        days = [day for day in days if day < start]
        snapshots = []
        for day in (start, end):
            snapshot = load_snapshot(folder, day.isoformat())
            verify_snapshot_source(snapshot, sources[snapshot.day])
            snapshots.append(snapshot)
        row, _ = snapshot_observation(*snapshots)
        if row is not None and reference_df is not None:
            opening = snapshots[0].dfs['base']
            row['curveGap'] = float(max(abs(opening[k] - v) for k, v in reference_df.items()))
        rows.append(row)
    return list(reversed(rows))


def book_flows(directory, contracts, day):
    directory.mkdir()
    source = directory / 'input.csv'
    write_rows(source, contracts.values(), tuple(next(iter(contracts.values()))), ';')
    output = directory / 'core'
    run([str(core_path()), '--input', str(source), '--output-dir', str(output), '--threads', '2'])
    if (read_rows(output / 'errors.csv') or
            {r['instrument_id'] for r in read_rows(output / 'deal_summary.csv')} != contracts.keys()):
        raise ValueError('Калькулятор отклонил сделки учебного эксперимента. Проверьте параметры.')
    flows = read_rows(output / 'cashflows.csv')
    signed = dated_flows(flows, {key: c['side'] for key, c in contracts.items()})
    books, totals = defaultdict(dict), defaultdict(lambda: defaultdict(Decimal))
    buckets = {}
    for key, contract in contracts.items():
        book = contract['portfolio_key']
        books[book][key] = position(contract, day)
        for (payment, kind), amount in signed[key].items():
            if payment not in buckets:
                buckets[payment] = bucket_for(report_date(payment), day)
            totals[book][buckets[payment], kind] += amount
    return books, totals, principal_schedule(flows)


def synthetic_transitions(before, after, seed, update):
    """Generate dated books without consulting a curve, a target or a fitted model."""
    horizon = after - before
    for i in range(BLOCKS):
        update(i, BLOCKS, f'Учебные портфели · период {i + 1} из {BLOCKS} · денежные потоки C++')
        end = before - timedelta(days=1) - (BLOCKS - i - 1) * (horizon + timedelta(days=1))
        start = end - horizon
        token = sha256(f'{seed}/{start}/{end}'.encode()).hexdigest()[:20]
        settings = {'before': start.isoformat(), 'after': end.isoformat(), 'seed': token, 'books': BOOKS}
        inputs = json.loads(run(['node', str(ROOT / 'generate.mjs'), '--study'], data=json.dumps(settings)))
        with TemporaryDirectory() as tmp, localcontext(prec=VALUATION_PRECISION):
            contracts = {r['deal_id']: r for r in csv.DictReader(StringIO(inputs['opening']), delimiter=';')}
            opening, cf0, schedule = book_flows(Path(tmp) / 'opening', contracts, start)
            roll_positions(contracts, schedule, end)
            for row in csv.DictReader(StringIO(inputs['arrivals']), delimiter=';'):
                contracts[row['deal_id']] = row
            closing, cf1, _ = book_flows(Path(tmp) / 'closing', contracts, end)
        for key, book in opening.items():
            yield book, closing[key], start, end, token + '-' + key, cf0[key], cf1[key]


def price_transition(transition, opening_df):
    first, last, start, end, ident, cf0, cf1 = transition
    with localcontext(prec=VALUATION_PRECISION):
        return observation(first, last, start, end, pv(cf1, opening_df) - pv(cf0, opening_df), ident, opening_df)


def synthetic_sample(before, after, seed, update, opening_df):
    """Hold the selected opening DF grid fixed across all synthetic time blocks."""
    return [price_transition(item, opening_df) for item in synthetic_transitions(before, after, seed, update)]
