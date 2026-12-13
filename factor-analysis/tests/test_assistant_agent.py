import json
import os
import unittest
from unittest.mock import patch

from service.assistant_context import evidence
from service.explanations import DIALOGS, StaleDialog, explain
from service.llm import DeepSeekProvider
from test_llm import SETTINGS, workspace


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
        literal = draft('На 28.02.2026 значение дошло до 135,00 ₽.', 'metric.end')
        with patch.object(DeepSeekProvider, 'turn', side_effect=[
                section('a', 'factors'), wrong, literal, verified()]):
            result = explain(workspace(), 'Каков итог?', allow_external=True)
        self.assertEqual(result['mode'], 'llm')
        self.assertEqual(result['presentation']['paragraphs'], ['На 28.02.2026 значение дошло до 135,00 ₽.'])

    def test_semantic_review_falls_back_when_supplied_sign_is_wrong(self):
        lie = draft('Учитывая движение, оценку потянуло вниз.', 'metric.change')
        with patch.object(DeepSeekProvider, 'turn', side_effect=[
                section('a', 'factors'), lie, verified(False), lie, verified(False)]):
            result = explain(workspace(), 'Почему NPV изменился?', allow_external=True)
        self.assertEqual(result['status'], 'unsupported_claim')
        self.assertEqual(result['mode'], 'facts')
        self.assertTrue(result['presentation']['breakdown'])
        self.assertNotIn('оценку потянуло вниз', json.dumps(result, ensure_ascii=False))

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
