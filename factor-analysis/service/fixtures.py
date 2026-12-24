"""Offline synthetic rates on the curves team's standard grid, without MOEX or a server."""

from datetime import date
from decimal import Context, Decimal, ROUND_HALF_EVEN, localcontext
from functools import cache
from math import exp
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import simplejson


FIXTURE_METHOD = 'midpoints-continuous-v2'
GRID_SPEC = Path(__file__).resolve().parents[2] / 'curves-module/backend/examples/moex-excel-grid-spec.json'
P, K, D = 4, 5, 3


@cache
def _midpoints():
    grid = simplejson.loads(GRID_SPEC.read_bytes())['grid']
    return tuple((point['bucket_label'], Decimal(point['tenor_years'])) for point in grid)


def _rates(base, years):
    # curves-module/stress/internal/stress/calculate.go uses float64 rates in percentage points.
    decay = exp(-float(years) / 4)
    short, long = K * decay, D * (1 - decay)
    return {
        'base': base, 'parallel_up': base + P, 'parallel_down': base - P,
        'steepener': base - 0.65 * short + 0.9 * long,
        'flattener': base + 0.8 * short - 0.6 * long,
        'short_rate_up': base + short, 'short_rate_down': base - short,
    }


def curve_fixture(day: date, codes, labels):
    grid = _midpoints()
    if tuple(labels) != tuple(label for label, _ in grid):
        raise ValueError('Бакеты калькулятора не совпадают с сеткой модуля кривых.')
    points = {code: [] for code in codes}
    # Match web/calculations/discount.py and discount the exact rate written to the snapshot.
    with localcontext(Context(prec=34, rounding=ROUND_HALF_EVEN)):
        for i, (label, years) in enumerate(grid):
            rates = _rates(round(11 + (day.month % 7) / 3 + i / 9, 8), years)
            for code, series in points.items():
                rate = Decimal(str(rates[code]))
                series.append({'bucketLabel': label, 'tenorYears': years, 'ratePercent': rate,
                               'discountFactor': (-(rate / 100) * years).exp()})
    value = {'reportDate': day.isoformat(), 'source': 'synthetic_fixture', 'dataProvenance': 'synthetic',
             'fixtureMethod': FIXTURE_METHOD,
             'runId': str(uuid5(NAMESPACE_URL, f'spectrum-offline-{FIXTURE_METHOD}-{day.isoformat()}')),
             'completedAt': day.isoformat() + 'T20:00:00Z', 'usedParameters': {'mode': 'standard', 'p': P, 'k': K, 'd': D},
             'curves': [{'curveCode': code, 'points': series} for code, series in points.items()]}
    return value, simplejson.dumps(value, use_decimal=True, allow_nan=False).encode()
