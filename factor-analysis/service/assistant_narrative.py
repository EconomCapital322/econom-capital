"""Compose dialogue from checked relationships and revision-bound evidence."""

from decimal import Decimal, localcontext

from .assistant_context import amount, evidence
from .assistant_protocol import fact_value, rendered_fact

CASH = 'factor.cashflows'
CURVE = 'factor.discounting'
CHANGE = 'metric.change'
ADDED = 'composition.added'
REMOVED = 'composition.removed'
EFFECTS = {
    CASH: 'Изменение будущих платежей по действующим сделкам',
    CURVE: 'Изменение оценки будущих платежей по рыночным кривым',
    ADDED: 'Включение новых сделок в портфель',
    REMOVED: 'Выбытие сделок из портфеля',
}
SHAPES = {
    'u': 'При увеличении признака модельный эффект сначала снижается, затем растёт.',
    'inverted_u': 'При увеличении признака модельный эффект сначала растёт, затем снижается.',
    'threshold': 'В наблюдаемом диапазоне есть граница, после которой эффект признака меняется.',
    'saturation': 'При дальнейшем изменении признака модельный эффект постепенно перестаёт заметно меняться.',
    'regimes': 'В разных диапазонах признака модельный эффект меняется с разной скоростью.',
    'linear': 'В наблюдаемом диапазоне модельный эффект меняется примерно с постоянной скоростью.',
    'nonmonotonic': 'В наблюдаемом диапазоне у модельного эффекта нет одного направления изменения.',
}


def decimal(fact):
    return Decimal(str(fact_value(fact)))


def contribution_keys(facts, unit):
    return [key for key, fact in facts.items() if fact['group'] == 'contribution'
            and fact['unit'] == unit and fact['value'] is not None]


def relationships(report, facts, main):
    """Offer only propositions whose predicates hold for the selected report."""
    if not main or main[0] != CHANGE or report.get('mode') not in ('valuation', 'ml'):
        return {}
    metric = facts[CHANGE]
    with localcontext() as precision:
        precision.prec = 44
        delta = decimal(metric)
        components = [key for key in contribution_keys(facts, metric['unit']) if decimal(facts[key])]
        aligned = [key for key in components if decimal(facts[key]) * delta > 0]
        if not aligned:
            return {}
        lead = max(aligned, key=lambda key: abs(decimal(facts[key])))
        first = decimal(facts[lead])
        valuation = report['mode'] == 'valuation'
        target = report.get('target')
        title = {'npv': 'NPV', 'stress_delta': 'стрессовую ΔPV'}.get(target, 'показатель')
        if valuation and lead in EFFECTS:
            direction = 'снизило' if first < 0 else 'увеличило'
            text = f'{EFFECTS[lead]} сильнее всего {direction} {title} за выбранный период.'
        else:
            direction = 'к снижению' if first < 0 else 'к росту'
            text = (f'В разложении самый большой вклад {direction} даёт «{facts[lead]["title"]}».' if valuation
                    else f'Модель связывает {direction[2:]} показателя прежде всего с изменением '
                         f'компонента «{facts[lead]["title"]}».')
        nodes = {}

        def add(key, label, content, inputs):
            nodes['interpretation.' + key] = evidence(label, content, '#waterfall',
                meta={'inputs': inputs, 'relationship': key})

        add('driver', 'Ведущий вклад в направлении изменения', text, [lead, CHANGE])
        others = [key for key in components if decimal(facts[key]) * first < 0]
        if others:
            magnitude = sum(abs(decimal(facts[key])) for key in others)
            labels = ', '.join(f'«{facts[key]["title"]}»' for key in others)
            if valuation and others == [ADDED] and magnitude < abs(first):
                action = 'смягчили снижение' if first < 0 else 'сдержали рост'
                text = f'Новые сделки {action}. Их вклада не хватило, чтобы покрыть влияние ведущего компонента.'
            elif valuation and set(others) == {ADDED, REMOVED} and magnitude < abs(first):
                action = 'смягчили снижение' if first < 0 else 'сдержали рост'
                text = f'Новые и выбывшие сделки частично {action}.'
            elif magnitude < abs(first):
                text = f'Вклады {labels} частично компенсировали эффект ведущего компонента.'
            else:
                text = f'Вклады {labels} действовали в обратную сторону. Итог зависит от остальных компонентов разложения.'
            add('offset', 'Встречные вклады', text, [*others, lead])
        if valuation and lead == CASH and CURVE in aligned and abs(decimal(facts[CURVE])) < abs(first):
            verb = 'снизило' if first < 0 else 'увеличило'
            add('comparison', 'Сравнение потоков и кривых',
                f'Изменение кривых тоже {verb} {title}. Его вклад был меньше влияния потоков.', [CURVE, CASH])
        return nodes


