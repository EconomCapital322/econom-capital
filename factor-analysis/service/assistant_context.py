"""Read-only evidence from published Spectrum calculations and data profiles."""

from collections import Counter
from datetime import date
from decimal import Decimal
from hashlib import sha256
from math import fsum, isfinite

from .balance import SIDES, optional_date
from .integration import BUCKET_LABELS, CODES, DIRECTIONS, LABELS, RATE_TYPES, SCENARIOS
from .reporting import composition_labels, format_number, is_csv_report

METRICS = {
    'npv': 'Приведённая стоимость договорных платежей по базовой кривой.',
    'stress_delta': 'Разница приведённой стоимости одних и тех же платежей по стрессовой и базовой кривым.',
    'interest12': 'Сумма договорных процентных потоков ближайших двенадцати месяцев с учётом стороны сделки.',
    'cash12': 'Сумма договорных платежей ближайших двенадцати месяцев с учётом стороны сделки.',
}
MEANINGS = {
    'cash_effect': 'Изменение состава, сумм и сроков платежей по общим сделкам.',
    'discount_effect': 'Изменение коэффициентов для тех же сроков платежей между отчётными датами.',
    'principal': 'Непогашенная часть основного долга на дату наблюдения.',
    'contract_rate': 'Договорная ставка, включая базовую ставку для плавающих сделок.',
    'term_years': 'Оставшийся срок до погашения.',
    'age_years': 'Время с даты возникновения сделки.',
    'payment_type': 'Порядок погашения основного долга.',
    'rate_type': 'Фиксированная либо плавающая договорная ставка.',
    'side': 'Актив или обязательство определяет знак договорных платежей.',
    'market_short': 'Нулевая ставка на коротком конце базовой кривой.',
    'market_long': 'Нулевая ставка на длинном конце базовой кривой.',
    'market_level': 'Среднее нулевых ставок на опорных сроках.',
    'market_slope': 'Разность нулевых ставок на длинном и коротком сроках.',
    'market_curvature': 'Отклонение среднего участка от опорных концов.',
}
SCENARIO_MEANINGS = {
    'parallel_up': 'Все сроки испытывают положительный шок ставок.',
    'parallel_down': 'Все сроки испытывают отрицательный шок ставок.',
    'steepener': 'Шок меняет наклон: короткий и длинный концы движутся по-разному.',
    'flattener': 'Шок уменьшает наклон: короткий и длинный концы движутся по-разному.',
    'short_rate_up': 'Положительный шок сосредоточен на коротких сроках.',
    'short_rate_down': 'Отрицательный шок сосредоточен на коротких сроках.',
}


def amount(value, unit='', precision=2):
    return format_number(value, precision) + (' ' + unit if unit else '')


def number(value):
    return isinstance(value, (float, int)) and not isinstance(value, bool) and isfinite(value)


def day(value):
    return date.fromisoformat(value).strftime('%d.%m.%Y')


def stable_key(value):
    if value in LABELS:
        return value
    return sha256(value.encode()).hexdigest()[:20]


def pair_key(a, b):
    return 'interaction.' + '_'.join(sorted((stable_key(a), stable_key(b))))


def evidence(title, text, source, *, value=None, unit='', group='', detail='', meta=None, meaning='', legacy=None):
    return dict(title=title, text=text, source=source, detail=detail, value=value, unit=unit,
                group=group, meta=meta or {}, meaning=meaning, legacy=legacy)


