"""Bounded JSON HTTP with endpoint validation and no redirects or retries."""

import ipaddress
import json
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from ..schemas import CopilotError


def endpoint_url(value, *, local):
    try:
        if not isinstance(value, str) or len(value) > 1000 or any(c.isspace() for c in value):
            raise ValueError()
        url = urlsplit(value)
        if not url.hostname or url.username is not None or url.password is not None or url.query or url.fragment:
            raise ValueError()
        port = url.port
        if port is not None and not 1 <= port <= 65535:
            raise ValueError()
        if local:
            host = '127.0.0.1' if url.hostname == 'localhost' else url.hostname
            if url.scheme != 'http' or not ipaddress.ip_address(host).is_loopback or url.path not in ('', '/', '/api/chat'):
                raise ValueError()
            authority = ('[' + host + ']' if ':' in host else host) + (':' + str(port) if port else '')
            return urlunsplit(('http', authority, '/api/chat', '', ''))
        if url.scheme != 'https' or not url.path.endswith('/chat/completions'):
            raise ValueError()
        return urlunsplit(('https', url.netloc, url.path, '', ''))
    except (ValueError, TypeError):
        raise CopilotError('invalid_endpoint', 'Use a loopback HTTP Ollama endpoint or an HTTPS cloud chat-completions endpoint without URL credentials, query, or fragment.') from None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def post_json(url, payload, headers, *, local=False):
    raw = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8')
    if len(raw) > 96_000:
        raise CopilotError('context_limit', 'Model request exceeds its context budget. Start a new conversation.')
    request = Request(url, data=raw, method='POST', headers={
        'Accept': 'application/json', 'Content-Type': 'application/json', **headers})
    handlers = [NoRedirect()]
    if local:
        handlers.append(ProxyHandler({}))  # Local prompts must not traverse an environment proxy.
    try:
        deadline = time.monotonic() + 60
        with build_opener(*handlers).open(request, timeout=60 if local else 30) as response:
            if response.status != 200:
                raise CopilotError('provider_http_error', 'Model endpoint returned an unsupported response status.')
            data = bytearray()
            while True:
                if time.monotonic() > deadline:
                    raise CopilotError('provider_timeout', 'Model response timed out. No provider switch or retry was attempted.')
                chunk = response.read1(min(65536, 2_000_001 - len(data)))
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > 2_000_000:
                    raise CopilotError('invalid_response', 'Model response exceeds its size limit.')
        value = json.loads(data)
        if not isinstance(value, dict):
            raise ValueError()
        return value
    except CopilotError:
        raise
    except HTTPError as exc:
        if exc.code in (401, 403):
            code, message = 'provider_authorization', 'The model provider rejected access. Check the configured key and account permissions.'
        elif exc.code == 429:
            code, message = 'provider_rate_limit', 'The model provider rate limit was reached. Retry manually later.'
        elif 300 <= exc.code < 400:
            code, message = 'redirect_denied', 'Model endpoint redirects are disabled. Configure the final trusted endpoint.'
        else:
            code, message = 'provider_http_error', 'The model request was rejected. Check endpoint, model and API compatibility.'
        exc.close()
        raise CopilotError(code, message) from None
    except (TimeoutError, URLError, OSError):
        raise CopilotError('provider_unavailable', 'Cannot reach the configured model endpoint. No retry or provider switch was attempted.') from None
    except (ValueError, UnicodeError, RecursionError):
        raise CopilotError('invalid_response', 'The model endpoint returned invalid JSON.') from None


def post_ollama_stream(url, payload, headers, *, local=False, on_text=None):
    """Read Ollama's bounded newline-delimited response and forward text deltas."""
    raw = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8')
    if len(raw) > 96_000:
        raise CopilotError('context_limit', 'Model request exceeds its context budget. Start a new session.')
    request = Request(url, data=raw, method='POST', headers={
        'Accept': 'application/x-ndjson', 'Content-Type': 'application/json', **headers})
    handlers = [NoRedirect()]
    if local:
        handlers.append(ProxyHandler({}))
    try:
        deadline = time.monotonic() + 60
        assembled = {'message': {'role': 'assistant', 'content': ''}}
        total = 0
        final_chunk = None
        with build_opener(*handlers).open(request, timeout=60 if local else 30) as response:
            if response.status != 200:
                raise CopilotError('provider_http_error', 'Model endpoint returned an unsupported response status.')
            while True:
                if time.monotonic() > deadline:
                    raise CopilotError('provider_timeout', 'Model response timed out. No provider switch or retry was attempted.')
                line = response.readline(2_000_001)
                if not line:
                    break
                total += len(line)
                if total > 2_000_000 or len(line) > 2_000_000:
                    raise CopilotError('invalid_response', 'Model response exceeds its size limit.')
                if not line.strip():
                    continue
                chunk = json.loads(line)
                if not isinstance(chunk, dict):
                    raise ValueError()
                if chunk.get('error'):
                    raise CopilotError('provider_http_error', 'Ollama rejected the model request.')
                part = chunk.get('message')
                if isinstance(part, dict):
                    content = part.get('content', '')
                    if not isinstance(content, str):
                        raise ValueError()
                    if content:
                        assembled['message']['content'] += content
                        if on_text:
                            on_text(content)
                    # Ollama sends tool calls as structured data, usually on its
                    # final chunk; keep the latest complete tool-call envelope.
                    if isinstance(part.get('tool_calls'), list):
                        assembled['message']['tool_calls'] = part['tool_calls']
                    for key in ('role', 'refusal'):
                        if key in part:
                            assembled['message'][key] = part[key]
                for key in ('done', 'done_reason', 'remote_host', 'remote_model', 'error'):
                    if key in chunk:
                        assembled[key] = chunk[key]
                final_chunk = chunk
        if final_chunk is None or assembled.get('done') is not True:
            raise ValueError()
        if assembled.get('error'):
            raise CopilotError('provider_http_error', 'Ollama rejected the model request.')
        return assembled
    except CopilotError:
        raise
    except HTTPError as exc:
        if exc.code in (401, 403):
            code, message = 'provider_authorization', 'The model provider rejected access. Check the configured key and account permissions.'
        elif exc.code == 429:
            code, message = 'provider_rate_limit', 'The model provider rate limit was reached. Retry manually later.'
        elif 300 <= exc.code < 400:
            code, message = 'redirect_denied', 'Model endpoint redirects are disabled. Configure the final trusted endpoint.'
        else:
            code, message = 'provider_http_error', 'The model request was rejected. Check endpoint, model and API compatibility.'
        exc.close()
        raise CopilotError(code, message) from None
    except (TimeoutError, URLError, OSError):
        raise CopilotError('provider_unavailable', 'Cannot reach the configured model endpoint. No retry or provider switch was attempted.') from None
    except (ValueError, UnicodeError, RecursionError):
        raise CopilotError('invalid_response', 'The model endpoint returned invalid JSON.') from None
