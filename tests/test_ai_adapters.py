"""Provider wire compatibility, endpoint safety, key isolation and HTTP failures."""

import asyncio
from io import BytesIO
import json
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from digibytes.ai.context import CloudConsent, model_tool_result
from digibytes.ai.credentials import CloudKeyStore
from digibytes.ai.permissions import Policy
from digibytes.ai.provider import Locality, Message
from digibytes.ai.providers import CloudProvider, OllamaProvider
from digibytes.ai.providers.transport import NoRedirect, endpoint_url, post_json, post_ollama_stream
from digibytes.ai.schemas import CopilotError, ToolCall, ToolResult


def ollama_reply(name='capability_probe', arguments=None, text=''):
    return dict(done=True, done_reason='stop', model_info={'general.architecture': 'test'}, message=dict(role='assistant', content=text,
        tool_calls=[dict(function=dict(name=name, arguments={'value': 7} if arguments is None else arguments))]))


def cloud_reply(name='capability_probe', arguments=None, text=''):
    return dict(choices=[dict(finish_reason='tool_calls', message=dict(role='assistant', content=text,
        tool_calls=[dict(id='call-1', type='function', function=dict(name=name,
            arguments=json.dumps({'value': 7} if arguments is None else arguments)))]))])


class AdapterTests(unittest.TestCase):
    def test_ollama_stream_forwards_text_deltas_and_collects_final_message(self):
        response = Mock()
        response.status = 200
        response.readline.side_effect = [
            b'{"message":{"role":"assistant","content":"Hello "},"done":false}\n',
            b'{"message":{"content":"world."},"done":false}\n',
            b'{"message":{"content":""},"done":true,"done_reason":"stop"}\n',
            b'',
        ]
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        tokens = []
        with patch('digibytes.ai.providers.transport.build_opener') as build:
            build.return_value.open.return_value = response
            result = post_ollama_stream('http://127.0.0.1:11434/api/chat', {}, {}, local=True, on_text=tokens.append)
        self.assertEqual(tokens, ['Hello ', 'world.'])
        self.assertEqual(result['message']['content'], 'Hello world.')
        self.assertEqual(result['done_reason'], 'stop')

    def test_ollama_probe_has_no_business_data_and_normalizes_calls(self):
        transport = Mock(return_value=ollama_reply())
        provider = OllamaProvider('test-model', transport=transport)
        self.assertFalse(provider.spec.tool_calling_verified)
        asyncio.run(provider.verify())
        self.assertTrue(provider.spec.tool_calling_verified)
        endpoint, payload, headers = transport.call_args.args
        self.assertEqual(endpoint, 'http://127.0.0.1:11434/api/chat')
        self.assertFalse(payload['stream'])
        self.assertFalse(payload['think'])
        self.assertEqual(payload['tools'][0]['function']['name'], 'capability_probe')
        self.assertEqual(headers, {})
        self.assertTrue(transport.call_args.kwargs['local'])

    def test_generation_is_disabled_before_capability_check(self):
        transport = Mock()
        provider = OllamaProvider('test-model', transport=transport)
        with self.assertRaises(CopilotError):
            asyncio.run(provider.generate((Message('user', 'test'),), ()))
        transport.assert_not_called()

    def test_failed_probe_does_not_mark_model_verified(self):
        provider = OllamaProvider('test-model', transport=Mock(return_value=ollama_reply(arguments={'value': 8})))
        with self.assertRaises(CopilotError):
            asyncio.run(provider.verify())
        self.assertFalse(provider.spec.tool_calling_verified)

    def test_ollama_cloud_tag_is_classified_cloud_before_any_prompt(self):
        transport = Mock(return_value=ollama_reply())
        provider = OllamaProvider('gemma4:31b-cloud', transport=transport)
        self.assertEqual(provider.spec.locality, Locality.CLOUD)
        with self.assertRaises(CopilotError) as caught:
            asyncio.run(provider.verify())
        self.assertEqual(caught.exception.code, 'cloud_consent_required')
        transport.assert_not_called()

    def test_authorized_ollama_cloud_preserves_native_protocol_without_byok_header(self):
        transport = Mock(return_value=ollama_reply())
        provider = OllamaProvider('gemma4:31b-cloud', transport=transport, allow_cloud=True)
        asyncio.run(provider.verify())
        self.assertEqual(provider.spec.locality, Locality.CLOUD)
        self.assertTrue(provider.spec.tool_calling_verified)
        payload = transport.call_args.args[1]
        self.assertFalse(payload['think'])
        self.assertIn('options', payload)
        self.assertNotIn('max_completion_tokens', payload)
        self.assertEqual(transport.call_args.args[2], {})
        self.assertTrue(transport.call_args.kwargs['local'])

    def test_ollama_generation_enables_streaming_and_forwards_text_callback(self):
        reply = dict(done=True, done_reason='stop', message=dict(role='assistant', content='Streamed answer'))
        transport = Mock(side_effect=[ollama_reply(), reply])
        provider = OllamaProvider('gemma4:31b-cloud', transport=transport, allow_cloud=True)
        asyncio.run(provider.verify())
        deltas = []
        provider.set_text_callback(deltas.append)
        answer = asyncio.run(provider.generate((Message('user', 'Hello'),), ()))
        self.assertEqual(answer.text, 'Streamed answer')
        self.assertEqual(deltas, ['Streamed answer'])
        self.assertTrue(transport.call_args.args[1]['stream'])

    def test_remote_ollama_alias_is_detected_from_metadata_before_probe(self):
        transport = Mock(return_value={'remote_host': 'https://ollama.com', 'remote_model': 'remote-model'})
        provider = OllamaProvider('innocent-alias', transport=transport)
        with self.assertRaises(CopilotError):
            asyncio.run(provider.verify())
        self.assertEqual(provider.spec.locality, Locality.CLOUD)
        self.assertEqual(transport.call_args.args[0], 'http://127.0.0.1:11434/api/show')
        self.assertEqual(transport.call_count, 1)

    def test_unclassified_ollama_metadata_fails_without_generation(self):
        transport = Mock(return_value={})
        provider = OllamaProvider('unknown-model', transport=transport)
        with self.assertRaises(CopilotError) as caught:
            asyncio.run(provider.verify())
        self.assertEqual(caught.exception.code, 'model_locality_unknown')
        self.assertEqual(transport.call_count, 1)

    def test_alias_switching_to_cloud_stops_before_business_prompt_even_with_consent(self):
        transport = Mock(side_effect=[
            {'model_info': {'general.architecture': 'test'}},
            ollama_reply(),
            {'remote_host': 'https://ollama.com', 'remote_model': 'remote-model'},
        ])
        provider = OllamaProvider('mutable-alias', transport=transport, allow_cloud=True)
        asyncio.run(provider.verify())
        with self.assertRaises(CopilotError) as caught:
            asyncio.run(provider.generate((Message('user', 'Private business question'),), ()))
        self.assertEqual(caught.exception.code, 'provider_changed')
        self.assertEqual(transport.call_count, 3)
        self.assertNotIn('Private business question', str(transport.call_args_list))

    def test_cloud_key_is_header_only_and_not_reflected_in_response(self):
        secret = 'fictional-private-cloud-key'
        transport = Mock(return_value=cloud_reply())
        provider = CloudProvider('test-model', 'https://example.invalid/v1/chat/completions', key=lambda: secret, transport=transport)
        asyncio.run(provider.verify())
        self.assertEqual(transport.call_args.args[2]['Authorization'], 'Bearer ' + secret)
        self.assertNotIn(secret, json.dumps(transport.call_args.args[1]))
        self.assertFalse(transport.call_args.args[1]['store'])
        self.assertEqual(transport.call_args.args[1]['max_completion_tokens'], 1024)
        transport.return_value = dict(choices=[dict(finish_reason='stop', message=dict(role='assistant', content=secret))])
        result = asyncio.run(provider.generate((Message('user', 'test'),), ()))
        self.assertNotIn(secret, result.text)

    def test_tool_history_formats_match_each_provider(self):
        call = ToolCall('call-1', 'get_exchange_rate', {})
        messages = (Message('assistant', '', (call,)), Message('tool', '{"ok":true}', tool_call_id=call.id, tool_name=call.name))
        local = OllamaProvider('test-model')._payload(messages, ())
        cloud = CloudProvider('test-model', 'https://example.invalid/v1/chat/completions', key=lambda: 'test-only-key')._payload(messages, ())
        self.assertEqual(local['messages'][1]['tool_name'], 'get_exchange_rate')
        self.assertEqual(cloud['messages'][1]['tool_call_id'], 'call-1')
        self.assertEqual(local['messages'][0]['tool_calls'][0]['function']['arguments'], {})
        self.assertEqual(cloud['messages'][0]['tool_calls'][0]['function']['arguments'], '{}')

    def test_malformed_or_truncated_responses_are_rejected(self):
        provider = CloudProvider('test-model', 'https://example.invalid/v1/chat/completions', key=lambda: 'test-only-key')
        cases = [{}, {'choices': []}, cloud_reply(arguments={'bad': 1.5}),
            {'choices': [{'finish_reason': 'length', 'message': {'role': 'assistant', 'content': 'partial'}}]},
            {'choices': [{'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': {}}}]}]
        for value in cases:
            with self.subTest(value=value), self.assertRaises(CopilotError):
                provider._decode(value)

    def test_local_urls_reject_remote_hosts_and_cloud_urls_reject_cleartext_or_secrets(self):
        self.assertEqual(endpoint_url('http://localhost:11434', local=True), 'http://127.0.0.1:11434/api/chat')
        for value, local in [('http://example.invalid:11434', True), ('http://127.0.0.1.evil.invalid', True),
                ('http://127.0.0.1:0', True), ('http://127.0.0.1:11434/other', True),
                ('http://example.invalid/v1/chat/completions', False),
                ('https://user:password@example.invalid/v1/chat/completions', False),
                ('https://example.invalid/v1/chat/completions?api_key=private', False)]:
            with self.subTest(value=value), self.assertRaises(CopilotError):
                endpoint_url(value, local=local)

    def test_local_http_bypasses_environment_proxy_and_disables_redirects(self):
        response = Mock()
        response.status = 200
        response.read1.side_effect = [b'{"done":true}', b'']
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        with patch('digibytes.ai.providers.transport.build_opener') as build:
            build.return_value.open.return_value = response
            self.assertEqual(post_json('http://127.0.0.1:11434/api/chat', {}, {}, local=True), {'done': True})
            handlers = build.call_args.args
            self.assertTrue(any(isinstance(handler, NoRedirect) for handler in handlers))
            self.assertTrue(any(getattr(handler, 'proxies', None) == {} for handler in handlers))

    def test_http_errors_never_echo_provider_body_key_or_url(self):
        for status in (302, 401, 403, 429, 500):
            error = HTTPError('https://private.invalid/path', status, 'private message', {}, BytesIO(b'private-secret'))
            with patch('digibytes.ai.providers.transport.build_opener') as build:
                build.return_value.open.side_effect = error
                with self.assertRaises(CopilotError) as caught:
                    post_json('https://example.invalid/v1/chat/completions', {}, {})
            self.assertNotIn('private', str(caught.exception))

    def test_plaintext_credential_backend_is_refused(self):
        vault = CloudKeyStore('https://example.invalid/v1/chat/completions')
        with patch('keyring.get_keyring', return_value=Mock()):
            with self.assertRaises(CopilotError):
                vault.set('test-only-key')

    def test_cloud_credentials_use_a_separate_endpoint_scoped_vault(self):
        vault = CloudKeyStore('https://example.invalid/v1/chat/completions')
        other = CloudKeyStore('https://other.invalid/v1/chat/completions')
        self.assertNotEqual(vault.account, other.account)
        backend = Mock()
        with patch.object(vault, '_backend', return_value=backend):
            vault.set('test-only-key')
        backend.set_password.assert_called_once_with('DigiBytes.AI', vault.account, 'test-only-key')

    def test_minimized_cloud_projection_excludes_labels_private_fields_and_draft_identities(self):
        data = dict(currency='USD', products=[dict(product_id=1, name='Private label', category='Private category',
            stock=2, information='private delivery', api_key='private credential')], token='private token')
        result = ToolResult('one', 'get_inventory_status', '2026-10-23T12:00:00+00:00', json.dumps(data))
        context = model_tool_result(result, Policy(allow_labels=True, cloud_sharing_enabled=True), Locality.CLOUD, CloudConsent(True))
        self.assertNotIn('Private', context)
        self.assertNotIn('private', context)
        self.assertEqual(json.loads(context)['data']['products'][0], {'product_id': 1, 'stock': 2})

    def test_context_projection_independently_requires_cloud_consent(self):
        result = ToolResult('one', 'get_exchange_rate', '2026-10-23T12:00:00+00:00', '{"available":false}')
        for policy, consent in ((Policy(), CloudConsent(True)), (Policy(cloud_sharing_enabled=True), CloudConsent())):
            with self.assertRaises(CopilotError):
                model_tool_result(result, policy, Locality.CLOUD, consent)
