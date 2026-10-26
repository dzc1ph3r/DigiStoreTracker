"""Registry, privacy, immutable payloads, SQL isolation and resource boundaries."""

from dataclasses import FrozenInstanceError
import json
from pathlib import Path
from unittest.mock import patch

from ai_support import LedgerFixture
from digibytes.ai import Copilot, CopilotError, ToolCall
from digibytes.ai.schemas import json_object


class ToolSecurityTests(LedgerFixture):
    def test_all_read_tools_and_drafts_leave_ledger_bytes_and_records_unchanged(self):
        before, raw = self.ledger_dump(), self.path.read_bytes()
        agent = self.make_agent(allow_drafts=True, allow_balances=True)
        for name, args in (
                ('get_business_summary', {'currency': 'USD'}), ('get_inventory_status', {'currency': 'USD'}),
                ('get_product_performance', {'currency': 'USD'}), ('get_account_balances', {'currency': 'USD'}),
                ('get_exchange_rate', {}), ('prepare_price_change', {'currency': 'USD', 'product_id': self.product_id, 'proposed_price_minor': 1500})):
            self.call(name, args, agent=agent)
        self.assertEqual(self.ledger_dump(), before)
        self.assertEqual(self.path.read_bytes(), raw)

    def test_tool_output_omits_notes_descriptions_guides_and_unrelated_settings(self):
        outputs = [self.call(name, args) for name, args in (
            ('get_business_summary', {'currency': 'USD'}), ('get_inventory_status', {'currency': 'USD'}),
            ('get_product_performance', {'currency': 'USD'}), ('get_exchange_rate', {}))]
        text = json.dumps(outputs)
        self.assertNotIn('NEVER_EMIT', text)
        self.assertNotIn('Private product label', text)
        self.assertNotIn('Private category', text)

    def test_labels_are_a_host_opt_in_and_still_exclude_private_descriptions(self):
        data = self.call('get_inventory_status', {'currency': 'USD'}, agent=self.make_agent(allow_labels=True))
        self.assertEqual(data['products'][0]['name'], 'Private product label')
        self.assertNotIn('NEVER_EMIT', json.dumps(data))

    def test_unknown_tools_cannot_execute_code_sql_financial_actions_or_network_requests(self):
        before = self.ledger_dump()
        for name in ('execute_sql', 'eval', 'execute_approved', 'approve_proposal', 'purchase', 'read_credentials'):
            with self.subTest(name=name), self.assertRaises(CopilotError) as caught:
                self.call(name)
            self.assertEqual(caught.exception.code, 'unknown_tool')
        self.assertEqual(self.ledger_dump(), before)

    def test_schema_rejects_extra_fields_bools_as_money_and_prompt_sql_strings(self):
        attempts = [('get_business_summary', {'currency': "USD' OR 1=1--"}),
            ('get_business_summary', {'currency': 'USD', 'sql': 'DELETE FROM products'}),
            ('get_inventory_status', {'currency': 'USD', 'limit': True}),
            ('get_inventory_status', {'currency': 'USD', 'lookback_days': 0}),
            ('get_business_summary', {'currency': 'USD', 'start_date': '20261001', 'end_date': '2026-10-02'})]
        for name, args in attempts:
            with self.subTest(args=args), self.assertRaises(CopilotError):
                self.call(name, args)

    def test_default_policy_cannot_be_enabled_by_model_arguments(self):
        with self.assertRaises(CopilotError):
            self.call('prepare_price_change', {'currency': 'USD', 'product_id': self.product_id,
                'proposed_price_minor': 1500, 'allow_drafts': True})
        names = {json.loads(schema)['name'] for schema in self.agent.tool_schemas()}
        self.assertNotIn('prepare_price_change', names)
        self.assertNotIn('get_account_balances', names)

    def test_typed_request_and_result_are_not_mutable_through_nested_dicts(self):
        args = {'currency': 'USD'}
        call = ToolCall('test', 'get_business_summary', args)
        args['currency'] = 'DZD'
        call.arguments['currency'] = 'DZD'
        self.assertEqual(call.arguments['currency'], 'USD')
        result = self.agent.call(call)
        result.data['currency'] = 'DZD'
        self.assertEqual(result.data['currency'], 'USD')
        with self.assertRaises(FrozenInstanceError):
            call.name = 'execute_sql'

    def test_json_parser_rejects_duplicate_keys_nan_and_fractional_money(self):
        for text in ('{"currency":"USD","currency":"DZD"}', '{"value":NaN}', '{"value":1.5}', '[]', ' ' * 8193):
            with self.assertRaises(CopilotError):
                json_object(text)

    def test_oversized_call_and_collection_payloads_are_rejected(self):
        for arguments in ({'value': 'x' * 2049}, {'value': [0] * 257},
                          {f'field_{i}': 0 for i in range(129)}):
            with self.assertRaises(CopilotError):
                ToolCall('test', 'get_exchange_rate', arguments)

    def test_sqlite_connection_rejects_writes_secret_columns_and_attachments(self):
        for sql in ('UPDATE products SET price=0', 'SELECT note FROM transactions',
                    'SELECT information FROM products', "ATTACH DATABASE ':memory:' AS other"):
            with self.subTest(sql=sql), self.assertRaises(CopilotError):
                with self.agent.reader.snapshot() as db:
                    db._connection.execute(sql)
        self.assertEqual(self.store.product(self.product_id)['price'], 1200)

    def test_absent_database_is_not_created_and_error_does_not_expose_path(self):
        missing = Path(self.tmp.name) / 'private-location.sqlite3'
        with self.assertRaises(CopilotError) as caught:
            self.call('get_business_summary', {'currency': 'USD'}, agent=Copilot(missing))
        self.assertFalse(missing.exists())
        self.assertNotIn(str(missing), str(caught.exception))

    def test_analysis_does_not_construct_store_or_open_network_connections(self):
        with (patch('digibytes.store.Store.__init__', side_effect=AssertionError('write-capable constructor')),
              patch('socket.create_connection', side_effect=AssertionError('network'))):
            self.call('get_business_summary', {'currency': 'USD'})

    def test_session_limit_and_audit_do_not_persist_arguments_or_results(self):
        for index in range(100):
            self.agent.call(ToolCall('test', 'get_exchange_rate', {}))
        with self.assertRaises(CopilotError) as caught:
            self.call('get_exchange_rate')
        self.assertEqual(caught.exception.code, 'session_limit')
        self.assertTrue(all(not hasattr(event, 'arguments') and not hasattr(event, 'data') for event in self.agent.audit))