def numeric_row(key, facts, *, signed=False):
    item = facts[key]
    value = decimal(item)
    text = amount(value, item['unit'])
    if text.startswith('-'):
        text = '−' + text[1:]
    if signed and value > 0:
        text = '+' + text
    return {'label': item['title'], 'value': text, 'sign': (value > 0) - (value < 0)}


def precise_lead(key, facts):
    item = facts.get(key)
    if not item:
        return None
    if key in ('metric.start', 'metric.end'):
        return f'{item["title"]} — {numeric_row(key, facts)["value"]}.'
    if key == 'validation.reconciliation' and item['meta'].get('status') == 'verified':
        return 'Сверка с калькулятором пройдена. ' + item['text'].partition('. ')[0] + '.'
    if key == 'model.quality' and item['meta'].get('status') == 'caution':
        issues = (
            ('beatsMedianOnComparisonDates', 'На части контрольных дат модель не прошла сравнение с медианой.'),
            ('stableRank', 'При перепроверках менялись места ведущих факторов в разложении.'),
            ('stableSign', 'При перепроверках менялись знаки вкладов.'),
            ('stableMagnitude', 'При повторном обучении менялась величина ведущих вкладов.'),
            ('residualWithinLimit', 'Остаток вышел за пределы устойчивого объяснения.'),
        )
        failed = [text for field, text in issues if item['meta'].get('criteria', {}).get(field) is False]
        if failed:
            return failed[0] + ' Поэтому выводы модели стоит трактовать осторожно.'
    if key.startswith(('factor.', 'composition.')) and item['group'] == 'contribution':
        if item['meta'].get('explainSign'):
            return item['text']
        value = numeric_row(key, facts, signed=True)['value']
        description = EFFECTS.get(key)
        if description:
            return f'{description} дало {value} к изменению показателя.' if key != CURVE else (
                f'{description} дало вклад {value}. Он связан с переоценкой прежних платежей по другим коэффициентам дисконтирования.')
    if key in ('scenario.parallel_up', 'scenario.parallel_down'):
        direction = 'снижается' if decimal(item) < 0 else 'растёт'
        scenario = 'параллельном росте' if key == 'scenario.parallel_up' else 'параллельном снижении'
        if not decimal(item):
            return f'При заданном {scenario} ставок приведённая стоимость совпадает с базовой оценкой.'
        size = amount(abs(decimal(item)), item['unit'])
        return f'При заданном {scenario} ставок приведённая стоимость {direction} на {size} относительно базовой оценки на ту же дату.'
    if key == 'derived.without':
        excluded = [ref for ref in item['meta']['inputs'] if ref != CHANGE]
        labels = ', '.join(f'«{facts[ref]["title"]}»' for ref in excluded)
        return (f'Если арифметически убрать вклад {labels}, изменение составит '
                f'{numeric_row(key, facts, signed=True)["value"]}. '
                'Это разность по текущему разложению. Сделки, потоки и кривые не пересчитывались.')
    if key.startswith('effect.') and item['meta'].get('method') == 'ALE':
        meta = item['meta']
        shape = meta.get('shape')
        if shape not in SHAPES:
            return f'Для «{item["title"]}» форма зависимости не подтвердилась на доступных наблюдениях.'
        text = f'Для «{item["title"]}» расчёт показал такую зависимость. {SHAPES[shape]}'
        if observed := meta.get('range'):
            text += f' Это видно для значений от {amount(observed[0])} до {amount(observed[1])}.'
        return text
    if key.startswith('interaction.') and item['group'] == 'interaction':
        title = item['title']
        if item['meta'].get('stable') is not True:
            return f'Для пары «{title}» модель оценила совместный эффект, но проверка устойчивости его силы не подтвердилась.'
        return (f'Модель учитывает «{title}» совместно. Сила взаимодействия прошла проверку. '
                'По её величине нельзя определить, усиливает пара эффект или ослабляет его.')
    return None


