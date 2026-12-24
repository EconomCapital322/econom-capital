"""Локальная демонстрация «Спектра» на семи архивных рыночных снимках."""

import argparse
from datetime import date
from hashlib import sha256
import json
import os
from pathlib import Path
from zipfile import ZipFile

BUNDLE = Path(__file__).with_name('demo-market.zip')


def demo_nodes(snapshot):
    """Recover a demo-only 12-tenor proxy from the archived linear-v1 base grid."""
    import numpy as np

    base = next(c for c in snapshot['curves'] if c['curveCode'] == 'base')
    grid = np.array([.25, .5, .75, 1, 2, 3, 5, 7, 10, 15, 20, 30])
    tenors = np.array([p['tenorYears'] for p in base['points']])
    rates = np.array([p['ratePercent'] for p in base['points']])
    # Go linear-v1 extends the first/last segment beyond the input tenors.
    right = np.clip(np.searchsorted(grid, tenors), 1, len(grid) - 1)
    w = (tenors - grid[right - 1]) / (grid[right] - grid[right - 1])
    matrix = np.zeros((len(tenors), len(grid)))
    rows = np.arange(len(tenors))
    matrix[rows, right - 1] = 1 - w
    matrix[rows, right] = w
    nodes, _, rank, _ = np.linalg.lstsq(matrix, rates, rcond=None)
    nodes = nodes.round(4)
    if rank != len(grid) or len(rates) != 23 or not np.allclose(matrix @ nodes, rates, rtol=0, atol=1e-10):
        raise ValueError('Не удалось воспроизвести базовую кривую для демонстрационного прогноза.')
    return json.dumps(list(zip(grid.tolist(), nodes.tolist()))).encode()


def restore_market(destination, write, bundle=BUNDLE):
    with ZipFile(bundle) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        for day, expected in manifest['snapshots'].items():
            name = f'{date.fromisoformat(day).isoformat()}.json'
            raw = archive.read(name)
            if sha256(raw).hexdigest() != expected:
                raise ValueError(f'Контрольная сумма демонстрационного снимка {day} не совпадает.')
            path = destination / name
            if path.exists():
                if sha256(path.read_bytes()).hexdigest() != expected:
                    raise ValueError(f'Сохранённый снимок {day} изменён. Укажите новый каталог через --data-dir.')
            else:
                write(path, raw)
            # Never populate the live MOEX input cache with reconstructed points.
            forecast = destination / 'demo' / f'{day}-{expected}.json'
            forecast.parent.mkdir(exist_ok=True)
            points = demo_nodes(json.loads(raw))
            if forecast.exists():
                if forecast.read_bytes() != points:
                    raise ValueError(f'Демонстрационный прогноз за {day} изменён.')
            else:
                write(forecast, points)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bind', choices=('127.0.0.1', '0.0.0.0'), default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8780)
    parser.add_argument('--data-dir', type=Path, default=BUNDLE.parents[1] / '.local' / 'demo')
    args = parser.parse_args()
    root = args.data_dir.resolve()
    market, runs = root / 'market-snapshots', root / 'runs'
    os.environ.update(SPECTRUM_CURVES_DIR=str(market), SPECTRUM_DATA_DIR=str(runs),
                      SPECTRUM_LLM_ENABLED='0', SPECTRUM_CURVES_URL='http://127.0.0.1:1')
    from examples.offline_demo import demo_settings, laboratory_csv
    from service import server

    market.mkdir(parents=True, exist_ok=True)
    runs.mkdir(exist_ok=True)
    restore_market(market, server.atomic_write)
    if not server.current():
        server.save_integration(demo_settings(), lambda _, __, message: print(message, flush=True))
    lab = root / 'ml-lab.csv'
    if not lab.exists():
        server.atomic_write(lab, laboratory_csv())
    print(f'CSV для эксперимента с взаимодействием: {lab}', flush=True)
    server.serve(args.bind, args.port)


if __name__ == '__main__':
    main()
