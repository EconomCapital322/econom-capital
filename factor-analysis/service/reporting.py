"""Versioned analytical exports and spreadsheet-safe text cells."""

import csv
from decimal import Decimal, ROUND_HALF_UP, localcontext
from html import escape
from io import StringIO
import json

from .balance import SIDES
from .panel import number


def format_number(value, precision=2):
    """Keep the sign of a nonzero change below display precision, as in the charts."""
    number = Decimal(str(value))
    with localcontext(rounding=ROUND_HALF_UP):
        text = f'{number:z,.{precision}f}'
        if number and abs(number) < Decimal(5).scaleb(-precision - 1):
            text = f'{number.normalize():.3g}'
    return text.replace(',', '\xa0').replace('.', ',')


def spreadsheet_cell(value):
    if isinstance(value, str) and value.lstrip().startswith(('=', '+', '-', '@')) and number(value) is None:
        return "'" + value
    if isinstance(value, str) and value.startswith(('\t', '\r', '\n')):
        return "'" + value
    return value


def csv_bytes(rows, delimiter=','):
    buffer = StringIO(newline='')
    writer = csv.writer(buffer, delimiter=delimiter)
    writer.writerows([spreadsheet_cell(value) for value in row] for row in rows)
    return buffer.getvalue().encode('utf-8-sig')


def safe_dataset(path, delimiter=','):
    with path.open(encoding='utf-8-sig', newline='') as source:
        if path.name == 'dataset.csv':
            sample = source.read(4096)
            source.seek(0)
            try:
                delimiter = csv.Sniffer().sniff(sample, delimiters=',;\t').delimiter
            except csv.Error:
                delimiter = max((',', ';', '\t'), key=lambda key: sample.split('\n', 1)[0].count(key))
        return csv_bytes(csv.reader(source, delimiter=delimiter), delimiter)


def is_csv_report(report):
    # Uploaded ZIPs may also have dataSource=external. Only the table importer
    # supplies a single filename instead of dated calculator snapshots.
    sources = report.get('sources', [])
    return report.get('mode') == 'ml' and len(sources) == 1 and 'filename' in sources[0]


def composition_labels(report):
    if is_csv_report(report):
        return {'added': 'Новые наблюдения', 'removed': 'Выбывшие наблюдения'}
    return {'added': 'Новые сделки', 'removed': 'Выбывшие сделки'}


def factor_rows(report):
    exact = report['mode'] == 'valuation'
    labels = report.get('labels', {})
    exact_values = report.get('decimal', {})
    composition = composition_labels(report)
    rows = [
        ('start', 'Начало', exact_values.get('start', report['start']), None, None),
        ('added', composition['added'], exact_values.get('additions', report['additions']), None, None),
        ('removed', composition['removed'], exact_values.get('exclusions', report['exclusions']), None, None),
    ]
    rows.extend((item['key'], item['label'], item['decimal'], None, None) for item in report.get('structuralEffects', []))
    exact_keys = {'cash_effect': 'cash', 'discount_effect': 'discount'}
    rows.extend((item['key'], labels.get(item['key'], item['key']),
                 exact_values.get(exact_keys.get(item['key']), item['value']), item.get('low'), item.get('high'))
                for item in report['factors'])
    gap = 'reconciliation' if exact else 'numericalGap'
    if not exact:
        rows.append(('residual', 'Необъяснённый остаток', report['residual'], None, None))
    rows.append((gap, 'Расчётная невязка', exact_values.get(gap, report.get(gap)), None, None))
    rows.append(('end', 'Конец', exact_values.get('end', report['end']), None, None))
    return rows


def html_table(headers, rows):
    heading = ''.join(f'<th scope="col">{escape(label)}</th>' for label in headers)
    body = ''.join('<tr>' + ''.join(f'<td>{escape(str(value)) if value is not None else "—"}</td>' for value in row) + '</tr>'
                   for row in rows)
    return f'<div class="table"><table><thead><tr>{heading}</tr></thead><tbody>{body}</tbody></table></div>'


