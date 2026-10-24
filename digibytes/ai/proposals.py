"""Session-only immutable drafts; execution belongs to the trusted desktop host."""

from dataclasses import replace
from datetime import datetime, timedelta
import hashlib
import uuid

from .analytics import MAX_PRICE_MINOR, now_utc, utc_now
from .permissions import Permission
from .schemas import CopilotError, PriceChangeProposal, SaleProposal, canonical


class ProposalBook:
    def __init__(self, reader, policy, clock=utc_now):
        self.reader, self.policy, self.clock = reader, policy, clock
        self._records = {}
        self._sales = {}
        self._scope = hashlib.sha256(str(reader.path).encode('utf-8')).hexdigest()

    def _snapshot(self, product_id):
        with self.reader.snapshot() as db:
            item = db.product(product_id)
        fingerprint = hashlib.sha256(canonical(dict(ledger_scope=self._scope, **item)).encode('utf-8')).hexdigest()
        return item, fingerprint

    def prepare_price_change(self, args):
        self.policy.require(Permission.PREPARE_ACTION)
        if len(self._records) >= 100:
            raise CopilotError('proposal_limit', 'The session draft limit has been reached. Start a new Copilot session.')
        item, state = self._snapshot(args['product_id'])
        price = args['proposed_price_minor']
        if type(price) is not int or not 0 <= price <= MAX_PRICE_MINOR:
            raise CopilotError('invalid_arguments', 'Use a supported non-negative integer price in minor units.')
        if args['currency'] != item['currency']:
            raise CopilotError('currency_mismatch', 'The draft currency must match the product currency.')
        if price == item['price']:
            raise CopilotError('no_change', 'The proposed price is already the current price.')
        created = now_utc(self.clock)
        identity = str(uuid.uuid4())
        operation = canonical(dict(proposal_id=identity, product_id=item['id'], currency=item['currency'],
            state_fingerprint=state, proposed_price_minor=price, created_at=created.isoformat()))
        proposal = PriceChangeProposal(identity, item['id'], item['currency'], item['price'], item['cost'], price,
            state, hashlib.sha256(operation.encode('utf-8')).hexdigest(), created.isoformat(),
            (created + timedelta(minutes=10)).isoformat())
        self._records[identity] = proposal
        return proposal.to_dict()

    def _sale_snapshot(self, product_id, account_id):
        with self.reader.snapshot() as db:
            product = db.sale_product(product_id)
            account = db.account(account_id)
        if not account['active']:
            raise CopilotError('account_archived', 'Choose an active account for this sale.')
        if account['currency'] != product['currency']:
            raise CopilotError('currency_mismatch', 'The product and receiving account must use the same currency.')
        state = hashlib.sha256(canonical(dict(ledger_scope=self._scope, product=product, account=account)).encode('utf-8')).hexdigest()
        return product, account, state

    def prepare_sale(self, args):
        self.policy.require(Permission.PREPARE_ACTION)
        if len(self._sales) >= 100:
            raise CopilotError('proposal_limit', 'The session draft limit has been reached. Start a new Copilot session.')
        product, _account, state = self._sale_snapshot(args['product_id'], args['account_id'])
        quantity, price, fee = args['quantity'], args['unit_price_minor'], args['fee_minor']
        if quantity > product['stock']:
            raise CopilotError('insufficient_stock', 'The requested sale exceeds current inventory stock.')
        total = quantity * price
        if total > MAX_PRICE_MINOR or fee > total:
            raise CopilotError('invalid_sale_total', 'The sale total or fee is outside supported limits.')
        created = now_utc(self.clock)
        identity = str(uuid.uuid4())
        operation = canonical(dict(proposal_id=identity, product_id=product['id'], account_id=args['account_id'],
            quantity=quantity, unit_price_minor=price, fee_minor=fee, note=args['note'], state_fingerprint=state,
            created_at=created.isoformat()))
        proposal = SaleProposal(identity, product['id'], product['name'], args['account_id'], product['currency'],
            quantity, product['stock'], price, fee, total, quantity * product['cost'], total - fee - quantity * product['cost'],
            _account['balance'], _account['balance'] + total - fee,
            args['note'], state, hashlib.sha256(operation.encode('utf-8')).hexdigest(), created.isoformat(),
            (created + timedelta(minutes=10)).isoformat())
        self._sales[identity] = proposal
        return proposal.to_dict()

    def get_sale(self, identity):
        if not isinstance(identity, str) or identity not in self._sales:
            raise CopilotError('proposal_not_found', 'This session does not own the requested sale proposal.')
        return self._sales[identity]

    def validate_sale(self, identity):
        self.policy.require(Permission.PREPARE_ACTION)
        record = self.get_sale(identity)
        if record.status != 'pending_review':
            return record
        if now_utc(self.clock) >= datetime.fromisoformat(record.expires_at):
            record = replace(record, status='expired')
        else:
            try:
                _, _, fingerprint = self._sale_snapshot(record.product_id, record.account_id)
            except CopilotError as exc:
                if exc.code not in ('product_not_found', 'account_not_found', 'account_archived', 'currency_mismatch'):
                    raise
                fingerprint = ''
            if fingerprint != record.state_fingerprint:
                record = replace(record, status='stale')
        self._sales[identity] = record
        return record

    def decide_sale(self, identity, status):
        if status not in ('applied', 'rejected'):
            raise CopilotError('invalid_decision', 'Invalid sale proposal decision.')
        current = self.get_sale(identity)
        if current.status != 'pending_review':
            raise CopilotError('proposal_closed', 'This proposal is already closed.')
        record = replace(current, status=status)
        self._sales[identity] = record
        return record

    def get(self, identity):
        if not isinstance(identity, str) or identity not in self._records:
            raise CopilotError('proposal_not_found', 'This session does not own the requested proposal.')
        return self._records[identity]

    def validate(self, identity):
        self.policy.require(Permission.PREPARE_ACTION)
        record = self.get(identity)
        if record.status != 'pending_review':
            return record
        if now_utc(self.clock) >= datetime.fromisoformat(record.expires_at):
            record = replace(record, status='expired')
        else:
            try:
                _, fingerprint = self._snapshot(record.product_id)
            except CopilotError as exc:
                if exc.code != 'product_not_found':
                    raise
                fingerprint = ''
            if fingerprint != record.state_fingerprint:
                record = replace(record, status='stale')
        self._records[identity] = record
        return record

    def reject(self, identity):
        return self.record_outcome(identity, 'rejected')

    def record_outcome(self, identity, status):
        """Host-only lifecycle bookkeeping; no execution or approval tool exists."""
        self.policy.require(Permission.PREPARE_ACTION)
        current = self.get(identity)
        if status not in ('applied', 'rejected') or current.status != 'pending_review':
            raise CopilotError('proposal_closed', 'This proposal is already closed.')
        record = replace(current, status=status)
        self._records[identity] = record
        return record