def analysis_evidence(report, legacy, labels, unit):
    facts = {}
    exact = report.get('mode') == 'valuation'
    target = labels.get(report['target'], report['target'])
    delta_unit = report.get('changeUnit', unit)
    if detail := report.get('aggregationDetail'):
        target = f"{detail['label']} · {target}"
    decimals = report.get('decimal', {})

    def precise(key, **meta):
        if key in decimals:
            meta['decimal'] = decimals[key]
        return meta

    def from_fact(key, old, **kwargs):
        source = legacy.get(old)
        if source:
            facts[key] = evidence(source['title'], source['text'], source['source'], detail=source.get('detail', ''),
                                  legacy=old, **kwargs)

    def add(key, title, val, source, *, units=unit, group='', detail='', meaning='', meta=None):
        if number(val):
            formatted = Decimal(meta['decimal']) if meta and 'decimal' in meta else val
            facts[key] = evidence(title, f'{title} — {amount(formatted, units)}.', source, value=val, unit=units, group=group,
                                  detail=detail, meaning=meaning, meta=meta)

    from_fact('metric.change', 'overview', value=report['change'], unit=delta_unit, group='change',
              meaning=METRICS.get(report['target'], 'Агрегированная целевая метрика выбранных наблюдений.'),
              meta=precise('change', metric=target, before=report['before'], after=report['after'],
                           start=report['start'], end=report['end'], levelUnit=unit,
                           startDecimal=decimals.get('start'), endDecimal=decimals.get('end')))
    for key, label in (('start', 'Начальное значение'), ('end', 'Конечное значение')):
        add(f'metric.{key}', label, report[key], '#waterfall', group='metric',
            meta=precise(key, date=report['before' if key == 'start' else 'after']))
    from_fact('composition.matched', 'cohort', value=report['matched'],
              unit='наблюдений' if is_csv_report(report) else 'сделок', group='count')
    for key, label in composition_labels(report).items():
        field = 'additions' if key == 'added' else 'exclusions'
        add(f'composition.{key}', label, report[field], '#waterfall', group='contribution', detail=key, units=delta_unit,
            meaning='Вклад изменения состава между двумя снимками.',
            meta=precise(field, **({'count': report[key]} if key in report else {})))
        if key in report:
            value = Decimal(decimals[field]) if field in decimals else report[field]
            facts[f'composition.{key}']['text'] = f'{label}. Количество — {report[key]}, вклад — {amount(value, delta_unit)}.'
    for i, item in enumerate(report['factors']):
        name, value = item['key'], item['value']
        key = {'cash_effect': 'cashflows', 'discount_effect': 'discounting'}.get(name) or stable_key(name)
        change = report['change']
        meta = precise({'cash_effect': 'cash', 'discount_effect': 'discount'}.get(name))
        if abs(change) > 1e-9:
            meta['shareOfNetChange'] = round(value / change, 6)
        meta.update({field: item[field] for field in ('low', 'high', 'signStability', 'refitSignMatches',
                                                      'refitMagnitudeDeviation', 'refits') if field in item})
        from_fact(f'factor.{key}', f'factor_{i}', value=value, unit=delta_unit, group='contribution',
                  meaning=MEANINGS.get(name, 'Модельный вклад изменения признака по общим наблюдениям.'), meta=meta)
    for item in report.get('structuralEffects', []):
        name = item['key']
        from_fact('structure.' + stable_key(name), 'structure_' + name, value=item['value'], unit=delta_unit,
                  group='reconciliation' if name == 'representation_gap' else 'contribution',
                  meta={'decimal': item['decimal']})
    if 'other' in legacy:
        factor = legacy['other']
        facts['factor.other'] = evidence(factor['title'], factor['text'], factor['source'], detail='other', legacy='other')
    if exact:
        facts.update(balance_evidence(report))
        from_fact('validation.reconciliation', 'residual', value=report['reconciliation'], unit=unit, group='reconciliation',
                  meta=precise('reconciliation', status=report.get('status', 'verified'), tolerance=report.get('tolerance')))
        from_fact('interaction.cashflows_discounting', 'cash_discount_joint', value=report['joint'], unit=unit,
                  group='joint', meaning='Совместный эффект уже распределён между потоками и дисконтированием.')
        add('validation.numerical_gap', 'Арифметическая невязка по общим сделкам', report.get('numericalGap'),
            '#valuation-detail', group='reconciliation')
        states = {'v00': 'Прежние потоки и прежние веса', 'v10': 'Новые потоки и прежние веса',
                  'v01': 'Прежние потоки и новые веса', 'v11': 'Новые потоки и новые веса'}
        for key, name in states.items():
            add(f'counterfactual.{key}', name, report.get('states', {}).get(key), '#valuation-detail', group='state', meta=precise(key),
                meaning='Расчёт на общих сделках. Веса зависят от выбранного показателя и сценария.')
        if cash := report.get('cashDetails'):
            from_fact('cash.coverage', 'cash_summary', meta={'method': 'cashflow-rollforward-shapley',
                      'covered': cash['covered'], 'common': cash['common']})
            from_fact('limitation.cash', 'cash_caution')
            for part in cash['parts']:
                key = part['key']
                from_fact(f'cash.{key}', f'cash_part_{key}', value=part['value'], unit=unit, group='cash',
                          meaning='Договорный эффект в изменении потоков. Прошедшие плановые платежи взяты из прежнего графика.')
        else:
            facts['limitation.cash'] = evidence('Детализация потоков', 'Расчёт договорной детализации ещё не выполнен. '
                'Откройте денежные потоки и запустите детализацию.', '#cash-details')
        facts['limitation.method'] = evidence('Границы расчётной сверки', 'Сверка подтверждает арифметическую согласованность '
            'с выгрузкой калькулятора. Плановые погашения следуют из договорного графика. Применимость банковской '
            'методики и фактические операции требуют отдельной проверки.', '#analysis-methodology', legacy='caution')
    else:
        from_fact('model.residual', 'residual', value=report.get('residual'), unit=delta_unit, group='residual',
                  meta={key: report[key] for key in ('residualRatio', 'residualLimit') if key in report})
        from_fact('model.quality', 'quality', meta={'status': report.get('status', 'insufficient'),
                  'reliable': report.get('reliable', False), 'criteria': report.get('criteria', {})})
        status_text = {'stable': 'Модельное разложение прошло применимые проверки качества и устойчивости.',
                       'caution': 'Вклады модели требуют осторожной интерпретации.'}
        if status := status_text.get(report.get('status')):
            facts['model.quality']['text'] = status + ' ' + facts['model.quality']['text']
        if failures := report.get('baselineFailedDates'):
            dates = ', '.join(day(value) for value in failures[:3])
            more = f' и ещё {len(failures) - 3}' if len(failures) > 3 else ''
            facts['model.quality']['text'] += f' Модель не обошла медианный ориентир на датах {dates}{more}.'
            facts['model.quality']['meta']['baselineFailedDates'] = failures[:3]
        from_fact('limitation.causality', 'caution')
        from_fact('limitation.validation', 'warning')
        add_model_evidence(facts, report, legacy, labels, unit)

    if detail:
        facts['method.aggregation'] = evidence('Разложение агрегата',
            f"{detail['label']}. Изменения числителя и знаменателя оценены симметрично по двум датам. "
            'Модель объясняет изменение целевой колонки по общим ID. Изменения состава, весов и знаменателя учтены в расчётных компонентах.',
            '#analysis-methodology')
    facts['method.analysis'] = evidence('Метод анализа',
        ('Точное разложение использует договорные потоки и веса из кривых. Сравниваются четыре состояния по общим '
         'сделкам, совместный эффект распределяется симметрично. Состав портфеля учитывается отдельно.' if exact else
         'ML-атрибуция раскладывает изменение прогнозов на вклады признаков. Обучение проводится на более ранних '
         'датах. Разница между наблюдаемым и объяснённым изменением остаётся в остатке.'),
        '#analysis-methodology', legacy='method')
    return facts