def brief_html(display):
    brief = display['brief']
    intro = display['paragraphs']
    if display['composition'] != 'tool_investigation':
        intro = intro[:1]
    result = [f'<p>{escape(text)}</p>' for text in intro]
    result.append(f'<h3>Разложение изменения {escape(brief["title"])}</h3>')
    rows = [*display['breakdown'], *display['totals']]
    result.append(html_table(['Компонент', 'Значение'], [(row['label'], row['value']) for row in rows]))
    result.append('<h3>Главные факторы</h3>')
    result.extend(f'<p>{escape(text)}</p>' for text in brief['drivers'])
    result.append(f'<h3>Вывод</h3><p>{escape(brief["conclusion"])}</p>')
    result.extend(f'<p>{escape(text)}</p>' for text in display['limits'])
    result.append('<h3>Источники данных</h3>')
    result.append('<ul>' + ''.join(f'<li>{escape(ref["title"])}</li>' for ref in display['sources']) + '</ul>')
    return result


def html_report(report, ai):
    def fmt(value, precision=2):
        if value is None:
            return '—'
        return format_number(value, precision)

    def factor_value(key, value):
        if key in ('reconciliation', 'residual', 'numericalGap') and value is not None and report.get('unit') in ('₽', 'RUB'):
            amount = Decimal(str(value))
            if 0 < abs(amount) < Decimal('0.01'):
                return f'{value} ({report["unit"]})'
        return fmt(value)

    labels = report.get('labels', {})
    target = labels.get(report['target'], report['target'])
    level_unit = report.get('unit') or 'ед. столбца'
    change_unit = report.get('changeUnit') or level_unit
    model_unit = report.get('modelUnit', report.get('unit')) or (
        'ед. числителя' if report.get('aggregation') in ('share', 'ratio') else 'ед. столбца')
    aggregation = report.get('aggregationDetail')
    if aggregation:
        target = f"{aggregation['label']} · {target}"
    state = {'verified': 'Расчёт проверен', 'stable': 'Модельное объяснение устойчиво',
             'caution': 'Требуется осторожность', 'insufficient': 'Недостаточно данных',
             'unavailable': 'Анализ недоступен'}
    exact = report['mode'] == 'valuation'
    scenario = report.get('scenario')
    model = report.get('model') or {}
    portfolio_source = {'synthetic': 'Синтетический портфель', 'bank': 'Банковский портфель', 'external': 'Загруженные данные'}
    curve_source = {'market': 'Рыночные кривые', 'api': 'MOEX через API', 'saved': 'Сохранённый ответ MOEX',
                    'imported': 'Загруженные рыночные кривые', 'synthetic': 'Учебные кривые', 'fixture': 'Учебные кривые'}
    blocks = [f'<h1>{escape(target)}</h1>', html_table(['Параметр', 'Значение'], [
        ('Начальная дата', report['before']), ('Конечная дата', report['after']),
        ('Изменение', fmt(report.get('decimal', {}).get('change', report['change']))),
        ('Единица изменения', report.get('changeUnit', report.get('unit')) or 'Единицы столбца'),
        ('Единица уровня', report.get('unit') or 'Единицы столбца'),
        ('Метод', report['method']), ('Модель', model.get('name')), ('Сценарий', scenario),
        ('Происхождение данных', portfolio_source.get(report.get('dataSource'))),
        ('Статус', state.get(report.get('status'), report.get('status'))), ('Версия расчёта', report.get('analysisId')),
        ('Общие / новые / выбывшие наблюдения', f"{report['matched']} / {report.get('added', 0)} / {report.get('removed', 0)}"),
    ]), '<h2>Факторное разложение</h2>', html_table(['Компонент', 'Значение', 'Единица', '10-й процентиль', '90-й процентиль'],
        [(label, factor_value(key, value), level_unit if key in ('start', 'end') else change_unit, fmt(low), fmt(high))
         for key, label, value, low, high in factor_rows(report)])]
    if aggregation:
        blocks.extend(['<h2>Числитель и знаменатель</h2>', html_table(['Дата', 'Числитель', 'Знаменатель'],
            [(report[stamp], aggregation[stamp]['numerator'], aggregation[stamp]['denominator'])
             for stamp in ('before', 'after')])])
    if balance := report.get('balance'):
        blocks.extend(['<h2>Структура баланса</h2>',
                       '<p>Вес равен модулю остатка. Изменения средних включают движение состава. '
                       'Денежные вклады ниже детализируют общее разложение.</p>'])
        for key, side in balance.items():
            fields = [('count', 'Сделки', 0), ('balance', 'Остаток, ₽', 2),
                      ('rate', 'Ставка, % (изменение в п. п.)', 4), ('days', 'До погашения, дни', 2)]
            blocks.extend([f'<h3>{SIDES[key]}</h3>',
                html_table(['Показатель', report['before'], report['after'], 'Изменение', 'К началу, %'],
                    [(title, *(fmt(side['metrics'][field][k], digits) for k in ('start', 'end', 'change')),
                      fmt(side['metrics'][field]['relative'], 4)) for field, title, digits in fields]),
                html_table(['Состав', 'Количество', 'Остаток, ₽', 'Вклад в изменение оценки, ₽'],
                    [(title, side[event]['count'], fmt(side[event]['balance']), fmt(side['decimal'][component]))
                     for event, title, component in [('added', 'Новые на конец', 'additions'),
                                                     ('removed', 'Выбывшие на начало', 'exclusions')]] +
                    [('Общие на конец', side['common']['count']['end'], fmt(side['common']['balance']['end']),
                      fmt(side['decimal']['commonChange']))])])
    if study := report.get('structureML'):
        blocks.extend(['<h2>ML баланса</h2>',
            '<p>Синтетические портфели</p>' if study['synthetic'] else '<p>Загруженная история</p>',
            html_table(['Последовательное разложение NPV', 'Изменение, ₽'],
                       [('Фиксированная начальная кривая', fmt(study['fixedChange'])),
                        ('Переоценка конечных потоков', fmt(study['repricing']))])])
        if local := study.get('local'):
            adjusted = 'correction' in local
            if adjusted:
                blocks.append(html_table(['Оценка при начальной кривой', 'Сумма, ₽'], [
                    ('Изменение чистого остатка', fmt(local['principal'])),
                    ('Поправка на проценты и дисконтирование', fmt(local['correction'])),
                    ('Полная оценка', fmt(local['prediction'])),
                    ('Необъяснённый остаток', fmt(local['residual']))]))
                if local.get('residualPercent') is not None:
                    blocks.append(f'<p>Модуль остатка составляет {fmt(local["residualPercent"])}% '
                                  'модуля изменения NPV при начальной кривой.</p>')
            else:
                blocks.append(f'<p>Прогноз {fmt(local["prediction"])} ₽. Остаток {fmt(local["residual"])} ₽.</p>')
            blocks.extend([f'<p>Выбранная модель — {escape(study["model"])}. '
                           'Связь в модели требует проверки причинности.</p>',
                html_table(['MAE, ₽ на млн ₽', 'Подбор', 'Контроль 1', 'Контроль 2'],
                           [(row['name'], fmt(row.get('selectionMae')), *(fmt(test['mae']) for test in row['tests']))
                            for row in [*study['scores'], *study.get('benchmarks', {}).values()]]),
                html_table(['Признак', 'Вклад в поправку, ₽' if adjusted else 'Вклад в прогноз, ₽'],
                           ([('Базовая поправка', fmt(local['correctionBaseline']))] if adjusted else
                            [('Базовый прогноз', fmt(local['baseline']))]) +
                           [(study['labels'][item['key']], fmt(item['value'])) for item in local['factors']])])
            if adjusted:
                blocks.append('<p>Базовая поправка и вклады признаков дают поправку модели. '
                              'Чистый остаток включён в оценку один раз.</p>')
            elif benchmarks := study.get('benchmarks'):
                blocks.append(f'<p>Ориентир по изменению чистого остатка — {fmt(benchmarks["principal"]["prediction"])} ₽. '
                              'Он не учитывает проценты и дисконтирование.</p>')
        else:
            blocks.append('<p>Недостаточно данных для обучения.</p>')
        blocks.extend(f'<p>{escape(message)}</p>' for message in study['warnings'])
    if detail := report.get('cashDetails'):
        blocks.extend(['<h2>Детализация денежных потоков</h2>',
                       f'<p>Проверено договорных изменений для {detail["covered"]} из {detail["common"]} общих сделок.</p>',
                       html_table(['Компонент', 'Вклад'], [(part['label'], fmt(part['decimal'])) for part in detail['parts']])])
        if detail.get('message'):
            blocks.append(f'<p>{escape(detail["message"])}</p>')
        if detail['excluded']:
            blocks.append(html_table(['Причина группировки', 'Сделок'],
                                     [(row['reason'], row['count']) for row in detail['excluded']]))
    blocks.append('<h2>Взаимодействия</h2>')
    if exact:
        blocks.append(f'<p>Совместный эффект потоков и весов {fmt(report["joint"])}. Он уже распределён между обоими вкладами.</p>')
    elif pairs := report.get('interactions'):
        blocks.append(html_table(['Первый фактор', 'Второй фактор', 'Сила в начале', 'Сила в конце', f'Изменение, {model_unit}', 'Наблюдений'],
            [(labels.get(p['a'], p['a']), labels.get(p['b'], p['b']), fmt(p['strengthBefore']), fmt(p['strength']),
              fmt(p['change']), p['rows']) for p in pairs]))
    elif report.get('diagnosticsReady') is False:
        blocks.append('<p>Детализация взаимодействий ещё не рассчитана.</p>')
    else:
        blocks.append('<p>Оценённых взаимодействий в отчёте нет.</p>')
    if triples := report.get('higherOrder', {}).get('triples'):
        if report.get('validationLoss') == 'weighted_mae':
            blocks.append('<p>В проверке троек обучение и MAE используют равные веса строк.</p>')
        blocks.extend(['<h2>Тройные взаимодействия</h2>',
                       '<p>Выигрыш в прогнозе измерен на сопоставимых контрольных строках для выбранных факторов и формы модели.</p>',
                       html_table(['Комбинация', 'Дата', 'Строк', 'MAE без пар', 'MAE с парами', 'MAE с тройкой',
                                   'Нижняя граница выигрыша', 'Последовательно подтверждено'],
                                  [(' × '.join(labels.get(name, name) for name in triple['keys']), row['date'], row['rows'],
                                    fmt(row.get('additiveMae')), fmt(row.get('pairMae')), fmt(row.get('tripleMae')),
                                    fmt(row.get('interval', [None])[0]), 'Да' if triple['confirmed'] else 'Нет')
                                   for triple in triples for row in triple['validation']])])
    if validation := report.get('validationPeriods', report.get('validation')):
        weighted = report.get('validationLoss') == 'weighted_mae'
        loss = 'Взвешенная MAE' if weighted else 'MAE'
        blocks.extend(['<h2>Качество модели на датах сравнения</h2>',
                       html_table(['Дата', f'{loss}, {model_unit}', f'RMSE, {model_unit}', 'R²', 'Наблюдений',
                                   f'Ошибка агрегата, {change_unit}', f'{loss} медианы, {model_unit}', 'Проверка',
                                   *(['Эффективный размер'] if weighted else [])],
                                  [(row['date'], fmt(row['mae']), fmt(row['rmse']), fmt(row['r2'], 4), row['rows'],
                                    fmt(row['aggregateError']), fmt(row.get('median', {}).get('mae')),
                                    ({None: '—', True: 'Пройдена', False: 'Не пройдена'}[row.get('beatsMedian')]
                                     if row.get('controlSupported') is not False else 'Мало наблюдений'),
                                    *([fmt(row.get('effectiveRows'))] if weighted else [])) for row in validation])])
    if limits := list(dict.fromkeys([*report.get('limitations', []), *report.get('warnings', [])])):
        blocks.append('<h2>Ограничения</h2><ul>' + ''.join(f'<li>{escape(line)}</li>' for line in limits) + '</ul>')
    blocks.extend(['<h2>Источники</h2>', html_table(['Дата', 'Запуск или файл', 'Источник кривой', 'SHA-256'],
        [(row.get('date'), row.get('runId', row.get('filename')),
          curve_source.get(row.get('curveSource') or row.get('curveProvenance')), row.get('sha256'))
         for row in report.get('sources', [])])])
    if ai and ai.get('analysisId') == report.get('analysisId') and ai.get('sections'):
        summary = ai.get('kind') == 'summary'
        blocks.append('<h2>Аналитическое резюме</h2>' if summary else '<h2>Пояснение по проверенным фактам</h2>')
        display = ai.get('presentation') or {}
        if display.get('brief'):
            blocks.extend(brief_html(display))
            blocks.append('<details><summary>Подтверждающие сведения</summary>')
        for section in ai['sections']:
            if not summary or section['title'] != 'Аналитическое резюме':
                blocks.append(f'<h3>{escape(section["title"])}</h3>')
            lines = []
            for fact in section['facts']:
                references = list(dict.fromkeys(ref['title'] for ref in fact.get('sources', [])))
                sources = f'<br><small>Источники · {escape(" / ".join(references))}</small>' if references else ''
                lines.append(f'<li>{escape(fact["text"])}{sources}</li>')
            blocks.append('<ul>' + ''.join(lines) + '</ul>')
        if display.get('brief'):
            blocks.append('</details>')
    return ('''<!doctype html><html lang="ru"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>Спектр · Отчёт анализа</title><style>
body{font:15px/1.55 Inter,system-ui,sans-serif;color:#101b33;background:#fff;margin:2rem auto;padding:0 1rem;max-width:72rem}
h1{font-size:1.75rem}h2{font-size:1.25rem}summary{cursor:pointer;color:#144fcf}td{font-variant-numeric:tabular-nums}
h1,h2,h3{line-height:1.2}h2{margin-top:2rem}.table{overflow:auto}table{border-collapse:collapse;width:100%;background:white}
td,th{text-align:left;vertical-align:top;border-bottom:1px solid #dfe5ef;padding:.55rem .75rem;overflow-wrap:anywhere}
th{background:#f4f7fb}@media print{body{background:white;margin:0}.table{overflow:visible}}
</style><main>''' + ''.join(blocks) + '</main></html>').encode('utf-8')


