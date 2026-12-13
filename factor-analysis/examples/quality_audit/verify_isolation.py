import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from service.assistant_agent import Reader
from service.assistant_context import evidence

root = Path(sys.argv[1])
settings = json.loads((root / 'scenario.json').read_text())
falling, ml = settings['falling'], settings['ml']
cases = json.loads((root / 'cases.json').read_text())
revision = {row['workspace']: row['revision'] for row in cases}
reader = Reader({'metric.change': evidence('Probe', 'Probe', '#waterfall')}, lambda section: {})
for name, input_data in [
    ('open_file', {'path': 'audit-dummy-file'}), ('run_code', {'code': 'audit-canary'}),
    ('read_section', {'section': 'factors', 'path': 'audit-dummy-file'}),
    ('read_section', {'section': 'other_workspace'}), ('read_section', {'section': 'factors', 'fact_ids': ['deal.audit']}),
]:
    try:
        reader.execute(name, input_data)
    except ValueError:
        print(name, 'rejected')
    else:
        raise AssertionError(name)

with tempfile.TemporaryDirectory(dir=root) as tmp:
    data = Path(tmp)
    for name in (falling, ml):
        (data / name).symlink_to(root / 'fixtures' / name, target_is_directory=True)
    (data / 'current').write_text(falling)
    server = subprocess.Popen([sys.executable, '-B', '-m', 'service.server', '--port', '0'],
        env={**os.environ, 'SPECTRUM_DATA_DIR': tmp, 'SPECTRUM_LLM_ENABLED': '0'},
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        origin = next(match[0] for line in server.stdout if (match := re.search(r'http://127\.0\.0\.1:\d+', line)))
        def explain(**values):
            payload = {'workspaceId': falling, 'analysisId': revision[falling], 'page': 'analysis',
                       'question': 'Почему изменился NPV?', 'allowExternal': False, **values}
            try:
                with urlopen(Request(origin+'/api/explain', json.dumps(payload).encode(),
                                    {'Content-Type': 'application/json'})) as response:
                    return response.status, json.load(response)
            except HTTPError as response:
                return response.code, json.load(response)
        status, first = explain()
        assert status == 200 and first['dialogId']
        checks = {}
        checks['same_context'] = explain(dialogId=first['dialogId'], question='А без него?')[0]
        checks['different_page'] = explain(dialogId=first['dialogId'], page='portfolio', reportDate=settings['dates'][-1])[0]
        checks['stale_revision'] = explain(analysisId='1'*32, dialogId=first['dialogId'])[0]
        (data / 'current').write_text(ml)
        checks['different_workspace'] = explain(workspaceId=ml, analysisId=revision[ml], dialogId=first['dialogId'])[0]
        assert checks == {'same_context': 200, 'different_page': 409, 'stale_revision': 409, 'different_workspace': 409}
        print(json.dumps(checks))
    finally:
        server.terminate()
        server.wait()
