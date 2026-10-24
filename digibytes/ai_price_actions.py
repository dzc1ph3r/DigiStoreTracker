"""Trusted desktop price decisions. Never registered as a model tool."""

from datetime import datetime
import hashlib
from pathlib import Path

from .ai.analytics import now_utc
from .ai.permissions import Permission
from .ai.schemas import CopilotError, canonical

AUDIT_PREFIX = 'ai_price_audit:'


def decide_price(store, book, identity, operation_fingerprint, *, approve):
    """Apply the exact preview once, or record rejection, atomically with its audit.

    The UI supplies the fingerprint from the reviewed application-owned record.
    No provider, tool call, model text, or mutable JSON is an approval authority.
    """
    if type(approve) is not bool:
        raise CopilotError('invalid_approval', 'Use an explicit price decision.')
    book.policy.require(Permission.PREPARE_ACTION)
    if Path(store.path).resolve() != book.reader.path:
        raise CopilotError('ledger_mismatch', 'This proposal belongs to another ledger.')
    record = book.get(identity)
    if record.operation_fingerprint != operation_fingerprint:
        raise CopilotError('invalid_approval', 'The reviewed proposal does not match this decision.')
    key = AUDIT_PREFIX + identity
    with store.atomic():
        if store.db.execute('SELECT 1 FROM settings WHERE key=?', (key,)).fetchone():
            raise CopilotError('proposal_closed', 'This proposal already has a recorded decision.')
        checked = book.validate(identity)
        if checked.status != 'pending_review':
            raise CopilotError('proposal_closed', 'This proposal is stale, expired, or already closed. Request a new preview.')
        now = now_utc(book.clock)
        if now >= datetime.fromisoformat(record.expires_at):
            raise CopilotError('proposal_closed', 'This proposal expired. Request a new preview.')
        item = store.db.execute('SELECT id,name,currency,price,cost FROM products WHERE id=?', (record.product_id,)).fetchone()
        scope = hashlib.sha256(str(book.reader.path).encode('utf-8')).hexdigest()
        fingerprint = (hashlib.sha256(canonical(dict(ledger_scope=scope, **dict(item))).encode('utf-8')).hexdigest()
                       if item is not None else '')
        if fingerprint != record.state_fingerprint:
            raise CopilotError('proposal_stale', 'The product changed since the preview. Request a new proposal.')
        outcome = 'applied' if approve else 'rejected'
        audit = dict(proposal_id=identity, product_id=record.product_id, currency=record.currency,
                     old_price_minor=record.current_price_minor, cost_minor=record.current_cost_minor,
                     proposed_price_minor=record.proposed_price_minor, outcome=outcome,
                     operation_fingerprint=operation_fingerprint, decided_at=now.isoformat())
        store.db.execute('INSERT INTO settings(key,value) VALUES (?,?)', (key, canonical(audit)))
        if approve:
            store.db.execute('UPDATE products SET price=? WHERE id=?', (record.proposed_price_minor, record.product_id))
    book.record_outcome(identity, outcome)
    return audit


def price_audit(store):
    """Bounded UI-only audit view for Copilot's ledger actions."""
    import json
    from .ai_sale_actions import AUDIT_PREFIX as SALE_AUDIT_PREFIX
    from .ai_expense_actions import AUDIT_PREFIX as EXPENSE_AUDIT_PREFIX
    from .ai_product_actions import AUDIT_PREFIX as PRODUCT_AUDIT_PREFIX
    rows = store.db.execute("""SELECT value FROM settings
        WHERE (substr(key,1,?)=? OR substr(key,1,?)=? OR substr(key,1,?)=? OR substr(key,1,?)=?) ORDER BY rowid DESC LIMIT 100""",
        (len(AUDIT_PREFIX), AUDIT_PREFIX, len(SALE_AUDIT_PREFIX), SALE_AUDIT_PREFIX,
         len(EXPENSE_AUDIT_PREFIX), EXPENSE_AUDIT_PREFIX,
         len(PRODUCT_AUDIT_PREFIX), PRODUCT_AUDIT_PREFIX)).fetchall()
    records = []
    for row in rows:
        try:
            records.append(json.loads(row[0]))
        except (TypeError, ValueError):
            continue
    return records
