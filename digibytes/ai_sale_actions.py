"""Trusted, explicitly approved AI sale decisions; never exposed to model tools."""

from datetime import datetime
import hashlib
from pathlib import Path

from .ai.analytics import now_utc
from .ai.permissions import Permission
from .ai.schemas import CopilotError, canonical

AUDIT_PREFIX = 'ai_sale_audit:'


def decide_sale(store, book, identity, operation_fingerprint, *, approve):
    if type(approve) is not bool:
        raise CopilotError('invalid_approval', 'Use an explicit sale decision.')
    book.policy.require(Permission.PREPARE_ACTION)
    if Path(store.path).resolve() != book.reader.path:
        raise CopilotError('ledger_mismatch', 'This proposal belongs to another ledger.')
    record = book.get_sale(identity)
    if record.operation_fingerprint != operation_fingerprint:
        raise CopilotError('invalid_approval', 'The reviewed proposal does not match this decision.')
    key = AUDIT_PREFIX + identity
    with store.atomic():
        if store.db.execute('SELECT 1 FROM settings WHERE key=?', (key,)).fetchone():
            raise CopilotError('proposal_closed', 'This proposal already has a recorded decision.')
        checked = book.validate_sale(identity)
        if checked.status != 'pending_review':
            raise CopilotError('proposal_closed', 'This sale proposal is stale, expired, or closed. Request a fresh preview.')
        now = now_utc(book.clock)
        if now >= datetime.fromisoformat(record.expires_at):
            raise CopilotError('proposal_closed', 'This sale proposal expired. Request a fresh preview.')
        product = store.db.execute('SELECT id,name,currency,price,cost,stock FROM products WHERE id=?',
                                   (record.product_id,)).fetchone()
        account = store.db.execute('SELECT id,currency,balance,active FROM accounts WHERE id=?',
                                   (record.account_id,)).fetchone()
        if product is None or account is None:
            raise CopilotError('proposal_stale', 'The product or account changed. Request a fresh preview.')
        scope = hashlib.sha256(str(book.reader.path).encode('utf-8')).hexdigest()
        product_state = {key: product[key] for key in ('id', 'name', 'currency', 'price', 'cost', 'stock')}
        account_state = {key: account[key] for key in ('id', 'currency', 'balance', 'active')}
        fingerprint = hashlib.sha256(canonical(dict(ledger_scope=scope, product=product_state,
            account=account_state)).encode('utf-8')).hexdigest()
        if fingerprint != record.state_fingerprint:
            raise CopilotError('proposal_stale', 'Inventory or account data changed since preview. Request a fresh proposal.')
        if not approve:
            store.db.execute('INSERT INTO settings(key,value) VALUES (?,?)',
                (key, canonical(dict(proposal_id=identity, outcome='rejected', decided_at=now.isoformat()))))
            outcome = 'rejected'
        else:
            if not account['active'] or product['currency'] != account['currency']:
                raise CopilotError('proposal_stale', 'The receiving account is no longer valid for this product.')
            if product['stock'] < record.quantity:
                raise CopilotError('insufficient_stock', 'Current inventory is below the approved sale quantity.')
            store._balance(record.account_id, record.total_minor - record.fee_minor)
            store.db.execute('UPDATE products SET stock=stock-? WHERE id=?',
                             (record.quantity, record.product_id))
            transaction_id = store._record('Sale', record.account_id, record.total_minor,
                record.note or 'AI Copilot sale approved', record.product_id, record.quantity,
                record.cogs_minor, record.fee_minor)
            store.db.execute('INSERT INTO settings(key,value) VALUES (?,?)',
                (key, canonical(dict(proposal_id=identity, outcome='applied', transaction_id=transaction_id,
                                     operation_fingerprint=operation_fingerprint, decided_at=now.isoformat()))))
            outcome = 'applied'
    book.decide_sale(identity, outcome)
    return dict(proposal_id=identity, outcome=outcome)
