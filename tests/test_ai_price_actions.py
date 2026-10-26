"""Only trusted desktop decisions can apply drafts; ledger and audit commit together."""

from datetime import timedelta
from unittest.mock import patch

from ai_support import LedgerFixture
from digibytes.ai import CopilotError
from digibytes.ai_price_actions import decide_price, price_audit


class PriceActionTests(LedgerFixture):
    def setUp(self):
        super().setUp()
        self.agent = self.make_agent(allow_drafts=True)

    def prepare(self):
        return self.agent.proposals.prepare_price_change(dict(product_id=self.product_id, currency='USD', proposed_price_minor=1500))

    def decide(self, draft, approve=True):
        return decide_price(self.store, self.agent.proposals, draft['proposal_id'], draft['operation_fingerprint'], approve=approve)

    def test_price_and_audit_are_applied_once_and_unrelated_fields_are_preserved(self):
        draft = self.prepare()
        original = dict(self.store.product(self.product_id))
        result = self.decide(draft)
        self.assertEqual(result['outcome'], 'applied')
        expected = dict(original, price=1500)
        self.assertEqual(dict(self.store.product(self.product_id)), expected)
        self.assertEqual(price_audit(self.store), [result])
        self.assertEqual(self.agent.proposals.get(draft['proposal_id']).status, 'applied')
        with self.assertRaises(CopilotError):
            self.decide(draft)
        self.assertEqual(len(price_audit(self.store)), 1)

    def test_rejection_is_durable_and_cannot_later_be_approved(self):
        draft = self.prepare()
        price = self.store.product(self.product_id)['price']
        self.decide(draft, False)
        self.assertEqual(self.store.product(self.product_id)['price'], price)
        self.assertEqual(price_audit(self.store)[0]['outcome'], 'rejected')
        with self.assertRaises(CopilotError):
            self.decide(draft)

    def test_stale_expired_forged_and_foreign_session_proposals_cannot_write(self):
        draft = self.prepare()
        forged = dict(draft, operation_fingerprint='0' * 64)
        with self.assertRaises(CopilotError):
            self.decide(forged)
        with self.assertRaises(CopilotError):
            decide_price(self.store, self.make_agent(allow_drafts=True).proposals,
                         draft['proposal_id'], draft['operation_fingerprint'], approve=True)
        with self.store.db:
            self.store.db.execute('UPDATE products SET cost=cost+1 WHERE id=?', (self.product_id,))
        with self.assertRaises(CopilotError):
            self.decide(draft)
        expired = self.prepare()
        self.now += timedelta(minutes=11)
        with self.assertRaises(CopilotError):
            self.decide(expired)
        self.assertEqual(self.store.product(self.product_id)['price'], 1200)
        self.assertEqual(price_audit(self.store), [])

    def test_audit_failure_rolls_back_and_failed_update_does_not_commit_audit(self):
        draft = self.prepare()
        self.store.db.execute("""CREATE TEMP TRIGGER block_price BEFORE UPDATE OF price ON products
            BEGIN SELECT RAISE(ABORT, 'Fictional write failure'); END""")
        import sqlite3
        with self.assertRaises(sqlite3.Error):
            self.decide(draft)
        self.assertEqual(price_audit(self.store), [])
        self.assertEqual(self.store.product(self.product_id)['price'], 1200)
        self.store.db.execute('DROP TRIGGER block_price')
        self.decide(draft)
        self.assertEqual(self.store.product(self.product_id)['price'], 1500)

    def test_sql_export_and_import_preserve_price_decision_audit(self):
        draft = self.prepare()
        self.decide(draft)
        target = self.path.parent / 'backup.sql'
        self.store.export_sql(target)
        preview = self.store.inspect_sql(target)
        self.store.import_sql(target, preview.digest)
        self.assertEqual(price_audit(self.store)[0]['proposal_id'], draft['proposal_id'])
        self.assertEqual(self.store.product(self.product_id)['price'], 1500)
