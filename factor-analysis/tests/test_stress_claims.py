"""Regression cases for published stress explanations."""

import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from service.assistant_agent import Reader, ResearchBudget, candidate, reviewed
from service.assistant_claims import check_paragraph, valid_claim
from service.assistant_context import scenario_evidence
from service.integration import BUCKET_LABELS
from service.llm import DeepSeekProvider
from test_assistant_agent import draft

AUDIT = Path(__file__).resolve().parents[1] / 'docs' / 'ai-quality-audit'


class StressClaimsTest(TestCase):
    def test_published_v08_cannot_pass_on_review_boolean_alone(self):
        report = json.loads((AUDIT / 'ground-truth.json').read_text())
        period = report['falling']['periods'][-1]
        with (AUDIT / 'automatic-mode' / 'dialogs.jsonl').open() as stream:
            old = next(row for line in stream if (row := json.loads(line))['run'] == 'auto-final'
                       and row['case'] == 'V08')
        facts, _ = scenario_evidence(period, 'parallel_up')
        reader = Reader(facts, lambda _: {})
        reader.execute('read_section', {'section': 'scenarios', 'facet': 'stress_buckets'})
        reader.execute('read_section', {'section': 'scenarios', 'fact_ids': ['scenario.parallel_up']})
        rows = [draft(old['paragraphs'][0], 'scenario.parallel_up', 'scenario.bucket_1,5y',
                      'scenario.bucket_3y', 'scenario.bucket_9m'),
                draft(old['paragraphs'][1], 'scenario.bucket_2y', 'scenario.bucket_1y', 'scenario.bucket_6m')]
        paragraphs = [line for row in rows for line in candidate(row, reader)]
        review = {'content': '{"supported":[true,true],"relevant":[true,true]}'}
        with patch.object(DeepSeekProvider, 'turn', return_value=review):
            rejected = reviewed(DeepSeekProvider(), {'question': old['question']}, paragraphs, reader,
                                ResearchBudget('fast'), [], None)
        self.assertEqual(rejected, [1, 2])

    def test_published_claims_fail_even_if_semantic_verifier_approves_them(self):
        report = json.loads((AUDIT / 'ground-truth.json').read_text())
        period = report['falling']['periods'][-1]
        facts, _ = scenario_evidence(period, 'parallel_up')
        reader = Reader(facts, lambda _: {})
        payload = reader.execute('read_section', {'section': 'scenarios', 'facet': 'stress_buckets'})
        source = 'scenario.bucket_summary.parallel_up'
        self.assertIn('+51,54 ₽', payload['coverage']['parallel_up']['text'])
        self.assertEqual(len(facts[source]['meta']['distribution']['values']), 23)
        sample = (
            ('Все вклады отрицательны.', [{'op': 'sign', 'source': source, 'items': [],
                                           'sign': 'negative', 'quantifier': 'all'}]),
            ('Большинство бакетов показало отрицательный вклад.', [{'op': 'sign', 'source': source, 'items': [],
                                                                     'sign': 'negative', 'quantifier': 'most'}]),
            ('Ни один бакет не дал положительный вклад.', [{'op': 'sign', 'source': source, 'items': [],
                                                            'sign': 'positive', 'quantifier': 'none'}]),
            ('Основная масса приведённой стоимости сосредоточена на средних сроках.', [{'op': 'unsupported'}]),
            ('Денежные потоки сосредоточены в тех же бакетах, где ΔPV больше всего.', [{'op': 'unsupported'}]),
        )
        for phrase, claims in sample:
            with self.subTest(phrase=phrase):
                candidate_answer = candidate(draft(phrase, 'scenario.bucket_1,5y'), reader)
                reviewer_json = {'supported': [True], 'relevant': [True],
                                 'claims': [{**claim, 'quote': phrase, 'paragraph': 1} for claim in claims]}
                with patch.object(DeepSeekProvider, 'turn', return_value={'content': json.dumps(reviewer_json)}):
                    result = reviewed(DeepSeekProvider(), {}, candidate_answer, reader, ResearchBudget('fast'), [], None)
                self.assertEqual(result, [1])
                self.assertEqual(reader.partial, [])

    def test_server_checks_sign_rank_and_share_on_a_different_portfolio(self):
        # A separate portfolio, with a different leader and tied bucket values.
        values = {label: 0 for label in BUCKET_LABELS}
        values.update({'1d': 94.97, '6m': -210, '9m': 27, '2y': -86, '3y': -86})
        scopes = {'up': {'measure': 'stress_delta', 'complete': True, 'values': values}}
        tests = (
            ('sign', {'items': ['1d'], 'sign': 'positive', 'quantifier': 'all'}, True),
            ('sign', {'items': ['1d'], 'sign': 'negative', 'quantifier': 'all'}, False),
            ('sign', {'items': [], 'sign': 'negative', 'quantifier': 'not_all'}, True),
            ('sign', {'items': [], 'sign': 'zero', 'quantifier': 'most'}, True),
            ('sign', {'items': [], 'sign': 'positive', 'quantifier': 'none'}, False),
            ('rank', {'items': ['6m'], 'basis': 'absolute', 'extreme': 'max'}, True),
            ('rank', {'items': ['6m'], 'basis': 'signed', 'extreme': 'max'}, False),
            ('rank', {'items': ['6m'], 'basis': 'signed', 'extreme': 'min'}, True),
            ('rank', {'items': ['1d'], 'basis': 'absolute', 'extreme': 'max', 'offset': 1}, True),
            ('rank', {'items': ['1d'], 'basis': 'absolute', 'extreme': 'max', 'offset': 2}, False),
            ('count', {'items': [], 'sign': 'any', 'number': 23}, True),
            ('count', {'items': [], 'sign': 'positive', 'number': 2}, True),
            ('count', {'items': [], 'sign': 'positive', 'number': 3}, False),
            ('compare', {'items': ['2y', '3y'], 'basis': 'signed', 'relation': 'eq'}, True),
            ('compare', {'items': ['6m', '1d'], 'basis': 'signed', 'relation': 'gt'}, False),
            ('compare', {'items': ['6m', '1d'], 'basis': 'absolute', 'relation': 'gt'}, True),
            ('share', {'measure': 'stress_delta', 'items': ['6m', '2y'], 'basis': 'absolute', 'relation': 'gt', 'percent': 50}, True),
            ('share', {'measure': 'stress_delta', 'items': ['6m'], 'basis': 'absolute', 'relation': 'gt', 'percent': 50}, False),
            ('share', {'measure': 'stress_delta', 'items': ['6m'], 'basis': 'signed', 'relation': 'gt', 'percent': 50}, False),
        )
        for op, args, expected in tests:
            with self.subTest(op=op, args=args):
                self.assertEqual(expected, valid_claim({'op': op, 'quote': 'фрагмент', 'source': 'up', **args}, scopes))
        incomplete = {'up': {**scopes['up'], 'complete': False}}
        self.assertFalse(valid_claim({'op': 'sign', 'quote': 'фрагмент', 'source': 'up',
                                     'items': [], 'sign': 'negative', 'quantifier': 'all'}, incomplete))

    def test_valid_paraphrase_and_explicit_limit_can_pass_freely(self):
        scopes = {'up': {'measure': 'stress_delta', 'complete': True, 'values': {'1d': 51.54, '9m': -300}}}
        text = 'Не все вклады ушли в минус. По ним нельзя судить о концентрации базовой стоимости.'
        claims = [
            {'op': 'sign', 'quote': 'Не все вклады ушли в минус', 'source': 'up',
             'items': [], 'sign': 'negative', 'quantifier': 'not_all'},
            {'op': 'boundary', 'quote': 'нельзя судить о концентрации базовой стоимости', 'measure': 'base_pv'},
        ]
        self.assertTrue(check_paragraph(text, claims, scopes, bucket_context=True))
        self.assertFalse(check_paragraph(text, claims[:1], scopes, bucket_context=True))
        alleged_pv = {'op': 'share', 'quote': 'концентрация PV', 'source': 'base_pv',
                      'items': ['9m'], 'measure': 'base_pv', 'basis': 'absolute', 'relation': 'gt', 'percent': 50}
        self.assertFalse(check_paragraph('Это концентрация PV.', [alleged_pv], scopes, bucket_context=True))
        error = {**alleged_pv, 'source': 'up', 'measure': 'stress_delta',
                 'quote': 'концентрация базовой PV'}
        self.assertFalse(check_paragraph('Это концентрация базовой PV.', [error], scopes, bucket_context=True))
        error['quote'] = 'основная масса приведённой стоимости'
        self.assertFalse(check_paragraph('Здесь основная масса приведённой стоимости.', [error], scopes,
                                         bucket_context=True))

    def test_correct_v08_keeps_its_verified_paragraph(self):
        report = json.loads((AUDIT / 'ground-truth.json').read_text())
        facts, _ = scenario_evidence(report['falling']['periods'][-1], 'parallel_up')
        reader = Reader(facts, lambda _: {})
        reader.execute('read_section', {'section': 'scenarios', 'facet': 'stress_buckets'})
        source = 'scenario.bucket_summary.parallel_up'
        text = ('Наибольший вклад по модулю у срока 1,5 г. '
                'На сроке 1 дн. вклад, напротив, положительный: +51,54 ₽. '
                'Из этого нельзя заключить, какой срок несёт основную массу приведённой стоимости.')
        paragraphs = candidate(draft(text, 'scenario.bucket_1,5y', source), reader)
        claims = [
            {'paragraph': 1, 'quote': 'Наибольший вклад по модулю у срока 1,5 г.',
             'op': 'rank', 'source': source, 'items': ['1,5y'], 'basis': 'absolute', 'extreme': 'max'},
            {'paragraph': 1, 'quote': 'На сроке 1 дн. вклад, напротив, положительный: +51,54 ₽.',
             'op': 'sign', 'source': source, 'items': ['1d'], 'sign': 'positive', 'quantifier': 'all'},
            {'paragraph': 1, 'quote': 'нельзя заключить, какой срок несёт основную массу приведённой стоимости',
             'op': 'boundary', 'measure': 'base_pv'},
        ]
        proof = {'content': json.dumps({'supported': [True], 'relevant': [True], 'claims': claims})}
        with patch.object(DeepSeekProvider, 'turn', return_value=proof):
            self.assertEqual(reviewed(DeepSeekProvider(), {}, paragraphs, reader, ResearchBudget('fast'), [], None), [])
        self.assertEqual(reader.partial, paragraphs)

    def test_deal_count_is_separate_from_amounts_and_sources_are_date_bound(self):
        from service.assistant_claims import scoped_sources
        counts = {'terms': {'measure': 'deal_count', 'complete': True, 'values': {'short': 30, 'long': 70}}}
        share = {'op': 'share', 'quote': 'концентрация сделок', 'source': 'terms', 'items': ['long'],
                 'measure': 'deal_count', 'basis': 'signed', 'relation': 'gt', 'percent': 50}
        self.assertTrue(check_paragraph('По количеству наблюдается концентрация сделок.', [share], counts))
        self.assertFalse(check_paragraph('По количеству наблюдается концентрация сделок.', [], counts))
        self.assertFalse(valid_claim({**share, 'measure': 'cashflows'}, counts))
        fact = {'group': 'stress_bucket', 'detail': 'parallel_up', 'meta': {'date': '2026-10-30'}}
        scopes = {'scenario.bucket_summary.parallel_up': {'date': '2026-09-30'}}
        self.assertEqual(scoped_sources(['bucket'], scopes, {'bucket': fact}), set())
        scopes['scenario.bucket_summary.parallel_up']['date'] = '2026-10-30'
        self.assertEqual(scoped_sources(['bucket'], scopes, {'bucket': fact}), set(scopes))