def report_brief(report, facts, supporting):
    """Build the numeric and interpretive sections exclusively from this revision's evidence."""
    metric = facts[CHANGE]
    title = metric['meta']['metric']
    if not report.get('aggregationDetail'):
        title = {'npv': 'NPV', 'stress_delta': 'ΔPV'}.get(report['target'], title)
    keys = sorted(contribution_keys(facts, metric['unit']), key=lambda k: -abs(decimal(facts[k])))
    keys = [key for key in keys if decimal(facts[key])]
    valuation = report['mode'] == 'valuation'
    tail = 'validation.reconciliation' if valuation else 'model.residual'
    levels = (CHANGE, 'metric.start', 'metric.end')
    totals = [numeric_row(key, facts, signed=key == CHANGE) for key in levels]
    totals[0]['label'] = 'Итоговое изменение'
    rows = [numeric_row(key, facts, signed=True) for key in keys]
    sources = [*keys, *levels]
    if not valuation:
        for key in rounding_adjustments(facts):
            rows.append(numeric_row(key, facts, signed=True))
            sources.append(key)
    if tail in facts and facts[tail]['value'] is not None:
        gap = decimal(facts[tail])
        if not valuation or gap:
            row = numeric_row(tail, facts, signed=True)
            row['label'] = 'Расхождение' if valuation else 'Остаток модели'
            if 0 < abs(gap) < Decimal('0.01') and metric['unit'] in ('₽', 'RUB'):
                row.update(value='< 0,01 ' + metric['unit'], sign=0)
            rows.append(row)
        sources.append(tail)

    drivers = [row['text'] for row in supporting]
    if not drivers:
        for key in keys[:2]:
            fact = facts[key]
            if key in (ADDED, REMOVED):
                drivers.append(fact['text'])
            elif fact['meaning']:
                direction = 'отрицательный' if decimal(fact) < 0 else 'положительный'
                drivers.append(f'Вклад «{fact["title"]}» {direction}. {fact["meaning"]}')
            else:
                drivers.append(fact['text'])
    if not drivers:
        drivers.append('В разложении нет ненулевых факторных вкладов.')
    if valuation:
        verdict = ('Сверка с калькулятором пройдена.' if facts.get(tail, {}).get('meta', {}).get('status') == 'verified'
                   else 'Проверьте расхождение с калькулятором.')
    else:
        verdict = ('Вклады описывают связи в модели. Причинность по ним установить нельзя.'
                   if report.get('status') == 'stable' else
                   'Устойчивость объяснения не подтверждена. Проверьте остаток и ошибки на контрольных датах.')
        sources.extend(key for key in ('model.quality', 'limitation.causality') if key in facts)
    movement = 'вырос' if decimal(metric) > 0 else 'снизился' if decimal(metric) < 0 else 'не изменился'
    conclusion = f'За период показатель «{title}» {movement}. {verdict}'
    return {'title': title, 'drivers': drivers, 'conclusion': conclusion}, rows, totals, sources


def rounding_adjustments(facts):
    return [key for key, fact in facts.items() if key.startswith('structure.')
            and fact['group'] == 'reconciliation' and fact['value'] is not None and decimal(fact)]


