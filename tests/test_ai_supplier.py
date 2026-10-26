"""Read-only supplier tools, privacy and immutable purchase previews; no network."""

from dataclasses import FrozenInstanceError
from datetime import timedelta
import json
from pathlib import Path
from unittest.mock import Mock

from ai_support import LedgerFixture
from digibytes.ai import Copilot, CopilotError, Policy, ToolCall, ProviderMode
from digibytes.ai.conversation import Conversation
from digibytes.ai.context import CloudConsent, model_tool_result, permitted_tools
from digibytes.ai.provider import Locality, ModelResponse, ProviderSpec
from digibytes.ai.supplier import SupplierTools
from digibytes.supplier_trading import SupplierJournal


def offer():
    return dict(id='P_demo', name='Example subscription', currency='USDT', unit_price_usdt='2.50',
        price_fingerprint='a' * 64, available=True, stock=5, quantity_limits={'minimum': 1, 'maximum': 5},
        required_inputs={}, description='NEVER_EMIT_DESCRIPTION', purchase_instructions='NEVER_EMIT_DELIVERY')


class SupplierToolTests(LedgerFixture):
    def setUp(self):
        super().setUp()
        self.client, self.credentials = Mock(), Mock()
        self.credentials.get.return_value = 'fictional-secret-value'
        self.journal = SupplierJournal(Path(self.tmp.name) / 'quickdigi.sqlite3')
        self.supplier = SupplierTools(self.client, self.credentials, journal=self.journal, clock=lambda: self.now)
        self.agent = Copilot(self.path, policy=Policy(allow_supplier=True), supplier=self.supplier, clock=lambda: self.now)

    def test_supplier_permission_and_config_are_required_before_any_network(self):
        denied = self.make_agent()
        with self.assertRaises(CopilotError) as caught:
            denied.call(ToolCall('blocked', 'search_supplier_catalog', {}))
        self.assertEqual(caught.exception.code, 'permission_denied')
        self.client.request.assert_not_called()
        self.credentials.get.assert_not_called()
        names = {json.loads(schema)['name'] for schema in denied.tool_schemas()}
        self.assertNotIn('search_supplier_catalog', names)
        self.assertNotIn('prepare_supplier_purchase', names)
        self.assertNotIn('prepare_supplier_margin_change', names)

    def test_search_reads_one_page_and_does_not_claim_global_absence(self):
        self.client.request.return_value = dict(items=[offer()], next_after=8)
        before = self.ledger_dump()
        data = self.call('search_supplier_catalog', {'query': 'absent'}, agent=self.agent)
        self.assertEqual(data['products'], [])
        self.assertTrue(data['page_only'])
        self.assertEqual(data['next_after'], 8)
        self.client.request.assert_called_once_with('fictional-secret-value', 'GET', '/products?limit=20&after=0')
        self.assertEqual(self.ledger_dump(), before)

    def test_preview_totals_and_private_supplier_fields_never_reach_model(self):
        self.client.request.return_value = offer()
        result = self.agent.call(ToolCall('quote', 'prepare_supplier_purchase',
            {'supplier_product_id': 'P_demo', 'quantity': 2, 'margin_per_unit_minor': 400}))
        data = result.data
        self.assertEqual((data['total_cost_minor'], data['retail_price_minor'], data['expected_margin_minor']), (500, 650, 800))
        self.assertFalse(data['executable'])
        with self.assertRaises(FrozenInstanceError):
            self.supplier.get(data['proposal_id']).quantity = 3
        policy = Policy(allow_supplier=True, cloud_sharing_enabled=True)
        self.assertNotIn('prepare_supplier_purchase', permitted_tools(policy, Locality.CLOUD, CloudConsent(True)))
        with self.assertRaises(CopilotError):
            model_tool_result(result, policy, Locality.CLOUD, CloudConsent(True))
        wire = model_tool_result(result, policy, Locality.CLOUD, CloudConsent(True, supplier=True))
        for private in ('fictional-secret-value', 'NEVER_EMIT', 'price_fingerprint', 'proposal_id'):
            self.assertNotIn(private, wire)
        self.assertTrue(all(call.args[1] == 'GET' for call in self.client.request.call_args_list))
        self.assertEqual(len(self.store.transactions()), 6)

    def test_supplier_catalogue_returns_automatic_margin_and_resale_recommendation(self):
        self.client.request.return_value = dict(items=[dict(offer(), unit_price_usdt='30.00')], next_after=None)
        data = self.call('search_supplier_catalog', {'query': 'Example'}, agent=self.agent)
        self.assertEqual(data['products'][0]['suggested_margin_minor'], 750)
        self.assertEqual(data['products'][0]['suggested_retail_price_minor'], 3750)

    def test_invalid_margin_quantity_availability_and_value_are_rejected(self):
        for args in ({'supplier_product_id': 'P_demo', 'quantity': 1, 'margin_per_unit_minor': 0},
                     {'supplier_product_id': 'P_demo', 'quantity': True}):
            with self.assertRaises(CopilotError):
                self.call('prepare_supplier_purchase', args, agent=self.agent)
        self.client.request.assert_not_called()
        self.client.request.return_value = offer()
        with self.assertRaises(CopilotError):
            self.call('prepare_supplier_purchase', {'supplier_product_id': 'P_demo', 'quantity': 6}, agent=self.agent)

    def test_fresh_validation_blocks_changed_expired_and_foreign_previews(self):
        self.client.request.return_value = offer()
        draft = self.call('prepare_supplier_purchase', {'supplier_product_id': 'P_demo', 'quantity': 1}, agent=self.agent)
        identity = draft['proposal_id']
        self.assertEqual(self.supplier.validate_fresh(identity, offer()).quantity, 1)
        with self.assertRaises(CopilotError):
            self.supplier.validate_fresh(identity, dict(offer(), price_fingerprint='b' * 64))
        self.now += timedelta(minutes=10)
        with self.assertRaises(CopilotError):
            self.supplier.validate_fresh(identity, offer())
        with self.assertRaises(CopilotError):
            SupplierTools(self.client, self.credentials).get(identity)

    def test_supplier_read_budget_is_bounded(self):
        self.client.request.return_value = dict(items=[], next_after=None)
        for _ in range(12):
            self.call('search_supplier_catalog', {}, agent=self.agent)
        with self.assertRaises(CopilotError) as caught:
            self.call('search_supplier_catalog', {}, agent=self.agent)
        self.assertEqual(caught.exception.code, 'supplier_limit')
        self.assertEqual(self.client.request.call_count, 12)

    def test_supplier_margin_change_requires_preview_confirmation_and_revalidation(self):
        self.client.request.return_value = offer()
        draft = self.call('prepare_supplier_margin_change',
            {'supplier_product_id': 'P_demo', 'proposed_margin_minor': 750}, agent=self.agent)
        self.assertFalse(draft['executable'])
        self.assertEqual((draft['current_margin_minor'], draft['proposed_margin_minor']), (400, 750))
        self.assertFalse(draft['current_margin_saved'])
        self.assertEqual(self.journal.saved_margin('P_demo'), None)
        self.supplier.get_margin_proposal(draft['proposal_id'])
        # A state change between preview and approval makes the draft stale.
        self.journal.set_margin('P_demo', 500)
        with self.assertRaises(CopilotError):
            self.supplier.get_margin_proposal(draft['proposal_id'])

    def test_approved_supplier_margin_proposal_is_atomic_and_idempotent(self):
        self.client.request.return_value = offer()
        draft = self.call('prepare_supplier_margin_change',
            {'supplier_product_id': 'P_demo', 'proposed_margin_minor': 800}, agent=self.agent)
        result = self.supplier.decide_margin_proposal(draft['proposal_id'], approve=True)
        self.assertEqual(result, 'approved')
        self.assertEqual(self.journal.margin('P_demo'), 800)
        backup = Path(self.tmp.name) / 'quickdigi.json'
        self.journal.export(backup)
        restored = SupplierJournal(Path(self.tmp.name) / 'restored.sqlite3')
        restored.merge(backup)
        with restored.db() as db:
            self.assertEqual(db.execute('SELECT outcome FROM margin_decisions').fetchone()[0], 'approved')
        with self.assertRaises(CopilotError):
            self.supplier.decide_margin_proposal(draft['proposal_id'], approve=True)

    def test_margin_proposal_model_projection_omits_local_proposal_identity(self):
        self.client.request.return_value = offer()
        result = self.agent.call(ToolCall('margin', 'prepare_supplier_margin_change',
            {'supplier_product_id': 'P_demo', 'proposed_margin_minor': 800}))
        wire = model_tool_result(result, self.agent.policy, Locality.LOCAL, CloudConsent())
        self.assertIn('proposed_margin_minor', wire)
        self.assertNotIn(result.data['proposal_id'], wire)
        self.assertNotIn('price_fingerprint', wire)

    def test_cloud_conversation_reads_catalogue_and_prepares_preview_without_order(self):
        import asyncio
        self.client.request.side_effect = [dict(items=[offer()], next_after=None), offer()]
        responses = [ModelResponse(tool_calls=(ToolCall('catalog', 'search_supplier_catalog', {}),)),
                     ModelResponse(tool_calls=(ToolCall('preview', 'prepare_supplier_purchase',
                         {'supplier_product_id': 'P_demo', 'quantity': 2}),)),
                     ModelResponse('Review the supplier preview; no order was placed.')]
        class Provider:
            spec = ProviderSpec('fictional-cloud', Locality.CLOUD, True)
            async def verify(inner):
                return inner.spec
            async def generate(inner, messages, schemas):
                return responses.pop(0)
        agent = Copilot(self.path, policy=Policy(mode=ProviderMode.CLOUD_ONLY,
            cloud_sharing_enabled=True, allow_supplier=True), supplier=self.supplier, clock=lambda: self.now)
        before = self.ledger_dump()
        result = asyncio.run(Conversation(agent, (Provider(),), consent=CloudConsent(True, supplier=True)).ask('Prepare two supplier units.'))
        self.assertEqual(len(result.verified_results), 2)
        self.assertEqual(result.verified_results[-1].data['total_cost_minor'], 500)
        self.assertTrue(all(call.args[1] == 'GET' for call in self.client.request.call_args_list))
        self.assertEqual(self.ledger_dump(), before)
