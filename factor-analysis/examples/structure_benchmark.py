"""Paired, out-of-time comparison for PR 34. Run as python -m examples.structure_benchmark."""

import argparse
from collections import defaultdict
from datetime import date, timedelta
from functools import lru_cache
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from service.attribution import MODEL_VERSIONS, SEED, choose, metrics, target
from service.balance import SIDES, measures
from service.fixtures import curve_fixture
from service.integration import BUCKET_LABELS, CODES, portfolio_history
from service.structure_ml import fit_candidates, principal_change, time_blocks
from service.structure_sample import (LABELS, PRIMARY, price_transition, snapshot_observation,
                                      synthetic_transitions)
from service.valuation import load_snapshot

# Declared before looking at test errors. 8 disjoint 30-day windows per anchor.
DESIGN = {
    'development': ((date(2024, 1, 31), date(2025, 5, 31), date(2026, 9, 30)), range(4317, 4322)),
    'confirmation': ((date(2027, 8, 31), date(2028, 11, 30), date(2029, 12, 31)), range(8101, 8106)),
}
LEGACY = (*PRIMARY, 'asset_term', 'liability_term')
WITH_RATES = (*LABELS, 'asset_initial_rate', 'liability_initial_rate')


@lru_cache
def fixture_df(day):
    curve, _ = curve_fixture(day, CODES, BUCKET_LABELS)
    base = next(c for c in curve['curves'] if c['curveCode'] == 'base')
    return {p['bucketLabel']: p['discountFactor'] for p in base['points']}


def add_initial_rates(row, positions):
    for side in SIDES:
        rates = measures([p for p in positions.values() if p.side == side])
        row['values'][side.lower() + '_initial_rate'] = str(rates['rate'])


def samples(anchor, seed):
    """Price the very same signed C++ flows under the old and common reference policies."""
    reference = fixture_df(anchor)
    rows, gaps = [], {}
    for item in synthetic_transitions(anchor, anchor + timedelta(days=30), seed, lambda *_: None):
        start = item[2]
        former = fixture_df(start)
        gaps[start.isoformat()] = float(max(abs(former[k] - reference[k]) for k in reference))
        row = price_transition(item, reference)
        old = price_transition(item, former)
        if row:
            assert row['values'] == old['values']
            add_initial_rates(row, item[0])
            rows.append({**row, 'oldTarget': old['observed']})
    return {'anchor': anchor.isoformat(), 'seed': seed, 'gaps': gaps, 'rows': rows}


def demonstration(seed='4317'):
    settings = {'valuationDate': '2026-10-30', 'periods': 7, 'count': 120, 'monthly': 16, 'seed': seed,
                'liabilityShare': 40, 'termMin': 1, 'termMax': 36, 'demoCurves': True}
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        portfolio_history(settings, folder, lambda *_: None)
        first, last = (load_snapshot(folder, d) for d in ('2026-09-30', '2026-10-30'))
        assert first.dfs['base'] == fixture_df(date.fromisoformat(first.day))
        row = snapshot_observation(first, last)[0]
        add_initial_rates(row, first.positions)
        return row


def score(actual, prediction):
    actual, prediction = np.asarray(actual), np.asarray(prediction)
    scores = metrics(actual, prediction)
    nonzero = actual != 0
    return {key: scores[key] for key in ('rows', 'mae', 'rmse', 'bias')} | {
        'direction': float(np.mean(np.sign(actual[nonzero]) == np.sign(prediction[nonzero]))) if nonzero.any() else None}


def evaluate(panel, demo=None, rolling=()):
    rows = sorted(panel['rows'], key=lambda row: (row['date'], row['id']))
    groups = time_blocks(rows, True)
    dates = sorted(groups)
    assert len(dates) == 8 and all(len(group) >= 10 for group in groups.values())
    assert len(set(row['id'] for row in rows)) == len(rows)
    assert all(a < groups[b][0]['before'] for a, b in zip(dates, dates[1:]))
    assert dates[-1] < panel['anchor']
    train, test = dates[:-2], dates[-2:]
    control = [row for day in test for row in groups[day]]
    predictions = {'zero': np.zeros(len(control)), 'principal': np.array([principal_change(r) for r in control])}
    local = {}
    transfer = {}
    if demo:
        local['principal'] = principal_change(demo) * demo['gross'] / 1e6
    if rolling:
        transfer['principal'] = score(target(rolling), [principal_change(r) for r in rolling])
    winners = {}
    for case, columns in [('original', LEGACY), ('sameCurve', LEGACY), ('withRates', WITH_RATES), ('updated', LABELS)]:
        # Only the original pipeline uses its month-specific targets for training and validation.
        # All methods are assessed on the same held-out books priced at the anchor's opening DF.
        past = {d: [{**r, 'observed': r['oldTarget']} if case == 'original' else r
                    for r in groups[d]] for d in train}
        encoder, fits, quality, _, _ = fit_candidates(past, train, columns)
        winner = choose(quality)
        winners[case] = winner
        x = encoder.transform(control)
        predictions[case] = fits[winner].predict(x)
        if case == 'updated':
            predictions.update({key: fit.predict(x) for key, fit in fits.items()})
        if demo:
            local[case] = float(fits[winner].predict(encoder.transform([demo]))[0]) * demo['gross'] / 1e6
        if rolling:
            transfer[case] = score(target(rolling), fits[winner].predict(encoder.transform(rolling)))
    actual = target(control)
    by_day = {}
    for day in test:
        mask = np.array([r['date'] == day for r in control])
        by_day[day] = {name: score(actual[mask], pred[mask]) for name, pred in predictions.items()}
    details = {'seed': panel['seed'], 'anchor': panel['anchor'], 'selection': winners,
               'trainRows': len(rows) - len(control), 'blocks': by_day, 'openingDfGaps': panel['gaps'],
               'targetShiftMAE': float(np.mean(np.abs(actual - [r['oldTarget'] for r in control])))}
    if demo:
        details['demo'] = {**local, 'observed': demo['observed'] * demo['gross'] / 1e6}
    if rolling:
        details['rolling'] = transfer
    return details, actual, predictions


def benchmark(panels, demo):
    actual, predictions, results = [], defaultdict(list), []
    for panel in panels:
        is_demo = panel['seed'] == '4317' and panel['anchor'] == demo['before']
        # Additional independent seven-snapshot portfolios, held out from all fitting.
        rolling = [demonstration(str(seed)) for seed in range(8201, 8213)] if is_demo else []
        result, y, estimates = evaluate(panel, demo if is_demo else None, rolling)
        actual.extend(y)
        for name, values in estimates.items():
            predictions[name].extend(values)
        results.append(result)
    overall = {name: score(actual, values) for name, values in predictions.items()}
    return {'versions': MODEL_VERSIONS, 'estimatorSeed': SEED, 'overall': overall, 'runs': results}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    demo = demonstration()
    result = {}
    for phase, (anchors, seeds) in DESIGN.items():
        result[phase] = benchmark((samples(anchor, str(seed)) for anchor in anchors for seed in seeds), demo)
        print(phase, json.dumps(result[phase]['overall'], indent=2), flush=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
