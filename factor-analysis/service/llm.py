"""Bounded calls to allowlisted public and loopback model endpoints."""

from dataclasses import dataclass
import json
import math
import os
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def flag(name, default=False):
    value = os.environ.get(name)
    return default if value is None else value.casefold() in ('1', 'true', 'yes', 'on')


def model_endpoint():
    url = os.environ.get('SPECTRUM_LLM_URL', 'http://127.0.0.1:8089/v1')
    parsed = urlsplit(url)
    if (parsed.scheme not in ('http', 'https') or parsed.hostname not in ('localhost', '127.0.0.1', '::1')
            or parsed.username or parsed.password or parsed.query or parsed.fragment):
        raise ValueError('Для локальной модели допустим только адрес на этом компьютере.')
    return url.rstrip('/')


def deepseek_endpoint():
    url = os.environ.get('DEEPSEEK_BASE_URL', 'https://api.deepseek.com').rstrip('/')
    if url != 'https://api.deepseek.com':
        raise ValueError('Для DeepSeek допустим официальный HTTPS-адрес.')
    return url


def timeout():
    try:
        value = float(os.environ.get('SPECTRUM_LLM_TIMEOUT', '12'))
    except ValueError:
        return 12.
    return min(20., max(1., value)) if math.isfinite(value) else 12.


@dataclass(frozen=True)
class LLMProvider:
    name: str
    model: str = ''
    status: str = 'disabled'

    def complete(self, messages, *, deadline=None):
        raise ProviderError(self.status)


class ProviderError(RuntimeError):
    pass


@dataclass(frozen=True)
class LocalProvider(LLMProvider):
    name: str = 'local'
    status: str = 'available'

    def complete(self, messages, *, deadline=None):
        return chat(model_endpoint(), self.model, messages, deadline=deadline)


@dataclass(frozen=True)
class DeepSeekProvider(LLMProvider):
    name: str = 'deepseek'
    status: str = 'available'

    def complete(self, messages, *, deadline=None):
        key = os.environ.get('DEEPSEEK_API_KEY', '').strip()
        if not key:
            raise ProviderError('unconfigured')
        return chat(deepseek_endpoint(), self.model, messages, auth=key, deadline=deadline)

    def mode_model(self, deep):
        return (os.environ.get('DEEPSEEK_REASONING_MODEL') or 'deepseek-flash') if deep else self.model

    def turn(self, messages, *, deadline, tools=None, deep=False, max_tokens=None):
        key = os.environ.get('DEEPSEEK_API_KEY', '').strip()
        if not key:
            raise ProviderError('unconfigured')
        data = {'model': self.mode_model(deep), 'messages': messages, 'max_tokens': max_tokens or (8192 if deep else 3600), 'stream': False,
                'thinking': {'type': 'enabled' if deep else 'disabled'},
                'response_format': {'type': 'json_object'}}
        if deep:
            data['reasoning_effort'] = 'high'
        else:
            data['temperature'] = 0
        if tools:
            data.update(tools=tools, tool_choice='auto')
        choice = completion(deepseek_endpoint(), data, key, deadline, request_limit=155_000,
                            response_limit=120_000, call_timeout=55 if deep else 30)
        try:
            message = choice['message']
            finish = choice.get('finish_reason')
            if not isinstance(message, dict) or finish not in ('stop', 'tool_calls'):
                raise ProviderError('invalid_response')
            if bool(message.get('tool_calls')) != (finish == 'tool_calls'):
                raise ProviderError('invalid_response')
            return message
        except (KeyError, TypeError, AttributeError):
            raise ProviderError('invalid_response') from None


class DisabledProvider(LLMProvider):
    pass


def provider():
    selected = os.environ.get('SPECTRUM_LLM_PROVIDER', 'local').casefold()
    if not flag('SPECTRUM_LLM_ENABLED', True) or selected in ('off', 'disabled', 'facts'):
        return DisabledProvider('facts')
    try:
        if selected == 'deepseek':
            if not flag('SPECTRUM_ALLOW_EXTERNAL_LLM'):
                return DisabledProvider(selected, status='forbidden')
            key = os.environ.get('DEEPSEEK_API_KEY', '').strip()
            if not key or len(key) > 300 or any(not 33 <= ord(char) <= 126 for char in key):
                return DisabledProvider(selected, status='unconfigured')
            deepseek_endpoint()
            return DeepSeekProvider(model=os.environ.get('DEEPSEEK_MODEL') or 'deepseek-flash')
        if selected == 'local':
            model_endpoint()
            return LocalProvider(model=os.environ.get('SPECTRUM_LLM_MODEL') or 'mlx-community/Qwen2.5-1.5B-Instruct-4bit')
    except ValueError:
        pass
    return DisabledProvider(selected if selected in ('deepseek', 'local') else 'facts', status='unconfigured')


def chat(endpoint, model, messages, auth=None, *, deadline=None):
    data = {'model': model, 'messages': messages, 'temperature': 0, 'max_tokens': 1250 if auth else 160, 'stream': False}
    if auth:
        data.update(response_format={'type': 'json_object'}, thinking={'type': 'disabled'})
    choice = completion(endpoint, data, auth, deadline, request_limit=16_384, response_limit=64_000)
    try:
        output = choice['message']['content']
        if not isinstance(output, str) or not output.strip() or len(output) > 8_000:
            raise ProviderError('invalid_response')
        return output.strip()
    except (KeyError, TypeError):
        raise ProviderError('invalid_response') from None


def completion(endpoint, data, auth, deadline, *, request_limit, response_limit, call_timeout=None):
    headers = {'Content-Type': 'application/json'}
    if auth:
        headers['Authorization'] = 'Bearer ' + auth
    body = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
    if len(body) > request_limit:
        raise ProviderError('context_limit')
    request = Request(endpoint + '/chat/completions', body, headers)
    opener = build_opener(ProxyHandler({}), NoRedirect)
    deadline = min(deadline if deadline is not None else math.inf, time.monotonic() + (call_timeout if call_timeout is not None else timeout()))
    for attempt in range(2 if auth else 1):
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProviderError('timeout')
            with opener.open(request, timeout=remaining) as response:
                raw = response.read(response_limit + 1)
            if len(raw) > response_limit:
                raise ProviderError('invalid_response')
            choice = json.loads(raw)['choices'][0]
            finish = choice.get('finish_reason')
            if finish in ('length', 'insufficient_system_resource', 'content_filter'):
                raise ProviderError('response_limit')
            return choice
        except HTTPError as error:
            transient = error.code in (429, 500, 502, 503, 504)
            status = {400: 'request_rejected', 401: 'authorization', 402: 'payment', 403: 'authorization',
                      404: 'model_unavailable', 422: 'request_rejected', 429: 'limited'}.get(error.code, 'unavailable')
            error.close()
            if not transient or attempt or not auth or time.monotonic() + .4 >= deadline:
                raise ProviderError(status) from None
            time.sleep(.35)
        except TimeoutError:
            raise ProviderError('timeout') from None
        except (URLError, OSError):
            raise ProviderError('unavailable') from None
        except (UnicodeError, ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise ProviderError('invalid_response') from None
    raise ProviderError('unavailable')
