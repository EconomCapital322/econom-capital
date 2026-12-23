"""One GNMA V4 sample, a controlled projection and USD zero rates from the Board."""
import calendar
import csv
import json
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal as D
from math import exp, expm1, isfinite
from statistics import median

from service.balance import Position, compare, measures
from service.fixtures import _midpoints
from service.integration import core_path, read_rows, run, write_rows
from service.structure_sample import LABELS, snapshot_observation
from service.valuation import Snapshot, bridge, bucket_for, pv
from .banks import ROOT

OPEN = date(2026, 3, 31)
CLOSE = date(2026, 4, 30)
GRID = dict(_midpoints())
FACE = D('1000000000')  # Technical coefficient test only. No USD amount in the RUB-only CLI.


def read_sample(path):
    """This control is restricted to single-loan pools, without address or borrower fields."""
    pools, kinds = {}, Counter()
    with path.open(encoding='latin1', newline='') as f:
        for r in csv.reader(f, delimiter='|', quoting=csv.QUOTE_NONE):
            if not r:
                continue
            kinds[r[0]] += 1
            if r[0] in ('H', 'N', 'T'):
                continue
            if (r[0] != 'M' or len(r) != 76 or r[73] != OPEN.strftime('%Y%m') or r[18] != '1'
                    or not r[1] or not r[32] or r[1] in pools or D(r[17]) != D(r[54])):
                raise ValueError('Expected one M per single-loan pool for the sample month')
            def position(side, balance, rate, start, end):
                maturity = date.fromisoformat(r[end])
                return Position(side, D(r[balance]), D(r[rate]), (maturity - OPEN).days,
                                date.fromisoformat(r[start]), maturity)
            loan = position('ASSET', 54, 39, 43, 38)
            paper = position('LIABILITY', 28, 5, 6, 7)
            pools[r[1]] = dict(loan=loan, paper=paper, sequence=r[32], pool=r[2], kind=r[4],
                               first=date.fromisoformat(r[37]), nonlevel=r[41], payment=D(r[68]))
    if not pools:
        raise ValueError('Missing M rows')
    return pools, kinds


def annual_yield(params, years):
    """GSW continuously compounded zero rate, percent. Flat outside the quoted range."""
    b0, b1, b2, b3, t1, t2 = params
    t = min(30., max(1., float(years)))
    a, b = t / t1, t / t2
    level = -expm1(-a) / a
    return b0 + b1 * level + b2 * (level - exp(-a)) + b3 * (-expm1(-b) / b - exp(-b))


def df(params, years):
    return D(str(exp(-annual_yield(params, years) * float(years) / 100)))


def curves(path):
    params, days, errors, chosen = {}, [], [], {}
    with path.open(encoding='utf-8-sig', newline='') as f:
        for line in f:
            if line.startswith('Date,BETA0,'):
                break
        for row in csv.DictReader(f, fieldnames=line.strip().split(',')):
            day = date.fromisoformat(row['Date'])
            days.append(day)
            if day > date(2026, 12, 18) or row['SVENY30'] in ('NA', ''):
                continue
            p = tuple(float(row[k]) for k in ('BETA0', 'BETA1', 'BETA2', 'BETA3', 'TAU1', 'TAU2'))
            if not all(map(isfinite, p)) or min(p[-2:]) <= 0:
                raise ValueError(day)
            errors.append(max(abs(annual_yield(p, y) - float(row[f'SVENY{y:02}'])) for y in range(1, 31)))
            if day in (OPEN, CLOSE):
                params[day] = p
                chosen[str(day)] = errors[-1]
    if set(params) != {OPEN, CLOSE} or max(chosen.values()) > .00005:
        raise ValueError(('Invalid curve', len(errors), max(errors)))
    return params, dict(rows=len(days), first=str(days[0]), last=str(days[-1]),
                        checkedCurves=len(errors), maxErrorPP=max(errors), selectedErrorsPP=chosen,
                        outsideRounding=sum(x > .00005 for x in errors))


def monthly_dates(maturity):
    for i in range(OPEN.year * 12 + OPEN.month, maturity.year * 12 + maturity.month):
        y, m = divmod(i, 12)
        yield date(y, m + 1, maturity.day)


def linked_projection(pair):
    """Stylized proportional principal pass-through. Never used as historical data."""
    loan, paper = pair['loan'], pair['paper']
    if (loan.maturity.replace(day=15) != paper.maturity or loan.maturity.day != 1
            or pair['first'] > CLOSE or pair['payment'] <= 0 or min(loan.balance, paper.balance) <= 0):
        raise ValueError('Unsupported loan calendar')
    x, y = loan.balance, paper.balance
    for day in monthly_dates(loan.maturity):
        interest = x * loan.rate / 1200
        principal = x if day == loan.maturity else min(x, pair['payment'] - interest)
        if principal <= 0:
            raise ValueError('Unsupported principal')
        passed = y * (principal / x)
        yield day, principal, interest
        yield day.replace(day=15), passed, y * paper.rate / 1200
        x, y = x - principal, y - passed
        if not x:
            break


