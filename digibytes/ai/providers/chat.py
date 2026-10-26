"""Ollama native chat and configurable cloud Chat Completions adapters.

Wire formats follow docs.ollama.com/api/chat and the official OpenAI Chat
Completions reference. No model name, provider account, or credential is bundled.
"""

import asyncio
import hashlib
import inspect
import json
import re
import uuid

from ..context import redact_value
from ..provider import Locality, Message, ModelResponse, ProviderSpec
from ..schemas import CopilotError, ToolCall, json_object
from .transport import endpoint_url, post_json, post_ollama_stream


PROBE_SCHEMA = json.dumps(dict(name='capability_probe', description='Return the requested integer for a protocol check.',
    input_schema=dict(type='object', properties=dict(value=dict(type='integer')), required=['value'], additionalProperties=False)))


def valid_key(value):
    if not isinstance(value, str) or not re.fullmatch(r'[\x21-\x7e]{8,4096}', value):
        raise CopilotError('provider_key_required', 'Configure a complete cloud API key in the system credential store.')
    return value


class ChatProvider:
    def __init__(self, model, endpoint, *, locality, key=None, transport=None, native_ollama=False,
                 ollama_openai_compat=False):
        if not isinstance(model, str) or not re.fullmatch(r'[A-Za-z0-9_./:@-]{1,120}', model):
            raise CopilotError('invalid_provider', 'Configure an explicit supported model identifier.')
        self._model = model
        self._locality = locality
        self._native_ollama = native_ollama
        self._ollama_openai_compat = ollama_openai_compat
        self._endpoint = endpoint_url(endpoint, local=native_ollama)
        self._key = key
        self._transport = transport
        self._verified = False
        self._text_callback = None

    @property
    def model(self):
        return self._model

    @property
    def endpoint(self):
        return self._endpoint

    @property
    def locality(self):
        return self._locality

    @property
    def spec(self):
        prefix = ('ollama-cloud' if self.locality == Locality.CLOUD else 'ollama') if self._native_ollama else 'cloud'
        identity = hashlib.sha256((self.endpoint + '\n' + self.model).encode('utf-8')).hexdigest()[:12]
        return ProviderSpec(prefix + '-' + identity, self.locality, self._verified)

    def _payload(self, messages, tool_schemas, *, stream=False):
        tools = []
        for value in tool_schemas:
            schema = json.loads(value)
            tools.append(dict(type='function', function=dict(name=schema['name'],
                description=schema['description'], parameters=schema['input_schema'])))
        wire = []
        for message in messages:
            item = dict(role=message.role, content=message.content)
            if message.tool_calls:
                item['tool_calls'] = [dict(type='function', **({} if self._native_ollama else {'id': call.id}),
                    function=dict(name=call.name, arguments=call.arguments if self._native_ollama else call.arguments_json))
                    for call in message.tool_calls]
            if message.role == 'tool':
                item['tool_name' if self._native_ollama else 'tool_call_id'] = (
                    message.tool_name if self._native_ollama else message.tool_call_id)
            wire.append(item)
        payload = dict(model=self.model, messages=wire, tools=tools, stream=stream)
        if self._native_ollama:
            payload.update(think=False, options=dict(num_predict=1024))
        elif self._ollama_openai_compat:
            # Ollama's OpenAI-compatible API documents max_tokens, and does not
            # implement OpenAI-only store/parallel_tool_calls parameters.
            payload['max_tokens'] = 1024
        else:
            payload.update(max_completion_tokens=1024, store=False, parallel_tool_calls=False)
        return payload

    def _decode(self, value):
        try:
            if self._native_ollama:
                if self.locality == Locality.LOCAL and (value.get('remote_host') or value.get('remote_model')):
                    raise CopilotError('cloud_model_detected', 'Ollama reported remote inference for a local-only model. No further prompts will be sent; configure cloud consent or choose downloaded local weights.')
                if value.get('done') is not True or value.get('done_reason') not in (None, 'stop'):
                    raise ValueError()
                message = value['message']
            else:
                choices = value['choices']
                if not isinstance(choices, list) or len(choices) != 1 or choices[0]['finish_reason'] not in ('stop', 'tool_calls'):
                    raise ValueError()
                message = choices[0]['message']
            if not isinstance(message, dict) or message.get('role') != 'assistant' or message.get('refusal'):
                raise ValueError()
            calls = message.get('tool_calls')
            if calls is None:
                calls = []
            if not isinstance(calls, list) or len(calls) > 8:
                raise ValueError()
            parsed = []
            for index, call in enumerate(calls):
                function = call['function']
                args = function['arguments'] if self._native_ollama else json_object(function['arguments'])
                identity = 'ollama-' + uuid.uuid4().hex + '-' + str(index) if self._native_ollama else call['id']
                if call.get('type', 'function') != 'function':
                    raise ValueError()
                parsed.append(ToolCall(identity, function['name'], args))
            if len({call.id for call in parsed}) != len(parsed):
                raise ValueError()
            content = message.get('content')
            if content is None:
                content = ''
            return ModelResponse(content, tuple(parsed))
        except CopilotError:
            raise
        except (ValueError, TypeError, KeyError, IndexError):
            raise CopilotError('invalid_response', 'The model returned unsupported or incomplete text/tool calls.') from None

    async def _generate(self, messages, tool_schemas, *, stream=False):
        if (not isinstance(messages, tuple) or len(messages) > 40
                or any(not isinstance(message, Message) for message in messages)
                or sum(len(m.content) for m in messages) > 64_000):
            raise CopilotError('context_limit', 'Conversation exceeds its message budget. Start a new session.')
        payload = self._payload(messages, tool_schemas, stream=stream)
        headers = {}
        secrets = ()
        if not self._native_ollama:
            secret = valid_key(self._key() if self._key else None)
            headers['Authorization'] = 'Bearer ' + secret
            secrets = (secret,)
        # Redact the exact configured secret too, even if a provider echoed it in history.
        payload = redact_value(payload, secrets)
        try:
            if self._transport is None:
                if stream and self._native_ollama:
                    value = await asyncio.to_thread(post_ollama_stream, self.endpoint, payload, headers,
                        local=True, on_text=self._text_callback)
                else:
                    value = await asyncio.to_thread(post_json, self.endpoint, payload, headers, local=self._native_ollama)
            else:
                # Injected transports are non-blocking test/host adapters. Only
                # the real urllib transport runs in the default executor.
                value = self._transport(self.endpoint, payload, headers, local=self._native_ollama)
                if inspect.isawaitable(value):
                    value = await value
        except CopilotError:
            raise
        except Exception:
            raise CopilotError('provider_unavailable', 'The model request failed. No raw provider error or automatic retry is exposed.') from None
        response = self._decode(redact_value(value, secrets))
        # Injected test/host transports return one complete JSON object. Preserve
        # the same callback contract without pretending their response streamed.
        if stream and self._transport is not None and self._text_callback and response.text:
            self._text_callback(response.text)
        return response

    async def verify(self):
        self._verified = False
        response = await self._generate((Message('user', 'Call capability_probe exactly once with value 7. Do not use business data.'),), (PROBE_SCHEMA,))
        if len(response.tool_calls) != 1 or response.tool_calls[0].name != 'capability_probe' or response.tool_calls[0].arguments != {'value': 7}:
            raise CopilotError('capability_check_failed', 'The selected model did not pass the tool-calling protocol check.')
        self._verified = True
        return self.spec

    async def generate(self, messages, tool_schemas):
        if not self._verified:
            raise CopilotError('capability_check_required', 'Verify tool-calling support before starting a model conversation.')
        return await self._generate(messages, tool_schemas, stream=self._native_ollama)

    def set_text_callback(self, callback):
        self._text_callback = callback


