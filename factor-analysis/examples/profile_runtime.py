"""Time matching quick/full analyses, reusable search and CSV at controlled sizes."""

import argparse
from inspect import signature
import json
from time import perf_counter

from examples.benchmark import SETTINGS, build_panel
from service.attribution import analyze
from service.panel import extract_csv
from service.reporting import csv_bytes, export


def measure(rows):
    panel, _ = build_panel('pair', rows, 9421)
    names = tuple(col.name for col in panel.columns)
    raw = csv_bytes([names, *(tuple(row[name] for name in names) for row in panel.rows)]).decode('utf-8-sig')
    start = perf_counter()
    parsed = extract_csv(raw)
    ingest = perf_counter() - start
    settings = {'rows': len(panel.rows), 'csvBytes': len(raw.encode()), 'ingestSeconds': ingest}
    start = perf_counter()
    quick = analyze(parsed, SETTINGS, diagnostics=False)
    settings['quickSeconds'] = perf_counter() - start
    start = perf_counter()
    deep = analyze(parsed, SETTINGS)
    settings['fullSeconds'] = perf_counter() - start
    settings['deepRefits'] = deep['stability']['refits']
    if 'selection_folds' in signature(analyze).parameters:
        start = perf_counter()
        fast = analyze(parsed, SETTINGS, selection_folds=quick['quality'])
        settings['fullReuseSeconds'] = perf_counter() - start
        if deep['factors'] != fast['factors'] or deep.get('higherOrder') != fast.get('higherOrder'):
            raise RuntimeError('The repeated search changed the analytical results.')
    start = perf_counter()
    body, _ = export({**deep, 'analysisId': 'profile', 'workspaceId': 'profile'}, 'analysis.json')
    settings.update(exportSeconds=perf_counter() - start, reportBytes=len(body))
    return settings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rows', type=int, nargs='+', default=[180, 750], help='Число наблюдений на одну дату.')
    args = parser.parse_args()
    if any(not 20 <= size <= 2500 for size in args.rows):
        parser.error('Укажите от 20 до 2500 наблюдений на дату.')
    print(json.dumps([measure(size) for size in args.rows], indent=2))


if __name__ == '__main__':
    main()
