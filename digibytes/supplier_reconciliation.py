"""User-reviewed local stock reconciliation; no model tools or supplier POSTs."""

from dataclasses import asdict, dataclass
from datetime import datetime, timezone, timedelta
import hashlib
import json
from pathlib import Path

from .ai.schemas import canonical
from .supplier_trading import cents, validate_body
from .quickdigi import SupplierError


def utc_now():
    return datetime.now(timezone.utc)


def order_key(remote_id):
    return 'supplier_reconciliation:' + hashlib.sha256(remote_id.encode('utf-8')).hexdigest()


def sale_key(remote_id):
    return 'supplier_sale:' + hashlib.sha256(remote_id.encode('utf-8')).hexdigest()


@dataclass(frozen=True)
class DeliveredOrder:
    identity: str
    remote_id: str
    supplier_product_id: str
    name: str
    quantity: int
    unit_cost_minor: int
    verified_at: str

    @property
    def total(self):
        return self.quantity * self.unit_cost_minor

    @property
    def fingerprint(self):
        data = asdict(self)
        del data['verified_at']
        return hashlib.sha256(canonical(data).encode()).hexdigest()


def verify_delivered(trading, identity, *, clock=utc_now):
    # Existing delivery validation verifies order identity, full quantity and all
    # units. Private unit contents are discarded here and never enter AI context.
    units = trading.delivery(identity)
    record = trading.journal.record(identity)
    body, snapshot = json.loads(record['body']), json.loads(record['snapshot'])
    validate_body('order', body)
    if (record['kind'] != 'order' or record['state'] != 'accepted' or not record['remote_id']
            or snapshot.get('delivery_ready') is not True or len(units) != body['quantity']
            or any(not unit.strip() for unit in units)
            or any(term in str(snapshot.get(field, '')).casefold()
                   for field in ('status', 'commerce_status', 'fulfillment_status')
                   for term in ('refund', 'cancel', 'fail', 'revers', 'chargeback'))):
        raise SupplierError('Only a fully delivered, non-refunded order can be reconciled.')
    return DeliveredOrder(identity, record['remote_id'], body['product_id'], record['name'],
                          body['quantity'], cents(body['unit_price_usdt']), clock().isoformat())


@dataclass(frozen=True)
class ReconciliationPlan:
    ledger_path: str
    proof_fingerprint: str
    product_id: int
    mode: str
    account_id: int | None
    transaction_id: int | None
    state_fingerprint: str


def _state(store, proof, product_id, mode, account_id, transaction_id):
    item = store.product(product_id)
    if item['currency'] != 'USD':
        raise ValueError('Select a USD inventory product for this USDT tracking entry.')
    product = {key: item[key] for key in ('id', 'name', 'currency', 'price', 'cost', 'stock')}
    if mode == 'new':
        account = store.db.execute('SELECT id,name,currency,balance,active FROM accounts WHERE id=?', (account_id,)).fetchone()
        if account is None or account['currency'] != 'USD' or not account['active']:
            raise ValueError('Select an active USD account.')
        if account['balance'] < proof.total:
            raise ValueError('This account has insufficient funds.')
        extra = dict(account)
    elif mode == 'link':
        tx = store.db.execute('''SELECT t.id,t.kind,t.account_id,t.product_id,t.quantity,t.amount,t.cost,t.fee,a.currency
            FROM transactions t JOIN accounts a ON a.id=t.account_id WHERE t.id=?''', (transaction_id,)).fetchone()
        if (tx is None or tx['kind'] != 'Stock purchase' or tx['product_id'] != product_id
                or tx['quantity'] != proof.quantity or tx['amount'] != -proof.total
                or tx['cost'] != proof.total or tx['fee'] != 0 or tx['currency'] != 'USD'):
            raise ValueError('Select an existing stock purchase matching this product, quantity, and cost exactly.')
        if store.db.execute('SELECT 1 FROM settings WHERE key=?', ('supplier_reconciliation_tx:' + str(transaction_id),)).fetchone():
            raise ValueError('This stock purchase is already linked to a supplier order.')
        extra = dict(tx)
    else:
        raise ValueError('Choose a supported reconciliation mode.')
    return hashlib.sha256(canonical(dict(product=product, selected=extra)).encode()).hexdigest()


def _check_proof(proof, clock):
    age = clock() - datetime.fromisoformat(proof.verified_at)
    if age < timedelta(seconds=-30) or age >= timedelta(minutes=10):
        raise ValueError('Delivery verification expired. Refresh the supplier order.')


def prepare_reconciliation(store, proof, product_id, *, account_id=None, transaction_id=None, clock=utc_now):
    _check_proof(proof, clock)
    if store.db.execute('SELECT 1 FROM settings WHERE key=?', (order_key(proof.remote_id),)).fetchone():
        raise ValueError('This supplier order is already reconciled.')
    mode = 'link' if transaction_id is not None else 'new'
    state = _state(store, proof, product_id, mode, account_id, transaction_id)
    return ReconciliationPlan(str(Path(store.path).resolve()), proof.fingerprint, product_id,
                              mode, account_id, transaction_id, state)