def export(report, filename, ai=None):
    if filename == 'analysis.json':
        return (json.dumps({**report, 'aiSummary': ai}, ensure_ascii=False, indent=2, allow_nan=False).encode(),
                'application/json')
    if filename == 'analysis.html':
        return html_report(report, ai), 'text/html'
    if filename == 'factors.csv':
        metadata = (report['target'], report['before'], report['after'], report['method'])
        unit = report.get('unit', '')
        return csv_bytes([('key', 'label', 'value', 'low', 'high', 'target', 'before', 'after', 'method', 'unit'),
                          *[(*line, *metadata, unit if line[0] in ('start', 'end') else report.get('changeUnit', unit))
                            for line in factor_rows(report)]]), 'text/csv'
    if filename == 'cash-details.csv' and (detail := report.get('cashDetails')) is not None:
        metadata = (detail['method'], report['before'], report['after'], report.get('unit', ''), detail['covered'], detail['common'])
        return csv_bytes([('key', 'label', 'value', 'method', 'before', 'after', 'unit', 'covered', 'common'),
                          *[(part['key'], part['label'], part['decimal'], *metadata) for part in detail['parts']]]), 'text/csv'
    if filename == 'interactions.csv':
        if report['mode'] == 'valuation':
            return csv_bytes([('cash_flow_factor', 'discount_factor', 'joint_already_allocated'),
                              ('cash_effect', 'discount_effect', report['decimal']['joint'])]), 'text/csv'
        fields = ('a', 'b', 'strengthBefore', 'strength', 'change', 'rows', 'population', 'low', 'high', 'stable',
                  'changeLow', 'changeHigh', 'changeStable', 'holdoutGain')
        unit = report.get('modelUnit', report.get('unit', ''))
        return csv_bytes([(*fields, 'unit'), *[(*(item.get(key) for key in fields), unit)
                                               for item in report['interactions']]]), 'text/csv'
    fields = ('date', 'mae', 'rmse', 'r2', 'rows', 'bias', 'aggregateError', 'observedTotal', 'predictedTotal')
    if filename == 'quality.csv':
        validation = report.get('validationPeriods', report.get('validation', []))
        unit = report.get('unit', '')
        return csv_bytes([(*fields, 'medianMae', 'controlSupported', 'beatsMedian',
                           'validationLoss', 'effectiveRows', 'positiveWeightRows', 'modelUnit', 'aggregateUnit', 'aggregateErrorUnit'),
                          *[(*[item.get(key) for key in fields], item.get('median', {}).get('mae'),
                             item.get('controlSupported'), item.get('beatsMedian'), report.get('validationLoss', 'mae'),
                             item.get('effectiveRows'), item.get('positiveWeightRows'), report.get('modelUnit', unit), unit,
                             report.get('changeUnit', unit))
                            for item in validation]]), 'text/csv'
    raise FileNotFoundError(filename)
