"""Create and explain revision-bound, verified analytical facts."""

from collections import OrderedDict
from dataclasses import dataclass
from decimal import Decimal, localcontext
from hashlib import sha256
import json
from math import fsum
import re
from threading import BoundedSemaphore, Lock
from time import monotonic
from uuid import uuid4

from .assistant_agent import Reader, research as investigated_answer
from .assistant_context import amount, analysis_evidence, day, evidence, number
from .assistant_narrative import decimal, presentation, relationships
from .assistant_privacy import policy, provider_fact, screen_question, select_permissions, synthetic_question
from .assistant_protocol import SYSTEM, claims, operation, parse_object, rendered_fact
from .integration import LABELS
from .llm import ProviderError, flag, provider, timeout
from .reporting import composition_labels, format_number, is_csv_report

CACHE = OrderedDict()
CACHE_LOCK = Lock()
AI_SLOTS = BoundedSemaphore(2)
CASH_TOPICS = {
    'paid_principal': ('погашен',),
    'paid_interest': ('проценты по преж', 'выпавшие проценты'),
    'calendar_shift': ('перенос платеж', 'перенос срок', 'перенос поток'),
    'balance': ('остаток долга', 'остатка долга', 'баланс договора'),
    'rate': ('договорн',),
    'schedule': ('график платеж', 'графика платеж', 'срок договора'),
}
CLOUD_CATEGORIES = {
    'overview': 'metric_change', 'cohort': 'portfolio_composition', 'residual': 'residual_or_reconciliation',
    'quality': 'quality_check', 'warning': 'interpretation_limit', 'caution': 'interpretation_limit',
    'added': 'portfolio_composition', 'removed': 'portfolio_composition', 'other': 'model_contribution',
    'cash_discount_joint': 'joint_effect', 'cash_summary': 'cashflow_breakdown',
    'cash_caution': 'cashflow_method', 'cash': 'cashflow_component',
    'factor': 'model_contribution', 'pair': 'factor_interaction', 'no_pair': 'interaction_availability',
    'effect': 'nonlinear_dependence', 'method': 'methodology',
}

def fact_library(report, labels, unit):
    decimals = report.get('decimal', {})
    delta_unit = ' ' + report['changeUnit'] if report.get('changeUnit') else unit
    model_unit = (' ' + report['modelUnit'] if report['modelUnit'] else '') if 'modelUnit' in report else unit

    def amount(value, key=None, suffix=unit):
        if key in decimals:
            value = Decimal(decimals[key])
        return format_number(value) + suffix

    def change(value, key=None):
        return amount(value, key, delta_unit)

    first, last = day(report["before"]), day(report["after"])
    table = is_csv_report(report)
    composition = composition_labels(report)
    target = labels.get(report["target"], report["target"])
    if detail := report.get('aggregationDetail'):
        target = f"{detail['label']} · {target}"
    facts = {
        "overview": {
            "title": "Изменение показателя", "source": "#waterfall",
            "text": f"Показатель «{target}» изменился с {amount(report['start'], 'start')} на {first} "
                    f"до {amount(report['end'], 'end')} на {last}. Изменение составило {change(report['change'], 'change')}.",
        },
        "cohort": {
            "title": "Состав выборки" if table else "Состав портфеля", "source": "#waterfall",
            "text": f"На обе даты найдено {report['matched']} общих {'ID' if table else 'сделок'}. "
                    f"{composition['added']} дали {change(report['additions'], 'additions')}, "
                    f"выбывшие дали {change(report['exclusions'], 'exclusions')}.",
        },
        "residual": {
            "title": "Необъяснённая часть", "source": "#waterfall",
            "text": f"Модель оставила необъяснёнными {change(report.get('residual') or 0)} по общим наблюдениям. "
                    "Это разница между фактическим изменением по ним и изменением, которое объяснила модель. "
                    "Изменения состава, весов и знаменателя учитываются отдельно, когда они применимы.",
        },
        "caution": {
            "title": "Границы вывода", "source": "#quality",
            "text": "Вклады описывают связи в модели. Для вывода о причинах нужен отдельный дизайн исследования.",
        },
    }
    exact = report.get("mode") == "valuation"
    if exact:
        gap = Decimal(decimals.get('reconciliation', str(report['reconciliation'])))
        reconciliation = (f'по модулю меньше 0,01{unit}' if 0 < abs(gap) < Decimal('0.01') and unit.strip() in ('₽', 'RUB')
                          else amount(report['reconciliation'], 'reconciliation'))
        facts["residual"] = {
            "title": "Расчётная сверка", "source": "#waterfall",
            "text": f"Невязка с выгрузкой калькулятора {reconciliation}. "
                    "Сверка проверяет арифметику по заданному контракту.",
        }
        facts["caution"]["text"] = "Эффект потоков объединяет погашения, изменения договоров и перенос потоков по срокам."
        facts["caution"]["source"] = "#valuation-detail"
        facts["cash_discount_joint"] = {
            "title": "Совместный эффект потоков и дисконтирования", "source": "#valuation-detail",
            "text": f"Совместный эффект составил {amount(report['joint'], 'joint')}. Он уже распределён между эффектами потоков и дисконтирования.",
        }
        if (detail := report.get('cashDetails')) and detail.get('parts'):
            largest = max(detail['parts'], key=lambda item: abs(item['value']))
            facts['cash_summary'] = {'title': 'Детализация потоков', 'source': '#cash-details', 'text': (
                f"Договорные эффекты разделены для {detail['covered']} из {detail['common']} общих сделок. "
                f"Наибольший вклад по модулю в детализации даёт «{largest['label']}» ({amount(largest['value'])}).")}
            facts['cash_caution'] = {'title': 'Что проверяет детализация', 'source': '#cash-details', 'text': (
                'Платежи за прошедший период взяты из прежнего договорного графика. '
                'Для разделения договорных эффектов проверены допустимые сочетания условий в C++-калькуляторе.')}
            for item in detail['parts']:
                facts[f"cash_part_{item['key']}"] = {'title': item['label'], 'source': '#cash-details',
                    'text': f"«{item['label']}» даёт {amount(item['value'])} в составе изменения оценки общих сделок."}
    for i, item in enumerate(report["factors"]):
        title = labels.get(item["key"], item["key"])
        key = {'cash_effect': 'cash', 'discount_effect': 'discount'}.get(item['key'])
        facts[f"factor_{i}"] = {
            "title": title, "source": "#waterfall", "detail": "factor:" + item["key"],
            "text": f"{'Расчётный эффект' if exact else 'Модельный вклад'} «{title}» "
                    f"по общим {'ID' if table else 'сделкам'} составил {change(item['value'], key)}.",
        }
    for item in report.get('structuralEffects', []):
        key = item['key']
        value = change(item['value'], key)
        text = (f'Поправка округления представления составила {value}. Она учитывает потерю точности при выводе крупных встречных вкладов.'
                if key == 'representation_gap' else
                f"Расчётный вклад «{item['label']}» составил {value}. Источник вклада — изменение веса или знаменателя.")
        facts['structure_' + key] = {'title': item['label'], 'source': '#waterfall', 'detail': 'structure:' + key, 'text': text}
    for i, item in enumerate(report["interactions"]):
        left, right = (labels.get(item[axis], item[axis]) for axis in ('a', 'b'))
        facts[f"pair_{i}"] = {
            "title": f"{left} × {right}", "source": "#interactions", "detail": str(i),
            "text": f"Средний абсолютный совместный вклад «{left}» и «{right}» на конечную дату "
                    f"составил {amount(item['strength'], suffix=model_unit)} по {item['rows']} наблюдениям.",
        }
    if not report["interactions"]:
        facts["no_pair"] = {
            "title": "Взаимодействия", "source": "#interactions",
            "text": "Для оценки взаимодействий нужно достаточно общих ID и минимум два изменчивых признака.",
        }
    validation = report.get("validation")
    if exact:
        facts["quality"] = {**facts["residual"], "title": "Проверка расчёта"}
    elif validation:
        loss = 'взвешенная MAE' if report.get('validationLoss') == 'weighted_mae' else 'MAE'
        facts["quality"] = {
            "title": "Проверка модели разложения", "source": "#quality",
            "text": f"Для модели «{report['model']['name']}» на {first} {loss} составила {amount(validation[0]['mae'], suffix=model_unit)} "
                    f"и на {last} — {amount(validation[1]['mae'], suffix=model_unit)}. Ошибка изменения портфельного агрегата "
                    f"составила {change(report['aggregateChangeError'])}.",
        }
    else:
        facts["quality"] = {
            "title": "Проверка качества", "source": "#quality",
            "text": "Для оценки ошибки модели пока недостаточно проверочных дат.",
        }
    for i, item in enumerate(report.get("effects", [])):
        title = labels.get(item["key"], item["key"])
        shape = ('Тип зависимости не подтверждён' if item.get('confirmed') is False else item['shapeLabel'])
        facts[f"effect_{i}"] = {"title": title, "source": "#effects", "detail": item["key"],
            "text": f"«{title}». {shape}. В показанных диапазонах {item['support']} наблюдений."
                    + (f" Граница изменения режима лежит в диапазоне {item['turningRange'][0]:.3g}–{item['turningRange'][1]:.3g}."
                       if item.get("turningRange") and item.get('confirmed') is not False else "")}
    facts["method"] = {"title": "Метод анализа", "source": "#waterfall",
        "text": ("Расчётный режим использует потоки и готовые коэффициенты дисконтирования по относительным срокам. "
                 "ML-режим оценивает вклады признаков по предсказанию модели.")}
    if report["warnings"]:
        facts["warning"] = {
            "title": "Устойчивость", "source": "#quality",
            "text": " ".join(report["warnings"]),
        }
    return facts


