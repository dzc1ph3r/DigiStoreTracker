"""Delivered-order proof, atomic accounting and persistent duplicate prevention."""

from datetime import datetime, timedelta, timezone
import json
import sqlite3
from unittest.mock import Mock

from ai_support import LedgerFixture
from digibytes.quickdigi import SupplierError
from digibytes.supplier_reconciliation import (
    DeliveredOrder, apply_reconciliation, order_key, prepare_reconciliation, verify_delivered,
)


class ReconciliationTests(LedgerFixture):
    def setUp(self):
        super().setUp()
        self.proof = DeliveredOrder('request-demo', 'QD-demo', 'P-demo', 'Example', 2, 250, self.now.isoformat())

    def prepare(self, **kwargs):
        return prepare_reconciliation(self.store, self.proof, self.product_id, clock=lambda: self.now, **kwargs)

    def apply(self, plan, proof=None):
        return apply_reconciliation(self.store, plan, proof or self.proof, clock=lambda: self.now)

    def test_new_purchase_records_stock_cost_and_debit_once_without_creating_profit(self):
        product = dict(self.store.product(self.product_id))
        account = next(row for row in self.store.accounts() if row['id'] == self.usd)
        original_profit = self.store.summary()['profit']
        plan = self.prepare(account_id=self.usd)
        result = self.apply(plan)
        item = self.store.product(self.product_id)
        self.assertEqual(item['stock'], product['stock'] + 2)
        self.assertEqual(item['cost'], (product['stock'] * product['cost'] + 500 + item['stock'] // 2) // item['stock'])
        self.assertEqual(self.store.db.execute('SELECT balance FROM accounts WHERE id=?', (self.usd,)).fetchone()[0], account['balance'] - 500)
        self.assertEqual(self.store.summary()['profit'], original_profit)
        tx = self.store.db.execute('SELECT * FROM transactions WHERE id=?', (result['transaction_id'],)).fetchone()
        self.assertEqual((tx['kind'], tx['amount'], tx['cost'], tx['quantity']), ('Stock purchase', -500, 500, 2))
        with self.assertRaises(ValueError):
            self.apply(plan)
        self.assertEqual(self.store.product(self.product_id)['stock'], product['stock'] + 2)

    def test_linking_existing_purchase_changes_neither_stock_nor_balance(self):
        self.store.restock(self.product_id, '2', '2.50', self.usd)
        transaction = self.store.db.execute('SELECT max(id) FROM transactions').fetchone()[0]
        plan = self.prepare(transaction_id=transaction)
        stock, accounts, tx = self.store.product(self.product_id)['stock'], self.store.accounts(), self.store.transactions()
        self.apply(plan)
        self.assertEqual(self.store.product(self.product_id)['stock'], stock)
        self.assertEqual(self.store.accounts(), accounts)
        self.assertEqual(self.store.transactions(), tx)
        second = DeliveredOrder('another-request', 'QD-another', 'P-demo', 'Example', 2, 250, self.now.isoformat())
        with self.assertRaises(ValueError):
            prepare_reconciliation(self.store, second, self.product_id, transaction_id=transaction, clock=lambda: self.now)

    def test_stale_balance_expired_delivery_mismatch_and_dzd_product_are_rejected(self):
        plan = self.prepare(account_id=self.usd)
        self.store.adjust_balance(self.usd, '99', 'Balance changed after preview')
        with self.assertRaises(ValueError):
            self.apply(plan)
        self.now += timedelta(minutes=10)
        with self.assertRaises(ValueError):
            self.prepare(account_id=self.usd)
        self.now -= timedelta(minutes=10)
        dinar = next(p['id'] for p in self.store.products() if p['currency'] == 'DZD')
        with self.assertRaises(ValueError):
            prepare_reconciliation(self.store, self.proof, dinar, account_id=self.usd, clock=lambda: self.now)
        with self.assertRaises(ValueError):
            self.prepare(transaction_id=1)

    def test_audit_failure_rolls_back_stock_account_and_transaction(self):
        plan = self.prepare(account_id=self.usd)
        before = tuple(self.store.db.iterdump())
        self.store.db.execute("""CREATE TEMP TRIGGER fail_reconciliation BEFORE INSERT ON settings
            WHEN NEW.key LIKE 'supplier_reconciliation:%'
            BEGIN SELECT RAISE(ABORT, 'Fictional failure'); END""")
        with self.assertRaises(sqlite3.Error):
            self.apply(plan)
        self.assertEqual(tuple(self.store.db.iterdump()), before)

    def test_sql_restore_preserves_reconciliation_identity(self):
        self.apply(self.prepare(account_id=self.usd))
        path = self.path.parent / 'backup.sql'
        self.store.export_sql(path)
        info = self.store.inspect_sql(path)
        self.store.import_sql(path, info.digest)
        self.assertTrue(self.store.setting(order_key(self.proof.remote_id)))
        with self.assertRaises(ValueError):
            self.prepare(account_id=self.usd)

    def test_verified_delivery_drops_private_codes_and_rejects_refunded_orders(self):
        record = dict(identity='request-demo', remote_id='QD-demo', kind='order', state='accepted', name='Example',
            body=json.dumps(dict(product_id='P-demo', quantity=2, unit_price_usdt='2.50', price_fingerprint='a' * 64, inputs={})),
            snapshot=json.dumps(dict(status='paid', delivery_ready=True)))
        trading = Mock()
        trading.delivery.return_value = ['NEVER_STORE_DELIVERY_ONE', 'NEVER_STORE_DELIVERY_TWO']
        trading.journal.record.return_value = record
        result = verify_delivered(trading, 'request-demo', clock=lambda: self.now)
        self.assertEqual(result.total, 500)
        self.assertNotIn('NEVER_STORE', repr(result))
        trading.delivery.return_value = ['', 'NEVER_STORE_DELIVERY_TWO']
        with self.assertRaises(SupplierError):
            verify_delivered(trading, 'request-demo', clock=lambda: self.now)
        trading.delivery.return_value = ['NEVER_STORE_DELIVERY_ONE', 'NEVER_STORE_DELIVERY_TWO']
        trading.journal.record.return_value = dict(record, snapshot=json.dumps(dict(status='refunded', delivery_ready=True)))
        with self.assertRaises(SupplierError):
            verify_delivered(trading, 'request-demo', clock=lambda: self.now)
