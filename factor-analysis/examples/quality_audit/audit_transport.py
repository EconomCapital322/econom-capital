"""Audit launcher for the unmodified Spectrum HTTP handler and real DeepSeek transport."""
from contextvars import ContextVar
from decimal import Decimal
from functools import wraps
import fcntl
import json
import os
from pathlib import Path
import sys
import threading
from time import monotonic

from service import llm, server


RUN = Path(sys.argv[1])
BUDGET = RUN / 'budget.json'
LEDGER = RUN / 'wire.jsonl'
LIMIT = Decimal('9.9')
MAX_ATTEMPTS = 2000
PRICES = {'deepseek-flash': ('0.006', '0.30', '1.20')}
CASE = ContextVar('audit_case', default='unmarked')
LOCK = threading.Lock()
MARKERS = ('sk-fake_audit_marker', 'audit-test@example.invalid', 'Иванова')
KEY = os.environ.get('DEEPSEEK_API_KEY', '')


def event(kind, **fields):
    row = {'case': CASE.get(), 'event': kind, **fields}
    with LEDGER.open('a') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        stream.write(json.dumps(row, ensure_ascii=False, separators=(',', ':')) + '\n')


def token_cost(prices, *, hit=0, miss=0, output=0):
    return sum(Decimal(rate) * tokens for rate, tokens in zip(prices, (hit, miss, output))) / 1_000_000


def budget(cost, *, reserve=False):
    with BUDGET.open('a+') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        handle.seek(0)
        data = json.loads(handle.read() or '{"upperUSD":"0","attempts":0}')
        charged = Decimal(data['upperUSD']) + cost
        if reserve and (charged > LIMIT or data['attempts'] >= MAX_ATTEMPTS):
            event('budget_limit')
            raise llm.ProviderError('audit_budget')
        data.update(upperUSD=str(charged), attempts=data['attempts'] + reserve)
        handle.seek(0)
        handle.truncate()
        json.dump(data, handle)
        handle.flush()


def hooks(choice):
    message = choice.get('message') or {}
    pending = []
    for call in message.get('tool_calls') or []:
        tool = call.get('function') or {}
        try:
            args = json.loads(tool.get('arguments', '{}'))
        except (ValueError, TypeError):
            args = {}
        safe = {name: args[name] for name in ('section', 'fact_ids', 'operation', 'offset')
                if isinstance(args, dict) and name in args}
        pending.append({'name': tool.get('name'), 'arguments': safe})
    return pending


class ReadResponse:
    def __init__(self, response, prices, reserved, start, phase):
        self.response = response
        self.prices = prices
        self.reserved = reserved
        self.start = start
        self.phase = phase

    def __enter__(self):
        self.response.__enter__()
        return self

    def __exit__(self, *exc):
        return self.response.__exit__(*exc)

    def read(self, size):
        raw = self.response.read(size)
        try:
            data = json.loads(raw)
            usage = data['usage']
            choice = data['choices'][0]
            counters = {field: usage[field] for field in ('prompt_cache_hit_tokens', 'prompt_cache_miss_tokens',
                                                          'completion_tokens', 'total_tokens')}
            actual = token_cost(self.prices, hit=counters['prompt_cache_hit_tokens'],
                                miss=counters['prompt_cache_miss_tokens'], output=counters['completion_tokens'])
            budget(actual - self.reserved)
            event('completion', phase=self.phase, usage=counters, cost_upper_usd=str(actual),
                  reasoning_tokens=(usage.get('completion_tokens_details') or {}).get('reasoning_tokens'),
                  finish=choice.get('finish_reason'), tools=hooks(choice),
                  seconds=round(monotonic() - self.start, 3))
        except (ValueError, KeyError, TypeError, IndexError):
            event('usage_missing', phase=self.phase, cost_upper_usd=str(self.reserved))
        return raw


class MeteredOpener:
    def __init__(self, opener):
        self.opener = opener

    def open(self, request, *, timeout):
        if request.full_url != 'https://api.deepseek.com/chat/completions':
            raise llm.ProviderError('audit_endpoint')
        body = json.loads(request.data)
        prices = PRICES.get(body['model'])
        if prices is None:
            raise llm.ProviderError('audit_pricing_unknown')
        # UTF-8 bytes plus envelope allowance exceed the number of input text tokens.
        reserved = token_cost(prices, miss=len(request.data) + 2048, output=body['max_tokens'])
        budget(reserved, reserve=True)
        start = monotonic()
        system = body['messages'][0]['content']
        phase = ('score' if system.startswith('Оценка аудита') else
                 'review' if system.startswith('Независимая проверка') else
                 'investigation' if body.get('tools') else 'legacy')
        plaintext = request.data.decode()
        event('request', phase=phase, deep=body.get('thinking', {}).get('type') == 'enabled',
              transcript_roles=[item.get('role') for item in body['messages']],
              forbidden_marker=any(marker in plaintext for marker in MARKERS),
              key_in_payload=bool(KEY and KEY in plaintext))
        try:
            response = self.opener.open(request, timeout=timeout)
        except Exception as error:
            event('transport_error', phase=phase, error=type(error).__name__, status=getattr(error, 'code', None),
                  cost_upper_usd=str(reserved))
            raise
        return ReadResponse(response, prices, reserved, start, phase)


opener = llm.build_opener
llm.build_opener = lambda *handlers: MeteredOpener(opener(*handlers))


def instrument(module, name):
    original = getattr(module, name)

    @wraps(original)
    def observed(*args, **kwargs):
        try:
            out = original(*args, **kwargs)
        except (ValueError, TypeError, KeyError, IndexError) as error:
            frames = []
            node = error.__traceback__
            while node:
                if node.tb_frame.f_code.co_filename.endswith(('assistant_agent.py', 'assistant_protocol.py')):
                    frames.append([Path(node.tb_frame.f_code.co_filename).name, node.tb_lineno,
                                   node.tb_frame.f_code.co_name])
                node = node.tb_next
            event('validation_error', step=name, error=type(error).__name__, where=frames)
            raise
        if name == 'reviewed':
            event('semantic_review', rejected=out)
        return out

    setattr(module, name, observed)


try:
    from service import assistant_agent
except ImportError:
    assistant_agent = None
if assistant_agent is not None:
    for accessor in ('candidate', 'check_literals', 'reviewed'):
        instrument(assistant_agent, accessor)


class Handler(server.Handler):
    def do_POST(self):
        token = CASE.set(self.headers.get('X-Spectrum-Audit-Case', 'browser'))
        try:
            super().do_POST()
        finally:
            CASE.reset(token)


if __name__ == '__main__':
    server.Handler = Handler
    server.serve('127.0.0.1', 0)