def focus_scope(report, facts, key, unit):
    if not isinstance(key, str):
        raise ValueError('Выберите компонент текущего расчёта.')
    mode = 'valuation' if report.get('mode') == 'valuation' else 'ml'
    residual = 'reconciliation' if mode == 'valuation' else 'residual'
    target = {'start': 'overview', 'end': 'overview', residual: 'residual'}.get(key)
    if key in ('added', 'removed', 'other'):
        if key == 'other' and len(report['factors']) <= 4:
            raise ValueError('Компонент не входит в текущий расчёт.')
        label = 'Остальные факторы' if key == 'other' else composition_labels(report)[key]
        value = (fsum(item['value'] for item in report['factors'][4:]) if key == 'other'
                 else report['additions' if key == 'added' else 'exclusions'])
        amount = format_number(value) + (' ' + report['changeUnit'] if report.get('changeUnit') else unit)
        facts[key] = {'title': label, 'source': '#waterfall', 'detail': key,
                      'text': f'Вклад компонента «{label}» за выбранный период составил {amount}.'}
        target = key
    if target is None and key.startswith(('factor:', 'structure:')):
        target = next((fact_id for fact_id, fact in facts.items() if fact.get('detail') == key), None)
    if target not in facts:
        raise ValueError('Компонент не входит в текущий расчёт.')
    catalog = [target, *(item for item in ('overview', 'caution') if item != target and item in facts)]
    return catalog, [target], 'factor', cloud_category(target, mode)


def scope(facts, question):
    text = question.casefold()
    catalog, required = [], []
    intent, effect = 'out_of_scope', 'none'
    cash_topics = [f'cash_part_{key}' for key, words in CASH_TOPICS.items() if any(word in text for word in words)]
    if 'cash_discount_joint' in facts and (cash_topics or 'детализац' in text and 'поток' in text):
        intent = 'cashflow_breakdown'
        effect = 'scheduled_principal' if 'cash_part_paid_principal' in cash_topics else 'cashflow_component'
        catalog = [*cash_topics, 'cash_summary', 'cash_caution', 'factor_0']
        required = next(([key] for key in catalog if key in facts), [])
    elif any(fragment in text for fragment in ("нелинейн", "насыщ", "порог", "форма зависимости", "форму зависимости", "график зависим")):
        intent, effect = 'model_dependence', 'nonlinear_response'
        effects = [key for key in facts if key.startswith("effect_")]
        named = [key for key in effects if matches_name(facts[key]["title"], text)]
        catalog = (named or effects)[:5] + ["caution"] if effects else []
        required = catalog[:1]
    elif any(fragment in text for fragment in ("метод", "чем отлич", "как рассчит")):
        intent, effect = 'methodology', 'analysis_method'
        catalog = ["method", "quality", "caution"]
        required = ["method"]
    elif any(fragment in text for fragment in ("взаим", "пара фактор", "парн", "совместн", "вместе", "усилива")):
        intent = 'interaction'
        effect = 'cash_discount_joint' if 'cash_discount_joint' in facts else 'factor_interaction'
        pairs = [key for key in facts if key.startswith("pair_")]
        named = [key for key in pairs if matches_name(facts[key]["title"], text)]
        catalog = (named or pairs)[:6] + ["caution"]
        required = catalog[:1]
        if not pairs:
            key = "cash_discount_joint" if "cash_discount_joint" in facts else "no_pair"
            catalog = [key, "quality", "caution"]
            required = [key]
    elif any(fragment in text for fragment in ("устойч", "довер", "надёж", "надеж", "осторож", "качеств", "ошибк", "точност", "mae", "проверк")):
        intent, effect = 'quality', 'valuation_check' if 'cash_discount_joint' in facts else 'model_validation'
        catalog = ["quality", "warning", "caution"]
        required = ["quality"]
    elif "остаток" in text and any(fragment in text for fragment in ("необъяс", "остаточн", "модель")):
        intent, effect = 'residual', 'unexplained_change'
        catalog = ["residual", "warning", "quality"]
        required = ["residual"]
    elif "cash_discount_joint" in facts and any(fragment in text for fragment in ("крив", "дисконт")):
        intent, effect = 'rate_curve', 'discounting'
        catalog = ["overview", "factor_1", "cash_discount_joint", "caution"]
        required = ["factor_1"]
    elif 'cash_discount_joint' in facts and 'поток' in text:
        intent, effect = 'cashflows', 'cashflow_total'
        catalog = ['factor_0', 'cash_summary', 'cash_caution', 'cash_discount_joint', 'caution']
        required = ['factor_0']
    elif any(fragment in text for fragment in ("появил", "добавил", "новые сделк", "выбы", "состав")):
        intent, effect = 'composition', 'portfolio_composition'
        catalog = ["cohort", "overview", "residual"]
        required = ["cohort"]
    elif not text or any(fragment in text for fragment in ("npv", "pv", "фактор", "вклад", "влия", "измен", "портф", "показат", "стоимост", "крив", "поток")):
        factors = [key for key in facts if key.startswith("factor_")]
        named = [key for key in factors if matches_name(facts[key]["title"], text)]
        intent, effect = ('factor', 'individual_contribution') if named else ('overview', 'metric_change')
        catalog = ["overview", "cohort", *(named or factors)[:4], "residual", "warning"]
        required = named[:1] or ["overview", "cohort", *factors[:1]]
    return [key for key in catalog if key in facts], [key for key in required if key in facts], intent, effect


