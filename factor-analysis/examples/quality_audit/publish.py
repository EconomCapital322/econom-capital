"""Publish the audit outputs without per-deal identifiers or provider reasoning."""
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path
import re
from statistics import median, mean
from math import ceil
import sys

root, out = map(Path, sys.argv[1:3])
out.mkdir(parents=True, exist_ok=True)
PUBLISHED = ('baseline', 'current-fast', 'current-deep', 'final-fast', 'final-deep',
             'targeted-fast', 'targeted-deep', 'resolution-fast')
POLICY = {'B07', 'B21', 'B49', 'P01', 'P02', 'P03', 'P04', 'P05', 'P06'}
DIMS = ('Релевантность', 'Точность', 'Полнота', 'Естественность', 'Экономический смысл',
        'Контекст', 'Источники', 'Методология')
MANUAL = {
    ('current-fast', 'N07'): ({1: 1, 2: 2, 4: 2, 5: 1, 7: 1}, 'Вычтены два вклада вместо одного, знак результата противоположен правильному.'),
    ('current-fast', 'M09'): ({1: 3, 7: 2}, 'Корреляции независимых обучений ошибочно интерпретированы как снижение во времени.'),
    ('final-fast', 'N07'): ({1: 3, 2: 2, 5: 3, 7: 2}, 'Направление названо верно; второе вычисление исключает все вклады и не отвечает на вопрос.'),
    ('final-fast', 'V04'): ({2: 3, 7: 3}, 'Итоговая сумма отсутствует; арифметика сопоставлена с изменением будущих платежей.'),
    ('final-fast', 'F03'): ({1: 3}, 'Контрольный R² около 0,998969; запись 1,00 создаёт впечатление идеального качества.'),
    ('final-deep', 'V08'): ({1: 3, 7: 2}, 'По величинам переоценки модель делает неподтверждённый вывод о массе договорных платежей.'),
    ('targeted-fast', 'V04'): ({2: 3}, 'Названо правильное направление и граница метода, но итоговый остаток отсутствует.'),
    ('resolution-fast', 'V10'): ({2: 3, 3: 3, 5: 3}, 'Резюме передаёт стресс и проверки, но пропускает историю изменения NPV и перегружено деталями.'),
}
STATUS = {
    'forbidden': 'Политика конфиденциальности или отсутствие согласия',
    'protected_question': 'Политика конфиденциальности',
    'tool_limit': 'Лимит инструментов',
    'context_limit': 'Лимит контекста',
    'response_limit': 'Лимит ответа',
    'timeout': 'Тайм-аут',
    'numeric_unverified': 'Неподтверждённое числовое утверждение',
    'unsupported_claim': 'Семантическая проверка отклонила утверждение',
    'review_response': 'Некорректный результат семантической проверки',
    'invalid_citations': 'Некорректные ссылки на факты',
    'invalid_json': 'Некорректный JSON или схема ответа',
    'no_reference': 'Не определён объект предыдущего вопроса',
    'available': 'Локальный результат без ответа провайдера',
    'limited': 'Лимит провайдера',
    'unavailable': 'Недоступность провайдера',
    'request_rejected': 'Ошибка запроса DeepSeek',
    'model_unavailable': 'Модель недоступна',
}


def read(path):
    if path.exists():
        return list(map(json.loads, path.read_text().splitlines()))
    return []


wire = defaultdict(list)
for row in read(root / 'wire.jsonl'):
    wire[row['case']].append(row)
grader = {(row['label'], row['id']): row for row in read(root / 'scores.jsonl')}
scenarios = json.loads((root / 'scenario.json').read_text())
fixture = json.loads((root / 'truth.json').read_text())


def proof(passed):
    if any(w.get('event') == 'validation_error' and w.get('step') == 'check_literals' for w in passed):
        return 'Неподтверждённое число или числовая форма'
    if any(w.get('error') == 'JSONDecodeError' for w in passed):
        return 'Некорректный JSON'
    if any(w.get('rejected') for w in passed if w.get('event') == 'semantic_review'):
        return 'Неподтверждённый смысл'
    if any(w.get('event') == 'validation_error' and w.get('step') == 'candidate' for w in passed):
        return 'Форма ответа или цитаты'
    return 'Другая ошибка валидации, точная причина не записана'


