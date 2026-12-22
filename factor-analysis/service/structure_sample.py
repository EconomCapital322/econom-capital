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
from .cash_details import dated_flows, priced_world
from .fixtures import curve_fixture
from .integration import (BUCKET_LABELS, CODES, ROOT, VALUATION_PRECISION, core_path, principal_schedule,
                          read_rows, roll_positions, run, write_rows)
from .valuation import ZERO, aggregate, load_snapshot, pv, report_date, verify_snapshot_source

BLOCKS = 8
BOOKS = 24
MILLION = Decimal(1_000_000)
LABELS = {
    'asset_added': 'Новые активы, % остатка',
    'asset_removed': 'Выбывшие активы, % остатка',
    'asset_rate': 'Изменение ставки активов, п. п.',
    'asset_days': 'Изменение срока активов, дни',
    'liability_added': 'Новые пассивы, % остатка',
    'liability_removed': 'Выбывшие пассивы, % остатка',
    'liability_rate': 'Изменение ставки пассивов, п. п.',
    'liability_days': 'Изменение срока пассивов, дни',
    'asset_term': 'Срок активов в конце, дни',
    'liability_term': 'Срок пассивов в конце, дни',
}
PRIORITY_PAIRS = (('asset_added', 'asset_rate'), ('asset_removed', 'asset_days'),
                  ('asset_term', 'liability_term'), ('asset_rate', 'liability_rate'))


def observation(first, last, before, after, fixed_change, ident):
    sides = compare(first, last, before, after)
    balances = [item['metrics']['balance']['start'] for item in sides.values()]
    if None in balances or not sum(balances):
        return None
    gross = sum(balances)
    values = {}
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
    # A missing side, weight or contract field cannot become a synthetic zero change.
    if None in values.values():
        return None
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
                          fixed - opening, 'portfolio')
        return row, {'fixedChange': float(fixed - opening), 'repricing': float(final - fixed),
                     'actualChange': float(final - opening)}


def history_sample(folder, sources, before, after):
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
        rows.append(row)
    return list(reversed(rows))


def price_books(directory, contracts, day, weights):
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
    prices = priced_world(signed, day, weights, {})
    books, totals = defaultdict(dict), defaultdict(Decimal)
    for key, contract in contracts.items():
        book = contract['portfolio_key']
        books[book][key] = position(contract, day)
        totals[book] += prices[key]
    return books, totals, principal_schedule(flows)


def synthetic_sample(before, after, seed, update):
    horizon = after - before
    rows = []
    for i in range(BLOCKS):
        update(i, BLOCKS, f'Учебные портфели · период {i + 1} из {BLOCKS} · денежные потоки C++')
        end = before - timedelta(days=1) - (BLOCKS - i - 1) * (horizon + timedelta(days=1))
        start = end - horizon
        token = sha256(f'{seed}/{start}/{end}'.encode()).hexdigest()[:20]
        settings = {'before': start.isoformat(), 'after': end.isoformat(), 'seed': token, 'books': BOOKS}
        inputs = json.loads(run(['node', str(ROOT / 'generate.mjs'), '--study'], data=json.dumps(settings)))
        curve, _ = curve_fixture(start, CODES, BUCKET_LABELS)
        base = next(item for item in curve['curves'] if item['curveCode'] == 'base')
        weights = {p['bucketLabel']: p['discountFactor'] for p in base['points']}
        with TemporaryDirectory() as tmp, localcontext(prec=VALUATION_PRECISION):
            contracts = {r['deal_id']: r for r in csv.DictReader(StringIO(inputs['opening']), delimiter=';')}
            opening, pv0, schedule = price_books(Path(tmp) / 'opening', contracts, start, weights)
            roll_positions(contracts, schedule, end)
            for row in csv.DictReader(StringIO(inputs['arrivals']), delimiter=';'):
                contracts[row['deal_id']] = row
            closing, pv1, _ = price_books(Path(tmp) / 'closing', contracts, end, weights)
            for key, book in opening.items():
                rows.append(observation(book, closing[key], start, end, pv1[key] - pv0[key], token + '-' + key))
    return rows
