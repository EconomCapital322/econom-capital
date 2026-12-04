"""Replay sourced dialogues on reproducible synthetic workspaces."""

import argparse
import json
import os
from pathlib import Path
from time import perf_counter

from examples.benchmark import SETTINGS, build_panel
from service.attribution import analyze
from service.config import load_env
from service.explanations import explain
from service.llm import provider


def workspace(case):
    panel, _ = build_panel(case, 160, 9421)
    report = analyze(panel, SETTINGS)
    report['analysisId'] = 'audit-' + case
    labels = {'Метрика': 'Учебная метрика', 'x': 'Условная ставка', 'z': 'Условный срок', 'w': 'Условный остаток'}
    return {'id': 'audit-' + case, 'source': 'integrated', 'portfolioSource': 'synthetic',
            'report': report, 'options': {'labels': labels}}


def run(*, live=False):
    pair, curves, triple = (workspace(case) for case in ('pair', 'u', 'three_way'))
    valuation = {
        'id': 'audit-valuation', 'source': 'integrated', 'portfolioSource': 'synthetic',
        'report': {'analysisId': 'audit-valuation', 'mode': 'valuation', 'target': 'npv', 'unit': '₽',
                   'before': '2025-01-31', 'after': '2025-02-28', 'start': 1200, 'end': 1285, 'change': 85,
                   'matched': 10, 'added': 2, 'removed': 1, 'additions': 15, 'exclusions': -10,
                   'factors': [{'key': 'cash_effect', 'value': 100}, {'key': 'discount_effect', 'value': -20}],
                   'joint': -5, 'reconciliation': 0, 'warnings': [], 'interactions': []},
    }
    scenarios = [
        (valuation, 'Почему изменился NPV?', ('metric.change',), '#waterfall', ''),
        (valuation, 'Какой фактор оказал наибольшее влияние?', ('factor.',), '#waterfall', ''),
        (valuation, 'Что произойдёт при исключении вклада этого фактора из текущего разложения?', ('derived.without',), '#waterfall', 'не пересчитывались'),
        (valuation, 'Почему вклад отрицательный?', ('factor.',), '#waterfall', ''),
        (valuation, 'Какие факторы компенсируют друг друга?', ('comparison.offset',), '#waterfall', 'в разные стороны'),
        (curves, 'Какие зависимости являются нелинейными?', ('effect.',), '#effects', ''),
        (pair, 'Какие факторы взаимодействуют?', ('interaction.',), '#interactions', ''),
        (triple, 'Есть ли тройные взаимодействия?', ('higher_order.',), '#higher-order', 'Улучшение'),
        (pair, 'Почему модели нельзя полностью доверять?', ('model.quality',), '#quality', ''),
        (pair, 'Как изменились результаты между периодами?', ('metric.change',), '#waterfall', ''),
        (pair, 'Почему сумма вкладов отличается от наблюдаемого изменения?', ('model.residual',), '#waterfall', ''),
        (pair, 'Какие ограничения имеет текущий анализ?', ('limitation.',), '#quality', ''),
    ]
    results, dialogue = [], {}
    for work, question, prefixes, anchor, needs in scenarios:
        started = perf_counter()
        answer = explain(work, question, allow_external=live, dialog_id=dialogue.get(work['id']))
        dialogue[work['id']] = answer['dialogId']
        facts = answer['facts']
        sources = [fact for fact in facts if fact['id'].startswith(prefixes)
                   and any(item['source'] == anchor for item in fact['sources'])]
        results.append({'question': question, 'revision': answer['analysisId'], 'mode': answer['mode'],
                        'status': answer['status'], 'provider': answer['provider'], 'model': answer['model'],
                        'discardedClaims': answer['discardedClaims'],
                        'seconds': round(perf_counter() - started, 3),
                        'grounded': bool(sources and all(fact['sources'] for fact in facts)
                                         and (not needs or any(needs in fact['text'] for fact in sources))),
                        'phrasing': [fact['claimType'] for fact in facts if fact.get('claimType') not in ('fact', None)],
                        'facts': facts})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', help='Разрешить платные запросы с синтетическими агрегатами.')
    parser.add_argument('--env-dir', type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    if args.live:
        load_env(args.env_dir)
        if provider().name != 'deepseek' or provider().status != 'available':
            parser.error('Укажите рабочую конфигурацию DeepSeek.')
    else:
        os.environ['SPECTRUM_LLM_ENABLED'] = 'false'
    results = run(live=args.live)
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return int(any(not row['grounded'] or args.live and row['mode'] != 'llm' for row in results))


if __name__ == '__main__':
    raise SystemExit(main())