def is_ollama_cloud_model(model):
    """Recognize explicit cloud tags without contacting the Ollama daemon."""
    return isinstance(model, str) and model.lower().endswith((':cloud', '-cloud', '-cloud:latest'))


class OllamaProvider(ChatProvider):
    def __init__(self, model, endpoint='http://127.0.0.1:11434', *, transport=None, allow_cloud=False):
        if type(allow_cloud) is not bool:
            raise CopilotError('invalid_policy', 'Ollama cloud authorization must be explicit.')
        cloud_tag = is_ollama_cloud_model(model)
        super().__init__(model, endpoint, locality=Locality.CLOUD if cloud_tag else Locality.LOCAL,
                         transport=transport, native_ollama=True)
        self._allow_cloud = allow_cloud
        self._cloud_tag = cloud_tag
        self._inspected = cloud_tag

    async def inspect_locality(self, *, force=False):
        """Read model metadata only; aliases can hide remote inference behind a local name."""
        if self._inspected and not force:
            return self.spec
        endpoint = self.endpoint.removesuffix('/api/chat') + '/api/show'
        payload = dict(model=self.model, verbose=False)
        try:
            if self._transport is None:
                value = await asyncio.to_thread(post_json, endpoint, payload, {}, local=True)
            else:
                value = self._transport(endpoint, payload, {}, local=True)
                if inspect.isawaitable(value):
                    value = await value
            if not isinstance(value, dict):
                raise ValueError()
            remote = bool(value.get('remote_host') or value.get('remote_model'))
            if not remote and (not isinstance(value.get('model_info'), dict) or not value['model_info']):
                raise ValueError()
        except CopilotError:
            raise
        except Exception:
            raise CopilotError('model_locality_unknown', 'Cannot establish Ollama model locality from /api/show. Check the installed model and Ollama version before sending business data.') from None
        if remote or self._cloud_tag or self.locality == Locality.CLOUD:
            self._locality = Locality.CLOUD  # Never silently downgrade a cloud classification.
        self._inspected = True
        return self.spec

    def _check_cloud_authorization(self):
        if self.locality == Locality.CLOUD and not self._allow_cloud:
            raise CopilotError('cloud_consent_required', 'This Ollama model uses cloud inference. Use --mode cloud_only --allow-cloud --consent-cloud, or choose downloaded local weights.')

    async def verify(self):
        await self.inspect_locality()
        self._check_cloud_authorization()
        return await super().verify()

    async def generate(self, messages, tool_schemas):
        if not self._verified:
            return await super().generate(messages, tool_schemas)
        if self.locality == Locality.LOCAL:
            await self.inspect_locality(force=True)
            if self.locality == Locality.CLOUD:
                raise CopilotError('provider_changed', 'The Ollama model now uses cloud inference. Start a new conversation with explicit cloud consent before sharing business data.')
        self._check_cloud_authorization()
        return await super().generate(messages, tool_schemas)


class CloudProvider(ChatProvider):
    def __init__(self, model, endpoint, *, key, transport=None, ollama_openai_compat=False):
        super().__init__(model, endpoint, locality=Locality.CLOUD, key=key, transport=transport,
                         ollama_openai_compat=ollama_openai_compat)