def balance_evidence(report):
    facts = {}
    metric = 'NPV' if report.get('scenario') == 'base' else 'ΔPV'
    for side, data in report.get('balance', {}).items():
        prefix = 'balance.' + side.lower() + '.'
        name = SIDES[side]
        for field, label, unit, delta_unit in (('rate', 'средневзвешенная ставка', '%', 'п. п.'),
                                              ('days', 'средневзвешенный срок до погашения', 'дн.', 'дн.')):
            item = data['metrics'][field]
            title = f'{name} · {label}'
            digits = 4 if field == 'rate' else 2
            if item['change'] is None:
                text = f'{title}. Сравнение недоступно. Проверьте остатки, заполненность полей и наличие сделок на обе даты.'
            else:
                text = (f'{title} изменилась' if field == 'rate' else f'{title} изменился')
                text += (f' с {amount(item["start"], unit, digits)} до {amount(item["end"], unit, digits)}. '
                         f'Изменение составило {amount(item["change"], delta_unit, digits)}.')
            facts[prefix + field] = evidence(title, text, '#balance-detail', value=item['change'], unit=delta_unit,
                group='weighted_' + field, meta={'start': item['start'], 'end': item['end'], 'levelUnit': unit},
                meaning='Вес равен модулю остатка долга на дату. Изменение включает смену состава.')
            parts = data['decomposition'][field]
            if parts:
                details = [('выбытие', 'removed'), ('изменение весов', 'weights'), ('условия сделок', 'terms'),
                           ('пополнение', 'added')]
                if field == 'days':
                    details.append(('течение времени', 'calendar'))
                text = '. '.join(f'{part.capitalize()} — {amount(parts[key], delta_unit, digits)}' for part, key in details)
                facts[prefix + field + '_parts'] = evidence(title + ' · составляющие', f'{title}. {text}.', '#balance-detail',
                    group='weighted_' + field, meta={'partUnit': delta_unit,
                    **{'part_' + key: parts[key] for _, key in details}})
        for event, label, key in (('added', 'новые сделки', 'additions'), ('removed', 'выбывшие сделки', 'exclusions')):
            cohort = data[event]
            title = f'{name} · {label}'
            balance = amount(cohort['balance'], '₽') if cohort['balance'] is not None else 'нет данных'
            value = data['valuation'][key]
            exact = data['decimal'][key]
            text = (f'{title}. Количество — {cohort["count"]}, остаток — {balance}, '
                    f'вклад в изменение {metric} — {amount(Decimal(exact), "₽")}.')
            if event == 'added':
                text += f' По дате договора в периоде открыто {cohort["opened"]}.'
            else:
                text += f' До срока погашения из снимка выбыло {cohort["beforeMaturity"]}. Причину нужно сверить с операциями.'
            facts[prefix + event] = evidence(title, text, '#balance-detail', value=value, unit='₽',
                group='balance_event', meta={'count': cohort['count'], 'decimal': exact, 'principal': cohort['balance'],
                    **{k: cohort[k] for k in ('opened', 'matured', 'beforeMaturity') if k in cohort}},
                meaning='Часть уже учтённого вклада состава. Новизна и выбытие определены по ID в двух снимках.')
        change = data['valuation']['change']
        facts[prefix + 'change'] = evidence(f'{name} · изменение {metric}',
            f'{name}. Изменение {metric} — {amount(change, "₽")}. По общим сделкам — '
            f'{amount(data["valuation"]["commonChange"], "₽")}.', '#balance-detail', value=change, unit='₽',
            group='balance_change', meta={'commonChange': data['valuation']['commonChange']})
    if facts:
        facts['balance.method'] = evidence('Как читать средние', 'Вес каждой сделки равен модулю остатка долга. '
            'Срок отсчитывается от отчётной даты. Средние уже включают смену состава и отдельно к денежным вкладам не прибавляются.',
            '#balance-detail')
    if study := report.get('structureML'):
        title = 'ML баланса'
        label = 'Синтетические портфели' if study['synthetic'] else 'Интервалы загруженной истории'
        text = (f'{label}. Изменение NPV при начальной кривой — {amount(study["fixedChange"], "₽")}. '
                f'Переоценка конечных потоков — {amount(study["repricing"], "₽")}.')
        meta = {'repricing': study['repricing']}
        if local := study.get('local'):
            text += f' По {study["trainingRows"]} наблюдениям выбрана модель {study["model"]}.'
            adjusted = 'correction' in local
            if adjusted:
                text += (f' Изменение чистого остатка {amount(local["principal"], "₽")}, '
                         f'поправка модели {amount(local["correction"], "₽")}.')
                meta.update(principal=local['principal'], correction=local['correction'])
            text += (f' Полная оценка {amount(local["prediction"], "₽")}. '
                     f'Необъяснённый остаток {amount(local["residual"], "₽")}.')
            if local.get('residualPercent') is not None:
                text += f' По модулю это {amount(local["residualPercent"], "%")} изменения при начальной кривой.'
                meta['residualPercent'] = local['residualPercent']
            meta.update(rows=study['trainingRows'], prediction=local['prediction'], residual=local['residual'])
            normalized = '₽ на млн ₽ начальных остатков'
            score = next(row for row in study['scores'] if row['name'] == study['model'])
            mae1, mae2 = (row['mae'] for row in score['tests'])
            facts['model.balance.quality'] = evidence('Проверка модели баланса',
                f'Контрольные блоки для {study["model"]}. MAE — {amount(mae1, normalized)} и {amount(mae2, normalized)}.',
                '#structure-study', meta={'mae1': mae1, 'mae2': mae2})
            if adjusted:
                facts['model.balance.benchmark'] = evidence('Как учтён номинал',
                    f'Базовая поправка {amount(local["correctionBaseline"], "₽")}. Вклады признаков меняют её. '
                    'Поправка оценивает влияние процентов и дисконтирования. Изменение чистого остатка уже '
                    'включено в полную оценку.', '#structure-study', meta={'correctionBaseline': local['correctionBaseline']})
            elif benchmarks := study.get('benchmarks'):
                principal = benchmarks['principal']['prediction']
                facts['model.balance.benchmark'] = evidence('Ориентир по остатку долга',
                    f'Изменение чистого остатка — {amount(principal, "₽")}. Этот ориентир не учитывает проценты '
                    'и дисконтирование. Его нельзя прибавлять к прогнозу.', '#structure-study',
                    value=principal, unit='₽', group='balance_benchmark')
            for i, pair in enumerate(p for p in study['interactions'] if p['priority']):
                pair_label = study['labels'][pair['a']] + ' × ' + study['labels'][pair['b']]
                if pair['holdoutGain'] is None:
                    facts[f'model.balance.pair_{i}'] = evidence(pair_label,
                        f'{pair_label}. В контрольных блоках недостаточно вариации для проверки пары.', '#structure-study')
                    continue
                facts[f'model.balance.pair_{i}'] = evidence(pair_label,
                    f'{study["tree"]}. {pair_label}. При вычитании парного эффекта из прогноза '
                    f'изменение MAE на контроле — {amount(pair["holdoutGain"], normalized)}.',
                    '#structure-study', value=pair['holdoutGain'], unit=normalized, group='balance_pair',
                    meaning='Исследовательская диагностика. Отрицательный знак означает улучшение без пары.')
            basis = 'базовой поправки' if adjusted else 'базового прогноза'
            for i, factor in enumerate(local['factors']):
                label = study['labels'][factor['key']]
                facts[f'model.balance.factor_{i}'] = evidence(label,
                    f'{label}. Вклад в отклонение от {basis} — {amount(factor["value"], "₽")}.',
                    '#structure-study', value=factor['value'], unit='₽', group='balance_model')
        facts['model.balance.result'] = evidence(title, text, '#structure-study', value=study['fixedChange'],
            unit='₽', group='balance_target', meta=meta)
        facts['model.balance.limits'] = evidence('Ограничения модели баланса', ' '.join([
            *study['warnings'], 'Модель описывает связи в данных. Причинность требует отдельной проверки.']), '#structure-study')
    # The first page of each assistant facet contains at most eight facts.
    leading = [f'balance.{side}.{key}' for key in ('rate', 'days', 'added', 'removed')
               for side in ('asset', 'liability')]
    leading.extend(['model.balance.result', 'model.balance.limits', 'model.balance.quality', 'model.balance.benchmark'])
    return {**{key: facts[key] for key in leading if key in facts}, **facts}


