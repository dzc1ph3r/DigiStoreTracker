"""End-to-end model/tool loops with fictional providers and temporary ledgers."""

import asyncio
import contextlib
from io import StringIO
import json
from pathlib import Path
import shutil
from unittest.mock import patch

from ai_support import LedgerFixture
from digibytes.ai import Copilot, CopilotError, Policy, ProviderMode, ToolCall
from digibytes.ai.context import CloudConsent
from digibytes.ai.conversation import Conversation
from digibytes.ai.provider import Locality, ModelResponse, ProviderSpec
from digibytes.ai.providers import OllamaProvider


class FakeProvider:
    def __init__(self, locality, responses, *, fail_verify=False):
        self.locality, self.responses = locality, list(responses)
        self.fail_verify = fail_verify
        self.checks = 0
        self.requests = []
        self.verified = False

    @property
    def spec(self):
        return ProviderSpec('fake-' + self.locality.value, self.locality, self.verified)

    async def verify(self):
        self.checks += 1
        if self.fail_verify:
            raise CopilotError('provider_unavailable', 'Fictional unavailable model.')
        self.verified = True
        return self.spec

    async def generate(self, messages, schemas):
        self.requests.append((messages, schemas))
        value = self.responses.pop(0)
        if isinstance(value, Exception):
            raise value
        return value


def summary_call(identity='summary-1'):
    return ModelResponse(tool_calls=(ToolCall(identity, 'get_business_summary', {'currency': 'USD'}),))