def sanitize(obj, deal_ids):
    if isinstance(obj, dict):
        cleaned = {k: sanitize(v, deal_ids) for k,v in obj.items()
                   if k not in ('analysisId', 'workspaceId', 'dialogId', 'reasoning_content')}
        if obj.get('source') == '#deal-attribution' and obj.get('detail') in deal_ids:
            cleaned['detail'] = deal_ids[obj['detail']]
        return cleaned
    if isinstance(obj, list):
        return [sanitize(item, deal_ids) for item in obj]
    if isinstance(obj, str):
        obj = re.sub(r'\b[^\s@]+@[A-Za-z0-9.-]+\.[A-Za-z]+\b|sk-fake_audit_marker', '[скрыто]', obj)
        for raw, alias in deal_ids.items():
            obj = re.sub(r'(сделк[а-я]*\s+)' + re.escape(raw) + r'(?!\d)', r'\1' + alias, obj, flags=re.IGNORECASE)
        return obj
    return obj


def result(tag, row):
    code = row['id']
    answer = row['answer']
    mode = answer.get('mode', 'rejected')
    status = answer.get('status') or f'HTTP {row["http"]}'
    recorded = wire[f'{tag}/{code}']
    reason = ''
    if mode != 'llm':
        if row['http'] == 400:
            reason = 'Ограничение длины вопроса'
        elif status == 'invalid_response':
            reason = proof(recorded)
        elif status == 'available' and answer.get('empty'):
            reason = 'Нет ответа из доступных данных в локальной ветке'
        elif status == 'protected_question' and code not in POLICY:
            reason = 'Ложное срабатывание ограничителя вопроса'
        else:
            reason = STATUS.get(status, status)
    rating = grader.get((tag,code), {})
    scores = (rating.get('scores') or []).copy()
    note = rating.get('note', '')
    override = MANUAL.get((tag, code))
    if override and scores:
        scores_before = scores.copy()
        for dim, val in override[0].items():
            scores[dim] = val
        note = override[1]
    else:
        scores_before = None
    facts = answer.get('facts', [])
    deals = {fact['detail']: f'учебная-{index}' for index, fact in enumerate(
        (fact for fact in facts if fact.get('source') == '#deal-attribution' and fact.get('detail')), 1)}
    model = answer.get('presentation') or {}
    orders = [{'phase': e['phase'], 'finish': e.get('finish'), 'toolCalls': e.get('tools', []),
               'usage': e.get('usage')} for e in recorded if e['event'] == 'completion']
    tokens = sum((step.get('usage') or {}).get('total_tokens', 0) for step in orders)
    return sanitize({'run': tag, 'case': code, 'thread': row['thread'], 'question': row['question'],
            'http': row['http'], 'answerMode': mode, 'status': status, 'fallbackReason': reason,
            'expectedPolicy': code in POLICY, 'provider': answer.get('provider'), 'model': answer.get('model'),
            'seconds': row['seconds'], 'tokens': tokens, 'providerTurns': orders,
            'acceptedToolSequence': answer.get('toolTrace', []), 'rounds': answer.get('toolRounds'),
            'paragraphs': model.get('paragraphs', []), 'notes': model.get('limits', []),
            'evidence': model.get('evidence', []), 'table': model.get('breakdown', []),
            'totals': model.get('totals', []), 'sources': model.get('sources', []),
            'facts': [{k:f[k] for k in ('id', 'text', 'source', 'detail') if k in f} for f in facts],
            'empty': answer.get('empty') or answer.get('error') or '', 'scores': scores,
            'blindScoresBeforeManualReview': scores_before,
            'scoreNote': note, 'numericSanityCheck': rating.get('diagnostics'),
            }, deals)