def add_model_evidence(facts, report, legacy, labels, unit):
    delta_unit = report.get('changeUnit', unit)
    unit = report.get('modelUnit', unit)
    weighted = report.get('validationLoss') == 'weighted_mae'
    loss = 'взвешенной MAE' if weighted else 'MAE'
    metric = 'Взвешенная MAE' if weighted else 'MAE'

    def title(name):
        return labels.get(name, name)

    if model := report.get('model'):
        folds = report.get('quality', [])
        model_name = model['name']
        scores = {key: fsum(row[key] for row in folds) / len(folds) for key in ('median', 'linear', 'forest', 'extra')
                  if folds and all(number(row.get(key)) for row in folds)}
        why = (f'При выборе сравнили {loss}, то есть среднюю абсолютную ошибку, на исторических проверках. '
               'При близких ошибках действует заранее заданный порядок моделей с допуском в 1% от минимальной ошибки.'
               if folds else 'Для сравнения кандидатов не хватило независимых дат. Применён базовый случайный лес.')
        chosen_score = scores.get(model.get('key'))
        if chosen_score is not None and 'median' in scores:
            why += f' {metric} выбранной модели {amount(chosen_score, unit)}, медианного ориентира {amount(scores["median"], unit)}.'
        facts['model.selection'] = evidence('Выбор модели',
            (f'Для разложения использована модель «{model_name}». Сравнение кандидатов выполнено на {len(folds)} '
             'проверочных датах до начала сравнения. ' + why),
            '#quality', meta={'model': model_name, 'folds': len(folds), 'trainedThrough': model.get('trainedThrough'),
                              'trainingRows': model.get('trainingRows'), 'candidateMae': scores})
    display = list(report.get('validation', []))
    control_dates = {row['date'] for row in display}
    display.extend(row for row in report.get('validationPeriods', []) if (row.get('beatsMedian') is False or row.get('controlSupported') is False)
                   and row['date'] not in control_dates and len(display) < 4)
    for i, row in enumerate(display):
        baseline = row.get('median', {}).get('mae')
        checks = [f'{metric} {amount(row["mae"], unit)}'] if number(row['mae']) else ['Ошибка по строкам недоступна']
        for key in ('rmse', 'r2', 'bias', 'aggregateError'):
            if number(row.get(key)):
                if key == 'r2':
                    checks.append(f'R² {row[key]:.6f}'.replace('.', ','))
                else:
                    checks.append(f'{key} {amount(row[key], delta_unit if key == "aggregateError" else unit)}')
        if number(baseline):
            checks.append(f'{metric} медианного ориентира {amount(baseline, unit)}')
            if baseline > 0 and number(row['mae']):
                improvement = 100 * (baseline - row['mae']) / baseline
                ratio = f'{amount(abs(improvement), "%")}'
                direction = 'снижение' if improvement >= 0 else 'рост'
                checks.append(f'{direction} MAE к медианному ориентиру на этой дате: {ratio}')
        status = {True: 'ориентир пройден', False: 'ориентир не пройден'}.get(row.get('beatsMedian'))
        if row.get('controlSupported') is False:
            checks.append('мало эффективных наблюдений' if weighted else 'мало наблюдений')
        elif status:
            checks.append(status)
        if number(row.get('effectiveRows')):
            checks.append(f'эффективный размер {amount(row["effectiveRows"])}')
        facts[f'validation.holdout_{i}'] = evidence(f'Проверка на {day(row["date"])}',
            f'{day(row["date"])} — {", ".join(checks)}.', '#quality', value=row['mae'], unit=unit, group='mae',
            meta={key: row[key] for key in ('date', 'mae', 'rmse', 'r2', 'bias', 'aggregateError', 'rows', 'median',
                                           'beatsMedian', 'controlSupported', 'effectiveRows', 'positiveWeightRows') if key in row})
    if report.get('stability'):
        stats = report['stability']
        ranks = ', '.join(amount(val) if number(val) else 'не определена' for val in stats.get('rankCorrelations', [])) or 'нет оценки'
        facts['model.stability'] = evidence('Повторное обучение',
            f'Повторных обучений: {stats["refits"]}. Корреляция рангов вкладов по модулю: {ranks}. '
            'Проверяются ранги, знаки и отклонение величины ведущих вкладов.',
            '#quality', meta={key: stats[key] for key in ('refits', 'rankCorrelations') if key in stats})
        facts['model.stability']['text'] += (' Повторные обучения используют разные подвыборки. '
                                            'Порядок их корреляций не описывает динамику во времени.')
        if sensitivity := stats.get('parameterSensitivity'):
            facts['model.sensitivity'] = evidence('Чувствительность к параметрам',
                f'На исторических датах значение {loss} другой настройки составило {amount(sensitivity["selectionMae"], unit)}. '
                f'У выбранной настройки {loss} — {amount(sensitivity["referenceMae"], unit)}. '
                f'Другая настройка дала модельное изменение {amount(sensitivity["modelChange"], delta_unit)}.',
                '#quality', meta={'competitive': sensitivity['competitive'], 'withinTolerance': sensitivity['withinTolerance']})
        if additive := stats.get('additiveReference'):
            details = '. '.join(f'{day(row["date"])} — ансамбль {amount(row["treeMae"], unit)}, '
                                f'аддитивный ориентир {amount(row["additiveMae"], unit)}' for row in additive)
            facts['model.additive_reference'] = evidence('Сравнение с аддитивной моделью',
                f'На отложенных датах измерено значение {loss}. {details}.', '#quality', meta={'validation': additive})
    for item in report.get('featureAudit', []):
        name = item['name']
        reason = item.get('reason')
        selected = name in report.get('selectedFeatures', [])
        text = 'Признак выбран для модели.' if selected else (reason or 'Признак не вошёл в текущую модель.')
        facts['selection.' + stable_key(name)] = evidence(title(name), f'{title(name)}. {text}', '#data-setup',
            detail=name, meta={'selected': selected, 'reason': reason})
    for item in report.get('importance', []):
        name = item['key']
        absolute, permutation = item['meanAbsShap'], item.get('value')
        added = (f' После перестановки ошибка MAE изменилась на {amount(permutation, unit)}.'
                 if number(permutation) else ' Индивидуальная перестановочная оценка недоступна.')
        facts['importance.' + stable_key(name)] = evidence(title(name),
            f'Средний модуль SHAP на конечную дату для «{title(name)}» — {amount(absolute, unit)} на наблюдение.'
            + added + ' Это глобальная важность. Вклад в изменение по общим наблюдениям приведён в разложении.',
            '#importance', detail=name, value=absolute, unit=unit, group='importance',
            meta={'permutation': permutation, 'low': item.get('low'), 'high': item.get('high')})
    facts['model.diagnostics'] = evidence('Как читать графики модели',
        'SHAP распределяет прогноз модели по признакам. Средний модуль показывает важность на наборе наблюдений. '
        'ALE усредняет локальные изменения предсказаний в наблюдаемых интервалах признака. '
        'PDP усредняет прогнозы при подстановке значения признака. '
        'Центрированный ICE показывает изменение индивидуального прогноза относительно первой точки сетки. '
        'PDP и ICE подавляются при сильной зависимости признаков или недостаточной опоре данных, если это указано '
        'для графика конкретного признака. Эти расчёты описывают модель и сами по себе не доказывают причинность.',
        '#analysis-methodology')
    for i, item in enumerate(report.get('effects', [])):
        name = item['key']
        kind = item.get('kind')
        method = 'ALE' if kind == 'numeric' else 'SHAP по категориям'
        shape = 'unconfirmed' if item.get('confirmed') is False else item.get('shape', 'unconfirmed')
        meta = {key: item[key] for key in ('shape', 'range', 'turningRange', 'stability', 'support') if key in item}
        meta.update(method=method, shape=shape, refits=[r['shape'] for r in item.get('refitShapes', [])])
        if shape == 'unconfirmed':
            meta.pop('turningRange', None)
        parts = [legacy[f'effect_{i}']['text'], f'Метод: {method}.']
        if observed := item.get('range'):
            parts.append(f'Наблюдаемый диапазон: {amount(observed[0])} — {amount(observed[1])}.')
        points = [p for p in item.get('points', []) if number(p['x'])]
        if kind == 'numeric' and shape != 'unconfirmed' and len(points) >= 2:
            diff = points[-1]['value'] - points[0]['value']
            parts.append(f'Разность оценок ALE между крайними показанными точками: {amount(diff, unit)}.')
            meta['endMinusStart'] = diff
            if shape in ('u', 'inverted_u') and item.get('turningRange'):
                lower, upper = item['turningRange']
                parts.append(f'Поворотный диапазон от {amount(lower)} до {amount(upper)} соответствует '
                             + ('минимуму.' if shape == 'u' else 'максимуму.'))
        if number(item.get('stability')):
            parts.append(f'Доля воспроизведения формы на подвыборках: {amount(100 * item["stability"], "%")}.')
        if meta['refits'] and any(refit != item.get('shape') for refit in meta['refits']):
            parts.append('При повторном обучении форма воспроизводится не во всех прогонах.')
        if item.get('outsideTrainingRows'):
            parts.append(f'Вне опорного интервала обучения — {item["outsideTrainingRows"]} наблюдений. Их ALE не использует.')
        parts.append('Оценка относится к наблюдаемому диапазону. Для причинного вывода нужна отдельная проверка.')
        facts['effect.' + stable_key(name)] = evidence(title(name), ' '.join(parts), '#effects',
            detail=name, meta=meta, meaning=MEANINGS.get(name, 'Зависимость прогноза от уровня признака.'),
            legacy=f'effect_{i}')
        if kind == 'numeric' and isinstance(plots := item.get('plots'), dict):
            pdp, ice = plots.get('pdp') or [], plots.get('ice') or []
            if pdp and ice:
                summary = (f'Для «{title(name)}» доступны PDP и центрированный ICE. '
                           f'PDP использует {plots["predictionRows"]} наблюдений и {len(pdp)} узлов '
                           f'от {amount(pdp[0]["x"])} до {amount(pdp[-1]["x"])}. '
                           f'Средний прогноз в крайних узлах: {amount(pdp[0]["value"], unit)} '
                           f'и {amount(pdp[-1]["value"], unit)}. '
                           f'Показано линий центрированного ICE: {len(ice)}.')
            else:
                summary = f'Для «{title(name)}» PDP и ICE недоступны. ' + (plots.get('reason') or 'Графики отсутствуют в отчёте.')
            facts['effect.plots.' + stable_key(name)] = evidence(
                f'PDP и ICE · {title(name)}', summary, '#effects', detail=name)
    for i, item in enumerate(report.get('interactions', [])):
        a, b = item['a'], item['b']
        key = pair_key(a, b)
        description = [legacy[f'pair_{i}']['text']]
        meta = {key: item[key] for key in ('strength', 'strengthBefore', 'change', 'changeInStrength', 'rows',
                                          'population', 'estimated', 'low', 'high', 'stable', 'changeStable',
                                          'changeLow', 'changeHigh', 'checks', 'holdoutGain', 'holdoutGainInterval') if key in item}
        meta.update(method='TreeSHAP interaction', factors=[title(a), title(b)],
                    meanings=[MEANINGS.get(name, 'Признак модели.') for name in (a, b)])
        if number(item.get('change')):
            description.append(f'Среднее изменение взаимодействия с учётом знака составило {amount(item["change"], unit)} на наблюдение.')
        if item.get('low') is not None:
            description.append(f'Интервал средней абсолютной силы: {amount(item["low"], unit)} — {amount(item["high"], unit)}.')
        if item.get('estimated'):
            description.append('Оценка выполнена на подвыборке.')
        if item.get('stable') is False:
            description.append('Проверка устойчивости силы взаимодействия не пройдена.')
        if item.get('checks', {}).get('beatsAdditive') is False:
            description.append('Ансамбль уступил аддитивному ориентиру хотя бы на одной дате или сравнялся с ним.')
        if item.get('changeStable') is False:
            description.append('Направление изменения взаимодействия не подтвердилось.')
        if number(item.get('holdoutGain')):
            description.append(f'При вычитании парной компоненты MAE меняется на {amount(item["holdoutGain"], unit)}.')
        profile = [(series['group'], point) for series in item.get('profile', []) for point in series['points']]
        if profile:
            opposite = sorted(profile, key=lambda row: -abs(row[1]['value']))[:3]
            meta['observedRanges'] = [{'second': group, 'first': row['range'], 'meanSigned': row['value'],
                                       'support': row['support']} for group, row in opposite]
            group, cell = opposite[0]
            description.append(f'В диапазонах «{band_label(cell["range"])}» и «{band_label(group)}» '
                               f'средний подписанный вклад пары {amount(cell["value"], unit)} по {cell["support"]} наблюдениям.')
        description.append('Модуль SHAP характеризует силу, а знак проверяется отдельно. '
                           'Парный вклад уже содержится во вкладах признаков и отдельно не суммируется.')
        facts[key] = evidence(f'{title(a)} × {title(b)}', ' '.join(description), '#interactions',
            detail=str(i), value=item['strength'], unit=unit, group='interaction', meta=meta, legacy=f'pair_{i}')
    if not report.get('effects'):
        facts['limitation.effects'] = evidence('Нелинейность', 'Подтверждённых форм зависимости в отчёте пока нет. '
            'Диагностику можно запустить в подробном анализе.', '#effects')
    if not report.get('interactions'):
        facts['limitation.interactions'] = evidence('Взаимодействия',
            'Подтверждённых парных взаимодействий в отчёте пока нет. Оценка требует поддерживаемой модели и общих наблюдений.',
            '#interactions', legacy='no_pair')
    research = report.get('higherOrder', {})
    if research.get('status') != 'evaluated':
        text = ('Для сравнения вложенных моделей мало данных или подходящих признаков.'
                if research else 'Исследовательскую проверку можно запустить в подробном анализе.')
        facts['limitation.higher_order'] = evidence('Тройные взаимодействия', text, '#higher-order')
    for i, triple in enumerate(research.get('triples', [])):
        names = ' × '.join(title(key) for key in triple['keys'])
        performance = ' '.join(
            (f"На {day(row['date'])} MAE снизилась на {amount(row['gain'], unit)} после добавления тройки."
             if row.get('gain', 0) > 0 else
             f"На {day(row['date'])} MAE с тройкой {amount(row['tripleMae'], unit)}, с парами {amount(row['pairMae'], unit)}."
             if 'gain' in row else f"На {day(row['date'])} недостаточно наблюдений в диапазоне обучения.")
            for row in triple['validation'])
        verdict = ('Улучшение на проверенных датах подтверждено.' if triple['confirmed'] else
                   'Улучшение на проверенных датах не подтверждено.')
        scope = (' Вложенные модели и их MAE используют равные веса строк.'
                 if report.get('validationLoss') == 'weighted_mae' else '')
        facts['higher_order.' + str(i)] = evidence(names, f'«{names}». {verdict} {performance} '
            'Это проверка точности для выбранной тройки и доступных дат. Причинный вывод требует отдельного эксперимента.' + scope,
            '#higher-order', detail=str(i), meta={'confirmed': triple['confirmed'], 'scope': 'predictive_gain',
                                                 'validationLoss': 'unweighted_mae'})


