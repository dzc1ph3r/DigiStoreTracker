"""Session-only immutable drafts; execution belongs to the trusted desktop host."""

from dataclasses import replace
from datetime import datetime, timedelta
import hashlib
import uuid

from .analytics import MAX_PRICE_MINOR, now_utc, utc_now
from .permissions import Permission
from .schemas import CopilotError, ExpenseProposal, PriceChangeProposal, ProductProposal, SaleProposal, canonical


class ProposalBook:
    def __init__(self, reader, policy, clock=utc_now):
        self.reader, self.policy, self.clock = reader, policy, clock
        self._records = {}
        self._sales = {}
        self._expenses = {}
        self._products = {}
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

    def _expense_snapshot(self, account_id):
        with self.reader.snapshot() as db:
            account = db.account(account_id)
        if not account['active']:
            raise CopilotError('account_archived', 'Choose an active account for this expense.')
        fingerprint = hashlib.sha256(canonical(dict(ledger_scope=self._scope, account=account)).encode('utf-8')).hexdigest()
        return account, fingerprint

    def prepare_expense(self, args):
        self.policy.require(Permission.PREPARE_ACTION)
        if len(self._expenses) >= 100:
            raise CopilotError('proposal_limit', 'The session draft limit has been reached. Start a new Copilot session.')
        account, state = self._expense_snapshot(args['account_id'])
        amount = args['amount_minor']
        description = args['description'].strip()
        if not description:
            raise CopilotError('invalid_arguments', 'Add a short description for this expense.')
        if type(amount) is not int or amount < 1 or amount > MAX_PRICE_MINOR:
            raise CopilotError('invalid_arguments', 'Use a supported positive integer amount in minor units.')
        if amount > account['balance']:
            raise CopilotError('insufficient_balance', 'The selected DigiBytes account does not have enough tracked balance.')
        created = now_utc(self.clock)
        identity = str(uuid.uuid4())
        operation = canonical(dict(proposal_id=identity, account_id=account['id'], currency=account['currency'],
            amount_minor=amount, description=description, state_fingerprint=state, created_at=created.isoformat()))
        proposal = ExpenseProposal(identity, account['id'], account['currency'], amount, account['balance'],
            account['balance'] - amount, description, state,
            hashlib.sha256(operation.encode('utf-8')).hexdigest(), created.isoformat(),
            (created + timedelta(minutes=10)).isoformat())
        self._expenses[identity] = proposal
        return proposal.to_dict()

    def get_expense(self, identity):
        if not isinstance(identity, str) or identity not in self._expenses:
            raise CopilotError('proposal_not_found', 'This session does not own the requested expense proposal.')
        return self._expenses[identity]

    def validate_expense(self, identity):
        self.policy.require(Permission.PREPARE_ACTION)
        record = self.get_expense(identity)
        if record.status != 'pending_review':
            return record
        if now_utc(self.clock) >= datetime.fromisoformat(record.expires_at):
            record = replace(record, status='expired')
        else:
            try:
                _, fingerprint = self._expense_snapshot(record.account_id)
            except CopilotError as exc:
                if exc.code not in ('account_not_found', 'account_archived'):
                    raise
                fingerprint = ''
            if fingerprint != record.state_fingerprint:
                record = replace(record, status='stale')
        self._expenses[identity] = record
        return record

    def decide_expense(self, identity, status):
        if status not in ('applied', 'rejected'):
            raise CopilotError('invalid_decision', 'Invalid expense proposal decision.')
        current = self.get_expense(identity)
        if current.status != 'pending_review':
            raise CopilotError('proposal_closed', 'This proposal is already closed.')
        record = replace(current, status=status)
        self._expenses[identity] = record
        return record

    def _product_fingerprint(self, item, *, has_transactions=False):
        return hashlib.sha256(canonical(dict(ledger_scope=self._scope, product=item,
            has_transactions=has_transactions)).encode('utf-8')).hexdigest()

    def _product_snapshot(self, product_id):
        with self.reader.snapshot() as db:
            item = db.inventory_product(product_id)
            has_transactions = db.product_has_transactions(product_id)
        return item, has_transactions, self._product_fingerprint(item, has_transactions=has_transactions)

    def _save_product_proposal(self, *, action, product_id, item, state):
        created = now_utc(self.clock)
        identity = str(uuid.uuid4())
        values = dict(action=action, product_id=product_id, name=item['name'], category=item['category'],
            currency=item['currency'], price_minor=item['price'], cost_minor=item['cost'], stock=item['stock'],
            information=item.get('information', ''), purchase_instructions=item.get('purchase_instructions', ''))
        operation = canonical(dict(proposal_id=identity, **values, state_fingerprint=state,
            created_at=created.isoformat()))
        proposal = ProductProposal(identity, action, product_id, values['name'], values['category'],
            values['currency'], values['price_minor'], values['cost_minor'], values['stock'],
            values['information'], values['purchase_instructions'], state,
            hashlib.sha256(operation.encode('utf-8')).hexdigest(), created.isoformat(),
            (created + timedelta(minutes=10)).isoformat())
        self._products[identity] = proposal
        return proposal.to_dict()

    def prepare_product_create(self, args):
        self.policy.require(Permission.PREPARE_ACTION)
        if len(self._products) >= 100:
            raise CopilotError('proposal_limit', 'The session draft limit has been reached. Start a new Copilot session.')
        item = dict(id=0, name=args['name'].strip(), category=args['category'].strip(), currency=args['currency'],
            price=args['price_minor'], cost=args['cost_minor'], stock=args['stock'], low_stock=3,
            information=args['information'].strip(), purchase_instructions=args['purchase_instructions'].strip())
        if not item['name'] or not item['category']:
            raise CopilotError('invalid_arguments', 'A product name and category are required.')
        with self.reader.snapshot() as db:
            existing = db.rows('SELECT id,name,currency FROM products WHERE currency=?', (item['currency'],))
        if any(row['name'].casefold() == item['name'].casefold() for row in existing):
            raise CopilotError('duplicate_product', 'A product with this name and currency already exists.')
        state = self._product_fingerprint(dict(name=item['name'], currency=item['currency'], exists=False))
        return self._save_product_proposal(action='create', product_id=None, item=item, state=state)

    def prepare_product_update(self, args):
        self.policy.require(Permission.PREPARE_ACTION)
        if len(self._products) >= 100:
            raise CopilotError('proposal_limit', 'The session draft limit has been reached. Start a new Copilot session.')
        item, _history, state = self._product_snapshot(args['product_id'])
        item = dict(item)
        original = dict(item)
        for argument, column in (('name', 'name'), ('category', 'category'),
                                 ('proposed_price_minor', 'price'), ('proposed_cost_minor', 'cost'),
                                 ('information', 'information'), ('purchase_instructions', 'purchase_instructions')):
            if argument in args:
                value = args[argument]
                item[column] = value.strip() if isinstance(value, str) else value
        if not item['name'].strip() or not item['category'].strip():
            raise CopilotError('invalid_arguments', 'Product name and category cannot be blank.')
        with self.reader.snapshot() as db:
            peers = db.rows('SELECT id,name FROM products WHERE currency=? AND id!=?',
                            (item['currency'], args['product_id']))
        if any(row['name'].casefold() == item['name'].casefold() for row in peers):
            raise CopilotError('duplicate_product', 'A product with this name and currency already exists.')
        if not any(item[key] != original[key]
                   for key in ('name', 'category', 'price', 'cost', 'information', 'purchase_instructions')):
            raise CopilotError('no_change', 'The proposed product details match the current product.')
        return self._save_product_proposal(action='update', product_id=args['product_id'], item=item, state=state)

    def prepare_product_delete(self, args):
        self.policy.require(Permission.PREPARE_ACTION)
        if len(self._products) >= 100:
            raise CopilotError('proposal_limit', 'The session draft limit has been reached. Start a new Copilot session.')
        item, has_transactions, state = self._product_snapshot(args['product_id'])
        if has_transactions:
            raise CopilotError('product_has_history', 'This product has transaction history and cannot be deleted without damaging accounting records.')
        return self._save_product_proposal(action='delete', product_id=args['product_id'], item=item, state=state)

    def get_product_proposal(self, identity):
        if not isinstance(identity, str) or identity not in self._products:
            raise CopilotError('proposal_not_found', 'This session does not own the requested product proposal.')
        return self._products[identity]

    def validate_product_proposal(self, identity):
        self.policy.require(Permission.PREPARE_ACTION)
        record = self.get_product_proposal(identity)
        if record.status != 'pending_review':
            return record
        if now_utc(self.clock) >= datetime.fromisoformat(record.expires_at):
            record = replace(record, status='expired')
        elif record.action == 'create':
            with self.reader.snapshot() as db:
                existing = db.rows('SELECT id,name,currency FROM products WHERE currency=?', (record.currency,))
            if any(row['name'].casefold() == record.name.casefold() for row in existing):
                record = replace(record, status='stale')
        else:
            try:
                _item, has_transactions, fingerprint = self._product_snapshot(record.product_id)
            except CopilotError as exc:
                if exc.code != 'product_not_found':
                    raise
                fingerprint, has_transactions = '', False
            if fingerprint != record.state_fingerprint or (record.action == 'delete' and has_transactions):
                record = replace(record, status='stale')
        self._products[identity] = record
        return record

    def decide_product_proposal(self, identity, status):
        if status not in ('applied', 'rejected'):
            raise CopilotError('invalid_decision', 'Invalid product proposal decision.')
        current = self.get_product_proposal(identity)
        if current.status != 'pending_review':
            raise CopilotError('proposal_closed', 'This proposal is already closed.')
        record = replace(current, status=status)
        self._products[identity] = record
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
