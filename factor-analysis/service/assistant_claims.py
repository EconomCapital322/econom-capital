"""Verify extracted analytical propositions against complete, revision-bound data."""

from decimal import Decimal
from operator import eq, ge, gt, le, lt
import re

COMPARISONS = {'eq': eq, 'gt': gt, 'lt': lt, 'ge': ge, 'le': le}
SIGNS = {'positive': gt, 'negative': lt, 'zero': eq, 'nonnegative': ge, 'nonpositive': le}
DISTRIBUTION_MEASURES = {'stress_delta', 'scenario_delta', 'deal_count'}
BOUNDARY_MEASURES = {'base_pv', 'cashflows'}
# Detect omitted high-risk assertions in bucket prose. There is no required sentence form.
BUCKET_QUANTIFIERS = re.compile(
    r'\b(?P<negation>не\s+)?(?P<quantifier>все(?:х)?|кажд\w+|большинств\w+|ни\s+од\w+)\s+(?:вклад\w*|бакет\w*|срок\w*)\b', re.I)
CONCENTRATION = re.compile(r'\b(?:сосредоточ\w+|концентраци\w+|основн\w+\s+масс\w+)\b', re.I)
OTHER_MEASURE = re.compile(
    r'\b(?:базов\w+\s+(?:pv|стоимост\w+|оценк\w+)|(?:объ[её]м\w*|сумм\w+)\s+(?:плат[её]ж\w*|поток\w*)|'
    r'(?:концентраци\w+|масс\w+|дол\w+)\s+привед[её]нн\w+\s+стоимост\w+)\b',
    re.I,
)
BUCKET_CUES = (
    (CONCENTRATION, {'share', 'boundary', 'unsupported'}),
    (re.compile(r'\b(?:максимальн\w+|минимальн\w+|наибольш\w+|наименьш\w+|сильнее\s+всего)\b', re.I),
     {'rank', 'compare', 'unsupported'}),
)


def mentions_bucket_claim(text):
    return re.search(r'\bбакет\w*\b', text, flags=re.I) is not None and (
        BUCKET_QUANTIFIERS.search(text) is not None or any(pattern.search(text) for pattern, _ in BUCKET_CUES))


EXTRACTION = """
Верни один JSON-объект с полями supported, relevant и claims.
Массивы supported и relevant содержат по одному флагу на абзац. claims — плоский список объектов, каждый содержит
paragraph (номер абзаца с 1), quote и op. Извлекай утверждения даже при supported=false. Не вкладывай массивы в claims.
В distributions указаны полные числовые наборы. Для бакетов обязательно извлекай отдельно каждое утверждение о
знаке (включая «все», «большинство», «ни один»), порядке, сравнении и концентрации. Различай знак и модуль.
Для распределений портфеля количество сделок не равно сумме платежей или базовой PV. Доля чувствительности считается
по сумме модулей ΔPV бакетов. Порог должен следовать из текста (например «больше половины» = 50);
субъективное «концентрация риска» без определённой величины и порога не подтверждай.
Каждый объект содержит quote — точную цитату соответствующего фрагмента абзаца, и op. Форматы остальных полей:
- sign: source (ID набора), items (ID элементов; [] означает весь набор), sign (positive, negative, zero,
  nonnegative, nonpositive), quantifier (all, not_all, most, none, some). Для одного элемента используй all.
- count: source, items ([] означает весь набор), sign, number. Для общего количества без условия используй sign:any;
  для «8 отрицательных» используй sign:negative. Для утверждения «единственный» проверь число и названный элемент.
- rank: source, items (названные элементы в указанном порядке), basis (signed или absolute),
  extreme (max или min), необязательный offset (число позиций перед перечисленными; например 3 для мест с четвёртого).
  «Сильнее всего» для чувствительности — absolute. Для сценариев «наиболее неблагоприятный» — signed min.
- compare: source, items (слева и справа), basis, relation (gt, lt, eq, ge, le).
- share: source, items (названные элементы), measure (stress_delta или deal_count), basis, relation, percent (0..100).
- boundary: measure (base_pv или cashflows) для явной оговорки об отсутствии данных для распределения этой
  величины. Обычная методологическая оговорка (сверка, статус детализации, вероятность) не требует claim.
  Оговорка в одном предложении не отменяет противоположное утверждение в другом.
- unsupported: только quote и op. Используй для утвердительных выводов о распределении PV, сумм или фактических
  платежей по срокам без отдельного расчётного источника, для подмены показателя, неясного порога или выборки.
  Фраза «из этих данных нельзя судить об объёме платежей» является boundary, она не unsupported.
Копируй точный source из distributionIds соответствующего абзаца: ID элементов набора пишутся в items.
Знак, сравнение и ранг проверяются сервером. Не заменяй перечисленные утверждения одним общим supported=true.
Абзацу без числовых утверждений не нужны элементы claims. Если во вводе две формулировки одного ранга,
например «сильнее всего» и «наибольший вклад», включи обе в quote либо дай два объекта. В quote не меняй пробелы. Не используй форматы числовых утверждений для
описания метода, допустимости сценария или иных ненумерических выводов.
"""