def band_label(value):
    if isinstance(value, (tuple, list)):
        return ' — '.join(amount(part) for part in value)
    return str(value)


def tenor_title(code):
    return code[:-1] + {'d': ' дн.', 'm': ' мес.', 'y': ' г.'}.get(code[-1:], code[-1:])


def bucket_summary(period, scenario):
    rows = period.get('bucketDeltas', {}).get(scenario['code'], ())
    values = {row['label']: row['value'] for row in rows if number(row['value'])}
    if not values:
        return None
    count = Counter((value > 0) - (value < 0) for value in values.values())
    complete = len(rows) == len(values) and set(values) == set(BUCKET_LABELS)
    scope = 'Все срочные бакеты' if complete else 'Доступные срочные бакеты'
    positive = [(key, value) for key, value in values.items() if value > 0]
    counterexample = ''
    if positive:
        key, value = max(positive, key=lambda row: row[1])
        counterexample = f' Положительный вклад на сроке {tenor_title(key)}: +{amount(value, "₽")}.'
    return evidence('Знаки вкладов по срокам', f'{scope} сценария «{scenario["name"]}» на {day(period["date"])}: '
                    f'{len(values)}. Отрицательных — {count[-1]}, положительных — {count[1]}, нулевых — {count[0]}.'
                    + counterexample,
                    '#scenario-buckets', detail=scenario['code'],
                    meaning='Это распределение ΔPV по срокам. Оно не определяет распределение базовой PV и сумм платежей.',
                    meta={'date': period['date'], 'distribution': {'measure': 'stress_delta', 'date': period['date'],
                          'complete': complete, 'values': values}})