def independent_bucket(payment, asof):
    if (payment - asof).days == 1:
        return '1d'
    for label in list(GRID)[1:]:
        months = int(float(label[:-1].replace(',', '.')) * (12 if label.endswith('y') else 1))
        year, m = divmod(asof.year * 12 + asof.month - 1 + months, 12)
        if payment <= date(year, m + 1, min(asof.day, calendar.monthrange(year, m + 1)[1])):
            return label
    raise ValueError(payment)


def snapshot(day, positions, payments, params):
    weights = {k: df(params, years) for k, years in GRID.items()}
    sides, flows, actual, remaining = {}, {}, {}, {}
    exact_dates = D(0)
    for key, p in positions.items():
        sign = 1 if p.side == 'ASSET' else -1
        sides[key] = p.side
        values = defaultdict(D)
        balance, reference = p.balance, D(0)
        for when, principal, interest in payments[key]:
            if when <= day:
                balance -= principal
                continue
            bucket = bucket_for(when, day)
            values[bucket, 'PRINCIPAL'] += sign * principal
            values[bucket, 'INTEREST'] += sign * interest
            label = independent_bucket(when, day)
            if bucket != label:
                raise ValueError('Bucket mismatch')
            amount = sign * (principal + interest)
            reference += amount * df(params, GRID[label])
            exact_dates += amount * df(params, (when - day).days / 365)
        flows[key] = values
        actual[key] = reference
        remaining[key] = Position(p.side, balance, p.rate, (p.maturity-day).days, p.opened, p.maturity)
        if abs(pv(values, weights) - reference) > D('.000001'):
            raise ValueError('PV mismatch')
    return Snapshot(day.isoformat(), sides, flows, {'base': weights}, {'base': actual}, {}, remaining), exact_dates


def check_core(positions, params):
    """Compare ANN ACT/365 monthly coefficients with an independent Decimal recursion."""
    fields = (ROOT.parents[2] / 'calculator/cf-normalizer/tests/golden/normalized_deals.csv'
              ).read_text(encoding='utf-8-sig').splitlines()[0].split(';')
    loans = list(positions.values())
    rows = []
    for i, p in enumerate(loans, 1):
        previous = OPEN.replace(day=p.maturity.day)
        rows.append(dict(deal_id=i, report_dttm=OPEN, discriminator='ANN', currency_id='RUB', side=p.side,
                         portfolio_key=0, current_principal_amt=FACE, deal_dttm=p.opened, maturity_dttm=p.maturity,
                         rate_type_cd='FIXED', interest_rate=p.rate/100, day_convention_cd='ACT_365',
                         regular_payment_rule_start_dttm=previous, regular_payment_rule_period_cd='1M',
                         regular_payment_rule_day_num=previous.day))
    path, out = ROOT / 'ann-coefficients.csv', ROOT / 'ann-core'
    write_rows(path, rows, fields, ';')
    run([str(core_path()), '--input', str(path), '--output-dir', str(out), '--threads', '2'])
    if read_rows(out / 'errors.csv') or len(read_rows(out / 'deal_summary.csv')) != len(rows):
        raise ValueError('C++ rejected coefficient checks')
    events = read_rows(out / 'cashflows.csv')
    amounts = {(int(r['instrument_id']), date.fromisoformat(r['payment_date']), r['cash_flow_type']):
               D(r['amount']) / FACE for r in events}
    if len(amounts) != len(events):
        raise ValueError('Duplicate payment')
    delta, max_flow, max_debt, actual, reference = D(0), D(0), D(0), D(0), D(0)
    weights = {k: df(params, t) for k, t in GRID.items()}
    for i, p in enumerate(loans, 1):
        balance, rate = p.balance, p.rate / 1200
        dates = list(monthly_dates(p.maturity))
        pmt = balance * rate / (1 - (1 + rate) ** -len(dates)) if rate else balance / len(dates)
        previous, principal_sum = OPEN.replace(day=p.maturity.day), D(0)
        flows = defaultdict(D)
        expected = D(0)
        sign = 1 if p.side == 'ASSET' else -1
        for day in dates:
            interest = balance * p.rate * (day-previous).days / 36500
            principal = balance if day == p.maturity else min(balance, pmt - interest)
            for name, value in (('INTEREST', interest), ('PRINCIPAL', principal)):
                amount = amounts.pop((i, day, name), D(0)) * p.balance
                if name == 'PRINCIPAL':
                    principal_sum += amount
                max_flow = max(max_flow, abs(amount-value))
                flows[bucket_for(day, OPEN), name] += sign * amount
            expected += sign * (principal + interest) * weights[independent_bucket(day, OPEN)]
            balance -= principal
            previous = day
        calculated = pv(flows, weights)
        delta = max(delta, abs(expected - calculated))
        actual += calculated
        reference += expected
        max_debt = max(max_debt, abs(principal_sum - p.balance))
    if amounts or max(delta, max_debt, max_flow, abs(actual-reference)) > D('.01'):
        raise ValueError(('ANN check failed', len(amounts), delta, max_flow, max_debt, actual-reference))
    return dict(instruments=len(loans), flows=len(events), annGridPV=actual, decimalGridPV=reference,
                maxInstrumentPVError=delta, maxFlowError=max_flow, maxPrincipalError=max_debt)