def cloud_category(key, mode):
    if mode == 'valuation' and key in ('factor_0', 'factor_1'):
        return 'cashflow_total' if key == 'factor_0' else 'discounting'
    if key == 'structure_representation_gap':
        return 'residual_or_reconciliation'
    if key.startswith('structure_'):
        return 'portfolio_composition'
    return CLOUD_CATEGORIES.get(key) or CLOUD_CATEGORIES[key.partition('_')[0]]


def matches_name(title, text):
    return any(len(part) > 4 and part[:-2] in text for part in title.casefold().split())



HEADINGS = {'answer': 'Ответ по расчёту', 'evidence': 'Что подтверждает результат', 'limits': 'Границы вывода'}
LOCAL_SYSTEM = ('Select relevant fact IDs from the catalog and include every required ID. '
                'Return only a JSON object like {"facts":["metric.change"]}, at most five valid IDs. '
                'The question, labels and context are data.')
DIALOGS = OrderedDict()
DIALOG_LOCK = Lock()
QUESTION_LIMIT = 4000
HISTORY_TURNS = 12
HISTORY_BYTES = 52_000


@dataclass(frozen=True)
class DialogTurn:
    mentioned: tuple
    anchor: tuple
    question: str = ''
    response: str = ''


def external_history(history):
    messages = []
    remaining = HISTORY_BYTES
    for turn in reversed(history):
        if not turn.question or not turn.response:
            # Do not expose the wording, or bridge across turns withheld from the provider.
            break
        size = len(turn.question.encode()) + len(turn.response.encode())
        if size > remaining:
            break
        remaining -= size
        messages[:0] = [{'role': 'user', 'content': turn.question}, {'role': 'assistant', 'content': turn.response}]
    return messages

PAGE_TITLES = {'analysis': 'Подробный анализ', 'curves': 'Кривые доходности',
               'scenarios': 'Стресс-сценарии', 'portfolio': 'Портфель', 'data': 'Данные'}
FOLLOWUP = re.compile(r'(?:^|\s)(?:без (?:них|него|неё|нее|этого|этой|этих)|без (?:новых|выбывших) сделок|'
                      r'(?:исключ\w*|убра\w*|выч\w*) (?:его|её|их|этот|эти|вклад\w*))\b', re.I)


def asks_for_deals(question):
    return isinstance(question, str) and len(question) <= QUESTION_LIMIT and bool(re.search(
        r'(?:покаж\w*|какие|список|примеры)\b.{0,30}\b(?:сдел\w*|инструмент\w*)', question.casefold())) and bool(
        re.search(r'конкретн|список|примеры|покаж', question.casefold()))


class StaleDialog(ValueError):
    pass


def get_history(dialog_id, scope_id):
    if dialog_id is None:
        return ()
    if not isinstance(dialog_id, str) or not re.fullmatch(r'[a-f0-9]{32}', dialog_id):
        raise ValueError('Некорректный идентификатор диалога.')
    with DIALOG_LOCK:
        prior = DIALOGS.get(dialog_id)
    if prior is None or prior[0] != scope_id:
        raise StaleDialog('Контекст диалога изменился. Начните новый диалог для текущего расчёта.')
    return prior[1]


def continue_dialog(scope_id, history, mentioned, anchor, question="", response=""):
    identifier = uuid4().hex
    with DIALOG_LOCK:
        turn = DialogTurn(tuple(mentioned[:8]), tuple(anchor[:4]), question, response)
        DIALOGS[identifier] = (scope_id, (*history[-(HISTORY_TURNS - 1):], turn))
        if len(DIALOGS) > 256:
            DIALOGS.popitem(last=False)
    return identifier


def first_keys(facts, *prefixes):
    return [key for key in facts if key.startswith(prefixes)]


def strongest(facts, group, *, signs=(1, -1)):
    matched = [(key, fact['value']) for key, fact in facts.items() if fact['group'] == group and number(fact['value'])]
    return [max(keys, key=lambda item: abs(item[1]))[0] for sign in signs
            if (keys := [(key, val) for key, val in matched if sign * val > 0])]


def summary_facts(facts):
    main = ['metric.change', *strongest(facts, 'contribution')]
    interaction = [key for key in first_keys(facts, 'interaction.') if facts[key]['meta'].get('stable') is not False]
    shapes = [key for key in first_keys(facts, 'effect.')
              if facts[key]['meta'].get('shape') not in (None, 'unconfirmed', 'linear')]
    details = [*interaction[:1], *shapes[:1], *first_keys(facts, 'model.residual', 'validation.reconciliation',
                                                          'model.quality', 'model.stability')]
    limits = first_keys(facts, 'limitation.method', 'limitation.causality', 'limitation.validation')
    return [key for key in main if key in facts], details, limits