def scenario_evidence(period, selected):
    items = period['scenarios']
    base = next(item for item in items if item['code'] == 'base')
    stresses = [item for item in items if item['code'] != 'base']
    worst = min(stresses, key=lambda item: item['delta'])
    focus = next((item for item in stresses if item['code'] == selected), worst)
    facts = {}
    for item in (focus, *(item for item in stresses if item != focus)):
        code, value = item['code'], item['delta']
        facts[f'scenario.{code}'] = evidence(item['name'],
            f'«{item["name"]}» на {day(period["date"])}: PV {amount(item["pv"], "₽")}, '
            f'к базовой оценке {amount(value, "₽")}.', '#scenario-results',
            detail=code, value=value, unit='₽', group='stress', meaning=SCENARIO_MEANINGS.get(code, ''),
            meta={'pv': item['pv'], 'base': base['pv'], 'date': period['date'], 'selected': item == focus})
    facts['limitation.scenario'] = evidence('Границы сценария',
        'Сценарий показывает чувствительность оценки на выбранную дату. '
        'Портфель и его договорные платежи при этом остаются прежними. Вероятность шока здесь не оценивается.',
        '#scenario-results', meta={'date': period['date']})
    facts['scenario.worst'] = evidence('Минимальное изменение PV',
        f'«{worst["name"]}» даёт минимальное изменение среди рассчитанных сценариев: {amount(worst["delta"], "₽")}. '
        'Сценарии описывают чувствительность на этой дате и не оценивают вероятность шока.',
        '#scenario-results', detail=worst['code'], meta={'scenario': worst['code'], 'date': period['date'],
            'distribution': {'measure': 'scenario_delta', 'date': period['date'],
                             'complete': len(stresses) == len(CODES) - 1 and
                             {item['code'] for item in stresses} == set(CODES[1:]),
                             'values': {item['code']: item['delta'] for item in stresses}}})
    buckets = sorted(period.get('bucketDeltas', {}).get(focus['code'], []), key=lambda row: abs(row['value']), reverse=True)
    for item in buckets[:6]:
        value = item['value']
        code = item['label']
        tenor = tenor_title(code)
        facts[f'scenario.bucket_{code}'] = evidence(f'Срок {tenor}',
            f'Бакет {tenor} даёт {amount(value, "₽")} к ΔPV сценария «{focus["name"]}».',
            '#scenario-buckets', detail=focus['code'], value=value, unit='₽', group='stress_bucket',
            meaning='Вклад срока в переоценку при шоке. Величина вклада не измеряет объём платежей по этому сроку.',
            meta={'bucket': tenor, 'scenario': focus['name'], 'date': period['date'],
                  'bucketId': code})
    for item in stresses:
        if summary := bucket_summary(period, item):
            facts['scenario.bucket_summary.' + item['code']] = summary
    return facts, focus['code']


