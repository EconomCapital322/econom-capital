"""Локальная демонстрация «Спектра» на семи архивных рыночных снимках."""

import argparse
from datetime import date
from hashlib import sha256
import json
import os
from pathlib import Path
from zipfile import ZipFile

BUNDLE = Path(__file__).with_name('demo-market.zip')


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
