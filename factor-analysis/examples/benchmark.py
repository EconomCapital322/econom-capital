"""Reproduce out-of-time experiments with known data-generating processes."""

import argparse
import csv
from io import StringIO
import json
from math import fsum
from time import perf_counter

import numpy as np

from service.attribution import analyze
from service.panel import extract_csv

SETTINGS = {'dateColumn': 'Дата', 'idColumn': 'Ключ', 'target': 'Метрика', 'unit': 'ед.'}
SHAPES = {name: name for name in ('linear', 'threshold', 'saturation', 'u', 'inverted_u', 'regimes')}
CASES = (*SHAPES, 'pair', 'three_way', 'correlated', 'dirty', 'leakage', 'drift', 'noise', 'few')


def build_panel(case, rows, seed):
    rng = np.random.default_rng(seed)
    if case == 'few':
        rows = 5
    columns = ['Дата', 'Ключ', 'Метрика', 'x', 'z', 'w', 'Сегмент', 'Шум', 'Дубликат x',
               'Архивная метка', 'Следующее значение']
    raw = StringIO()
    writer = csv.writer(raw)
    writer.writerow(columns)
    structural, oracle = [], []
    for month in range(1, 9):
        x, z, w = rng.uniform(-2.5, 2.5, size=(3, rows))
        segment = rng.integers(0, 3, size=rows)
        if month == 8:
            x += .25
            z -= .10
        x_effect = {
            'threshold': lambda: 23 * np.maximum(0, x - .1),
            'saturation': lambda: 110 * (1 - np.exp(-1.3 * (x + 2.51))),
            'u': lambda: 14 * (x + .4) ** 2,
            'inverted_u': lambda: -14 * (x - .4) ** 2,
            'regimes': lambda: 11 * x + 17 * np.maximum(0, x),
        }.get(case, lambda: 15 * x)()
        z_effect = z * 4
        categorical = segment * 3
        signal = 120 + x_effect + z_effect + categorical
        if case in ('pair', 'three_way'):
            signal = 120 + 3 * x + 3 * z + 29 * x * z
        if case == 'three_way':
            signal = 120 + 3 * x + 3 * z + 33 * x * z * w
        if case == 'noise':
            signal = np.full(rows, 120.)
        y = signal + rng.normal(0, 22 if case == 'noise' else 1.0, size=rows)
        observed_x = x.copy()
        if case == 'drift' and month == 8:
            observed_x = x * 4 + 8
        if case == 'dirty':
            observed_x[rng.random(rows) < .17] = np.nan
            observed_x[rng.random(rows) < .015] = 27.0
        copy = x + rng.normal(0, .04, size=rows) if case == 'correlated' else np.zeros(rows)
        proxy = y ** 3 if case == 'leakage' else np.zeros(rows)
        future = y + 7 if case == 'leakage' else np.zeros(rows)
        nuisance = rng.normal(0, 1, size=rows)
        for i in range(rows):
            writer.writerow([f'2026-{month:02d}-25', f'row-{i:04d}', y[i],
                             observed_x[i] if np.isfinite(observed_x[i]) else '', z[i], w[i],
                             ('розница', 'малый бизнес', 'корпоративный')[segment[i]],
                             nuisance[i], copy[i], proxy[i], future[i]])
        if month in (7, 8):
            structural.append(signal)
            oracle.append({'x': fsum(x_effect), 'z': fsum(z_effect), 'Сегмент': fsum(categorical)})
    truth = {'structuralChange': fsum(structural[-1] - structural[-2]), 'shape': SHAPES.get(case),
             'interaction': ['x', 'z'] if case == 'pair' else ['x', 'z', 'w'] if case == 'three_way' else None}
    if case in SHAPES:
        truth['additiveContributions'] = {key: oracle[-1][key] - oracle[-2][key] for key in oracle[0]}
    return extract_csv(raw.getvalue()), truth


def run_case(case, rows, seed):
    panel, truth = build_panel(case, rows, seed)
    started = perf_counter()
    report = analyze(panel, SETTINGS)
    elapsed = perf_counter() - started
    folds = report.get('quality', [])
    shape = next((item for item in report['effects'] if item['key'] == 'x'), {})
    return {
        'case': case, 'seed': seed, 'rows': len(panel.rows), 'seconds': round(elapsed, 3), 'truth': truth,
        'selectedModel': report.get('model', {}).get('key'), 'status': report['status'],
        'searchMae': {name: fsum(row[name] for row in folds) / len(folds)
                      for name in ('median', 'linear', 'forest', 'extra')} if folds else {},
        'outOfTimeMae': [{'date': row['date'], 'model': row['mae'], 'median': row['median']['mae']}
                         for row in report.get('validation', [])],
        'observedChange': report['change'], 'modelChange': report['modelChange'], 'residual': report['residual'],
        'contributions': {item['key']: item['value'] for item in report['factors']},
        'largestImportance': [item['key'] for item in report['importance'][:3]],
        'shape': shape.get('shape'), 'shapeConfirmed': shape.get('confirmed'),
        'topInteractions': [{key: item[key] for key in ('a', 'b', 'strength', 'stable', 'changeStable')}
                            for item in report['interactions'][:3]],
        'higherOrder': report.get('higherOrder'),
        'excluded': {item['name']: item['reason'] for item in report['featureAudit'] if not item['eligible']},
        'drift': report.get('drift', []), 'warnings': report['warnings'],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case', choices=CASES, nargs='+', default=CASES)
    parser.add_argument('--rows', type=int, default=180, help='Observations per snapshot')
    parser.add_argument('--seed', type=int, default=9421)
    arguments = parser.parse_args()
    if not 5 <= arguments.rows <= 2500:
        parser.error('--rows must be between 5 and 2500')
    print(json.dumps([run_case(case, arguments.rows, arguments.seed) for case in arguments.case],
                     ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
