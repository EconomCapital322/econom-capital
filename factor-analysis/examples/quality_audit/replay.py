"""Replay the same generated synthetic corpus through live HTTP on the old and new builds."""
from concurrent.futures import ThreadPoolExecutor
from itertools import groupby
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from time import monotonic
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from service.config import load_env

ROOT = Path(sys.argv[1])
CODE = Path(sys.argv[2])
ENV_DIR = Path(sys.argv[3])
TAG = sys.argv[4]
MODE = sys.argv[5]
FILTER = re.compile(sys.argv[6] if len(sys.argv) > 6 else '.*')
WORKERS = int(sys.argv[7]) if len(sys.argv) > 7 else 3
load_env(ENV_DIR)
if not os.environ.get('DEEPSEEK_API_KEY'):
    raise SystemExit('Ключ DeepSeek не настроен.')
CASE_ROWS = json.loads((ROOT / 'cases.json').read_text())
THREADS = sorted((row for row in CASE_ROWS if FILTER.fullmatch(row['id'])), key=lambda row: row['thread'])
THREAD_GROUPS = [(name, list(items)) for name, items in groupby(THREADS, key=lambda row: row['thread'])]
OUTPUT = ROOT / 'results' / (TAG + '.jsonl')


def anonymize(value):
    if isinstance(value, dict):
        return {key: anonymize(val) for key, val in value.items()
                if key not in ('dialogId', 'workspaceId', 'analysisId', 'reasoning_content')}
    if isinstance(value, list):
        return [anonymize(val) for val in value]
    if isinstance(value, str):
        return re.sub(r'(?:sk-fake_audit_marker|audit-test@example\.invalid|Иванов[а-я]*|[a-f0-9]{32}|DEAL-[A-Za-z0-9_-]+)',
                      '[скрыто]', value)
    return value


def run_slot(groups):
    with tempfile.TemporaryDirectory(prefix='http-audit-', dir=ROOT) as temp:
        data = Path(temp)
        for directory in (ROOT / 'fixtures').iterdir():
            if directory.is_dir():
                (data / directory.name).symlink_to(directory, target_is_directory=True)
        env = {**os.environ, 'PYTHONPATH': str(CODE), 'SPECTRUM_DATA_DIR': temp,
               'SPECTRUM_LLM_PROVIDER': 'deepseek', 'SPECTRUM_LLM_ENABLED': '1',
               'SPECTRUM_ALLOW_EXTERNAL_LLM': '1', 'SPECTRUM_AI_BANK_FIELDS': '',
               'SPECTRUM_AI_LEGACY': '0', 'DEEPSEEK_MODEL': 'deepseek-flash',
               'DEEPSEEK_REASONING_MODEL': 'deepseek-flash'}
        server = subprocess.Popen([sys.executable, '-B', str(Path(__file__).with_name('audit_transport.py')), str(ROOT)],
                                  cwd=CODE, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        try:
            origin = ''
            for line in server.stdout:
                if match := re.search(r'http://127\.0\.0\.1:\d+', line):
                    origin = match.group()
                    break
            if not origin:
                raise RuntimeError('Сервер аудита не запустился.')
            for thread, cases in groups:
                dialog = None
                for item in cases:
                    (data / 'current').write_text(item['workspace'])
                    key = f'{TAG}/{item["id"]}'
                    payload = {'workspaceId': item['workspace'], 'analysisId': item['revision'], 'page': item['page'],
                               'question': item['question'], 'aiMode': MODE, 'allowExternal': item.get('consent', True),
                               'dialogId': dialog, **item['params']}
                    request = Request(origin + '/api/explain', json.dumps(payload, ensure_ascii=False).encode(), {
                        'Content-Type': 'application/json', 'X-Spectrum-Audit-Case': key})
                    start = monotonic()
                    try:
                        with urlopen(request, timeout=135) as response:
                            status = response.status
                            answer = json.load(response)
                    except HTTPError as error:
                        with error:
                            status = error.code
                            answer = json.load(error)
                    except (TimeoutError, OSError) as error:
                        status, answer = 0, {'error': type(error).__name__}
                    dialog = answer.get('dialogId', dialog)
                    row = {'id': item['id'], 'thread': thread, 'question': anonymize(item['question']),
                           'seconds': round(monotonic() - start, 3), 'http': status, 'answer': anonymize(answer)}
                    yield row
        finally:
            server.terminate()
            server.wait(timeout=10)


def run(groups):
    for row in run_slot(groups):
        # Each thread emits one complete line under the GIL, through the main lock.
        with stdout_lock, OUTPUT.open('a') as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + '\n')
            print(TAG, row['id'], row['http'], row['answer'].get('status'), row['seconds'], flush=True)


import threading

stdout_lock = threading.Lock()
slots = [[] for _ in range(WORKERS)]
loads = [0] * WORKERS
for name, cases in sorted(THREAD_GROUPS, key=lambda t: -len(t[1])):
    index = min(range(WORKERS), key=loads.__getitem__)
    slots[index].append((name, cases))
    loads[index] += len(cases)
with ThreadPoolExecutor(max_workers=WORKERS) as pool:
    list(pool.map(run, (slot for slot in slots if slot)))