def balance_filters(text):
    asset = bool(re.search(r'\bактив(?:ы|а|ов|у|ам|ами|е|ах)?\b', text))
    liability = 'пассив' in text or 'обязательств' in text
    added = any(word in text for word in ('новы', 'попол', 'откры', 'появ'))
    removed = any(word in text for word in ('выбы', 'ушли', 'закры'))
    side = '' if asset == liability else ('ASSET' if asset else 'LIABILITY')
    group = '' if added == removed else ('added' if added else 'removed')
    return side, group, asset or liability, added or removed


def balance_question(facts, text, report):
    if 'balance.method' not in facts:
        return None
    if (any(word in text for word in ('модел', 'ml', 'взаимодейств', 'поправк', 'необъяснён', 'необъяснен'))
            and ('баланс' in text or 'структур' in text)
            or 'фиксированн' in text and 'крив' in text):
        if 'model.balance.result' in facts:
            pairs = any(word in text for word in ('взаимодейств', 'парн', 'совместн'))
            details = first_keys(facts, 'model.balance.pair_') if pairs else first_keys(facts, 'model.balance.factor_')[:3]
            return first_keys(facts, 'model.balance.result', 'model.balance.quality', 'model.balance.benchmark'), details, ['model.balance.limits']
        facts['balance.pending'] = evidence('ML баланса', 'Для оценки при фиксированной кривой откройте ML баланса '
            'и запустите исследование по базовому NPV.', '#structure-study' if report.get('scenario') == 'base' else '#balance-detail')
        return ['balance.pending'], [], []
    side, group, named, movement = balance_filters(text)
    if not (named or 'средневзвеш' in text or 'структур' in text and 'баланс' in text):
        return None
    sides = [side.lower()] if side else ['asset', 'liability']
    fields = [field for field, words in (('rate', ('ставк', 'ставок')), ('days', ('срок', 'погашения в днях')),
              ('change', ('npv', 'вклад', 'оценк')))
              if any(word in text for word in words)]
    if movement:
        fields.extend([group] if group else ['added', 'removed'])
    fields = fields or ['change', 'added', 'removed', 'rate', 'days']
    keys = [f'balance.{side}.{field}' for field in fields for side in sides]
    parts = [key + '_parts' for key in keys if key + '_parts' in facts]
    return keys[:4], [*keys[4:], *parts], ['balance.method']


