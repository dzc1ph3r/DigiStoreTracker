"""Draft ownership, immutability, expiry and state validation; never execution."""

from dataclasses import FrozenInstanceError
from datetime import timedelta

from ai_support import LedgerFixture
from digibytes.ai import CopilotError


class ProposalTests(LedgerFixture):
    def setUp(self):
        super().setUp()
        self.agent = self.make_agent(allow_drafts=True)

    def prepare(self, **overrides):
        args = dict(product_id=self.product_id, currency='USD', proposed_price_minor=1500)
        args.update(overrides)
        return self.call('prepare_price_change', args)

    def test_draft_uses_trusted_current_values_and_cannot_execute(self):
        before = self.ledger_dump()
        data = self.prepare()
        self.assertEqual(data['current_price_minor'], 1200)
        self.assertEqual(data['current_cost_minor'], self.store.product(self.product_id)['cost'])
        self.assertEqual(data['status'], 'pending_review')
        self.assertFalse(data['executable'])
        self.assertEqual(len(data['operation_fingerprint']), 64)
        self.assertEqual(self.ledger_dump(), before)
        self.assertFalse(hasattr(self.agent.proposals, 'execute'))
        self.assertFalse(hasattr(self.agent.proposals, 'approve'))

    def test_currency_amount_and_extra_state_cannot_be_forged(self):
        for overrides in ({'currency': 'DZD'}, {'proposed_price_minor': -1},
                          {'proposed_price_minor': True}, {'proposed_price_minor': 100_000_000_001},
                          {'current_price_minor': 1}, {'proposed_price_minor': 1200}):
            with self.subTest(overrides=overrides), self.assertRaises(CopilotError):
                self.prepare(**overrides)

    def test_preview_is_immutable_and_session_owned(self):
        data = self.prepare()
        proposal = self.agent.proposals.get(data['proposal_id'])
        with self.assertRaises(FrozenInstanceError):
            proposal.proposed_price_minor = 0
        data['proposed_price_minor'] = 0
        self.assertEqual(self.agent.proposals.get(proposal.proposal_id).proposed_price_minor, 1500)
        with self.assertRaises(CopilotError):
            self.make_agent(allow_drafts=True).proposals.get(proposal.proposal_id)

    def test_price_or_cost_changes_invalidate_preview(self):
        for column in ('price', 'cost'):
            data = self.prepare()
            with self.store.db:
                self.store.db.execute(f'UPDATE products SET {column}={column}+1 WHERE id=?', (self.product_id,))
            checked = self.agent.proposals.validate(data['proposal_id'])
            self.assertEqual(checked.status, 'stale')
            self.assertFalse(checked.to_dict()['executable'])

    def test_expired_and_rejected_previews_never_become_approved(self):
        first = self.prepare()
        self.now += timedelta(minutes=10)
        self.assertEqual(self.agent.proposals.validate(first['proposal_id']).status, 'expired')
        second = self.prepare()
        self.agent.proposals.reject(second['proposal_id'])
        self.assertEqual(self.agent.proposals.validate(second['proposal_id']).status, 'rejected')
        self.assertEqual(self.store.product(self.product_id)['price'], 1200)

    def test_deleted_product_makes_preview_stale(self):
        self.store.save_product('Untraded item', '', '3', '1')
        product_id = next(p['id'] for p in self.store.products() if p['name'] == 'Untraded item')
        data = self.prepare(product_id=product_id)
        with self.store.db:
            self.store.db.execute('DELETE FROM products WHERE id=?', (product_id,))
        self.assertEqual(self.agent.proposals.validate(data['proposal_id']).status, 'stale')