def presentation(report, facts, main, order, nodes, preferred=(), *, checked=(), overview=False, report_facts=None):
    if not order.get('answer'):
        return ({'paragraphs': [row['text'] for row in checked], 'breakdown': [], 'totals': [],
                 'evidence': [], 'limits': [], 'sources': [], 'paragraphSources': [[] for _ in checked],
                 'composition': 'tool_investigation'} if checked else None)
    primary = main[0] if main else order['answer'][0]['id']
    details = []
    rows, totals = [], []
    source_rows = []
    if nodes:
        # Keep the conclusion first. The model may order the remaining supported points.
        keys = list(dict.fromkeys(['interpretation.driver', *preferred, *nodes]))
        selected = [rendered_fact(key, {**facts, **nodes}) for key in keys]
        paragraphs = [selected[0]['text']]
        if len(selected) > 1:
            paragraphs.append(' '.join(row['text'] for row in selected[1:]))
        if report['mode'] == 'ml':
            details = [row['text'] for row in order.get('evidence', []) if row['id'] == 'model.residual']
        source_rows = selected + order['answer']
    else:
        rendered = [row for row in order['answer'] if row['id'] == primary]
        lead = precise_lead(primary, facts)
        paragraphs = [lead] if lead else [row['text'] for row in (rendered or order['answer'][:1])[:1]]
        details = [row['text'] for row in order.get('evidence', [])[:3]]
        if lead and primary == 'model.quality':
            training = rendered_fact(primary, facts)['text']
            if training.startswith(('Вклады модели', 'Модельное разложение')):
                training = training.partition('. ')[2]
            if training:
                paragraphs.append(training)
        if primary == 'deal.list':
            deal_keys = [row['id'] for row in order.get('evidence', []) if row['id'].startswith('deal.') and row['id'] in facts]
            rows = [{**numeric_row(key, facts, signed=True), 'source': rendered_fact(key, facts)['sources'][0]}
                    for key in deal_keys]
            if rows:
                details = []
        if lead and primary.startswith(('effect.', 'interaction.')):
            details.insert(0, rendered_fact(primary, facts)['text'])
        for row in order['answer']:
            if row['id'] != primary and row['text'] not in paragraphs:
                details.append(row['text'])
        source_rows = (rendered or order['answer'][:1]) + order['answer'] + order.get('evidence', [])
    limits = [row['text'] for row in order.get('limits', []) if row['text'] not in paragraphs]
    if primary in ('metric.start', 'metric.end'):
        limits, details = [], []
        source_rows = [rendered_fact(primary, facts)]
    if nodes and report['mode'] == 'valuation':
        check = facts.get('validation.reconciliation')
        if check and check['meta'].get('status') == 'verified':
            details = [check['text'], *limits, *details]
            limits = [] if overview else ['Сверено с калькулятором. Вклад потоков объединяет изменения платежей по действующим договорам.']
            source_rows.append(rendered_fact('validation.reconciliation', facts))
    brief = None
    # Cross-section tool results must not become components of this report's total.
    ledger = report_facts if report_facts is not None else facts
    if (overview or nodes) and all(key in ledger for key in (CHANGE, 'metric.start', 'metric.end')):
        brief, rows, totals, inputs = report_brief(report, ledger, selected[1:] if nodes else ())
        if not checked and report['mode'] == 'ml' and rows:
            # The residual is not a feature and must not be presented as one.
            residual = ledger.get('model.residual')
            if residual and residual['value'] is not None and decimal(residual) and all(
                    abs(decimal(residual)) > abs(decimal(ledger[key]))
                    for key in contribution_keys(ledger, ledger[CHANGE]['unit'])):
                paragraphs = ['Необъяснённый остаток больше каждого отдельного вклада. По модели нельзя уверенно выделить основную причину изменения.']
        if not checked and not nodes and not decimal(ledger[CHANGE]):
            paragraphs = ['Начальное и конечное значения совпали. Направление отдельных вкладов показано в разложении.']
        source_rows.extend(rendered_fact(key, ledger) for key in inputs)
    sources = []
    for row in source_rows + order.get('limits', []):
        for ref in row['sources']:
            route = (ref['source'], ref['detail'], ref.get('date'))
            if not any((old['source'], old['detail'], old.get('date')) == route for old in sources):
                sources.append(ref)
    if checked:
        paragraphs = [row['text'] for row in checked]
        refs_by_id = {row['id']: row['sources'] for row in order['answer']}
        paragraph_sources = []
        for paragraph in checked:
            refs = []
            for key in paragraph['fact_ids']:
                for ref in refs_by_id[key]:
                    if ref not in refs:
                        refs.append(ref)
            paragraph_sources.append(refs)
        details = [row['text'] for row in order['answer'] if row['id'].startswith('derived.')]
    return {'paragraphs': paragraphs, 'breakdown': rows, 'totals': totals,
            **({'brief': brief} if brief else {}),
            'evidence': list(dict.fromkeys(details))[:4], 'limits': list(dict.fromkeys(limits)), 'sources': sources,
            **({'paragraphSources': paragraph_sources, 'composition': 'tool_investigation'} if checked else
               {'composition': 'verified_plan' if preferred else 'verified_evidence'})}