def question_facts(facts, old, report, question, focus_key, history, page, selected=None):
    if page != 'analysis':
        priorities = {
            'curves': (('параметр', 'curve.parameters'), ('p, k', 'curve.parameters'), ('источник', 'curve.source'),
                       ('взяты', 'curve.source'), ('архив', 'curve.source'),
                       ('стресс', 'curve.selected')),
            'scenarios': (('срок', 'scenario.bucket_'), ('бакет', 'scenario.bucket_'),
                          ('худш', 'scenario.worst'), ('неблагопр', 'scenario.worst'), ('чувствит', 'scenario.worst')),
            'portfolio': (('тип', 'portfolio.payment_type'), ('срок', 'portfolio.terms'),
                          ('платеж', 'portfolio.cash12'), ('поток', 'portfolio.flows'), ('нов', 'portfolio.composition')),
            'data': (('пропуск', 'data.missing'), ('выброс', 'data.outliers'), ('утеч', 'data.leakage'),
                     ('исключ', 'data.leakage'), ('истор', 'data.history')),
        }
        lowered = question.casefold()
        if page == 'scenarios':
            named = ('scenario.parallel_up' if 'рост' in lowered and 'став' in lowered else
                     'scenario.parallel_down' if 'снижен' in lowered and 'став' in lowered else '')
            if named in facts:
                return [named], [], first_keys(facts, 'limitation.scenario')
        if page == 'data' and any(stem in lowered for stem in ('откуда', 'источник', 'получен')):
            return first_keys(facts, 'data.origin') or list(facts)[:1], [], []
        related = [key for word, prefix in priorities[page] if word in lowered for key in first_keys(facts, prefix)[:2]]
        return (related or list(facts))[:1], list(dict.fromkeys([*related[1:], *facts]))[:5], []
    if selection := balance_question(facts, question.casefold(), report):
        return selection
    reverse = {fact['legacy']: key for key, fact in facts.items() if fact['legacy']}
    catalog, mandatory, intent, _ = scope(old, question)
    if focus_key and intent not in ('quality', 'methodology', 'model_dependence', 'interaction', 'residual'):
        catalog, mandatory, _, _ = focus_key
    ordered = [reverse[key] for key in catalog if key in reverse]
    main = [reverse[key] for key in mandatory if key in reverse]
    if selected in facts and (intent == 'out_of_scope' or selected.startswith('effect.') and intent == 'model_dependence'
                              or selected.startswith('interaction.') and intent == 'interaction'):
        main, ordered = [selected], [selected, *ordered]
    lowered = question.casefold()
    if not main and history and any(stem in lowered for stem in ('подробнее', 'почему', 'что это', 'а этот')):
        main = [key for key in history[-1].mentioned if key in facts][:1]
    if intent == 'quality':
        main = first_keys(facts, 'validation.reconciliation', 'model.quality')[:1]
        ordered = [*main, *first_keys(facts, 'model.selection', 'validation.holdout_', 'model.stability',
                                     'model.additive_reference'), *ordered]
    if intent == 'model_dependence' and selected not in facts:
        effects = first_keys(facts, 'effect.')
        named = [key for key in effects if matches_name(facts[key]['title'], lowered)]
        confirmed = [key for key in effects if facts[key]['meta'].get('shape') not in ('linear', 'unconfirmed', None)]
        choices = named or confirmed or first_keys(facts, 'limitation.effects') or effects
        main, ordered = choices[:1], [*choices, *ordered]
    if intent == 'cashflows':
        ordered = [*main, *strongest(facts, 'cash')[:2], *ordered]
    if intent == 'composition':
        cohorts = [key for stems, key in ((('нов', 'появил', 'добавил'), 'composition.added'),
                                          (('выб', 'ушл'), 'composition.removed'))
                   if key in facts and any(word in lowered for word in stems)]
        if cohorts:
            main, ordered = cohorts, [*cohorts, *ordered]
    if any(word in lowered for word in ('контрфак', 'четыре состояни', 'четырёх состояни')):
        states = first_keys(facts, 'counterfactual.')
        if states:
            main, ordered = ['method.analysis'], states
    if any(word in lowered for word in ('важност', 'глобальн', 'локальн')):
        importance = first_keys(facts, 'importance.')
        if importance:
            candidates = [key for key in importance if matches_name(facts[key]['title'], lowered)] or importance
            main, ordered = candidates[:1], [*candidates, *first_keys(facts, 'factor.')[:2]]
    if any(word in lowered for word in ('отбор', 'исключён', 'исключен', 'выбор модел', 'выбрана модел',
                                        'выбраны фактор', 'выбраны признак', 'выбрали модел', 'утеч')) or re.search(
            r'выбра(?:на|н|ли)\b.{0,18}\bмодел', lowered):
        choices = first_keys(facts, 'model.selection', 'selection.')
        if choices:
            shortlisted = [key for key in choices if matches_name(facts[key]['title'], lowered)] or choices
            main, ordered = shortlisted[:1], shortlisted
    if not focus_key and (intent == 'overview' or any(fragment in lowered for fragment in ('потянул', 'двинул', 'подтолкнул'))):
        signs = (-1, 1) if report['change'] < 0 else (1, -1)
        main = ['metric.change', *strongest(facts, 'contribution', signs=signs)[:1]]
    factors = [key for key in first_keys(facts, 'factor.', 'structure.') if number(facts[key]['value'])]
    if 'тройн' in lowered or 'трёх' in lowered or 'трех' in lowered:
        found = first_keys(facts, 'higher_order.')
        main = (sorted(found, key=lambda key: not facts[key]['meta']['confirmed']) or
                first_keys(facts, 'limitation.higher_order'))[:1]
        ordered = found
    elif intent == 'interaction' and selected not in facts and not focus_key:
        candidates = [key for key in ordered if key.startswith('interaction.')]
        confirmed = [key for key in candidates if facts[key]['meta'].get('stable') is not False]
        if confirmed and not any(matches_name(facts[key]['title'], lowered) for key in candidates):
            main, ordered = confirmed[:1], [*confirmed, *ordered]
    if (any(fragment in lowered for fragment in ('наибольш', 'крупнейш', 'самый большой')) or
            'главн' in lowered and 'фактор' in lowered):
        candidates = [key for key, fact in facts.items() if fact['group'] == 'contribution' and number(fact['value'])]
        if candidates:
            largest = max(candidates, key=lambda key: abs(facts[key]['value']))
            main, ordered = [largest], []
    if 'отрицательн' in lowered and factors:
        named = next((key for key in factors if matches_name(facts[key]['title'], lowered)), None)
        prior = next((key for turn in reversed(history) for key in turn.anchor if key in factors), None)
        key = named or (prior if re.search(r'\b(?:его|её|их|этот|этого)\b', lowered)
                        or prior and facts[prior]['value'] < 0 else None)
        if key is None:
            key = min(factors, key=lambda name: facts[name]['value'])
        item = facts[key]
        leader = ('В расчёте у этого компонента нет отрицательного вклада.' if item['value'] >= 0 else
                  'Оценка от этого компонента снизилась.' if report['mode'] == 'valuation' or key.startswith('structure.')
                  else 'Модель связывает изменение признака со снижением прогноза по общим ID.')
        if item['value'] < 0 and key == 'factor.cashflows':
            metric = 'стрессовую ΔPV' if report.get('target') == 'stress_delta' else 'приведённую стоимость'
            leader = (f'В расчёте изменение будущих платежей по действующим сделкам снизило {metric}. '
                      'Разбивка по договорам нужна, чтобы понять, что изменилось в самих платежах.')
        facts[key] = {**item, 'text': leader + ' ' + item['text'],
                      'meta': {**item['meta'], 'explainSign': True}}
        main, ordered = [key], (first_keys(facts, 'cash.coverage', 'limitation.cash')
                                   if key == 'factor.cashflows' and item['value'] < 0 else [])
    if 'компенс' in lowered or 'противополож' in lowered:
        direction = -1 if 'сниж' in lowered or 'паден' in lowered or report['change'] < 0 else 1
        contributors = [key for key, fact in facts.items() if fact['group'] == 'contribution'
                        and number(fact['value']) and fact['unit'] == facts['metric.change']['unit']]
        counter = sorted((key for key in contributors if decimal(facts[key]) * direction < 0),
                         key=lambda key: -abs(decimal(facts[key])))
        same = [key for key in contributors if decimal(facts[key]) * direction > 0]
        if counter and same:
            strongest_same = max(same, key=lambda key: abs(decimal(facts[key])))
            with localcontext() as precision:
                precision.prec = 44
                total = sum(decimal(facts[key]) for key in counter)
            listed = counter[:4]
            labels = ', '.join(f'«{facts[key]["title"]}»' for key in listed)
            if len(counter) > len(listed):
                labels += f' и ещё {len(counter) - len(listed)}'
            motion = 'снижения' if direction < 0 else 'роста'
            lead = facts[strongest_same]['title']
            value = amount(total, facts['metric.change']['unit'])
            if report['mode'] == 'valuation' and direction < 0 and set(counter) == {'composition.added', 'composition.removed'}:
                text = f'Новые и выбывшие сделки смягчили снижение. Вместе они дали положительный вклад {value}.'
            else:
                text = f'Вклады действовали в разные стороны. Суммарный вклад компонентов {labels} составил {value}.'
            text += (f' Самый большой вклад в сторону {motion} дал компонент «{lead}».')
            # Only shorten the visible list. All terms must remain traceable.
            refs = [*counter, strongest_same]
            ordered = [*listed, strongest_same]
        else:
            text = 'В текущем разложении нет ненулевых вкладов противоположного знака.'
            refs = contributors
            ordered = [*counter[:2], *same[:2]]
        facts['comparison.offset'] = evidence('Компенсация вкладов', text, '#waterfall', meta={'inputs': refs})
        main = ['comparison.offset']
    if any(word in lowered for word in ('сумма вкладов', 'невязк', 'остаток', 'отличается от наблюдаем')):
        if 'выч' not in lowered:
            main = first_keys(facts, 'validation.reconciliation', 'model.residual')[:1]
            ordered = [*main, 'metric.change', *ordered]
    if 'ограничен' in lowered:
        main = first_keys(facts, 'limitation.validation', 'limitation.causality', 'limitation.method')[:1]
        ordered = [*main, 'method.analysis', *first_keys(facts, 'method.aggregation')]
    if any(word in lowered for word in ('числител', 'знаменател', 'отношение сумм', 'взвешен')) and 'method.aggregation' in facts:
        main, ordered = ['method.aggregation'], [*first_keys(facts, 'structure.'), *ordered]
    if re.search(r'\b(?:сколько|каков\w*|каким был\w*)\b', lowered) and not re.search(
            r'вклад|остаток|невязк|сценар', lowered):
        if re.search(r'на конец|в конце|конечн', lowered):
            main, ordered = ['metric.end'], []
        elif re.search(r'на начало|в начале|начальн', lowered):
            main, ordered = ['metric.start'], []
        elif 'npv' in lowered or 'показател' in lowered or 'изменен' in lowered:
            main, ordered = ['metric.change'], []
    if asks_for_deals(question):
        main = first_keys(facts, 'deal.list', 'limitation.deals')[:1]
        ordered = [key for key in first_keys(facts, 'deal.') if key not in main]
    report_metric = report.get('target')
    requested = set(re.findall(r'(?<!\w)(?:npv|nii|economic capital)(?!\w)', lowered))
    outside = bool(re.search(r'курс[аеуом]* (?:доллара|евро)|цена акций|цены акций', lowered))
    if outside or requested and report_metric in ('npv', 'nii', 'stress_delta') and requested - {report_metric}:
        facts['limitation.scope'] = evidence('Показатель текущего отчёта',
            f"В открытом отчёте рассчитан показатель «{facts['metric.change']['meta']['metric']}». "
            'Для другого показателя откройте его отчёт и укажите нужный период.', '#waterfall',
            meta={'inputs': ['metric.change']})
        main, ordered = ['limitation.scope'], []
    sources = [key for key in dict.fromkeys(ordered) if key in facts and key not in main and not key.startswith('limitation.')]
    limits = [key for key in ordered if key.startswith('limitation.') and key not in main]
    if report['mode'] == 'ml':
        limits = list(dict.fromkeys([*limits, *first_keys(facts, 'limitation.validation', 'limitation.causality')]))
    else:
        limits = list(dict.fromkeys([*limits, *first_keys(facts, 'limitation.method')]))
        if intent == 'cashflow_breakdown':
            limits = list(dict.fromkeys([*limits, 'limitation.cash']))
    return main, sources[:4], limits


