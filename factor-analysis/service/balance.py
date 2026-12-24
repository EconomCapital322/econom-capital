"""Endpoint contract measures. All weights are unsigned outstanding principal."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation, localcontext

ZERO = Decimal(0)
SIDES = {'ASSET': 'Активы', 'LIABILITY': 'Пассивы'}


def optional_number(raw):
    try:
        value = Decimal(str(raw))
    except InvalidOperation:
        return None
    return value if value.is_finite() and value.copy_abs() <= Decimal('1e19') else None


def optional_date(raw):
    try:
        return date.fromisoformat(raw)
    except (ValueError, TypeError):
        return None


def contract_rate(row):
    """Annual percentage at the snapshot, under the normalized fixed/spread convention."""
    component = optional_number(row.get('interest_rate'))
    if component is None or row.get('repricing_dttm_rate_schedule_fixed'):
        return None
    if row.get('rate_type_cd') == 'FLOAT':
        index = optional_number(row.get('base_indicator_rate'))
        if index is None:
            return None
        component += index
    elif row.get('rate_type_cd') != 'FIXED':
        return None
    floor = row.get('floor_limit_interest_rate')
    cap = row.get('cap_limit_interest_rate')
    lower = optional_number(floor)
    upper = optional_number(cap)
    if (floor not in ('', None) and lower is None) or (cap not in ('', None) and upper is None):
        return None
    if lower is not None and upper is not None and lower > upper:
        return None
    if lower is not None:
        component = max(lower, component)
    if upper is not None:
        component = min(upper, component)
    return component * 100


@dataclass(frozen=True)
class Position:
    side: str
    balance: Decimal | None
    rate: Decimal | None
    days: int | None
    opened: date | None
    maturity: date | None


def position(row, day):
    principal = optional_number(row.get('current_principal_amt'))
    maturity = optional_date(row.get('maturity_dttm'))
    return Position(row['side'], abs(principal) if principal is not None else None,
                    contract_rate(row), (maturity - day).days if maturity and maturity >= day else None,
                    optional_date(row.get('deal_dttm')), maturity)


def measures(positions):
    missing = sum(p.balance is None for p in positions)
    total = None if missing else sum((p.balance for p in positions), ZERO)
    result = {'count': len(positions), 'balance': total, 'missingBalances': missing,
              'zeroBalances': sum(p.balance == 0 for p in positions)}
    for field in ('rate', 'days'):
        weighted = ZERO
        missing_count = 0
        for p in positions:
            if not p.balance:
                continue
            value = getattr(p, field)
            if value is None:
                missing_count += 1
            else:
                weighted += p.balance * value
        result[field] = weighted / total if total and not missing_count else None
        result[field + 'Missing'] = missing_count
    return result


def change(start, end):
    delta = end - start if start is not None and end is not None else None
    relative = Decimal(100) * delta / start if delta is not None and start > 0 else None
    return {'start': start, 'end': end, 'change': delta, 'relative': relative}


def mean_bridge(field, initial, final, first, last, a, b, elapsed):
    """Exit → matched book → entry. Split the matched change symmetrically."""
    if initial[field] is None or final[field] is None:
        return None
    if a[field] is None or b[field] is None:
        return None
    mix = terms = ZERO
    clock = -elapsed if field == 'days' else 0
    for x, y in zip(first, last, strict=True):
        w0, w1 = x.balance / a['balance'], y.balance / b['balance']
        if not w0 and not w1:
            continue
        v0, v1 = getattr(x, field), getattr(y, field)
        if v0 is None or v1 is None:
            return None
        mix += (w1 - w0) * (v0 + v1) / 2
        terms += (w0 + w1) * (v1 - v0 - clock) / 2
    return {'removed': a[field] - initial[field], 'weights': mix, 'calendar': clock,
            'terms': terms, 'added': final[field] - b[field]}


def compare_side(first, last, before, after):
    common = sorted(first.keys() & last.keys())
    added = [last[k] for k in sorted(last.keys() - first.keys())]
    removed = [first[k] for k in sorted(first.keys() - last.keys())]
    old, new = [first[k] for k in common], [last[k] for k in common]
    initial, final = measures(first.values()), measures(last.values())
    common_start, common_end = measures(old), measures(new)
    fields = ('count', 'balance', 'rate', 'days')
    return {
        'metrics': {key: change(initial[key], final[key]) for key in fields},
        'common': {key: change(common_start[key], common_end[key]) for key in fields},
        'added': {**measures(added), 'opened': sum(bool(p.opened and before < p.opened <= after) for p in added)},
        'removed': {**measures(removed), 'matured': sum(bool(p.maturity and p.maturity <= after) for p in removed),
                    'beforeMaturity': sum(bool(p.maturity and p.maturity > after) for p in removed)},
        'coverage': {key: [initial[key], final[key]]
                     for key in ('missingBalances', 'zeroBalances', 'rateMissing', 'daysMissing')},
        'decomposition': {key: mean_bridge(key, initial, final, old, new, common_start, common_end, (after - before).days)
                          for key in ('rate', 'days')},
    }


def compare(first, last, before, after):
    if before >= after or any(first[k].side != last[k].side for k in first.keys() & last.keys()):
        raise ValueError('Проверьте порядок дат и неизменность стороны по общим ID сделок.')
    with localcontext(prec=44):
        return {side: compare_side({k: p for k, p in first.items() if p.side == side},
                                   {k: p for k, p in last.items() if p.side == side}, before, after)
                for side in SIDES}


def public_numbers(data):
    if isinstance(data, dict):
        return {key: public_numbers(value) for key, value in data.items()}
    if isinstance(data, Decimal):
        return float(data)
    return data
