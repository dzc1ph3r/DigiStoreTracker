"""Trusted, explicitly approved AI expense decisions; never exposed as model tools."""

from datetime import datetime
import hashlib
from pathlib import Path

from .ai.analytics import now_utc
from .ai.permissions import Permission
from .ai.schemas import CopilotError, canonical

AUDIT_PREFIX = 'ai_expense_audit:'


def decide_expense(store, book, identity, operation_fingerprint, *, approve):
    if type(approve) is not bool:
        raise CopilotError('invalid_approval', 'Use an explicit expense decision.')
    book.policy.require(Permission.PREPARE_ACTION)
    if Path(store.path).resolve() != book.reader.path:
        raise CopilotError('ledger_mismatch', 'This proposal belongs to another ledger.')
    record = book.get_expense(identity)
    if record.operation_fingerprint != operation_fingerprint:
        raise CopilotError('invalid_approval', 'The reviewed proposal does not match this decision.')
    key = AUDIT_PREFIX + identity
    with store.atomic():
        if store.db.execute('SELECT 1 FROM settings WHERE key=?', (key,)).fetchone():
            raise CopilotError('proposal_closed', 'This proposal already has a recorded decision.')
        checked = book.validate_expense(identity)
        if checked.status != 'pending_review':
            raise CopilotError('proposal_closed', 'This expense proposal is stale, expired, or closed. Request a fresh preview.')
        now = now_utc(book.clock)
        if now >= datetime.fromisoformat(record.expires_at):
            raise CopilotError('proposal_closed', 'This expense proposal expired. Request a fresh preview.')
        account = store.db.execute('SELECT id,currency,balance,active FROM accounts WHERE id=?',
                                   (record.account_id,)).fetchone()
        if account is None:
            raise CopilotError('proposal_stale', 'The account changed. Request a fresh preview.')
        scope = hashlib.sha256(str(book.reader.path).encode('utf-8')).hexdigest()
        account_state = {name: account[name] for name in ('id', 'currency', 'balance', 'active')}
        fingerprint = hashlib.sha256(canonical(dict(ledger_scope=scope, account=account_state)).encode('utf-8')).hexdigest()
        if fingerprint != record.state_fingerprint:
            raise CopilotError('proposal_stale', 'The account changed since preview. Request a fresh proposal.')
        if not account['active'] or account['currency'] != record.currency:
            raise CopilotError('proposal_stale', 'The selected account is no longer active for this currency.')
        if account['balance'] < record.amount_minor:
            raise CopilotError('insufficient_balance', 'The selected account no longer has enough tracked balance.')
        outcome = 'applied' if approve else 'rejected'
        audit = dict(proposal_id=identity, account_id=record.account_id, currency=record.currency,
            amount_minor=record.amount_minor, description=record.description, outcome=outcome,
            operation_fingerprint=operation_fingerprint, decided_at=now.isoformat())
        if approve:
            store._balance(record.account_id, -record.amount_minor)
            transaction_id = store._record('Expense', record.account_id, -record.amount_minor, record.description)
            audit['transaction_id'] = transaction_id
        store.db.execute('INSERT INTO settings(key,value) VALUES (?,?)', (key, canonical(audit)))
    book.decide_expense(identity, outcome)
    return audit