def apply_reconciliation(store, plan, fresh_proof, *, clock=utc_now):
    _check_proof(fresh_proof, clock)
    if plan.ledger_path != str(Path(store.path).resolve()) or plan.proof_fingerprint != fresh_proof.fingerprint:
        raise ValueError('The order or ledger changed. Review reconciliation again.')
    key = order_key(fresh_proof.remote_id)
    with store.atomic():
        if store.db.execute('SELECT 1 FROM settings WHERE key=?', (key,)).fetchone():
            raise ValueError('This supplier order is already reconciled.')
        state = _state(store, fresh_proof, plan.product_id, plan.mode, plan.account_id, plan.transaction_id)
        if state != plan.state_fingerprint:
            raise ValueError('Inventory, account, or transaction changed. Review reconciliation again.')
        transaction_id = plan.transaction_id
        if plan.mode == 'new':
            transaction_id = store._restock_record(plan.product_id, fresh_proof.quantity,
                fresh_proof.unit_cost_minor, plan.account_id, 'QuickDigi order ' + fresh_proof.remote_id)
        audit = dict(supplier_order_id=fresh_proof.remote_id, supplier_product_id=fresh_proof.supplier_product_id,
            product_id=plan.product_id, transaction_id=transaction_id, quantity=fresh_proof.quantity,
            cost_minor=fresh_proof.total, supplier_currency='USDT', ledger_currency='USD',
            usd_tracking_proxy=True, mode=plan.mode, verified_at=fresh_proof.verified_at, recorded_at=clock().isoformat())
        store.db.execute('INSERT INTO settings(key,value) VALUES (?,?)', (key, canonical(audit)))
        store.db.execute('INSERT INTO settings(key,value) VALUES (?,?)',
                         ('supplier_reconciliation_tx:' + str(transaction_id), fresh_proof.remote_id))
    return audit


def record_customer_sale(store, proof, *, account_id, unit_price_minor, fee_minor,
                         payment_reference, payment_confirmed, clock=utc_now):
    """Credit one confirmed delivered supplier order exactly once, atomically."""
    _check_proof(proof, clock)
    if (type(account_id) is not int or account_id <= 0
            or type(unit_price_minor) is not int or unit_price_minor <= 0
            or type(fee_minor) is not int or fee_minor < 0
            or not isinstance(payment_reference, str) or not payment_reference.strip()
            or len(payment_reference.strip()) > 200 or payment_confirmed is not True):
        raise ValueError('Check the customer payment, amount, fee, and receiving account.')
    units = proof.quantity
    if unit_price_minor - proof.unit_cost_minor < 400:
        raise ValueError('Supplier resale margin must be at least $4 per unit.')
    gross = unit_price_minor * units
    if gross > 100_000_000_000:
        raise ValueError('Sale total exceeds the supported limit.')
    if fee_minor > gross:
        raise ValueError('Fee cannot exceed the sale total.')
    reconciliation = store.setting(order_key(proof.remote_id))
    if not reconciliation:
        raise ValueError('Reconcile the delivered supplier order to inventory before recording its sale.')
    try:
        linked = json.loads(reconciliation)
    except (TypeError, ValueError):
        raise ValueError('Supplier reconciliation record is invalid.') from None
    if (linked.get('supplier_order_id') != proof.remote_id
            or linked.get('supplier_product_id') != proof.supplier_product_id
            or linked.get('quantity') != units):
        raise ValueError('Supplier reconciliation does not match this delivered order.')

    key = sale_key(proof.remote_id)
    with store.atomic():
        if store.db.execute('SELECT 1 FROM settings WHERE key=?', (key,)).fetchone():
            raise ValueError('A sale has already been recorded for this supplier order.')
        current = store.db.execute('SELECT value FROM settings WHERE key=?',
                                   (order_key(proof.remote_id),)).fetchone()
        if current is None or current[0] != reconciliation:
            raise ValueError('Supplier reconciliation changed. Review this sale again.')
        product = store.product(linked['product_id'])
        if product['currency'] != 'USD' or product['stock'] < units:
            raise ValueError('The reconciled product has insufficient USD stock for this sale.')
        account = store.db.execute('SELECT id,currency,active FROM accounts WHERE id=?',
                                   (account_id,)).fetchone()
        if account is None or account['currency'] != 'USD' or not account['active']:
            raise ValueError('Select an active USD receiving account.')
        store._balance(account_id, gross - fee_minor)
        store.db.execute('UPDATE products SET stock=stock-? WHERE id=?', (units, product['id']))
        note = 'QuickDigi order ' + proof.remote_id + ' · payment ' + payment_reference.strip()
        transaction_id = store._record('Sale', account_id, gross, note, product['id'], units,
                                       units * product['cost'], fee_minor)
        audit = dict(supplier_order_id=proof.remote_id, transaction_id=transaction_id,
                     product_id=product['id'], account_id=account_id, quantity=units,
                     revenue_minor=gross, fee_minor=fee_minor,
                     payment_reference=payment_reference.strip(), recorded_at=clock().isoformat())
        store.db.execute('INSERT INTO settings(key,value) VALUES (?,?)', (key, canonical(audit)))
    return audit
