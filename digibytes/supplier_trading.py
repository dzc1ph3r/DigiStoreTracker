"""Supplier quotes and durable purchase/deposit intents shared by both desktops."""

from datetime import datetime, timezone
from contextlib import contextmanager
from decimal import Decimal
import json
from pathlib import Path
import re
import sqlite3
from urllib.parse import quote
import uuid

from .quickdigi import SupplierError
from .store import money

MIN_MARGIN_MINOR = 400


def price(cents):
    return f'{cents // 100}.{cents % 100:02d}'


def cents(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d+\.\d{2}', value):
        raise SupplierError('Invalid supplier price.')
    return money(value)


def recommended_margin_minor(supplier_cost_minor):
    """Suggest a price-tiered markup, rounded up to cents."""
    if type(supplier_cost_minor) is not int or supplier_cost_minor < 0:
        raise SupplierError('Invalid supplier cost for price recommendation.')
    rate_bps = recommended_markup_bps(supplier_cost_minor)
    return max(MIN_MARGIN_MINOR, (supplier_cost_minor * rate_bps + 9_999) // 10_000)


def recommended_markup_bps(supplier_cost_minor):
    """Return a lower markup rate at higher supplier price points."""
    if type(supplier_cost_minor) is not int or supplier_cost_minor < 0:
        raise SupplierError('Invalid supplier cost for price recommendation.')
    if supplier_cost_minor < 500:
        return 4_000  # 40% below $5
    if supplier_cost_minor < 2_000:
        return 3_000  # 30% from $5 to under $20
    if supplier_cost_minor < 5_000:
        return 2_500  # 25% from $20 to under $50
    if supplier_cost_minor < 10_000:
        return 2_000  # 20% from $50 to under $100
    return 1_500      # 15% at $100 and above


def payment_method_name(identity):
    known = {'usdt_bep20': 'USDT BEP20 (BSC)', 'binance_pay_id': 'Binance Pay'}
    return known.get(identity, identity.replace('_', ' ').replace('-', ' ').upper())


def available_payment_methods(payload):
    """Extract enabled method IDs from QuickDigi's live payment-method response."""
    source = payload
    containers = ('methods', 'payment_methods', 'deposit_methods', 'available_methods',
                  'supported_methods', 'paymentMethods', 'payment_options', 'options', 'data')
    while isinstance(source, dict):
        nested = next((source[key] for key in containers
                       if isinstance(source.get(key), (dict, list))), None)
        if nested is not None:
            source = nested
            continue
        if source is payload:
            metadata = {'limits', 'minimum', 'maximum', 'currency', 'success', 'status', 'message'}
            direct = {key: value for key, value in payload.items()
                      if key not in metadata
                      if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,79}', str(key))
                      and isinstance(value, (bool, str, dict))}
            if direct:
                source = direct
            elif not any(key in payload for key in ('limits', 'minimum', 'maximum', 'currency')):
                source = payload
            else:
                raise SupplierError('QuickDigi returned no deposit payment methods.')
        break
    options = []
    if isinstance(source, list):
        entries = []
        for item in source:
            if isinstance(item, str):
                entries.append((item, item, True))
            elif isinstance(item, dict):
                identity = next((item.get(key) for key in ('id', 'code', 'key', 'method', 'payment_method', 'slug')
                                 if isinstance(item.get(key), str)), None)
                label = next((item.get(key) for key in ('label', 'name', 'title', 'display_name')
                              if isinstance(item.get(key), str) and item.get(key).strip()), identity)
                enabled = item.get('enabled', item.get('available', item.get('active', True)))
                entries.append((identity, label, enabled is True))
    elif isinstance(source, dict):
        entries = []
        for identity, item in source.items():
            if isinstance(item, bool):
                entries.append((identity, payment_method_name(identity), item))
            elif isinstance(item, str):
                entries.append((identity, item, True))
            elif isinstance(item, dict):
                label = next((item.get(key) for key in ('label', 'name', 'title', 'display_name')
                              if isinstance(item.get(key), str) and item.get(key).strip()), payment_method_name(identity))
                enabled = item.get('enabled', item.get('available', item.get('active', True)))
                entries.append((identity, label, enabled is True))
    else:
        raise SupplierError('QuickDigi returned unsupported deposit payment methods.')
    for identity, label, enabled in entries:
        if (enabled and isinstance(identity, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,79}', identity)
                and isinstance(label, str) and label.strip()):
            if not any(value == identity for value, _ in options):
                options.append((identity, label.strip()[:120]))
    if not options:
        raise SupplierError('QuickDigi returned no enabled deposit payment methods.')
    return tuple(options)


def product(value):
    try:
        if (not isinstance(value['id'], str) or not value['id'] or len(value['id']) > 200
                or not isinstance(value['name'], str) or not value['name']
                or (value.get('description') is not None and not isinstance(value['description'], str))
                or (value.get('purchase_instructions') is not None and not isinstance(value['purchase_instructions'], str))
                or value['currency'] != 'USDT'
                or not isinstance(value['price_fingerprint'], str)
                or not re.fullmatch('[0-9a-f]{64}', value['price_fingerprint'])
                or type(value['available']) is not bool):
            raise ValueError()
        cents(value['unit_price_usdt'])
        limits = value['quantity_limits']
        if (type(limits['minimum']) is not int or type(limits['maximum']) is not int
                or not 1 <= limits['minimum'] <= limits['maximum']
                or (value.get('stock') is not None
                    and (type(value['stock']) is not int or value['stock'] < 0))):
            raise ValueError()
        inputs = value.get('required_inputs', {})
        if not isinstance(inputs, dict) or inputs.get('required') or inputs.get('properties'):
            raise ValueError()
    except (KeyError, TypeError, ValueError):
        raise SupplierError('QuickDigi returned an unsupported product.') from None
    return value


def purchase_body(item, quantity):
    product(item)
    limits = item['quantity_limits']
    if (type(quantity) is not int or not item['available']
            or not limits['minimum'] <= quantity <= min(100, limits['maximum'])
            or (item.get('stock') is not None and quantity > item['stock'])
            or cents(item['unit_price_usdt']) * quantity >= 1500):
        raise SupplierError('Quantity or supplier order value is outside the purchase limits (total below 15 USDT).')
    return dict(product_id=item['id'], quantity=quantity,
                unit_price_usdt=item['unit_price_usdt'], price_fingerprint=item['price_fingerprint'], inputs={})


class SupplierJournal:
    """SQLite FULL commits persist original bodies and keys before any POST.

    This is a separate journal: SQL inventory restores must never erase purchase
    identities. Each call opens its own connection for background Qt workers.
    """
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self.db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS operations (
                    identity TEXT PRIMARY KEY, kind TEXT NOT NULL,
                    reference TEXT NOT NULL, body TEXT NOT NULL, retail TEXT NOT NULL,
                    name TEXT NOT NULL, created TEXT NOT NULL, remote_id TEXT NOT NULL DEFAULT '',
                    state TEXT NOT NULL DEFAULT 'prepared', snapshot TEXT NOT NULL DEFAULT '{}',
                    UNIQUE(kind, reference));
                CREATE TABLE IF NOT EXISTS pricing (product_id TEXT PRIMARY KEY, margin INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS margin_decisions (
                    proposal_id TEXT PRIMARY KEY, product_id TEXT NOT NULL,
                    previous_margin INTEGER NOT NULL, proposed_margin INTEGER NOT NULL,
                    outcome TEXT NOT NULL CHECK(outcome IN ('approved','rejected')),
                    created TEXT NOT NULL, decided TEXT NOT NULL);
            ''')
            # Upgrade saved product margins so the $4 minimum applies consistently.
            db.execute('UPDATE pricing SET margin=? WHERE margin<?', (MIN_MARGIN_MINOR, MIN_MARGIN_MINOR))
        self.path.chmod(0o600)

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA synchronous=FULL')
        try:
            with db:
                yield db
        finally:
            db.close()

    def records(self, kind=None):
        with self.db() as db:
            rows = db.execute('SELECT * FROM operations WHERE kind=? ORDER BY created DESC', (kind,)) if kind else db.execute('SELECT * FROM operations ORDER BY created DESC')
            return [dict(row) for row in rows]

    def record(self, identity):
        with self.db() as db:
            row = db.execute('SELECT * FROM operations WHERE identity=?', (identity,)).fetchone()
            if row is None:
                raise SupplierError('Saved supplier operation not found.')
            return dict(row)

    def prepare(self, kind, body, reference, retail='', name=''):
        reference = reference.strip()
        if kind not in ('order', 'deposit') or not reference or len(reference) > 200:
            raise SupplierError('Enter a unique payment reference (up to 200 characters).')
        encoded = json.dumps(body, ensure_ascii=False, separators=(',', ':'))
        if len(encoded.encode('utf-8')) > 16 * 1024:
            raise SupplierError('Supplier request is too large.')
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            existing = db.execute('SELECT * FROM operations WHERE kind=? AND reference=?', (kind, reference)).fetchone()
            if existing:
                if existing['body'] != encoded or existing['retail'] != retail:
                    raise SupplierError('This reference already belongs to a different request. Inspect the saved operation.')
                return dict(existing)
            if kind == 'deposit' and db.execute("SELECT 1 FROM operations WHERE kind='deposit' AND remote_id='' LIMIT 1").fetchone():
                raise SupplierError('Recover the saved deposit request before creating another one.')
            identity = str(uuid.uuid4())
            db.execute('INSERT INTO operations(identity,kind,reference,body,retail,name,created) VALUES (?,?,?,?,?,?,?)',
                       (identity, kind, reference, encoded, retail, name,
                        datetime.now(timezone.utc).isoformat()))
        return self.record(identity)

    def update(self, identity, *, state, remote_id=None, snapshot=None):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM operations WHERE identity=?', (identity,)).fetchone()
            if row is None or (row['remote_id'] and remote_id and row['remote_id'] != remote_id):
                raise SupplierError('Supplier operation identity mismatch.')
            db.execute('UPDATE operations SET state=?, remote_id=?, snapshot=? WHERE identity=?',
                       (state, remote_id or row['remote_id'],
                        json.dumps(snapshot, ensure_ascii=False) if snapshot is not None else row['snapshot'], identity))

    def margin(self, product_id):
        saved = self.saved_margin(product_id)
        return MIN_MARGIN_MINOR if saved is None else saved

    def saved_margin(self, product_id):
        with self.db() as db:
            row = db.execute('SELECT margin FROM pricing WHERE product_id=?', (product_id,)).fetchone()
            return row[0] if row else None

    def set_margin(self, product_id, amount):
        if type(amount) is not int or not MIN_MARGIN_MINOR <= amount <= 100_000_000_000:
            raise SupplierError('The margin must be at least $4 per unit.')
        with self.db() as db:
            db.execute('INSERT INTO pricing VALUES (?,?) ON CONFLICT(product_id) DO UPDATE SET margin=excluded.margin', (product_id, amount))

    def decide_margin(self, proposal_id, product_id, expected, proposed, *, approve, created, expected_saved=True):
        """Record a reviewed AI proposal and conditionally apply it atomically."""
        if (not isinstance(proposal_id, str) or not product_id or type(expected) is not int
                or type(proposed) is not int or not MIN_MARGIN_MINOR <= proposed <= 100_000_000_000
                or type(approve) is not bool or type(expected_saved) is not bool):
            raise SupplierError('Invalid supplier margin proposal.')
        try:
            if str(uuid.UUID(proposal_id)) != proposal_id:
                raise ValueError()
        except (ValueError, AttributeError):
            raise SupplierError('Invalid supplier margin proposal.') from None
        outcome = 'approved' if approve else 'rejected'
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM margin_decisions WHERE proposal_id=?', (proposal_id,)).fetchone():
                raise SupplierError('This supplier margin proposal was already decided.')
            row = db.execute('SELECT margin FROM pricing WHERE product_id=?', (product_id,)).fetchone()
            if (row is not None) != expected_saved or (row is not None and row[0] != expected):
                raise SupplierError('Supplier margin changed since the proposal. Prepare a fresh proposal.')
            if approve:
                db.execute('INSERT INTO pricing VALUES (?,?) ON CONFLICT(product_id) DO UPDATE SET margin=excluded.margin',
                           (product_id, proposed))
            db.execute('INSERT INTO margin_decisions VALUES (?,?,?,?,?,?,?)',
                       (proposal_id, product_id, expected, proposed, outcome, created,
                        datetime.now(timezone.utc).isoformat()))
        return outcome

    def export(self, path):
        # Use a portable JSON journal, excluding API keys and delivery contents.
        with self.db() as db:
            margins = [dict(row) for row in db.execute('SELECT * FROM pricing')]
            decisions = [dict(row) for row in db.execute('SELECT * FROM margin_decisions')]
        Path(path).write_text(json.dumps({'version': 1, 'operations': self.records(), 'pricing': margins,
            'margin_decisions': decisions}, ensure_ascii=False, indent=2), encoding='utf-8')
        Path(path).chmod(0o600)

    def merge(self, path):
        """Validate entirely before merging; original request identities are immutable."""
        if Path(path).stat().st_size > 20 * 1024 * 1024:
            raise SupplierError('Supplier journal is too large.')
        try:
            data = json.loads(Path(path).read_text(encoding='utf-8'))
            if data['version'] != 1 or not isinstance(data['operations'], list):
                raise ValueError()
            fields = ('identity', 'kind', 'reference', 'body', 'retail', 'name', 'created', 'remote_id', 'state', 'snapshot')
            for row in data['operations']:
                if set(row) != set(fields) or any(not isinstance(row[key], str) for key in fields):
                    raise ValueError()
                if str(uuid.UUID(row['identity'])) != row['identity'] or row['kind'] not in ('order', 'deposit'):
                    raise ValueError()
                body = json.loads(row['body'])
                validate_body(row['kind'], body)
                if row['kind'] == 'order' and cents(row['retail']) <= cents(body['unit_price_usdt']):
                    raise ValueError()
                if not row['reference'].strip() or len(row['reference']) > 200 or len(row['body'].encode('utf-8')) > 16384:
                    raise ValueError()
                if row['state'] not in ('prepared', 'uncertain', 'accepted') or not isinstance(json.loads(row['snapshot']), dict):
                    raise ValueError()
            for rule in data.get('pricing', []):
                if not isinstance(rule['product_id'], str) or type(rule['margin']) is not int or not 1 <= rule['margin'] <= 100_000_000_000:
                    raise ValueError()
            decision_fields = ('proposal_id', 'product_id', 'previous_margin', 'proposed_margin', 'outcome', 'created', 'decided')
            for row in data.get('margin_decisions', []):
                if (set(row) != set(decision_fields) or not isinstance(row['proposal_id'], str)
                        or not isinstance(row['product_id'], str) or not row['product_id']
                        or any(type(row[key]) is not int or not 1 <= row[key] <= 100_000_000_000
                               for key in ('previous_margin', 'proposed_margin'))
                        or row['outcome'] not in ('approved', 'rejected')
                        or not isinstance(row['created'], str) or not isinstance(row['decided'], str)):
                    raise ValueError()
        except (ValueError, KeyError, TypeError):
            raise SupplierError('Invalid supplier journal.') from None
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            for row in data['operations']:
                existing = db.execute('SELECT * FROM operations WHERE identity=? OR (kind=? AND reference=?)',
                                      (row['identity'], row['kind'], row['reference'])).fetchall()
                if existing:
                    if any(any(old[k] != row[k] for k in fields[:7]) or (old['remote_id'] and row['remote_id'] and old['remote_id'] != row['remote_id']) for old in existing):
                        raise SupplierError('Supplier journal conflicts with an existing operation.')
                    # Keep current records; a backup must not regress accepted state.
                    continue
                # Treat imported snapshots as unverified. Refresh before delivery/payment.
                row = dict(row, snapshot='{}', state='uncertain')
                db.execute('INSERT INTO operations VALUES (?,?,?,?,?,?,?,?,?,?)', tuple(row[k] for k in fields))
            for rule in data.get('pricing', []):
                db.execute('INSERT OR IGNORE INTO pricing VALUES (?,?)',
                           (rule['product_id'], max(MIN_MARGIN_MINOR, rule['margin'])))
            for row in data.get('margin_decisions', []):
                existing = db.execute('SELECT * FROM margin_decisions WHERE proposal_id=?', (row['proposal_id'],)).fetchone()
                if existing and any(existing[key] != row[key] for key in row):
                    raise SupplierError('Supplier margin decision conflicts with an existing record.')
                if not existing:
                    db.execute('INSERT INTO margin_decisions VALUES (?,?,?,?,?,?,?)',
                        tuple(row[key] for key in ('proposal_id', 'product_id', 'previous_margin',
                            'proposed_margin', 'outcome', 'created', 'decided')))


def validate_body(kind, body):
    if kind == 'order':
        if set(body) != {'product_id', 'quantity', 'unit_price_usdt', 'price_fingerprint', 'inputs'}:
            raise SupplierError('Invalid saved purchase.')
        if (not isinstance(body['product_id'], str) or not body['product_id']
                or type(body['quantity']) is not int or not 1 <= body['quantity'] <= 100
                or cents(body['unit_price_usdt']) * body['quantity'] >= 1500
                or not isinstance(body['price_fingerprint'], str)
                or not re.fullmatch('[0-9a-f]{64}', body['price_fingerprint']) or body['inputs'] != {}):
            raise SupplierError('Invalid saved purchase.')
    elif (not isinstance(body, dict) or set(body) != {'amount_usdt', 'payment_method'}
          or cents(body['amount_usdt']) <= 0 or not isinstance(body['payment_method'], str)
          or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,79}', body['payment_method'])):
        raise SupplierError('Invalid saved deposit.')


class SupplierTrading:
    def __init__(self, client, credentials, journal):
        self.client, self.credentials, self.journal = client, credentials, journal

    def request(self, method, path, body=None, identity=None):
        key = self.credentials.get()
        if not key:
            raise SupplierError('Connect your QuickDigi API key first.')
        return self.client.request(key, method, path, body, identity)

    def catalog(self):
        result, cursor, seen = [], 0, set()
        for _ in range(100):
            data = self.request('GET', f'/products?limit=100&after={cursor}')
            if not isinstance(data.get('items'), list):
                raise SupplierError('Invalid supplier catalogue.')
            result.extend(product(item) for item in data['items'])
            next_cursor = data.get('next_after')
            if next_cursor is None:
                return result
            if type(next_cursor) is not int or next_cursor <= cursor or next_cursor in seen:
                raise SupplierError('Invalid supplier catalogue pagination.')
            seen.add(next_cursor)
            cursor = next_cursor
        raise SupplierError('Supplier catalogue is too large. Try a smaller selection.')

    def fresh(self, product_id):
        item = product(self.request('GET', '/products/' + quote(product_id, safe='')))
        if item['id'] != product_id:
            raise SupplierError('Supplier product identity mismatch.')
        return item

    def ready(self):
        data = self.client.request(None, 'GET', '/health/ready')
        if data.get('status') != 'ready' or data.get('purchasing_enabled') is not True:
            raise SupplierError('QuickDigi purchasing is currently unavailable.')

    def buy(self, item, quantity, margin, reference):
        body = purchase_body(item, quantity)
        validate_body('order', body)
        if type(margin) is not int or margin < MIN_MARGIN_MINOR:
            raise SupplierError('The margin must be at least $4 per unit.')
        retail = price(cents(item['unit_price_usdt']) + margin)
        cents(retail)
        record = self.journal.prepare('order', body, reference,
                                      retail, item['name'])
        return self.submit(record['identity'])

    def deposit(self, amount, method, reference):
        body = {'amount_usdt': amount, 'payment_method': method}
        validate_body('deposit', body)
        options = available_payment_methods(self.request('GET', '/payment-methods'))
        if method not in {identity for identity, _ in options}:
            raise SupplierError('The selected deposit method is no longer enabled. Refresh payment methods and try again.')
        data = self.request('GET', '/deposits/active')
        if 'deposit' not in data:
            raise SupplierError('QuickDigi returned an invalid response.')
        active = data['deposit']
        if active is not None:
            raise SupplierError('An active deposit already exists. Read the active deposit before creating another.')
        record = self.journal.prepare('deposit', body, reference)
        return self.submit(record['identity'], payment_methods={identity for identity, _ in options})

    def submit(self, identity, *, payment_methods=None):
        record = self.journal.record(identity)
        if record['remote_id']:
            return self.refresh(identity)
        if record['state'] not in ('prepared', 'uncertain'):
            raise SupplierError('Inspect the saved supplier operation before retrying.')
        body = json.loads(record['body'])
        validate_body(record['kind'], body)
        if record['kind'] == 'deposit':
            supported = (payment_methods if payment_methods is not None else
                         {method for method, _ in available_payment_methods(self.request('GET', '/payment-methods'))})
            if body['payment_method'] not in supported:
                raise SupplierError('This saved deposit method is no longer enabled. Do not create a replacement deposit.')
        # Unknown outcomes remain uncertain, even on transport failure/5xx.
        self.journal.update(identity, state='uncertain')
        response = self.request('POST', '/' + record['kind'] + 's', record['body'], identity)
        return self.accept(record, response.get(record['kind']))

    def accept(self, record, remote):
        original = json.loads(record['body'])
        if (not isinstance(remote, dict) or not isinstance(remote.get('id'), str) or not remote['id']
                or remote.get('currency') != 'USDT' or not isinstance(remote.get('status'), str)
                or (record['remote_id'] and record['remote_id'] != remote['id'])):
            raise SupplierError('Supplier response does not match the saved operation.')
        if record['kind'] == 'order':
            item = remote.get('product', {})
            try:
                match = (item['id'] == original['product_id'] and item['quantity'] == original['quantity']
                         and item['unit_price_usdt'] == original['unit_price_usdt']
                         and Decimal(remote['total_usdt']) == Decimal(original['unit_price_usdt']) * original['quantity']
                         and isinstance(remote['delivery'], dict))
            except (KeyError, TypeError, ValueError, ArithmeticError):
                match = False
            if not match:
                raise SupplierError('Supplier response does not match the saved operation.')
            snapshot = {k: remote.get(k) for k in ('id', 'status', 'commerce_status', 'fulfillment_status')}
            snapshot['delivery_ready'] = remote['delivery'].get('ready') is True
        else:
            try:
                match = (remote['payment_method'] == original['payment_method']
                         and Decimal(remote['amount_usdt']) == Decimal(original['amount_usdt']))
            except (KeyError, TypeError, ValueError, ArithmeticError):
                match = False
            if not match:
                raise SupplierError('Supplier response does not match the saved operation.')
            snapshot = {k: remote.get(k) for k in ('id', 'status', 'currency', 'amount_usdt', 'exact_amount_usdt', 'payment_method', 'payment_code', 'expires_at', 'payable', 'can_cancel', 'credit_amount_usdt', 'instructions')}
        self.journal.update(record['identity'], state='accepted', remote_id=remote['id'], snapshot=snapshot)
        return self.journal.record(record['identity'])

    def refresh(self, identity):
        record = self.journal.record(identity)
        if not record['remote_id']:
            raise SupplierError('Retry the saved request to recover its supplier identity.')
        remote = self.request('GET', '/' + record['kind'] + 's/' + quote(record['remote_id'], safe=''))
        return self.accept(record, remote)

    def delivery(self, identity):
        record = self.refresh(identity)
        if record['kind'] != 'order' or not json.loads(record['snapshot']).get('delivery_ready'):
            raise SupplierError('Delivery is not ready. Refresh the saved order later.')
        value = self.request('GET', '/orders/' + quote(record['remote_id'], safe='') + '/delivery')
        body = json.loads(record['body'])
        if (value.get('order_id') != record['remote_id'] or type(value.get('quantity')) is not int
                or value['quantity'] != body['quantity'] or not isinstance(value.get('items'), list)
                or len(value['items']) != body['quantity'] or any(not isinstance(s, str) for s in value['items'])):
            raise SupplierError('Invalid supplier delivery content.')
        return value['items']


def payable_instructions(deposit, now=None):
    """Never present historical/expired deposit receivers as payable instructions."""
    now = now or datetime.now(timezone.utc)
    try:
        expires = datetime.fromisoformat(deposit['expires_at'].replace('Z', '+00:00'))
        exact = deposit['exact_amount_usdt']
        method = deposit['payment_method']
        instructions = deposit['instructions']
        exact_pattern = (r'\d+\.\d{4}' if method == 'usdt_bep20' else
                         r'\d+\.\d{8}' if method == 'binance_pay_id' else r'\d+\.\d{2,12}')
        if (deposit.get('payable') is not True or deposit.get('status') != 'awaiting_payment'
                or expires <= now or expires.tzinfo is None
                or not isinstance(exact, str) or not re.fullmatch(exact_pattern, exact)
                or Decimal(exact) <= 0 or not isinstance(instructions, dict)
                or instructions.get('send_exact_amount') is not True):
            return None
        if method == 'usdt_bep20':
            if (not isinstance(instructions.get('address'), str)
                    or not re.fullmatch(r'0x[0-9a-fA-F]{40}', instructions['address'])
                    or instructions.get('network') not in ('BSC', 'BEP20', 'BSC (BEP20)')):
                return None
            return exact, instructions['address'], instructions['network']
        if method == 'binance_pay_id' and isinstance(instructions.get('binance_pay_id'), str) and re.fullmatch(r'\d{1,30}', instructions['binance_pay_id']):
            return exact, instructions['binance_pay_id'], 'Binance Pay'
        if method not in ('usdt_bep20', 'binance_pay_id'):
            details = {str(key): value for key, value in instructions.items()
                       if key != 'send_exact_amount' and isinstance(key, str)
                       and isinstance(value, (str, int, float, bool))}
            if details and len(details) <= 30:
                encoded = json.dumps(details, ensure_ascii=False, sort_keys=True)
                if len(encoded) <= 4096:
                    return exact, encoded, payment_method_name(method)
    except (KeyError, TypeError, ValueError, ArithmeticError):
        pass
    return None