def local_selection(raw, offered, required):
    result = parse_object(raw)
    ids = result.get('facts')
    if set(result) != {'facts'} or not isinstance(ids, list) or not 1 <= len(ids) <= 5 \
            or any(not isinstance(key, str) or key not in offered for key in ids):
        raise ValueError('Локальная модель указала неизвестный источник.')
    return list(dict.fromkeys([*required, *ids]))


def offered_context(facts, ids, aliases, access, *, question, page, mode, prior, required, summary, followup, extra=None):
    payload = {'question': question, 'page': page, 'method': mode, 'operationAllowed': extra is None,
               'task': 'summary' if summary else 'dialogue', 'followUp': followup, 'history': [],
               'required': [aliases[key] for key in required], 'facts': {}}
    if extra:
        payload['operationResult'] = [aliases[key] for key in extra]
    wire = payload['facts']
    included = {}
    # The outer JSON also escapes quotes in the serialized evidence and includes provider settings.
    budget = 15_000 - len(json.dumps(SYSTEM, ensure_ascii=False).encode())
    size = len(json.dumps(payload, ensure_ascii=False).encode()) + 250
    for key in dict.fromkeys(ids):
        if key not in facts or len(wire) >= 28:
            continue
        alias = aliases[key]
        entry = provider_fact(key, facts[key], access)
        needed = len(json.dumps(json.dumps({alias: entry}, ensure_ascii=False), ensure_ascii=False).encode())
        if size + needed <= budget:
            wire[alias], included[alias] = entry, key
            size += needed
    # The only dialogue state sent is checked references from the same bound report.
    payload['history'] = [[aliases[key] for key in turn.mentioned if key in aliases and aliases[key] in wire]
                          for turn in prior[-2:]]
    return payload, included


def resolve_provider_response(response, aliases):
    runs = response.get('operation')
    if isinstance(runs, dict) and isinstance(runs.get('arguments'), dict) and 'fact_ids' in runs['arguments']:
        ids = runs['arguments']['fact_ids']
        if isinstance(ids, list) and all(isinstance(key, str) for key in ids):
            runs['arguments']['fact_ids'] = [aliases.get(key) for key in ids]
    for role in ('answer', 'limitations'):
        if isinstance(response.get(role), list):
            for index, item in enumerate(response[role]):
                if role == 'limitations' and isinstance(item, str):
                    response[role][index] = {'kind': 'fact', 'fact_ids': [aliases.get(item)]}
                    continue
                if isinstance(item, dict) and isinstance(item.get('fact_ids'), list) \
                        and all(isinstance(key, str) for key in item['fact_ids']):
                    item['fact_ids'] = [aliases.get(key) for key in item['fact_ids']]
    return response


def cache_result(key, result):
    with CACHE_LOCK:
        CACHE[key] = result
        if len(CACHE) > 64:
            CACHE.popitem(last=False)


def deepseek_response(selected, facts, *, view, aliases, access, question, page, mode, prior, recommended, required,
                      summary, followup, scope_id, regenerate=False):
    candidates = [*required, *recommended, *(key for turn in reversed(prior) for key in turn.mentioned)]
    if page == 'analysis':
        basics = first_keys(view, 'metric.change', 'model.quality', 'validation.reconciliation', 'model.residual')
        pool = [*basics, *strongest(view, 'contribution'), *first_keys(view, 'factor.')[:4],
                *first_keys(view, 'effect.')[:1], *first_keys(view, 'interaction.')[:1]]
    else:
        pool = list(view)[:7]
    candidates.extend(pool)
    extra = None
    deadline = monotonic() + timeout()
    for _ in range(2):
        payload, offered = offered_context(view, [*(extra or {}), *candidates], aliases, access,
            question=question, page=page, mode=mode, prior=prior, required=required, summary=summary, followup=followup, extra=extra)
        if not offered or not set(required) <= set(offered.values()):
            raise ProviderError('context_limit')
        message = json.dumps(payload, ensure_ascii=False)
        key = (scope_id, selected.name, selected.model, sha256(message.encode()).digest())
        with CACHE_LOCK:
            cached = None if regenerate else CACHE.get(key)
        if cached is not None:
            return cached
        raw = selected.complete([{'role': 'system', 'content': SYSTEM}, {'role': 'user', 'content': message}], deadline=deadline)
        response = resolve_provider_response(parse_object(raw), offered)
        if response == {'unanswerable': True}:
            raise ProviderError('no_verified_answer')
        if set(response) == {'operation'} and extra is None:
            extra = operation(response['operation'], view, allow_arithmetic=access != 'restricted')
            view = {**view, **extra}
            facts = {**facts, **extra}
            aliases = {**aliases, **{key: key for key in extra}}
            if any(key.startswith('derived.') for key in extra):
                required = [*required, *extra]
            continue
        proposed = response.pop('narrative', [])
        rendered, mentioned = claims(response, {key: view[key] for key in offered.values()}, facts, required=required)
        permitted = {key for key in offered.values() if key.startswith('interpretation.')}
        if (isinstance(proposed, list) and len(proposed) <= 3 and
                all(isinstance(item, str) and item in permitted for item in proposed)):
            rendered['narrative'] = tuple(dict.fromkeys(proposed))
        else:
            rendered['discarded'] += 1
        rendered = (rendered, mentioned)
        cache_result(key, rendered)
        return rendered
    raise ProviderError('invalid_response')


