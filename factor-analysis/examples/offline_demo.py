"""Rebuild a demonstration portfolio on verified, saved team 2 market snapshots."""

import argparse
import base64
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from examples.benchmark import build_panel
from service import server
from service.explanations import explain
from service.history import pack
from service.reporting import csv_bytes, export


def demo_settings(count=120, monthly=16):
    return {'count': count, 'monthly': monthly, 'periods': 7, 'valuationDate': '2026-10-30',
                'liabilityShare': 15, 'seed': 'spectr-bank-demo', 'termMin': 3, 'termMax': 36,
                'termProfile': 'short', 'rateMin': 18, 'rateMax': 24, 'benchmark': 18,
                'useSavedCurves': True, 'regimes': [
                    {'from': '2026-07-31', 'liabilityShare': 65, 'rateMin': 20, 'rateMax': 27, 'benchmark': 20,
                     'termMin': 6, 'termMax': 30, 'fixed': 38, 'floating': 62},
                    {'from': '2026-09-30', 'liabilityShare': 35, 'rateMin': 14, 'rateMax': 20, 'benchmark': 17,
                     'termMin': 3, 'termMax': 24, 'fixed': 80, 'floating': 20}]}


def laboratory_csv():
    lab, _ = build_panel('three_way', 160, 9421)
    names = tuple(column.name for column in lab.columns)
    return csv_bytes([names, *(tuple(row[name] for name in names) for row in lab.rows)])


def build(output, curves, count, monthly):
    output.mkdir()
    os.environ.update(SPECTRUM_CURVES_DIR=str(curves), SPECTRUM_LLM_ENABLED='0', SPECTRUM_CURVES_URL='http://127.0.0.1:1')
    settings = demo_settings(count, monthly)
    timings = {}
    quiet = lambda *_: None
    with TemporaryDirectory(prefix='spectrum-demo-') as scratch:
        server.DATA = Path(scratch)
        started = perf_counter()
        work = server.save_integration(settings, quiet)
        timings['portfolioSeconds'] = round(perf_counter() - started, 3)
        if any(period.get('curveProvenance') != 'market' for period in work['periods']):
            raise ValueError('Офлайн-демо требует сохранённых рыночных снимков команды 2.')
        report, folder = work['report'], server.run_folder(work['id'])
        archive = pack(folder, work['periods'], work['portfolioSource'])
        restored = server.import_history(base64.b64encode(archive).decode(), quiet)
        if restored['report']['decimal'] != report['decimal']:
            raise ValueError('Отчёт после импорта отличается от исходной расчётной ревизии.')
        if [item['fileSha256'] for item in restored['periods']] != [item['fileSha256'] for item in work['periods']]:
            raise ValueError('Контрольные суммы входов изменились после импорта.')
        dataset = server.extract_csv(server.text_of(folder))
        started = perf_counter()
        page = server.instrument_page(folder, report, {'sort': ['change']})
        timings['dealPageSeconds'] = round(perf_counter() - started, 4)
        stress = server.compute(folder, dataset, work, {'mode': 'valuation', 'target': 'stress_delta',
                                                         'scenario': 'parallel_up'})['report']
        started = perf_counter()
        ml = server.compute(folder, dataset, work, {'mode': 'ml', 'target': 'npv'}, diagnostics=True)['report']
        timings['mlSeconds'] = round(perf_counter() - started, 3)
        answer = explain(work, 'Почему изменился NPV?')
        (output / 'portfolio-history.zip').write_bytes(archive)
        for name, result, summary in (('valuation', report, answer), ('stress', stress, None), ('ml-market', ml, None)):
            (output / (name + '.html')).write_bytes(export(result, 'analysis.html', summary)[0])
        snapshots = output / 'market-snapshots'
        snapshots.mkdir()
        for period in work['periods']:
            name = period['date'] + '.json'
            (snapshots / name).write_bytes((curves / name).read_bytes())
        (output / 'ml-lab.csv').write_bytes(laboratory_csv())
        manifest = {'settings': settings, 'workspaceId': work['id'], 'analysisId': report['analysisId'],
                    'periods': [{key: item[key] for key in ('date', 'deals', 'flowRows', 'runId', 'sha256', 'fileSha256',
                                                                'curveProvenance', 'scenarios')} for item in work['periods']],
                    'valuation': report['decimal'], 'stress': stress['decimal'],
                    'dealTotal': page['total'], 'trainingRows': ml.get('trainingRows'), 'mlStatus': ml['status'],
                    'mlControl': ml.get('validationPeriods'), 'mlWarnings': ml['warnings'],
                    'offlineRoundTrip': True, **timings}
        (output / 'manifest.json').write_bytes(server.json_bytes(manifest))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--curves', type=Path, required=True, help='Каталог семи сохранённых ответов команды 2.')
    parser.add_argument('--output', type=Path, required=True, help='Новый каталог для ZIP, CSV, отчётов и контрольных сумм.')
    parser.add_argument('--deals', type=int, default=120)
    parser.add_argument('--monthly', type=int, default=16)
    args = parser.parse_args()
    build(args.output, args.curves, args.deals, args.monthly)


if __name__ == '__main__':
    main()
