"""Durable financial intent, exact prices, delivery and deposit boundary tests."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from digibytes.quickdigi import QuickDigiClient, SupplierError
from digibytes.supplier_trading import (
    SupplierJournal, SupplierTrading, payable_instructions, price, product, purchase_body,
    available_payment_methods, recommended_margin_minor,
)


def offer():
    return dict(id='P_demo', name='Example', description='A test product', currency='USDT',
                unit_price_usdt='2.50', price_fingerprint='a' * 64, available=True,
                stock=10, quantity_limits={'minimum': 1, 'maximum': 5},
                required_inputs={'type': 'object', 'properties': {}, 'additionalProperties': False})


def order():
    return dict(id='QD-demo', status='paid', currency='USDT', total_usdt='5.00000000',
                product={'id': 'P_demo', 'quantity': 2, 'unit_price_usdt': '2.50'},
                delivery={'ready': False})


def deposit():
    return dict(id='wdi-demo', status='awaiting_payment', currency='USDT',
                payment_method='usdt_bep20', amount_usdt='10.00000000',
                exact_amount_usdt='10.0007', payable=True, payment_code='code-123',
                expires_at=(datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
                instructions={'address': '0x' + '1' * 40, 'network': 'BSC', 'send_exact_amount': True})


def payment_methods():
    return {'methods': [
        {'id': 'usdt_bep20', 'name': 'USDT BEP20', 'enabled': True},
        {'id': 'binance_pay_id', 'name': 'Binance Pay', 'enabled': True},
        {'id': 'usdt_trc20', 'name': 'USDT TRC20', 'enabled': True},
        {'id': 'usdt_erc20', 'name': 'USDT ERC20', 'enabled': False},
    ]}


class TradingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.journal = SupplierJournal(Path(self.tmp.name) / 'supplier.sqlite3')
        self.credentials = Mock()
        self.credentials.get.return_value = 'qd_rk_demo.ExampleSecret'
        self.transport = Mock()
        self.client = QuickDigiClient(api_transport=self.transport)
        self.trading = SupplierTrading(self.client, self.credentials, self.journal)

    def tearDown(self):
        self.tmp.cleanup()

    def test_catalog_continues_after_empty_page_and_validates_cursor(self):
        self.transport.side_effect = [(200, {'items': [], 'next_after': 7}, None),
                                      (200, {'items': [offer()], 'next_after': None}, None)]
        self.assertEqual(self.trading.catalog()[0]['id'], 'P_demo')
        self.assertIn('after=7', self.transport.call_args.args[1])
        self.transport.side_effect = None
        self.transport.return_value = (200, {'items': [], 'next_after': 0}, None)
        with self.assertRaises(SupplierError):
            self.trading.catalog()

    def test_price_and_purchase_limits(self):
        self.assertEqual(price(650), '6.50')
        for units in (0, 6, True, 100):
            with self.assertRaises(SupplierError):
                purchase_body(offer(), units)
        item = offer()
        item['unit_price_usdt'] = '7.50'
        with self.assertRaises(SupplierError):
            purchase_body(item, 2)
        item = offer()
        item['required_inputs']['properties'] = {'email': {}}
        with self.assertRaises(SupplierError):
            product(item)

    def test_purchase_is_committed_before_post_and_uses_supplier_cost(self):
        def transport(method, path, key, body, identity):
            saved = SupplierJournal(self.journal.path).record(identity)
            self.assertEqual(saved['state'], 'uncertain')
            self.assertEqual(saved['body'], body)
            self.assertEqual(saved['retail'], '6.50')
            self.assertEqual(json.loads(body)['unit_price_usdt'], '2.50')
            return 202, {'order': order()}, None
        self.transport.side_effect = transport
        record = self.trading.buy(offer(), 2, 400, 'customer-1')
        self.assertEqual(record['remote_id'], 'QD-demo')
        self.assertEqual(record['state'], 'accepted')

    def test_no_post_if_journal_commit_fails(self):
        with patch.object(self.journal, 'prepare', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                self.trading.buy(offer(), 2, 400, 'customer-1')
        self.transport.assert_not_called()

    def test_timeout_survives_restart_and_key_rotation_with_exact_body_identity(self):
        self.transport.side_effect = SupplierError('Cannot reach QuickDigi.')
        with self.assertRaises(SupplierError):
            self.trading.buy(offer(), 2, 400, 'customer-1')
        saved = self.journal.records()[0]
        self.assertEqual(saved['state'], 'uncertain')
        first_body, first_identity = self.transport.call_args.args[3:]
        restarted = SupplierTrading(self.client, self.credentials, SupplierJournal(self.journal.path))
        self.credentials.get.return_value = 'qd_rk_rotated.NewSecret'
        self.transport.side_effect = None
        self.transport.return_value = (202, {'order': order()}, None)
        restarted.submit(saved['identity'])
        self.assertEqual(self.transport.call_args.args[3:], (first_body, first_identity))
        self.assertEqual(self.transport.call_args.args[2], 'qd_rk_rotated.NewSecret')

    def test_known_order_is_read_never_rebought_and_receipt_cannot_change(self):
        self.transport.return_value = (202, {'order': order()}, None)
        saved = self.trading.buy(offer(), 2, 400, 'customer-1')
        self.transport.return_value = (200, order(), None)
        self.trading.buy(offer(), 2, 400, 'customer-1')
        self.assertEqual(self.transport.call_args.args[:2], ('GET', '/orders/QD-demo'))
        with self.assertRaises(SupplierError):
            self.trading.buy(offer(), 1, 400, 'customer-1')
        self.assertEqual(len(self.journal.records()), 1)

    def test_mismatched_response_keeps_uncertain_identity(self):
        remote = order()
        remote['total_usdt'] = '0.01'
        self.transport.return_value = (202, {'order': remote}, None)
        with self.assertRaises(SupplierError):
            self.trading.buy(offer(), 2, 400, 'customer-1')
        self.assertEqual(self.journal.records()[0]['state'], 'uncertain')
        self.assertEqual(self.journal.records()[0]['remote_id'], '')

    def test_delivery_preserves_complete_units(self):
        self.transport.return_value = (202, {'order': order()}, None)
        saved = self.trading.buy(offer(), 2, 400, 'customer-1')
        remote = order()
        remote['delivery']['ready'] = True
        units = [' user | password | inner|payload\n\tآخر ', '']
        self.transport.side_effect = [(200, remote, None),
            (200, {'order_id': 'QD-demo', 'quantity': 2, 'items': units}, None)]
        self.assertEqual(self.trading.delivery(saved['identity']), units)
        self.assertNotIn('password', self.journal.record(saved['identity'])['snapshot'])

    def test_margin_is_per_product_and_auto_recommendation_scales_with_cost(self):
        self.assertEqual(recommended_margin_minor(250), 400)
        self.assertEqual(recommended_margin_minor(3000), 750)
        self.assertEqual(self.journal.saved_margin('P_demo'), None)
        self.journal.set_margin('P_demo', 725)
        self.assertEqual(SupplierJournal(self.journal.path).margin('P_demo'), 725)
        self.assertEqual(self.journal.margin('P_other'), 400)
        with self.assertRaises(SupplierError):
            self.journal.set_margin('P_demo', 0)
        with self.assertRaises(SupplierError):
            self.trading.buy(offer(), 2, 0, 'customer-1')
        self.transport.assert_not_called()

    def test_deposit_saved_before_post_and_exact_instructions_not_base_amount(self):
        self.transport.side_effect = [(200, payment_methods(), None), (200, {'deposit': None}, None),
                                      (201, {'deposit': deposit()}, None)]
        record = self.trading.deposit('10.00', 'usdt_bep20', 'deposit-1')
        self.assertEqual(json.loads(record['body'])['amount_usdt'], '10.00')
        instructions = payable_instructions(json.loads(record['snapshot']))
        self.assertEqual(instructions[0], '10.0007')

    def test_active_deposit_prevents_new_intent_or_post(self):
        self.transport.side_effect = [(200, payment_methods(), None), (200, {'deposit': deposit()}, None)]
        with self.assertRaises(SupplierError):
            self.trading.deposit('10.00', 'usdt_bep20', 'deposit-1')
        self.assertEqual(self.transport.call_count, 2)
        self.assertEqual(self.journal.records(), [])

    def test_malformed_active_deposit_response_never_creates_instructions(self):
        self.transport.side_effect = [(200, payment_methods(), None), (200, {}, None)]
        with self.assertRaises(SupplierError):
            self.trading.deposit('10.00', 'usdt_bep20', 'deposit-1')
        self.assertEqual(self.transport.call_count, 2)
        self.assertEqual(self.journal.records(), [])

    def test_expired_nonpayable_and_wrong_network_deposits_hide_receivers(self):
        for changes in ({'payable': False}, {'status': 'credited'},
                        {'expires_at': '2000-01-01T00:00:00+00:00'},
                        {'expires_at': '2030-01-01T00:00:00'}, {'exact_amount_usdt': '10.00'},
                        {'instructions': {'address': '0x' + '1'*40, 'network': 'ETH', 'send_exact_amount': True}}):
            value = deposit()
            value.update(changes)
            self.assertIsNone(payable_instructions(value))

    def test_unknown_deposit_blocks_new_intent_until_recovered(self):
        self.transport.side_effect = [(200, payment_methods(), None), (200, {'deposit': None}, None),
                                      SupplierError('Network failure')]
        with self.assertRaises(SupplierError):
            self.trading.deposit('10.00', 'usdt_bep20', 'deposit-1')
        self.transport.side_effect = None
        self.transport.side_effect = [(200, payment_methods(), None), (200, {'deposit': None}, None)]
        with self.assertRaises(SupplierError):
            self.trading.deposit('11.00', 'usdt_bep20', 'deposit-2')
        self.assertEqual(len(self.journal.records()), 1)

    def test_all_live_enabled_payment_methods_are_available_and_generic_instructions_are_safe(self):
        options = available_payment_methods(payment_methods())
        self.assertEqual([item[0] for item in options], ['usdt_bep20', 'binance_pay_id', 'usdt_trc20'])
        value = deposit()
        value.update(payment_method='usdt_trc20', exact_amount_usdt='10.00001234',
                     instructions={'address': 'T' + 'A' * 33, 'network': 'TRC20',
                                   'send_exact_amount': True})
        instructions = payable_instructions(value)
        self.assertEqual(instructions[0], '10.00001234')
        self.assertIn('TRC20', instructions[1])
        self.assertEqual(instructions[2], 'USDT TRC20')

    def test_journal_merge_restores_identity_and_rejects_conflicts_atomically(self):
        saved = self.journal.prepare('order', purchase_body(offer(), 2), 'customer-1', '6.50', 'Example')
        path = Path(self.tmp.name) / 'backup.json'
        self.journal.export(path)
        restored = SupplierJournal(Path(self.tmp.name) / 'restored.sqlite3')
        restored.merge(path)
        self.assertEqual(restored.records()[0]['identity'], saved['identity'])
        self.assertEqual(restored.records()[0]['state'], 'uncertain')
        changed = json.loads(path.read_text())
        changed['operations'][0]['retail'] = '7.50'
        path.write_text(json.dumps(changed))
        with self.assertRaises(SupplierError):
            restored.merge(path)
        self.assertEqual(restored.records()[0]['retail'], '6.50')

    def test_rate_limit_blocks_further_requests(self):
        self.transport.return_value = (429, {}, None)
        for _ in range(2):
            with self.assertRaises(SupplierError):
                self.trading.request('GET', '/products')
        self.transport.assert_called_once()


if __name__ == '__main__':
    unittest.main()