def curve_evidence(result, selected, archived):
    base = next(item for item in result['curves'] if item['curveCode'] == 'base')
    focus = next((item for item in result['curves'] if item['curveCode'] == selected), base)
    facts = {}
    for key, curve in [('base', base), ('selected', focus)]:
        if key == 'selected' and curve is base:
            continue
        points = sorted(curve['points'], key=lambda item: float(item['tenorYears']))
        first, last = points[0], points[-1]
        short, long = float(first['ratePercent']), float(last['ratePercent'])
        rates = [float(point['ratePercent']) for point in points]
        monotone = ('возрастает по срокам' if all(x <= y for x, y in zip(rates, rates[1:])) and short < long else
                    'убывает по срокам' if all(x >= y for x, y in zip(rates, rates[1:])) and short > long else
                    'плоская в показанных узлах' if short == long and len(set(rates)) == 1 else
                    'меняет направление между узлами')
        label = SCENARIOS[curve['curveCode']]
        facts[f'curve.{key}'] = evidence(label,
            f'Кривая «{label}» {monotone}. Ставка {first["bucketLabel"]} — {amount(short, "%")}, '
            f'{last["bucketLabel"]} — {amount(long, "%")}. Разность длинной и короткой ставок: {amount(long - short, "п. п.")}.',
            '#curve-context', detail=curve['curveCode'], value=long - short, unit='п. п.', group='curve_slope',
            meaning=SCENARIO_MEANINGS.get(curve['curveCode'], 'Нулевые ставки для разных сроков дисконтирования.'),
            meta={'code': curve['curveCode'], 'date': result['reportDate'], 'shape': monotone, 'short': short, 'long': long,
                  'shortBucket': first['bucketLabel'], 'longBucket': last['bucketLabel']})
    used = result['usedParameters']
    provenance = 'данные MOEX' if result.get('source') == 'moex' and result.get('dataProvenance') != 'synthetic' else 'синтетический пример'
    date_text = day(result['reportDate'])
    facts['curve.parameters'] = evidence('Параметры стрессовых кривых',
        f'Для расчёта применены P = {amount(float(used["p"]))}, K = {amount(float(used["k"]))}, '
        f'D = {amount(float(used["d"]))} п. п. Они задают размеры параллельного, короткого и длинного шоков.',
        '#curve-context', meta={**{key: float(used[key]) for key in ('p', 'k', 'd')}, 'mode': used['mode'], 'date': result['reportDate']})
    snapshot = ('Архивный снимок портфеля фиксирует кривые, использованные в оценке.'
                if archived else 'Готовый запуск модуля кривых относится к выбранной дате и применённым параметрам.')
    facts['curve.source'] = evidence('Источник кривых',
        f'{snapshot} Дата {date_text}, {provenance}. Сравнение опирается на опубликованные узлы выбранного запуска.',
        '#curve-context', meta={'date': result['reportDate'], 'archive': archived, 'provenance': provenance})
    return facts, focus['curveCode']