def weighted(positions):
    output = {}
    for side in ('ASSET', 'LIABILITY'):
        items = [p for p in positions.values() if p.side == side]
        stats = measures(items)
        # Recompute WAC and WAM from original dates and normalized weights.
        volume = sum(p.balance for p in items)
        for key, value in [('rate', lambda p: p.rate), ('days', lambda p: (p.maturity - OPEN).days)]:
            check = sum((p.balance / volume) * value(p) for p in items)
            if abs(stats[key] - check) > D('1e-12'):
                raise ValueError('Weighted measure mismatch')
        output[side] = stats
    return output


def audit():
    from service.structure_ml import study
    pools, kinds = read_sample(ROOT / 'mfplmon4_sample.txt')
    params, history = curves(ROOT / 'feds200628.csv')
    all_positions, positions, payments, first_errors, records = {}, {}, {}, [], []
    for cusip, pair in sorted(pools.items()):
        asset, debt = 'L-' + cusip + '-' + pair['sequence'], 'S-' + cusip
        loan, paper = pair['loan'], pair['paper']
        use = pair['kind'] == 'PN' and not pair['nonlevel']
        for key, p in ((asset, loan), (debt, paper)):
            all_positions[key] = p
            records.append(dict(deal_id=key, pool=pair['pool'], report_month='202603', currency_id='USD',
                                side=p.side, current_principal_amt=p.balance, deal_dttm=p.opened,
                                maturity_dttm=p.maturity, interest_rate=p.rate/100, projection=use,
                                first_payment=pair['first'] if key == asset else '',
                                principal_and_interest=pair['payment'] if key == asset else ''))
        if not use:
            continue
        positions.update({asset: loan, debt: paper})
        events = list(linked_projection(pair))
        payments[asset], payments[debt] = events[::2], events[1::2]
        first_errors.append(abs(loan.balance - events[0][1] - paper.balance))
        for key in (asset, debt):
            if abs(sum(x[1] for x in payments[key]) - positions[key].balance) > D('.000001'):
                raise ValueError('Incomplete repayment')
    write_rows(ROOT / 'gnma-usd.csv', records, list(records[0]))
    first, exact0 = snapshot(OPEN, positions, payments, params[OPEN])
    last, exact1 = snapshot(CLOSE, positions, payments, params[CLOSE])
    row, fixed = snapshot_observation(first, last)
    status = study([], row, False)
    if set(row['values']) != set(LABELS) or status['status'] != 'insufficient':
        raise ValueError('The projection must not train a balance model')
    # A second mechanical check changes membership of two complete pairs, without training.
    keys = list(positions)
    left = {k: positions[k] for k in keys[:-2]}
    right = {k: positions[k] for k in keys[2:]}
    a, _ = snapshot(OPEN, left, payments, params[OPEN])
    b, _ = snapshot(CLOSE, right, payments, params[CLOSE])
    rotation = bridge(a, b)
    sides = compare(a.positions, b.positions, OPEN, CLOSE)
    for i, side in enumerate(('ASSET', 'LIABILITY')):
        if (sides[side]['added']['balance'] != b.positions[keys[-2+i]].balance
                or sides[side]['removed']['balance'] != a.positions[keys[i]].balance):
            raise ValueError('Incorrect additions or exits')
    if (rotation['added'] != 2 or rotation['removed'] != 2
            or abs(sum(b.actual['base'][k] for k in keys[-2:]) - D(rotation['decimal']['additions'])) > D('1e-6')
            or abs(sum(a.actual['base'][k] for k in keys[:2]) + D(rotation['decimal']['exclusions'])) > D('1e-6')):
        raise ValueError('Rotation PV mismatch')
    details = bridge(first, last)['decimal']
    if (abs(D(details['change']) - D(str(fixed['actualChange']))) > D('1e-6')
            or abs(D(details['v10']) - D(details['v00']) - D(str(fixed['fixedChange']))) > D('1e-6')):
        raise ValueError('Opening curve attribution mismatch')
    split = compare(first.positions, last.positions, OPEN, CLOSE)
    return dict(currency='USD', month='202603', kinds=kinds, poolTypes=Counter(p['kind'] for p in pools.values()),
                allPositions=weighted(all_positions), projectedPositions=weighted(positions), curves=history,
                firstPrincipalVsSpread=dict(median=median(first_errors), maximum=max(first_errors)),
                exactDatesStart=exact0, exactDatesEnd=exact1, grid=details, openingCurve=fixed,
                projectedChanges={s: v['metrics'] for s, v in split.items()}, factors=row['values'],
                projectedRotation=rotation['decimal'], core=check_core(positions, params[OPEN]),
                historicalML=dict(status=status['status'], observations=status['observations'],
                                  warnings=status['warnings']))


if __name__ == '__main__':
    report = audit()
    (ROOT / 'usd-results.json').write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str) + '\n',
                                          encoding='utf-8')
    print(report['historicalML'], report['grid'], report['core'])
