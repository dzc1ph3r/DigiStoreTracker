"""Trusted, explicitly approved inventory product decisions."""

from datetime import datetime
import json
from pathlib import Path

from .ai.analytics import now_utc
from .ai.permissions import Permission
from .ai.schemas import CopilotError, canonical

AUDIT_PREFIX = 'ai_product_audit:'


def decide_product(store, book, identity, operation_fingerprint, *, approve):
    if type(approve) is not bool:
        raise CopilotError('invalid_approval', 'Use an explicit product decision.')
    book.policy.require(Permission.PREPARE_ACTION)
    if Path(store.path).resolve() != book.reader.path:
        raise CopilotError('ledger_mismatch', 'This proposal belongs to another ledger.')
    record = book.get_product_proposal(identity)
    if record.operation_fingerprint != operation_fingerprint:
        raise CopilotError('invalid_approval', 'The reviewed proposal does not match this decision.')
    key = AUDIT_PREFIX + identity
    with store.atomic():
        if store.db.execute('SELECT 1 FROM settings WHERE key=?', (key,)).fetchone():
            raise CopilotError('proposal_closed', 'This proposal already has a recorded decision.')
        checked = book.validate_product_proposal(identity)
        if checked.status != 'pending_review':
            raise CopilotError('proposal_closed', 'This product proposal is stale, expired, or closed. Prepare a fresh preview.')
        now = now_utc(book.clock)
        if now >= datetime.fromisoformat(record.expires_at):
            raise CopilotError('proposal_closed', 'This product proposal expired. Prepare a fresh preview.')

        if record.action == 'create':
            matches = store.db.execute('SELECT name FROM products WHERE currency=?', (record.currency,)).fetchall()
            if any(row['name'].casefold() == record.name.casefold() for row in matches):
                raise CopilotError('proposal_stale', 'A product with this name and currency now exists.')
            product_id = None
        else:
            current = store.db.execute('''SELECT id,name,category,currency,price,cost,stock,low_stock,
                information,purchase_instructions FROM products WHERE id=?''', (record.product_id,)).fetchone()
            if current is None:
                raise CopilotError('proposal_stale', 'The product no longer exists.')
            current = dict(current)
            has_transactions = store.db.execute('SELECT 1 FROM transactions WHERE product_id=? LIMIT 1',
                                                (record.product_id,)).fetchone() is not None
            fingerprint = book._product_fingerprint(current, has_transactions=has_transactions)
            if fingerprint != record.state_fingerprint:
                raise CopilotError('proposal_stale', 'The product changed since preview. Prepare a fresh proposal.')
            if record.action == 'update':
                peers = store.db.execute('SELECT id,name FROM products WHERE currency=? AND id!=?',
                                         (record.currency, record.product_id)).fetchall()
                if any(row['name'].casefold() == record.name.casefold() for row in peers):
                    raise CopilotError('duplicate_product', 'A product with this name and currency already exists.')
            if record.action == 'delete' and has_transactions:
                raise CopilotError('product_has_history', 'Products with transaction history cannot be deleted.')
            product_id = record.product_id

        outcome = 'applied' if approve else 'rejected'
        audit = dict(proposal_id=identity, action=record.action, product_id=product_id,
            name=record.name, category=record.category, currency=record.currency,
            price_minor=record.price_minor, cost_minor=record.cost_minor, stock=record.stock,
            outcome=outcome, operation_fingerprint=operation_fingerprint, decided_at=now.isoformat())
        if approve:
            if record.action == 'create':
                cursor = store.db.execute('''INSERT INTO products
                    (name,category,currency,price,cost,stock,information,purchase_instructions)
                    VALUES (?,?,?,?,?,?,?,?)''', (record.name, record.category, record.currency,
                    record.price_minor, record.cost_minor, record.stock, record.information,
                    record.purchase_instructions))
                product_id = cursor.lastrowid
                audit['product_id'] = product_id
            elif record.action == 'update':
                store.db.execute('''UPDATE products SET name=?,category=?,price=?,cost=?,information=?,
                    purchase_instructions=? WHERE id=?''', (record.name, record.category, record.price_minor,
                    record.cost_minor, record.information, record.purchase_instructions, record.product_id))
            elif record.action == 'delete':
                store.db.execute('DELETE FROM products WHERE id=?', (record.product_id,))
            else:
                raise CopilotError('invalid_proposal', 'Unsupported product action.')
        store.db.execute('INSERT INTO settings(key,value) VALUES (?,?)', (key, canonical(audit)))
    book.decide_product_proposal(identity, outcome)
    return audit
