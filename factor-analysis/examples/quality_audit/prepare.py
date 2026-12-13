import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil

from examples.offline_demo import demo_settings
from examples.serve_demo import restore_market
from examples.assistant_conversations import conversation_cases
from service import server
from service.explanations import analysis_sources
from service.valuation import analyze_valuation
from suite import extend, holdout

parser = argparse.ArgumentParser(description='Создать синтетический портфель с архивными кривыми.')
parser.add_argument('directory', type=Path)
parser.add_argument('--seed')
parser.add_argument('--holdout', action='store_true')
args = parser.parse_args()
root = args.directory.resolve()
for name in ('market', 'fixtures', 'results'):
    (root / name).mkdir(parents=True, exist_ok=True)
os.environ.update(SPECTRUM_CURVES_DIR=str(root / 'market'), SPECTRUM_LLM_ENABLED='0',
                  SPECTRUM_CURVES_URL='http://127.0.0.1:1')
restore_market(root / 'market', server.atomic_write)
server.DATA = root / 'fixtures'
settings = demo_settings()
if args.seed is not None:
    settings['seed'] = args.seed
manifest = root / 'scenario.json'
if manifest.is_file() and json.loads(manifest.read_text())['settings']['seed'] != settings['seed']:
    raise SystemExit('Для другого seed укажите новый каталог аудита.')
seed_file = root / ('seed-workspace-' + sha256(settings['seed'].encode()).hexdigest()[:12] + '.json'
                    if args.seed is not None else 'seed-workspace.json')
if seed_file.is_file():
    seed = json.loads(seed_file.read_text())
else:
    seed = server.save_integration(settings, lambda *args: print(args[-1], flush=True))
    seed_file.write_bytes(server.json_bytes(seed))
source = server.run_folder(seed['id'])
dates = [item['date'] for item in seed['periods']]
adjacent = [analyze_valuation(source, seed['periods'], before, after, 'base')
            for before, after in zip(dates, dates[1:])]
decrease = max((report for report in adjacent if report['change'] < 0),
               key=lambda report: report['after'])
increase = max((report for report in adjacent if report['change'] > 0),
               key=lambda report: report['after'])


def install(name, work, disk=None, **changes):
    identity = sha256(('spectrum-quality-audit/' + name).encode()).hexdigest()[:32]
    folder = server.DATA / identity
    if not folder.exists():
        if disk is not None:
            shutil.copytree(disk, folder, copy_function=os.link)
        else:
            folder.mkdir()
    details = dict(work, id=identity, **changes)
    if details.get('report'):
        report = dict(details['report'], analysisId=sha256(('spectrum-quality-revision/' + name).encode()).hexdigest()[:32])
        details['report'] = report
    server.publish(folder, details, active=False)
    return details


market = install('market', seed, source)
falling = install('falling', dict(seed, report=decrease), source)
rising = install('rising', dict(seed, report=increase), source)
ml_folder = source
ml_work = server.compute(ml_folder, server.extract_csv(server.text_of(ml_folder)), seed,
                         {'mode': 'ml', 'target': 'npv', 'before': dates[-2], 'after': dates[-1]}, diagnostics=True)
server.publish(source, seed)
ml = install('market-ml', ml_work, source)
bank_sim = install('simulated-bank', dict(falling, portfolioSource='bank'), source)
original, curve = conversation_cases(market)
cases = []
fixtures = {item['id']: item for item in (market, falling, rising, ml, bank_sim)}
translated = {}
for i, (name, work, question, page, _context) in enumerate(original, 1):
    if work['id'] not in translated:
        translated[work['id']] = (market if work is market else
            install(work['id'] + '-' + str(work['report']['analysisId']), work,
                    source if work.get('periods') else None))
    selected = market if work is market else translated[work['id']]
    if work.get('report', {}).get('target') == 'stress_delta':
        selected = install('benchmark-stress', work, source)
    fixtures[selected['id']] = selected
    params = {}
    if page in ('portfolio', 'scenarios'):
        params['reportDate'] = dates[-1]
    if page == 'scenarios':
        params['scenario'] = 'parallel_up'
    if page == 'curves':
        params.update(curve)
        params['curveWorkspaceId'] = selected['id']
    cases.append({'id': f'B{i:02}', 'thread': 'benchmark-' + name, 'question': question, 'page': page,
                  'workspace': selected['id'], 'revision': selected['report']['analysisId'], 'params': params})
cases.extend(extend(falling, rising, ml, bank_sim))
if args.holdout:
    cases.extend(holdout(falling, ml))
(root / 'cases.json').write_bytes(server.json_bytes(cases))
truth = {}
for key, work in fixtures.items():
    report = work['report']
    folder = server.run_folder(key)
    context = {'identity': None}
    cross = server.assistant_section_reader(work, folder, {}, 'analysis', context)
    extra = {section: cross(section) for section in ('portfolio', 'scenarios', 'curves', 'quality')} if cross else {}
    truth[key] = {'report': report, 'analytics': analysis_sources(work), 'adjacent': extra,
                  'periods': work.get('periods', [])}
(root / 'truth.json').write_bytes(server.json_bytes(truth))
(root / 'scenario.json').write_bytes(server.json_bytes({'settings': settings, 'dates': dates, 'decline': [
    decrease['before'], decrease['after'], decrease['decimal']['change']], 'increase': [
    increase['before'], increase['after'], increase['decimal']['change']], 'market': market['id'],
    'falling': falling['id'], 'ml': ml['id'], 'bank': bank_sim['id'],
    'marketBundle': sha256(Path('examples/demo-market.zip').read_bytes()).hexdigest()}))
print('Вопросов:', len(cases), 'падение:', decrease['decimal']['change'], 'рост:', increase['decimal']['change'], flush=True)