def distributions(facts):
    return {key: fact['meta']['distribution'] for key, fact in facts.items() if 'distribution' in fact['meta']}


def scoped_sources(refs, sources, facts):
    """Match citations to the collection they describe, including scenario and date."""
    allowed = set(refs) & sources.keys()
    for ref in refs:
        fact = facts[ref]
        if fact['group'] == 'stress_bucket':
            key = 'scenario.bucket_summary.' + fact['detail']
        elif fact['group'] == 'stress' or ref == 'limitation.scenario':
            key = 'scenario.worst'
        else:
            continue
        if key in sources and fact['meta'].get('date') == sources[key]['date']:
            allowed.add(key)
    return allowed


def valid_claim(claim, sources):
    """The model maps prose to predicates. Only the server evaluates them."""
    op = claim['op']
    if op == 'unsupported':
        return False
    if op == 'boundary':
        return (set(claim) == {'op', 'quote', 'measure'} and claim['measure'] in BOUNDARY_MEASURES
                and any(source['measure'] in DISTRIBUTION_MEASURES for source in sources.values())
                and re.search(r'\b(?:не|нельзя|невозможно|недостаточно|нет|отсутству\w+)\b', claim['quote'], re.I) is not None)
    if op not in ('sign', 'count', 'rank', 'compare', 'share'):
        return False

    extra = {'sign': {'sign', 'quantifier'}, 'count': {'sign', 'number'}, 'rank': {'basis', 'extreme'},
             'compare': {'basis', 'relation'}, 'share': {'measure', 'basis', 'relation', 'percent'}}[op]
    fields = set(claim) - ({'offset'} if op == 'rank' else set())
    if fields != {'op', 'quote', 'source', 'items'} | extra or claim['source'] not in sources:
        return False
    scope = sources[claim['source']]
    if not scope['complete'] or scope['measure'] not in DISTRIBUTION_MEASURES:
        return False
    values = {key: Decimal(str(value)) for key, value in scope['values'].items()}
    items = claim['items']
    if (not isinstance(items, list) or not all(isinstance(item, str) and item in values for item in items)
            or len(set(items)) != len(items) or not values):
        return False
    if op in ('sign', 'count'):
        selected = items or list(values)
        if op == 'count' and claim['sign'] == 'any':
            return type(claim['number']) is int and len(selected) == claim['number']
        sign = SIGNS.get(claim['sign'])
        if sign is None:
            return False
        n = sum(sign(values[key], 0) for key in selected)
        if op == 'count':
            return type(claim['number']) is int and n == claim['number']
        return {'all': n == len(selected), 'not_all': n < len(selected), 'most': 2 * n > len(selected),
                'none': n == 0, 'some': n > 0}.get(claim['quantifier'], False)
    if not items or claim['basis'] not in ('signed', 'absolute'):
        return False
    if claim['basis'] == 'absolute':
        values = {key: abs(value) for key, value in values.items()}
    chosen = [values[key] for key in items]
    if op == 'rank':
        if claim['extreme'] not in ('max', 'min'):
            return False
        offset = claim.get('offset', 0)
        if type(offset) is not int or not 0 <= offset < len(values):
            return False
        return chosen == sorted(values.values(), reverse=claim['extreme'] == 'max')[offset:offset + len(chosen)]
    compare = COMPARISONS.get(claim['relation'])
    if compare is None:
        return False
    if op == 'compare':
        return len(chosen) == 2 and compare(*chosen)

    threshold = claim['percent']
    total = sum(values.values())
    if (type(threshold) not in (int, float) or not 0 <= threshold <= 100 or not total
            or claim['measure'] != scope['measure'] or OTHER_MEASURE.search(claim['quote'])
            or scope['measure'] == 'scenario_delta'
            or scope['measure'] == 'stress_delta' and claim['basis'] != 'absolute'):
        return False
    return compare(sum(chosen) * 100, Decimal(str(threshold)) * total)


def check_paragraph(text, claims, sources, *, bucket_context=False):
    if not isinstance(claims, list) or len(claims) > 24:
        return False
    for claim in claims:
        if not isinstance(claim, dict):
            return False
        quote = claim.get('quote')
        if not isinstance(quote, str) or not quote.strip() or quote not in text:
            return False
        try:
            if not valid_claim(claim, sources):
                return False
        except (ArithmeticError, KeyError, TypeError, ValueError):
            return False
    if bucket_context:
        for match in BUCKET_QUANTIFIERS.finditer(text):
            word = match['quantifier'].casefold()
            quantifier = 'most' if word.startswith('большинств') else 'none' if word.startswith('ни ') else 'all'
            if match['negation'] and quantifier == 'all':
                quantifier = 'not_all'
            if not any(claim['op'] == 'sign' and claim['quantifier'] == quantifier and not claim['items']
                       and match.group() in claim['quote'] for claim in claims):
                return False
    checks = BUCKET_CUES if bucket_context else BUCKET_CUES[:1] if sources else ()
    for pattern, operations in checks:
        for match in pattern.finditer(text):
            if not any(claim['op'] in operations and match.group() in claim['quote'] for claim in claims):
                return False
    return True
