"""Temporary, fictional Copilot ledger fixtures; no personal database access."""

from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest

from digibytes.ai import Copilot, Policy, ToolCall
from digibytes.store import Store


class LedgerFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'ledger.sqlite3'
        self.now = datetime(2026, 10, 23, 12, tzinfo=timezone.utc)
        self.store = Store(self.path)
        self.usd, self.bybit, self.dzd = 1, 2, 5
        self.store.save_product('Private product label', 'Private category', '12', '5', '20',
            information='NEVER_EMIT_DESCRIPTION', purchase_instructions='NEVER_EMIT_PURCHASE_GUIDE')
        self.product_id = self.store.products()[0]['id']
        self.store.save_product('Dinar product', '', '150', '50', '4', currency='DZD')
        self.store.adjust_balance(self.usd, '100', 'NEVER_EMIT_CUSTOMER_NOTE')
        self.store.sale(self.product_id, '2', '12', self.usd, '.50', 'NEVER_EMIT_CUSTOMER_NOTE')
        self.store.expense(self.usd, '3', 'NEVER_EMIT_CUSTOMER_NOTE')
        self.store.transfer(self.usd, self.bybit, '10', '1')
        self.store.restock(self.product_id, '2', '6', self.usd)
        self.store.set_setting('private_setting', 'NEVER_EMIT_OTHER_SETTINGS')
        with self.store.db:
            self.store.db.execute("UPDATE transactions SET created='2026-10-10T12:00:00+00:00'")
        self.agent = self.make_agent()

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def make_agent(self, **permissions):
        return Copilot(self.path, policy=Policy(**permissions), clock=lambda: self.now)

    def call(self, name, args=None, *, agent=None):
        return (agent or self.agent).call(ToolCall('test-1', name, {} if args is None else args)).data

    def ledger_dump(self):
        return tuple(self.store.db.iterdump())