def portfolio_distributions(report_date, contracts):
    stamp = date.fromisoformat(report_date)
    return {
        'payment_type': Counter(DIRECTIONS.get(row['discriminator'], 'Другой тип') for row in contracts),
        'rate_type': Counter(RATE_TYPES.get(row.get('rate_type_cd'), 'Другой тип') for row in contracts),
        'side': Counter('Активы' if row['side'] == 'ASSET' else 'Обязательства' for row in contracts),
        'terms': Counter(term_band(stamp, row.get('maturity_dttm')) for row in contracts),
    }


def portfolio_evidence(workspace, period, contracts):
    result = {}
    for key, title, val, units in (
        ('deals', 'Сделки в снимке', period['deals'], 'сделок'),
        ('flows', 'Строки договорных потоков', period['flowRows'], 'строк'),
        ('cash12', 'Платежи на ближайший год', period['cash12'], '₽'),
        ('interest12', 'Процентные потоки на ближайший год', period['interest12'], '₽'),
    ):
        result[f'portfolio.{key}'] = evidence(title, f'{title} на {day(period["date"])}: {amount(val, units)}.',
            '#portfolio-holdings', value=val, unit=units, group=key,
            meaning='Платежи из договорного графика калькулятора с учётом стороны сделки.', meta={'date': period['date']})
    titles = {'payment_type': 'Типы платежей', 'rate_type': 'Типы ставок',
              'side': 'Стороны сделок', 'terms': 'Оставшиеся сроки'}
    for key, counts in portfolio_distributions(period['date'], contracts).items():
        title = titles[key]
        result[f'portfolio.{key}'] = evidence(title,
            f'{title} на {day(period["date"])}: ' + ', '.join(f'{name} — {n}' for name, n in counts.most_common()) + '.',
            '#portfolio-holdings', meta={'counts': dict(counts), 'date': period['date'],
                  'distribution': {'measure': 'deal_count', 'date': period['date'],
                                   'complete': sum(counts.values()) == period['deals'], 'values': dict(counts)}})
    report = workspace.get('report') or {}
    if report.get('after') == period['date'] and 'added' in report and 'removed' in report:
        result['portfolio.composition'] = evidence('Изменение состава',
            f'Между {day(report["before"])} и {day(report["after"])} появилось {report["added"]} '
            f'и выбыло {report["removed"]} сделок. Сопоставление выполнено по ID.',
            '#waterfall', meta={key: report[key] for key in ('before', 'after', 'added', 'removed')})
    return result


def term_band(stamp, maturity):
    end = optional_date(maturity)
    if end is None or end < stamp:
        return 'Срок неизвестен'
    days = (end - stamp).days
    if days <= 365:
        return 'До 1 года'
    if days <= 3 * 365:
        return 'От 1 до 3 лет'
    return 'Свыше 3 лет'


def data_evidence(workspace):
    profile = workspace.get('profile') or {}
    columns = profile.get('columns', [])
    dates = profile.get('dates', [])
    result = {}
    periods = workspace.get('periods') or []
    sources = {period.get('curveSource') for period in periods}
    if periods:
        portfolio = {'synthetic': 'Договоры синтетические и рассчитаны штатным калькулятором.',
                     'bank': 'Договоры загружены из банковского набора.',
                     'external': 'Договоры взяты из загруженных снимков.'}.get(workspace.get('portfolioSource'),
                         'Договоры взяты из снимков оценки.')
        curve = ('Для оценки использованы архивные снимки кривых MOEX.' if sources == {'saved'} else
                 'Для оценки использованы рыночные кривые, полученные через API.' if sources == {'api'} else
                 'Для оценки использованы учебные кривые.' if sources == {'fixture'} else
                 'Происхождение кривой указано отдельно у каждой даты в источниках расчёта.')
        result['data.origin'] = evidence('Источники расчёта', f'{portfolio} {curve} '
            'В источниках можно сверить дату, Run ID и контрольную сумму снимка.', '#data-sources')
    elif workspace.get('source') == 'imported':
        result['data.origin'] = evidence('Источник таблицы', 'Данные взяты из загруженного CSV. '
            'Профиль показывает состав таблицы и отчётные даты.', '#data-profile')
    if columns:
        result['data.profile'] = evidence('Профиль данных',
            f'В наборе {profile["rows"]} строк, {len(columns)} колонок и {len(dates)} отчётных дат.',
            '#data-profile', meta={'rows': profile['rows'], 'columns': len(columns), 'dates': len(dates)})
    for key, title, field in (('missing', 'Пропуски', 'missing'), ('outliers', 'Выбросы по межквартильному правилу', 'outliers')):
        counted = sorted((col for col in columns if col.get(field)), key=lambda col: col[field], reverse=True)
        checked = sum(col.get(field) is not None for col in columns)
        results = (', '.join(f'{col["name"]} — {col[field]}' for col in counted[:4]) + '.'
                   if counted else 'в проверенных колонках замечаний нет.' if checked else 'нет данных для этой проверки.')
        result[f'data.{key}'] = evidence(title,
            f'{title}: {results} Проверено колонок: {checked}.',
            '#data-profile', meta={'affectedColumns': len(counted), 'checkedColumns': checked})
    report = workspace.get('report') or {}
    audit = [item for item in report.get('featureAudit', []) if not item.get('eligible')]
    result['data.leakage'] = evidence('Проверка утечки цели',
        ('Исключённые признаки: ' + '; '.join(f'{item["name"]}: {item["reason"]}' for item in audit[:6]) + '. '
         if audit else '') + 'Для прогноза допустимы только признаки, доступные на дату наблюдения. '
        'Профиль и автоматический отбор не заменяют проверку экономического смысла колонок.',
        '#data-setup', meta={'excluded': len(audit)})
    result['data.history'] = evidence('История для временной проверки',
        f'Доступно {len(dates)} отчётных дат. Для обучения нужна история до начала сравнения. '
        'При недостаточной истории отчёт показывает изменение и ограничивает выводы о факторах.',
        '#data-profile', value=len(dates), unit='дат', group='date_count')
    return result