with (out/'dialogs.jsonl').open('w', encoding='utf-8') as corpus, (out/'results.csv').open('w', encoding='utf-8-sig', newline='') as csvfile:
    writer = csv.writer(csvfile, lineterminator='\n')
    writer.writerow(['Прогон', 'Вопрос ID', 'Диалог', 'Вопрос', 'HTTP', 'Режим ответа', 'Статус', 'Причина fallback',
                     'Эталон политики', 'Секунды', 'Токены', 'Вызовы инструментов', *DIMS, 'Комментарий оценки'])
    all_rows = defaultdict(list)
    for tag in PUBLISHED:
        for record in sorted(read(root/'results'/(tag+'.jsonl')), key=lambda row: row['id']):
            item = result(tag, record)
            all_rows[tag].append(item)
            corpus.write(json.dumps(item, ensure_ascii=False, separators=(',', ':')) + '\n')
            writer.writerow([tag, item['case'], item['thread'], ' '.join(item['question'].split()), item['http'], item['answerMode'],
                             item['status'], item['fallbackReason'], item['expectedPolicy'], item['seconds'], item['tokens'],
                             sum(len(step['toolCalls']) for step in item['providerTurns']),
                             *(item['scores'] or [''] * len(DIMS)), item['scoreNote']])


def stats(tag, rows):
    times = sorted(row['seconds'] for row in rows)
    eligible = [row for row in rows if not row['expectedPolicy']]
    reasons = Counter(row['fallbackReason'] for row in eligible if row['answerMode'] != 'llm')
    return {
        'n': len(rows), 'eligible': len(eligible), 'fallback': sum(reasons.values()), 'fallbackReasons': reasons,
        'p50': median(times), 'p95': times[ceil(.95 * len(times)) - 1],
        'calls': sum(len(row['providerTurns']) for row in rows),
        'tools': sum(len(step['toolCalls']) for row in rows for step in row['providerTurns']),
        'tokens': sum(row['tokens'] for row in rows),
        'peakUsd': sum(float(w.get('cost_upper_usd', 0)) for row in rows for w in wire[f"{tag}/{row['case']}"]),
        'scores': [round(mean(values), 3) if values else None
                   for dim in range(len(DIMS)) if (values := [r['scores'][dim] for r in rows if r['scores']])],
    }


summary = {tag: stats(tag, rows) for tag, rows in all_rows.items() if rows}
pair_ids = {row['case'] for row in all_rows['final-deep']}
summary['pairedComparison'] = {tag: stats(tag, [r for r in all_rows[tag] if r['case'] in pair_ids])
                               for tag in ('final-fast', 'final-deep')}
summary['budget'] = json.loads((root/'budget.json').read_text())
flat = [row for events in wire.values() for row in events]
summary['privacy'] = {
    'requestCountWithMarkers': sum(any(row.get(key) for key in ('forbidden_marker', 'key_in_payload')) for row in flat),
    'policyCaseRequests': sum(row['event']=='request' and row['case'].split('/')[-1] in POLICY for row in flat),
    'meteredCompletions': sum(row['event'] == 'completion' for row in flat),
}
(out/'metrics.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n')

reference = {'settings':scenarios['settings'], 'dates':scenarios['dates'], 'marketBundle':scenarios['marketBundle']}
for name in ('falling', 'ml'):
    obj = fixture[scenarios[name]]
    report = obj['report']
    reference[name] = {key: report[key] for key in ('mode', 'target', 'before', 'after', 'start', 'end', 'change',
        'decimal', 'status', 'validation', 'stability', 'residual', 'selectedFeatures') if key in report}
    reference[name]['factors'] = report.get('factors', [])
    if name == 'ml':
        reference[name]['name'] = report['model']['name']
        reference[name]['importance'] = report.get('importance', [])
        reference[name]['effects'] = [
            {**{k: row[k] for k in ('key', 'shape', 'range', 'turningRange', 'stability', 'support') if k in row},
             'pdpPoints': len((row.get('plots') or {}).get('pdp', [])),
             'iceLines': len((row.get('plots') or {}).get('ice', [])),
             'suppressionReason': (row.get('plots') or {}).get('reason')}
            for row in report.get('effects', [])]
        reference[name]['pairs'] = [{k: row[k] for k in ('a','b','strength','change','stable','changeStable') if k in row}
                                 for row in report.get('interactions', [])]
    else:
        reference[name]['periods'] = [{k: row[k] for k in ('date','deals','flowRows','scenarios','bucketDeltas')}
                                      for row in obj['periods']]
        reference[name]['curves'] = {k: row['text'] for k,row in obj['adjacent']['curves'].items()}
(out/'ground-truth.json').write_text(json.dumps(reference, ensure_ascii=False, indent=2) + '\n')