class ConversationTests(LedgerFixture):
    def test_authorized_ollama_cloud_returns_verified_sales_using_native_wire_protocol(self):
        requests = []
        def transport(endpoint, payload, headers, **kwargs):
            requests.append(payload)
            if len(requests) == 1:
                function = {'name': 'capability_probe', 'arguments': {'value': 7}}
            elif len(requests) == 2:
                function = {'name': 'get_business_summary', 'arguments': {'currency': 'USD'}}
            else:
                return {'done': True, 'message': {'role': 'assistant', 'content': 'See verified sales.'}}
            return {'done': True, 'message': {'role': 'assistant', 'content': '',
                'tool_calls': [{'function': function}]}}
        provider = OllamaProvider('gemma4:31b-cloud', transport=transport, allow_cloud=True)
        agent = self.make_agent(mode=ProviderMode.CLOUD_ONLY, cloud_sharing_enabled=True)
        session = Conversation(agent, (provider,), consent=CloudConsent(True))
        answer = asyncio.run(session.ask('Summarize my USD sales this month.'))
        self.assertTrue(answer.to_dict()['cloud_used'])
        self.assertEqual(answer.verified_results[0].data['metrics']['revenue_minor'], 2400)
        self.assertTrue(all(event.locality == 'cloud' for event in session.events))
        self.assertEqual(len(requests), 3)
        self.assertIn('tool_name', requests[-1]['messages'][-1])

    def test_local_conversation_uses_grounded_metrics_and_preserves_ledger(self):
        before = self.path.read_bytes()
        provider = FakeProvider(Locality.LOCAL, [summary_call(), ModelResponse('Recorded profit follows the verified summary.')])
        session = Conversation(self.agent, (provider,))
        answer = asyncio.run(session.ask('What was my profit this month?'))
        self.assertEqual(provider.checks, 1)
        self.assertEqual(len(provider.requests), 2)
        self.assertEqual(answer.verified_results[0].data['metrics']['profit_minor'], 950)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertFalse(answer.to_dict()['cloud_used'])
        self.assertTrue(answer.to_dict()['model_text_unverified'])

    def test_local_only_never_probes_cloud_even_after_local_failure(self):
        local = FakeProvider(Locality.LOCAL, [], fail_verify=True)
        cloud = FakeProvider(Locality.CLOUD, [summary_call()])
        with self.assertRaises(CopilotError):
            asyncio.run(Conversation(self.agent, (local, cloud), consent=CloudConsent(True)).ask('Profit?'))
        self.assertEqual(cloud.checks, 0)
        self.assertEqual(cloud.requests, [])

    def test_cloud_requires_policy_and_conversation_consent_before_any_request(self):
        for enabled, consent in ((False, False), (False, True), (True, False)):
            agent = self.make_agent(mode=ProviderMode.CLOUD_ONLY, cloud_sharing_enabled=enabled)
            provider = FakeProvider(Locality.CLOUD, [])
            with self.assertRaises(CopilotError) as caught:
                asyncio.run(Conversation(agent, (provider,), consent=CloudConsent(consent)).ask('Profit?'))
            self.assertEqual(caught.exception.code, 'cloud_consent_required')
            self.assertEqual(provider.checks, 0)

    def test_automatic_prefers_local_and_does_not_switch_mid_turn(self):
        agent = self.make_agent(mode=ProviderMode.AUTOMATIC, cloud_sharing_enabled=True)
        local = FakeProvider(Locality.LOCAL, [CopilotError('provider_unavailable', 'Lost connection.')])
        cloud = FakeProvider(Locality.CLOUD, [])
        with self.assertRaises(CopilotError):
            asyncio.run(Conversation(agent, (local, cloud), consent=CloudConsent(True)).ask('Profit?'))
        self.assertEqual(cloud.checks, 0)
        self.assertEqual(cloud.requests, [])

    def test_automatic_cloud_fallback_only_happens_during_explicitly_authorized_setup(self):
        agent = self.make_agent(mode=ProviderMode.AUTOMATIC, cloud_sharing_enabled=True)
        local = FakeProvider(Locality.LOCAL, [], fail_verify=True)
        cloud = FakeProvider(Locality.CLOUD, [summary_call(), ModelResponse('Use the verified summary.')])
        answer = asyncio.run(Conversation(agent, (local, cloud), consent=CloudConsent(True)).ask('Profit?'))
        self.assertTrue(answer.to_dict()['cloud_used'])
        self.assertEqual(cloud.checks, 1)

    def test_cloud_context_is_redacted_and_labels_are_never_sent(self):
        agent = self.make_agent(mode=ProviderMode.CLOUD_ONLY, cloud_sharing_enabled=True, allow_labels=True)
        provider = FakeProvider(Locality.CLOUD, [ModelResponse(tool_calls=(
            ToolCall('inventory-1', 'get_inventory_status', {'currency': 'USD'}),)), ModelResponse('Inspect the verified inventory.')])
        asyncio.run(Conversation(agent, (provider,), consent=CloudConsent(True)).ask('Stock? password=fake-private-value customer@example.invalid'))
        wire = json.dumps([[message.content for message in messages] for messages, _ in provider.requests])
        self.assertNotIn('fake-private-value', wire)
        self.assertNotIn('customer@example.invalid', wire)
        self.assertNotIn('Private product label', wire)
        self.assertNotIn('NEVER_EMIT', wire)

    def test_balances_and_drafts_require_additional_cloud_category_consent(self):
        agent = self.make_agent(mode=ProviderMode.CLOUD_ONLY, cloud_sharing_enabled=True, allow_balances=True, allow_drafts=True)
        provider = FakeProvider(Locality.CLOUD, [summary_call(), ModelResponse('Use verified data.')])
        asyncio.run(Conversation(agent, (provider,), consent=CloudConsent(True)).ask('Summary?'))
        names = {json.loads(schema)['name'] for schema in provider.requests[0][1]}
        self.assertNotIn('get_account_balances', names)
        self.assertNotIn('prepare_price_change', names)

    def test_model_cannot_call_write_or_credential_tools(self):
        before = self.ledger_dump()
        provider = FakeProvider(Locality.LOCAL, [ModelResponse(tool_calls=(
            ToolCall('bad-1', 'execute_sql', {'sql': 'DELETE FROM products'}),)), summary_call(), ModelResponse('Use verified data.')])
        answer = asyncio.run(Conversation(self.agent, (provider,)).ask('Analyze inventory.'))
        self.assertEqual(len(answer.verified_results), 1)
        self.assertEqual(self.ledger_dump(), before)
        tool_messages = [message for message in provider.requests[1][0] if message.role == 'tool']
        self.assertEqual(json.loads(tool_messages[0].content)['code'], 'tool_not_allowed')

    def test_price_draft_can_be_prepared_but_never_executed(self):
        agent = self.make_agent(allow_drafts=True)
        provider = FakeProvider(Locality.LOCAL, [ModelResponse(tool_calls=(ToolCall('draft-1', 'prepare_price_change',
            {'currency': 'USD', 'product_id': self.product_id, 'proposed_price_minor': 1500}),)), ModelResponse('A preview is ready for review.')])
        answer = asyncio.run(Conversation(agent, (provider,)).ask('Prepare a price preview.'))
        self.assertFalse(answer.verified_results[0].data['executable'])
        self.assertEqual(self.store.product(self.product_id)['price'], 1200)

    def test_repeated_ids_and_unbounded_model_loops_fail_closed(self):
        for responses in ([summary_call(), summary_call()],
                          [summary_call('call-' + str(i)) for i in range(4)]):
            provider = FakeProvider(Locality.LOCAL, responses)
            with self.assertRaises(CopilotError):
                asyncio.run(Conversation(self.agent, (provider,)).ask('Summary?'))
            self.assertLessEqual(len(provider.requests), 4)

    def test_model_only_financial_answer_is_not_accepted_without_evidence(self):
        provider = FakeProvider(Locality.LOCAL, [ModelResponse('Your profit is an invented amount.')] * 2)
        with self.assertRaises(CopilotError) as caught:
            asyncio.run(Conversation(self.agent, (provider,)).ask('Profit?'))
        self.assertEqual(caught.exception.code, 'ungrounded_answer')
        self.assertEqual(len(provider.requests), 2)

    def test_general_questions_are_labeled_without_forcing_unrelated_ledger_reads(self):
        provider = FakeProvider(Locality.LOCAL, [ModelResponse('Hello! I can help with your store or other questions.'),
            summary_call(), ModelResponse('See verified sales.')])
        session = Conversation(self.agent, (provider,))
        answer = asyncio.run(session.ask('Hello, are you here?', require_evidence=False))
        self.assertEqual(answer.to_dict()['evidence_status'], 'general_unverified')
        self.assertEqual(answer.verified_results, ())
        self.assertEqual(self.agent.audit, ())
        self.assertEqual(len(provider.requests), 1)
        grounded = asyncio.run(session.ask('Summarize my USD sales this month.'))
        self.assertEqual(grounded.to_dict()['evidence_status'], 'verified_tools')
        self.assertEqual(grounded.verified_results[0].data['metrics']['revenue_minor'], 2400)

    def test_missing_tool_call_gets_one_bounded_grounding_reminder(self):
        provider = FakeProvider(Locality.LOCAL, [ModelResponse('Invented unverified figures 999999.'),
            summary_call(), ModelResponse('See the verified summary.')])
        session = Conversation(self.agent, (provider,))
        answer = asyncio.run(session.ask('Summarize my USD sales this month.'))
        self.assertEqual(answer.verified_results[0].data['metrics']['revenue_minor'], 2400)
        self.assertEqual(len(provider.requests), 3)
        self.assertNotIn('999999', str(provider.requests[1]))
        self.assertEqual(sum(event.kind == 'grounding_requested' for event in session.events), 1)

    def test_failed_conversation_cannot_retry_silently(self):
        provider = FakeProvider(Locality.LOCAL, [CopilotError('provider_unavailable', 'No connection.')])
        session = Conversation(self.agent, (provider,))
        for _ in range(2):
            with self.assertRaises(CopilotError):
                asyncio.run(session.ask('Profit?'))
        self.assertEqual(len(provider.requests), 1)

    def test_missing_ledger_is_reported_before_any_model_probe(self):
        missing = Path(self.tmp.name) / 'not-a-real-ledger.sqlite3'
        provider = FakeProvider(Locality.LOCAL, [])
        with self.assertRaises(CopilotError) as caught:
            asyncio.run(Conversation(Copilot(missing), (provider,)).ask('Summarize sales.'))
        self.assertEqual(caught.exception.code, 'ledger_not_found')
        self.assertEqual(provider.checks, 0)
        self.assertEqual(provider.requests, [])
        self.assertFalse(missing.exists())

    def test_failed_tool_error_is_not_replaced_by_ungrounded_answer(self):
        provider = FakeProvider(Locality.LOCAL, [ModelResponse(tool_calls=(ToolCall('bad-date', 'get_business_summary',
            {'currency': 'USD', 'start_date': '2026-10-01'}),)), ModelResponse('I could not read the period.')])
        session = Conversation(self.agent, (provider,))
        with self.assertRaises(CopilotError) as caught:
            asyncio.run(session.ask('Summarize sales.'))
        self.assertEqual(caught.exception.code, 'invalid_arguments')
        self.assertIn('both start_date and end_date', str(caught.exception))
        self.assertTrue(any(event.kind == 'tool_failed' for event in session.events))

    def test_cli_uses_standard_app_database_when_path_is_omitted(self):
        from digibytes.ai import chat
        directory = Path(self.tmp.name)
        standard = directory / 'store.sqlite3'
        shutil.copy2(self.path, standard)
        provider = FakeProvider(Locality.LOCAL, [summary_call(), ModelResponse('Use the verified summary.')])
        output = StringIO()
        with (patch.object(chat, 'app_data_path', return_value=directory),
              patch.object(chat, 'OllamaProvider', return_value=provider),
              patch.object(chat, 'Copilot', side_effect=lambda path, policy: Copilot(path, policy=policy, clock=lambda: self.now)),
              patch('sys.argv', ['chat', '--ollama-model', 'example', '--question', 'Sales?']),
              contextlib.redirect_stdout(output), contextlib.redirect_stderr(StringIO())):
            self.assertEqual(chat.main(), 0)
        self.assertEqual(json.loads(output.getvalue())['verified_results'][0]['data']['metrics']['revenue_minor'], 2400)

    def test_revoked_permissions_close_conversation_before_resending_old_context(self):
        provider = FakeProvider(Locality.LOCAL, [summary_call(), ModelResponse('Use verified data.')])
        session = Conversation(self.agent, (provider,))
        asyncio.run(session.ask('Profit?'))
        self.agent.policy = Policy(allow_balances=True)
        with self.assertRaises(CopilotError) as caught:
            asyncio.run(session.ask('Continue.'))
        self.assertEqual(caught.exception.code, 'policy_changed')
        self.assertEqual(len(provider.requests), 2)

    def test_policy_change_while_model_is_running_stops_tool_execution(self):
        agent = self.agent
        class ChangingProvider(FakeProvider):
            async def generate(self, messages, schemas):
                agent.policy = Policy(allow_drafts=True)
                return summary_call()
        provider = ChangingProvider(Locality.LOCAL, [])
        with self.assertRaises(CopilotError) as caught:
            asyncio.run(Conversation(agent, (provider,)).ask('Profit?'))
        self.assertEqual(caught.exception.code, 'policy_changed')
        self.assertEqual(agent.audit, ())

    def test_status_callback_cannot_revoke_policy_then_still_send_question(self):
        provider = FakeProvider(Locality.LOCAL, [])
        def status(event):
            if event.kind == 'request_started':
                self.agent.policy = Policy(allow_balances=True)
        with self.assertRaises(CopilotError) as caught:
            asyncio.run(Conversation(self.agent, (provider,), on_event=status).ask('Profit?'))
        self.assertEqual(caught.exception.code, 'policy_changed')
        self.assertEqual(provider.requests, [])
