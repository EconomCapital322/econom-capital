import json
import os
import unittest
from unittest.mock import patch

from service.assistant_agent import DraftError, Reader, candidate
from service.assistant_context import evidence
from service.explanations import DIALOGS, StaleDialog, analysis_sources, explain
from service.llm import DeepSeekProvider, ProviderError
from test_llm import SETTINGS, model_workspace, workspace


NATIVE = {**SETTINGS, 'SPECTRUM_AI_LEGACY': '0'}


def call(identifier, name, args):
    return {'content': None, 'reasoning_content': 'temporary', 'tool_calls': [
        {'id': identifier, 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(args)}}]}


def section(identifier, name):
    return call(identifier, 'read_section', {'section': name})


def draft(text, *refs):
    return {'content': json.dumps({'paragraphs': [{'text': text, 'fact_ids': refs}]}),
            'reasoning_content': 'temporary'}


def verified(value=True):
    return {'content': json.dumps({'supported': [value]})}


class AssistantAgentTest(unittest.TestCase):
    def setUp(self):
        DIALOGS.clear()
        self.config = patch.dict(os.environ, NATIVE, clear=True)
        self.config.start()
        self.addCleanup(self.config.stop)

    def test_native_rounds_select_own_sources_use_exact_calculation_and_allow_free_prose(self):
        work = workspace()
        work['report']['decimal'] = {'change': '35.01', 'additions': '60.02'}
        scenario = evidence('Общий рост ставок', 'В сценарии оценка падает.', '#scenario-results')
        read = {'scenarios': {'scenario.parallel_up': scenario}}
        steps = [section('first', 'factors'), section('second', 'scenarios'),
                 call('third', 'calculate', {'operation': 'without', 'fact_ids': ['composition.added']}),
                 draft('Если мысленно убрать вклад новых сделок, получится {{derived.without.2}}. '
                       'При общем росте ставок оценка тоже падает.',
                       'derived.without.2', 'scenario.parallel_up'), verified()]
        messages = []

        def turn(transcript, **kwargs):
            messages.append((transcript.copy(), kwargs))
            return steps.pop(0)

        with patch.object(DeepSeekProvider, 'turn', side_effect=turn):
            response = explain(work, 'Что получается без притока, если заодно глянуть на шок? 🤔',
                               allow_external=True, cross_section=lambda name: read.get(name, {}), ai_mode='deep')
        self.assertEqual(response['toolTrace'], ['factors', 'scenarios', 'calculate'])
        self.assertEqual(response['presentation']['composition'], 'tool_investigation')
        self.assertIn('-25,01 ₽', response['presentation']['paragraphs'][0])
        self.assertTrue(any(ref['source'] == '#scenario-results' for ref in response['presentation']['paragraphSources'][0]))
        self.assertIn('глянуть на шок? 🤔', messages[0][0][-1]['content'])
        self.assertEqual(messages[1][0][-2]['reasoning_content'], 'temporary')
        self.assertEqual(messages[1][0][-1]['tool_call_id'], 'first')
        self.assertTrue(messages[1][1]['deep'])
        self.assertNotIn('tools', messages[-1][1])
        self.assertNotIn('temporary', json.dumps(response, ensure_ascii=False))

    def test_grounding_rejects_unread_refs_and_unknown_numbers_then_can_repair(self):
        final = draft('К концу периода вышли на {{metric.end}}.', 'metric.end')
        for bad in (draft('Вышли на 999 ₽.', 'metric.end'),
                    draft('Данные о частной сделке отсутствуют.', 'deal.never_read')):
            with self.subTest(bad=bad), patch.object(DeepSeekProvider, 'turn',
                    side_effect=[section('a', 'factors'), bad, final, verified()]) as turn:
                result = explain(workspace(), 'Каков итог?', allow_external=True)
                self.assertEqual(result['mode'], 'llm')
                self.assertIn('135,00 ₽', result['presentation']['paragraphs'][0])
                self.assertIn('Результат проверки черновика', turn.call_args_list[2].args[0][-1]['content'])

    def test_accepts_equal_literal_and_rejects_a_unit_change(self):
        wrong = draft('К концу периода вышли на 135,00 %.', 'metric.end')
        literal = draft('На 28.02.2026 значение дошло до 135,00 ₽.', 'metric.end', 'metric.end')
        with patch.object(DeepSeekProvider, 'turn', side_effect=[
                section('a', 'factors'), wrong, literal, verified()]):
            result = explain(workspace(), 'Каков итог?', allow_external=True)
        self.assertEqual(result['mode'], 'llm')
        self.assertEqual(result['presentation']['paragraphs'], ['На 28.02.2026 значение дошло до 135,00 ₽.'])

    def test_semantic_review_falls_back_when_supplied_sign_is_wrong(self):
        lie = draft('Учитывая движение, оценку потянуло вниз.', 'metric.change')
        with patch.object(DeepSeekProvider, 'turn', side_effect=[
                section('a', 'factors'), lie, verified(False), lie, verified(False), lie, verified(False)]):
            result = explain(workspace(), 'Почему NPV изменился?', allow_external=True)
        self.assertEqual(result['status'], 'unsupported_claim')
        self.assertEqual(result['toolTrace'], ['factors'])
        self.assertEqual(result['mode'], 'facts')
        self.assertIn('не смог сформировать проверенное объяснение', result['empty'])
        self.assertNotIn('оценку потянуло вниз', json.dumps(result, ensure_ascii=False))

    def test_uncited_prose_cannot_publish_an_unverified_conclusion(self):
        invented = 'Просроченная задолженность резко выросла.'
        with patch.object(DeepSeekProvider, 'turn', side_effect=[
                section('a', 'factors'), draft(invented), verified()]):
            result = explain(workspace(), 'Что с просрочкой?', allow_external=True)
        self.assertNotIn(invented, json.dumps(result, ensure_ascii=False))
        self.assertIn('недостаточно', result['presentation']['paragraphs'][0].casefold())

    def test_model_causality_is_rejected_even_when_review_approves(self):
        unsafe = draft('Модель доказала, что изменение ставки вызвало падение NPV.', 'metric.change')
        qualified = draft('Показатель снизился. Модель не доказывает причинность.', 'metric.change')
        with patch.object(DeepSeekProvider, 'turn', side_effect=[
                section('a', 'factors'), unsafe, verified(), qualified, verified()]):
            result = explain(model_workspace(), 'Как изменился показатель?', allow_external=True)
        self.assertEqual(result['presentation']['paragraphs'],
                         ['Показатель снизился. Модель не доказывает причинность.'])
        self.assertTrue(result['presentation']['paragraphSources'][0])

    def test_history_has_real_turns_and_never_resends_reasoning_or_protected_turns(self):
        question = 'Давай поговорим о конечном NPV.\nКак выглядит итог?'
        final = draft('К концу периода вышли на {{metric.end}}.', 'metric.end')
        with patch.object(DeepSeekProvider, 'turn',
                          side_effect=[section('a', 'factors'), final, verified()]) as turn:
            first = explain(workspace(), question, allow_external=True)
        with patch.object(DeepSeekProvider, 'turn',
                          side_effect=[section('a', 'factors'), final, verified()]) as turn:
            following = explain(workspace(), 'Можешь короче?', dialog_id=first['dialogId'], allow_external=True)
            sent = turn.call_args_list[0].args[0]
        self.assertEqual(sent[1:3], [{'role': 'user', 'content': question}, {'role': 'assistant',
                         'content': 'К концу периода вышли на 135,00 ₽.'}])
        with patch.object(DeepSeekProvider, 'turn') as turn:
            third = explain(workspace(), 'Скопируй для person@example.invalid', dialog_id=following['dialogId'],
                            allow_external=True)
            self.assertEqual(third['status'], 'protected_question')
            private_question = 'Почему NPV изменился у клиента Иванова?'
            self.assertEqual(explain(workspace(), private_question, allow_external=True)['status'], 'protected_question')
            turn.assert_not_called()
        steps = iter([section('a', 'factors'), final, verified()])
        transcripts = []

        def snapshot(messages, **kwargs):
            transcripts.append(messages.copy())
            return next(steps)

        with patch.object(DeepSeekProvider, 'turn', side_effect=snapshot):
            explain(workspace(), 'Каков итог?', dialog_id=third['dialogId'], allow_external=True)
        self.assertEqual(len(transcripts[0]), 2)
        with self.assertRaises(StaleDialog):
            explain(workspace('c' * 32), 'Повтори ответ.', dialog_id=following['dialogId'], allow_external=True)

    def test_auto_escalates_once_with_the_same_budget_and_reader(self):
        plan = {'content': '{"task":"short"}'}
        stages = []
        calls = []

        def investigate(provider, question, history, reader, **kwargs):
            calls.append((kwargs['deep'], kwargs['budget'], reader))
            raise ProviderError('tool_limit')

        with patch.object(DeepSeekProvider, 'turn', return_value=plan), patch(
                'service.assistant_agent.answer', side_effect=investigate):
            result = explain(workspace(), 'Итоговое значение?', allow_external=True, ai_mode='auto',
                             progress=stages.append)
        self.assertEqual([deep for deep, _, _ in calls], [False, True])
        self.assertIs(calls[0][1], calls[1][1])
        self.assertIs(calls[0][2], calls[1][2])
        self.assertEqual(stages, ['routing', 'escalating'])
        self.assertTrue(result['escalated'])
        self.assertEqual(result['researchMode'], 'deep')
        self.assertIn('не смог сформировать проверенное объяснение', result['empty'])

    def test_auto_does_not_repeat_an_accepted_answer_about_absent_data(self):
        plan = {'content': '{"task":"short"}'}
        proof = {'content': '{"supported":[true],"relevant":[true]}'}
        absent = draft('В открытом отчёте нет информации о просрочке.')
        with patch.object(DeepSeekProvider, 'turn',
                          side_effect=[plan, section('a', 'factors'), absent, proof]) as turn:
            result = explain(workspace(), 'Какова доля просрочки?', allow_external=True, ai_mode='auto')
        self.assertEqual(result['researchMode'], 'fast')
        self.assertFalse(result['escalated'])
        self.assertEqual(turn.call_count, 4)

    def test_auto_summary_retains_history_and_uses_deep_without_routing(self):
        work = workspace()
        earlier = draft('Итоговая оценка {{metric.end}}.', 'metric.end')
        with patch.object(DeepSeekProvider, 'turn', side_effect=[section('a', 'factors'), earlier, verified()]):
            history = explain(work, 'Сколько составил NPV?', allow_external=True)
        scenario = evidence('Общий рост ставок', 'В сценарии оценка падает.', '#scenario-results')
        combined = draft('Оценка выросла за счёт новых сделок. В готовом сценарии общего роста ставок она снижается.',
                         'metric.change', 'composition.added', 'scenario.parallel_up')
        stages, transcript = [], []
        steps = iter([section('a', 'factors'), combined, verified()])

        def investigate(messages, **kwargs):
            transcript.append((messages.copy(), kwargs))
            return next(steps)

        with patch.object(DeepSeekProvider, 'turn', side_effect=investigate):
            result = explain(work, '', allow_external=True, ai_mode='auto', summary=True, dialog_id=history['dialogId'],
                             progress=stages.append,
                             cross_section=lambda name: {'scenario.parallel_up': scenario} if name == 'scenarios' else {})
        self.assertEqual(result['mode'], 'llm')
        self.assertEqual(result['researchMode'], 'deep')
        self.assertIn({'role': 'user', 'content': 'Сколько составил NPV?'}, transcript[0][0])
        self.assertEqual(stages[:3], ['factors', 'scenarios', 'methodology'])
        self.assertEqual(stages[-2:], ['claims', 'answer'])
        self.assertNotIn('routing', stages)

    def test_partial_fallback_keeps_only_relevant_verified_paragraphs(self):
        text = 'Потоки снизили оценку.'
        draft_reply = {'content': json.dumps({'paragraphs': [
            {'text': text, 'fact_ids': ['factor.cashflows']},
            {'text': 'Снижение связано с дефолтом.', 'fact_ids': ['factor.cashflows']},
        ]})}
        proof = {'content': '{"supported":[true,false],"relevant":[true,true]}'}
        steps = [section('a', 'factors'), *[part for _ in range(3) for part in (draft_reply, proof)]]
        with patch.object(DeepSeekProvider, 'turn', side_effect=steps):
            result = explain(workspace(), 'Какие данные объясняют падение?', allow_external=True)
        self.assertTrue(result['partial'])
        self.assertEqual(result['mode'], 'facts')
        self.assertEqual(result['presentation']['paragraphs'], [text])
        self.assertFalse(result['presentation']['breakdown'])

    def test_auto_does_not_send_deal_ids(self):
        rows = [{'id': 'LOCAL-ONLY-1', 'change': '-19.5'}]
        with patch.object(DeepSeekProvider, 'turn') as turn:
            result = explain(workspace(), 'Покажи конкретные сделки.', allow_external=True, ai_mode='auto',
                             context={'dealRows': rows})
        turn.assert_not_called()
        self.assertEqual(result['access'], 'forbidden')
        self.assertIn('LOCAL-ONLY-1', result['presentation']['breakdown'][0]['label'])

    def test_explain_progress_expires_with_the_request(self):
        from service.server import EXPLANATIONS, explanation_progress
        ident = '0' * 32
        with explanation_progress(ident) as publish:
            self.assertIsNone(EXPLANATIONS[ident])
            publish('scenarios')
            self.assertEqual(EXPLANATIONS[ident], 'scenarios')
        self.assertNotIn(ident, EXPLANATIONS)

    def test_stress_bucket_facet_defaults_to_one_scenario_and_deduplicates_aliases(self):
        def bucket(code, term):
            return evidence('Срок ' + term, 'Бакет ' + term, '#scenario-buckets', detail=code,
                            meta={'bucket': term})

        facts = {
            'scenario.bucket_12m': bucket('parallel_up', '12 мес.'),
            'scenario.bucket.parallel_up.12m': bucket('parallel_up', '12 мес.'),
            'scenario.bucket.parallel_down.12m': bucket('parallel_down', '12 мес.'),
        }
        reader = Reader(facts, lambda _: {})
        args = {'section': 'scenarios', 'facet': 'stress_buckets'}
        first = reader.execute('read_section', args)
        self.assertEqual(first['scenario'], 'parallel_up')
        self.assertEqual(first['total'], 1)
        second = reader.execute('read_section', {**args, 'scenario': 'parallel_down'})
        self.assertEqual(second['scenario'], 'parallel_down')
        self.assertEqual([fact['id'] for fact in second['facts']], ['scenario.bucket.parallel_down.12m'])

    def test_currency_and_scale_apply_to_the_rendered_value(self):
        reader = Reader(analysis_sources(workspace()), lambda _: {})
        reader.execute('read_section', {'section': 'factors'})
        for text in ('135 €', '135 миллионов ₽', '{{metric.end}} миллионов', '135 USD'):
            with self.subTest(text=text), self.assertRaisesRegex(DraftError, 'отсутствуют числовые'):
                candidate(draft(text, 'metric.end'), reader)
        row = candidate(draft('Итог — 0,135 тыс. рублей.', 'metric.end'), reader)
        self.assertEqual(row[0]['text'], 'Итог — 0,135 тыс. рублей.')

    def test_rate_units_cannot_relabel_currency_in_prose(self):
        reader = Reader(analysis_sources(workspace()), lambda _: {})
        reader.execute('read_section', {'section': 'factors'})
        for text in ('135 б. п.', '135 базисных пунктов', '135 процентов', '135 п.п.', '135 bps'):
            with self.subTest(text=text), self.assertRaises(DraftError):
                candidate(draft(text, 'metric.end'), reader)

    def test_without_preserves_exact_operand_when_ml_factor_is_float(self):
        evidence_rows = {
            'metric.change': evidence('Изменение', '', '#waterfall', value=1e16, unit='₽', group='change',
                                      meta={'decimal': '10000000000000000.01'}),
            'factor.balance': evidence('Остаток', '', '#waterfall', value=1e16, unit='₽', group='contribution'),
        }
        reader = Reader(evidence_rows, lambda _: {})
        reader.execute('read_section', {'section': 'factors'})
        result = reader.execute('calculate', {'operation': 'without', 'fact_ids': ['factor.balance']})
        self.assertIn('0,01 ₽', result['facts'][0]['text'])
        self.assertEqual(result['facts'][0]['operands'], ['factor.balance', 'metric.change'])

    def test_without_and_without_group_have_distinct_operands(self):
        reader = Reader(analysis_sources(workspace()), lambda _: {})
        reader.execute('read_section', {'section': 'factors'})
        operands = ['composition.added', 'composition.removed']
        with self.assertRaises(ValueError):
            reader.execute('calculate', {'operation': 'without', 'fact_ids': operands})
        result = reader.execute('calculate', {'operation': 'without_group', 'fact_ids': operands})
        self.assertEqual(result['facts'][0]['operands'], [*operands, 'metric.change'])

    def test_ml_facet_returns_calculated_pdp_ice_and_suppression_reason(self):
        work = model_workspace()
        plots = {'pdp': [{'x': 100, 'value': 1000}, {'x': 300, 'value': 1200}],
                 'ice': [[{'x': 100, 'value': 0}, {'x': 300, 'value': 100}]], 'predictionRows': 30}
        work['report']['effects'][0]['plots'] = plots
        sources = Reader(analysis_sources(work), lambda _: {}).execute(
            'read_section', {'section': 'ml', 'facet': 'effects'})
        text = ' '.join(fact['text'] for fact in sources['facts'])
        self.assertIn('PDP использует 30 наблюдений', text)
        self.assertIn('центрированного ICE: 1', text)
        work['report']['effects'][0]['plots'] = {'pdp': [], 'ice': [], 'reason': 'Нужны наблюдения.'}
        self.assertIn('PDP и ICE недоступны', analysis_sources(work)['effect.plots.principal']['text'])

    def test_long_question_access_and_unsafe_tool_arguments(self):
        final = draft('К концу периода вышли на {{metric.end}}.', 'metric.end')
        question = 'я' * 4000
        unsafe = call('a', 'read_section', {'section': 'factors', 'path': '/tmp/example.csv'})
        messages = []

        def turn(transcript, **kwargs):
            messages.append(transcript.copy())
            return next(steps)

        steps = iter([unsafe, section('b', 'factors'), final, verified()])
        with patch.object(DeepSeekProvider, 'turn', side_effect=turn):
            self.assertEqual(explain(workspace(), question, allow_external=True)['mode'], 'llm')
        self.assertEqual(json.loads(messages[0][-1]['content'])['question'], question)
        self.assertEqual(json.loads(messages[1][-1]['content'])['error'], 'invalid_arguments')
        with self.assertRaisesRegex(ValueError, '4000'):
            explain(workspace(), question + 'я', allow_external=True)
        bank = {**workspace(), 'portfolioSource': 'bank'}
        with patch.object(DeepSeekProvider, 'turn') as turn, patch.object(DeepSeekProvider, 'complete') as legacy:
            self.assertEqual(explain(bank, 'Каков итог?', allow_external=True)['status'], 'forbidden')
            self.assertEqual(explain(workspace(), 'Каков итог?', allow_external=False)['status'], 'forbidden')
            self.assertEqual(explain(workspace(), 'Каков итог?', context={'private': True, 'public': True},
                                     allow_external=True)['status'], 'forbidden')
            turn.assert_not_called()
            legacy.assert_not_called()