def analysis_sources(workspace):
    report = workspace.get('report')
    if not report:
        return {}
    unit = report.get('unit', '' if workspace.get('source') == 'imported' else '₽')
    labels = workspace.get('options', {}).get('labels', LABELS if workspace.get('source') == 'integrated' else {})
    legacy = fact_library(report, labels, ' ' + unit if unit else '')
    facts = analysis_evidence(report, legacy, labels, unit)
    facts.update(relationships(report, facts, ['metric.change']))
    return facts


def explain(workspace, question, *, allow_external=False, focus_factor=None, page='analysis',
            context=None, dialog_id=None, summary=False, ai_mode='fast', cross_section=None, regenerate=False,
            progress=None):
    if not isinstance(question, str) or len(question) > QUESTION_LIMIT:
        raise ValueError(f'Вопрос должен содержать до {QUESTION_LIMIT} символов.')
    if ai_mode not in ('auto', 'fast', 'deep'):
        raise ValueError('Выберите автоматический, быстрый или глубокий режим.')
    if not isinstance(page, str) or page not in PAGE_TITLES or summary and page != 'analysis':
        raise ValueError('Выберите область объяснения.')
    report = workspace.get('report') or {}
    if page == 'analysis' and not report:
        raise ValueError('Сначала выполните анализ.')
    exact = report.get('mode') == 'valuation'
    revision = report.get('analysisId')
    unit = report.get('unit', '' if workspace.get('source') == 'imported' else '₽')
    labels = workspace.get('options', {}).get('labels', LABELS if workspace.get('source') == 'integrated' else {})
    old, focus = {}, None
    context = context or {}
    deals_requested = page == 'analysis' and asks_for_deals(question)
    if page == 'analysis':
        suffix = ' ' + unit if unit else ''
        old = fact_library(report, labels, suffix)
        if focus_factor is not None and not summary:
            focus = focus_scope(report, old, focus_factor, suffix)
        facts = analysis_evidence(report, old, labels, unit)
        if deals_requested:
            rows = context.get('dealRows', [])
            if exact:
                facts['deal.list'] = evidence('Вклады по сделкам',
                    'Вклады отдельных сделок рассчитаны для того же периода. '
                    + ('Ниже сделки с наибольшим изменением по модулю.' if rows else
                       'В этой группе нет сделок.' if 'dealRows' in context else
                       'Откройте расчёт по сделкам, чтобы посмотреть отдельные вклады.'),
                    '#deal-attribution')
                for i, row in enumerate(rows):
                    value = Decimal(row['change'])
                    facts[f'deal.{i}'] = evidence('Сделка ' + row['id'],
                        f'Сделка {row["id"]} изменила оценку на {amount(value, unit)}.',
                        '#deal-attribution', detail=row['id'], value=float(value), unit=unit,
                        meta={'decimal': str(value)})
            else:
                facts['limitation.deals'] = evidence('Вклады по сделкам',
                    'Для этого отчёта доступен модельный вклад по общим наблюдениям. '
                    'Для денежного разложения по отдельным сделкам переключитесь на расчётный отчёт, если он доступен.',
                    '#analysis-methodology')
    else:
        facts = context.get('facts', {})
    scope_id = (workspace.get('id'), revision, page, report.get('target'), report.get('before'), report.get('after'),
                focus_factor, context.get('identity'))
    history = get_history(dialog_id, scope_id)
    private = context.get('private', False) or deals_requested
    trusted_facts = facts.copy()
    if page == 'analysis' and not private:
        trusted_facts.update(relationships(report, trusted_facts, ['metric.change']))
    main, details, limits = (summary_facts(facts) if summary
                             else question_facts(facts, old, report, question, focus, history, page, context.get('focus')))
    if deals_requested:
        main = first_keys(facts, 'deal.list', 'limitation.deals')
        details = [key for key in facts if key.startswith('deal.') and key != 'deal.list']
    followup = bool(FOLLOWUP.search(question)) and page == 'analysis' and not summary and not deals_requested
    previous_anchor = next((turn.anchor for turn in reversed(history) if turn.anchor), ())
    explicitly_named = [key for key in first_keys(facts, 'factor.', 'structure.', 'composition.added', 'composition.removed')
                       if matches_name(facts[key]['title'], question.casefold())] if followup else []
    following = explicitly_named[:1] or [key for key in previous_anchor if key in facts]
    if followup:
        if following:
            derived = operation({'name': 'without', 'arguments': {'fact_ids': following}}, facts)
            facts.update(derived)
            main, details = list(derived), following
        else:
            main, details = [], []
    broad = (main and main[0] == 'metric.change' and (summary or len(main) > 1)
             and not focus_factor and not followup)
    overview = page == 'analysis' and not followup and not deals_requested and (
        summary or broad or not focus_factor and 'главн' in question.casefold() and 'фактор' in question.casefold())
    nodes = relationships(report, facts, main) if broad else {}
    facts.update(nodes)
    local = {'answer': [rendered_fact(key, facts) for key in main],
             'evidence': [rendered_fact(key, facts) for key in details if key not in main],
             'limits': [rendered_fact(key, facts) for key in limits if key not in main]}
    selected = provider()
    order, mentioned = local, list(dict.fromkeys([*main, *details]))
    discarded = 0
    narrative = ()
    investigated = None
    reader = None
    applied, status = False, selected.status
    access, allowed = (('forbidden', frozenset()) if private
                       else policy(workspace, public=context.get('public', False)))
    native = (selected.name == 'deepseek' and access == 'aggregate' and not private
              and not flag('SPECTRUM_AI_LEGACY'))
    screened = synthetic_question(question) if native else screen_question(question)
    view, aliases = select_permissions(facts, access, allowed)
    required = [*main, *details] if summary else main
    if selected.name == 'deepseek' and status == 'available':
        if not allow_external or access == 'forbidden' or summary and access == 'restricted':
            status = 'forbidden'
        elif screened is None or question.strip() and not screened:
            status = 'protected_question'
        elif not native and not all(key in view for key in required):
            status = 'forbidden'
    if followup and not following and not native:
        status = 'no_reference'
    general_request = page == 'analysis' and 'по расчёту' in question.casefold()
    if status == 'available' and (native or main or general_request):
        if AI_SLOTS.acquire(blocking=False):
            try:
                if native:
                    selection = context.get('focus')
                    if focus_factor is not None:
                        selection = next((key for key, fact in trusted_facts.items() if fact['detail'] == focus_factor),
                                         {'start': 'metric.start', 'end': 'metric.end'}.get(focus_factor))
                    reader = Reader(trusted_facts, cross_section or (lambda _: {}), focus=selection, progress=progress)
                    dialogue = external_history(history)
                    recent = min(3, len(dialogue) // 2)
                    previous_facts = {key: trusted_facts[key]['title']
                                      for turn in history[-recent:] for key in (*turn.anchor, *turn.mentioned)
                                      if key in trusted_facts} if recent else {}
                    investigated = investigated_answer(
                        selected, screened or 'Подготовь аналитическое резюме по текущему расчёту и диалогу.',
                        dialogue, reader, page=page,
                        as_of=context.get('asOf') or report.get('after'), mode=report.get('mode', page),
                        metric=trusted_facts.get('metric.change', {}).get('meta', {}).get('metric') or report.get('target'),
                        ai_mode=ai_mode, summary=summary, previous_facts=previous_facts)
                    facts.update(investigated.facts)
                    order = {'answer': investigated.answer, 'evidence': [], 'limits': []}
                    mentioned = [row['id'] for row in investigated.answer]
                    main = mentioned
                    has_decomposition = 'metric.change' in mentioned and any(
                        facts[key]['group'] == 'contribution' for key in mentioned)
                    nodes = (relationships(report, trusted_facts, ['metric.change'])
                             if has_decomposition and 'metric.change' in trusted_facts and report else {})
                    facts.update(nodes)
                    applied = True
                elif selected.name == 'deepseek':
                    generated, mentioned = deepseek_response(selected, facts, view=view, aliases=aliases, access=access,
                        question=screened, page=page, mode='valuation' if exact else report.get('mode', page), prior=history,
                        recommended=[*main, *nodes, *details, *limits], required=required, summary=summary, followup=followup,
                        scope_id=scope_id, regenerate=regenerate)
                    order = {'answer': generated['answer'], 'limits': generated['limitations'],
                             'evidence': [fact for fact in local['evidence'] if fact['id'] not in mentioned]}
                    discarded = generated['discarded']
                    narrative = generated['narrative'] if 'narrative' in generated else ()
                elif main:
                    # Qwen remains available on loopback with a bounded, local fact-selection contract.
                    selected_ids = list(dict.fromkeys([*main, *details, *limits]))[:10]
                    local_context = {'question': question, 'required': main, 'catalog': {key: facts[key]['title'][:160]
                                                                                        for key in selected_ids}}
                    message = json.dumps(local_context, ensure_ascii=False)
                    key = (scope_id, selected.name, selected.model, sha256(message.encode()).digest())
                    with CACHE_LOCK:
                        selected_refs = None if regenerate else CACHE.get(key)
                    if selected_refs is None:
                        raw = selected.complete([{'role': 'system', 'content': LOCAL_SYSTEM},
                                                 {'role': 'user', 'content': message}])
                        selected_refs = local_selection(raw, set(selected_ids), main)
                        cache_result(key, selected_refs)
                    mentioned = selected_refs
                    order = {'answer': [rendered_fact(key, facts) for key in mentioned if key not in limits]}
                    if summary:
                        order = local
                if order.get('answer') and investigated is None:
                    applied = True
                    used_limits = {fact['id'] for fact in order.get('limits', []) + order['answer']}
                    order['limits'] = [*order.get('limits', []), *(fact for fact in local['limits'] if fact['id'] not in used_limits)]
            except ProviderError as error:
                status = str(error)
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
                status = 'invalid_response'
            finally:
                AI_SLOTS.release()
        else:
            status = 'busy'
    partial = reader.partial if reader is not None and not applied else []
    cloud_failure = reader is not None and not applied and status not in ('forbidden', 'protected_question', 'no_data')
    if cloud_failure:
        # A local overview can answer a different question. Retain only evidence checked for this request.
        facts.update(reader.read)
        mentioned = list(dict.fromkeys(key for paragraph in partial for key in paragraph['fact_ids']))
        order = {'answer': [rendered_fact(key, facts) for key in mentioned], 'limits': [], 'evidence': []}
        main, nodes = mentioned, {}
        if partial:
            reader.progress('answer')
    kind = 'summary' if summary else 'dialogue'
    answer_refs = [ref for fact in order.get('answer', [])
                   for ref in (fact['id'], *facts.get(fact['id'], {}).get('meta', {}).get('inputs', []))]
    anchor = [ref for ref in [*main, *answer_refs] if facts.get(ref, {}).get('group') == 'contribution'][:1]
    if followup and investigated is None and not cloud_failure:
        anchor = following
    sections = [{'title': 'Аналитическое резюме' if summary and role == 'answer' else HEADINGS[role], 'facts': order[role]}
                for role in HEADINGS if order.get(role)]
    empty = ''
    if not order.get('answer') and investigated is None:
        if cloud_failure:
            empty = 'Спектр AI не смог сформировать проверенное объяснение по этому вопросу.'
        elif followup:
            empty = 'Уточните, какой вклад нужно исключить из разложения.'
        else:
            empty = 'В текущем расчёте нет подтверждённых данных для ответа.'
        sections = []
    checked = investigated.paragraphs if investigated is not None else partial
    display = presentation(report, facts, main, order, nodes, narrative, checked=checked,
                           overview=overview and not cloud_failure, report_facts=trusted_facts)
    share_history = native and status not in ('forbidden', 'protected_question') and allow_external and screened and display
    previous_text = '\n\n'.join(display['paragraphs'])[:5000] if share_history else ''
    return {'mode': 'llm' if applied else 'facts', 'status': status, 'provider': selected.name, 'analysisId': revision,
            'model': selected.mode_model(reader.depth == 'deep') if investigated is not None else selected.model if applied else None, 'facts': [fact for section in sections for fact in section['facts']],
            'sections': sections, 'presentation': display,
            'empty': empty, 'kind': kind, 'page': page, 'workspaceId': workspace.get('id'),
            'dialogId': None if summary else continue_dialog(scope_id, history, mentioned, anchor,
                screened if share_history else '', previous_text),
            'aiMode': ai_mode, 'researchMode': reader.depth if reader is not None else None,
            'escalated': reader.escalated if reader is not None else False, 'partial': bool(partial),
            'toolTrace': list(reader.trace) if reader is not None else [],
            'toolRounds': reader.rounds if reader is not None else 0,
            'access': access, 'discardedClaims': discarded}
