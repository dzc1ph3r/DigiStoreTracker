"""Telegram reseller wallets, BSC deposit verification, and QuickDigi checkout."""

from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
from urllib.parse import urlparse
from urllib.request import Request, urlopen
import uuid

from .quickdigi import QuickDigiClient, SupplierCredentials, SupplierError
from .store import data_directory
from .supplier_trading import (SupplierJournal, SupplierTrading, cents, price,
                               recommended_margin_minor, purchase_body)

BSC_CHAIN_ID = 56
USDT_BEP20 = '0x55d398326f99059fF775485246999027B3197955'
TRANSFER_TOPIC = '0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef'
DEFAULT_RPC = 'https://bsc-dataseed.bnbchain.org'
# Same public BEP20 receiving address already configured for the desktop
# QuickDigi workspace. Override it with the environment for another wallet.
DEFAULT_RECEIVING_ADDRESS = '0xa255bef31abe666abc23e89a1c055fdceb5c24ba'
DEFAULT_BINANCE_ID = '776061494'
DEFAULT_BYBIT_ID = '102078043'
DEFAULT_BYBIT_BEP20_ADDRESS = '0xc0bc1c505aea73e12ed9207bb64dcabbf9d7ec0b'
MIN_DEPOSIT_MICRO = 5_000_000
MICRO = 1_000_000


def _address(value):
    if not isinstance(value, str) or not re.fullmatch(r'0x[0-9a-fA-F]{40}', value):
        raise ValueError('Configure a valid BSC receiving address in DIGIBYTES_RESELLER_RECEIVING_ADDRESS.')
    return value.lower()


def _amount_micro(value):
    try:
        amount = Decimal(value)
        if not amount.is_finite() or amount < 5 or amount > 1_000_000_000:
            raise ValueError()
        result = amount * MICRO
        if result != result.to_integral_value():
            raise ValueError()
        return int(result)
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError('Deposit amount must be at least 5 USDT, with up to 6 decimal places.') from None


def _display(micro):
    whole, fraction = divmod(int(micro), MICRO)
    return f'{whole}.{fraction:06d}'


class ResellerLedger:
    """Crash-safe prepaid balances, unique deposit claims, and order receipts."""

    def __init__(self, path=None):
        self.path = Path(path or data_directory() / 'reseller.sqlite3')
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self.db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS wallets (
                    chat_id TEXT PRIMARY KEY, balance_micro INTEGER NOT NULL DEFAULT 0 CHECK(balance_micro >= 0));
                CREATE TABLE IF NOT EXISTS preferences (
                    chat_id TEXT PRIMARY KEY, language TEXT NOT NULL DEFAULT 'en' CHECK(language IN ('en','ar')));
                CREATE TABLE IF NOT EXISTS ledger (
                    id INTEGER PRIMARY KEY, chat_id TEXT NOT NULL, kind TEXT NOT NULL,
                    amount_micro INTEGER NOT NULL, reference TEXT NOT NULL UNIQUE,
                    created TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS deposits (
                    id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, amount_micro INTEGER NOT NULL UNIQUE,
                    tx_hash TEXT NOT NULL DEFAULT '', log_index INTEGER, block_number INTEGER,
                    status TEXT NOT NULL, created TEXT NOT NULL, scan_block INTEGER NOT NULL DEFAULT 0,
                    rail TEXT NOT NULL DEFAULT 'binance_bep20', receiver TEXT NOT NULL DEFAULT '',
                    UNIQUE(tx_hash, log_index));
                CREATE TABLE IF NOT EXISTS orders (
                    id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, product_id TEXT NOT NULL,
                    product_name TEXT NOT NULL, quantity INTEGER NOT NULL, retail_unit_micro INTEGER NOT NULL,
                    total_micro INTEGER NOT NULL, supplier_cost_micro INTEGER NOT NULL DEFAULT 0,
                    margin_micro INTEGER NOT NULL DEFAULT 0, supplier_identity TEXT NOT NULL UNIQUE,
                    supplier_order_id TEXT NOT NULL DEFAULT '', status TEXT NOT NULL,
                    delivery TEXT NOT NULL DEFAULT '[]', created TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS reseller_orders_chat ON orders(chat_id, created DESC);
                CREATE INDEX IF NOT EXISTS reseller_deposits_chat ON deposits(chat_id, created DESC);
            ''')
        self.path.chmod(0o600)
        with self.db() as db:
            columns = {row['name'] for row in db.execute('PRAGMA table_info(deposits)')}
            if 'scan_block' not in columns:
                db.execute('ALTER TABLE deposits ADD COLUMN scan_block INTEGER NOT NULL DEFAULT 0')
            if 'rail' not in columns:
                db.execute("ALTER TABLE deposits ADD COLUMN rail TEXT NOT NULL DEFAULT 'binance_bep20'")
            if 'receiver' not in columns:
                db.execute('ALTER TABLE deposits ADD COLUMN receiver TEXT NOT NULL DEFAULT \'\'')
            order_columns = {row['name'] for row in db.execute('PRAGMA table_info(orders)')}
            if 'supplier_cost_micro' not in order_columns:
                db.execute('ALTER TABLE orders ADD COLUMN supplier_cost_micro INTEGER NOT NULL DEFAULT 0')
            if 'margin_micro' not in order_columns:
                db.execute('ALTER TABLE orders ADD COLUMN margin_micro INTEGER NOT NULL DEFAULT 0')

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA synchronous=FULL')
        try:
            with db:
                yield db
        finally:
            db.close()

    def balance(self, chat_id):
        with self.db() as db:
            row = db.execute('SELECT balance_micro FROM wallets WHERE chat_id=?', (str(chat_id),)).fetchone()
            return int(row[0]) if row else 0

    def language(self, chat_id):
        with self.db() as db:
            row = db.execute('SELECT language FROM preferences WHERE chat_id=?', (str(chat_id),)).fetchone()
            return row[0] if row else 'en'

    def set_language(self, chat_id, language):
        if language not in ('en', 'ar'):
            raise ValueError('Unsupported reseller language.')
        with self.db() as db:
            db.execute('INSERT INTO preferences(chat_id,language) VALUES(?,?) ON CONFLICT(chat_id) DO UPDATE SET language=excluded.language',
                       (str(chat_id), language))

    def new_deposit(self, chat_id, amount, start_block=0, rail='binance_bep20', receiver=''):
        base = _amount_micro(amount)
        # Distinct 6-decimal amounts make on-chain transfers attributable without
        # treating screenshots or sender-supplied amounts as proof.
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            for _ in range(100):
                exact = base + secrets.randbelow(900) + 100
                try:
                    identity = str(uuid.uuid4())
                    db.execute('INSERT INTO deposits(id,chat_id,amount_micro,status,created,scan_block,rail,receiver) VALUES(?,?,?,?,?,?,?,?)',
                               (identity, str(chat_id), exact, 'pending', datetime.now(timezone.utc).isoformat(), start_block, rail, receiver.lower()))
                    return identity, exact
                except sqlite3.IntegrityError:
                    continue
        raise RuntimeError('Could not allocate a unique deposit amount; try again.')

    def new_manual_deposit(self, chat_id, amount, rail, receiver_id):
        base = _amount_micro(amount)
        if base % 10_000:
            raise ValueError('ID transfers must use a whole-cent base amount.')
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            for _ in range(100):
                exact = base + secrets.randbelow(99) * 10_000 + 10_000
                try:
                    identity = str(uuid.uuid4())
                    db.execute('INSERT INTO deposits(id,chat_id,amount_micro,status,created,rail,receiver) VALUES(?,?,?,?,?,?,?)',
                        (identity, str(chat_id), exact, 'manual_pending', datetime.now(timezone.utc).isoformat(), rail, receiver_id))
                    return identity, exact
                except sqlite3.IntegrityError:
                    continue
        raise RuntimeError('Could not allocate a unique payment amount; try again.')

    def pending_deposit(self, chat_id):
        with self.db() as db:
            row = db.execute("SELECT * FROM deposits WHERE chat_id=? AND status IN ('pending','confirming','manual_pending','manual_review') ORDER BY created DESC LIMIT 1",
                              (str(chat_id),)).fetchone()
            return dict(row) if row else None

    def attach_tx(self, chat_id, tx_hash):
        tx_hash = tx_hash.lower()
        if not re.fullmatch(r'0x[0-9a-f]{64}', tx_hash):
            raise ValueError('Provide the transaction hash beginning with 0x.')
        with self.db() as db:
            row = db.execute("SELECT * FROM deposits WHERE chat_id=? AND status IN ('pending','confirming') ORDER BY created DESC LIMIT 1",
                             (str(chat_id),)).fetchone()
            if row is None:
                raise ValueError('No pending deposit found. Start with /deposit 5.')
            if row['tx_hash'] and row['tx_hash'] != tx_hash:
                raise ValueError('A transaction is already attached to this deposit request.')
            db.execute("UPDATE deposits SET tx_hash=?,status='confirming' WHERE id=?", (tx_hash, row['id']))
            return dict(row) | {'tx_hash': tx_hash}

    def credit_deposit(self, deposit_id, log_index, block_number, tx_hash):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM deposits WHERE id=?', (deposit_id,)).fetchone()
            if row is None:
                raise ValueError('Deposit request not found.')
            if row['status'] == 'credited':
                return int(row['amount_micro'])
            if row['tx_hash'] != tx_hash or row['status'] != 'confirming':
                raise ValueError('Deposit request changed during verification.')
            db.execute("INSERT INTO wallets(chat_id,balance_micro) VALUES(?,?) ON CONFLICT(chat_id) DO NOTHING",
                       (row['chat_id'], 0))
            db.execute('UPDATE wallets SET balance_micro=balance_micro+? WHERE chat_id=?',
                       (row['amount_micro'], row['chat_id']))
            db.execute('INSERT INTO ledger(chat_id,kind,amount_micro,reference,created) VALUES(?,?,?,?,?)',
                       (row['chat_id'], 'deposit', row['amount_micro'], tx_hash + ':' + str(log_index),
                        datetime.now(timezone.utc).isoformat()))
            db.execute("UPDATE deposits SET status='credited',log_index=?,block_number=? WHERE id=?",
                       (log_index, block_number, deposit_id))
            return int(row['amount_micro'])

    def mark_deposit_terminal(self, deposit_id, status):
        if status not in ('failed', 'mismatch'):
            raise ValueError('Invalid deposit state.')
        with self.db() as db:
            db.execute('UPDATE deposits SET status=? WHERE id=? AND status IN (\'pending\',\'confirming\')',
                       (status, deposit_id))

    def advance_deposit_scan(self, deposit_id, block_number):
        with self.db() as db:
            db.execute("UPDATE deposits SET scan_block=MAX(scan_block,?) WHERE id=? AND status='pending'",
                       (block_number, deposit_id))

    def match_auto_deposit(self, deposit_id, tx_hash, log_index, block_number):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute("SELECT * FROM deposits WHERE id=? AND status='pending'", (deposit_id,)).fetchone()
            if row is None:
                return None
            try:
                db.execute("UPDATE deposits SET tx_hash=?,log_index=?,block_number=?,status='confirming' WHERE id=?",
                           (tx_hash, log_index, block_number, deposit_id))
            except sqlite3.IntegrityError:
                return None
            return dict(row) | {'tx_hash': tx_hash, 'log_index': log_index, 'block_number': block_number,
                                'status': 'confirming'}

    def prepare_order(self, chat_id, item, quantity, margin_minor, supplier_record):
        unit_micro = (cents(item['unit_price_usdt']) + margin_minor) * 10_000
        total_micro = unit_micro * quantity
        identity = supplier_record['identity']
        order_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            wallet = db.execute('SELECT balance_micro FROM wallets WHERE chat_id=?', (str(chat_id),)).fetchone()
            balance = int(wallet[0]) if wallet else 0
            if balance < total_micro:
                raise ValueError('Insufficient reseller balance. Price: ' + _display(total_micro) + ' USDT; balance: ' + _display(balance) + ' USDT. Use /deposit.')
            db.execute('UPDATE wallets SET balance_micro=balance_micro-? WHERE chat_id=?', (total_micro, str(chat_id)))
            supplier_cost = cents(item['unit_price_usdt']) * quantity * 10_000
            margin_total = margin_minor * quantity * 10_000
            db.execute('INSERT INTO orders(id,chat_id,product_id,product_name,quantity,retail_unit_micro,total_micro,supplier_cost_micro,margin_micro,supplier_identity,status,created) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                       (order_id, str(chat_id), item['id'], item['name'][:200], quantity, unit_micro,
                        total_micro, supplier_cost, margin_total, identity, 'submitting', now))
            db.execute('INSERT INTO ledger(chat_id,kind,amount_micro,reference,created) VALUES(?,?,?,?,?)',
                       (str(chat_id), 'order_hold', -total_micro, 'order:' + order_id, now))
        return order_id

    def update_order(self, order_id, *, status, supplier_order_id=None, delivery=None):
        with self.db() as db:
            db.execute('UPDATE orders SET status=?,supplier_order_id=COALESCE(NULLIF(?,\'\'),supplier_order_id),delivery=COALESCE(?,delivery) WHERE id=?',
                       (status, supplier_order_id or '', json.dumps(delivery) if delivery is not None else None, order_id))

    def order(self, order_id):
        with self.db() as db:
            row = db.execute('SELECT * FROM orders WHERE id=?', (order_id,)).fetchone()
            return dict(row) if row else None

    def orders(self, chat_id=None, limit=20):
        with self.db() as db:
            if chat_id is None:
                rows = db.execute('SELECT * FROM orders ORDER BY created DESC LIMIT ?', (limit,))
            else:
                rows = db.execute('SELECT * FROM orders WHERE chat_id=? ORDER BY created DESC LIMIT ?', (str(chat_id), limit))
            return [dict(row) for row in rows]

    def claim_manual_deposit(self, chat_id, identity):
        with self.db() as db:
            cursor = db.execute("UPDATE deposits SET status='manual_review' WHERE id=? AND chat_id=? AND status='manual_pending'",
                                (identity, str(chat_id)))
            if not cursor.rowcount:
                raise ValueError('That manual deposit request is not pending for your account.')

    def manual_deposits(self, *, limit=50):
        with self.db() as db:
            rows = db.execute("SELECT * FROM deposits WHERE status IN ('manual_pending','manual_review') ORDER BY created LIMIT ?", (limit,))
            return [dict(row) for row in rows]

    def decide_manual_deposit(self, identity, approve):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute("SELECT * FROM deposits WHERE id=? AND status='manual_review'", (identity,)).fetchone()
            if row is None:
                raise ValueError('The claimed deposit is missing or already decided.')
            if approve:
                db.execute('INSERT INTO wallets(chat_id,balance_micro) VALUES(?,?) ON CONFLICT(chat_id) DO NOTHING',
                           (row['chat_id'], 0))
                db.execute('UPDATE wallets SET balance_micro=balance_micro+? WHERE chat_id=?',
                           (row['amount_micro'], row['chat_id']))
                db.execute('INSERT INTO ledger(chat_id,kind,amount_micro,reference,created) VALUES(?,?,?,?,?)',
                           (row['chat_id'], 'manual_deposit', row['amount_micro'], 'manual:' + identity,
                            datetime.now(timezone.utc).isoformat()))
                db.execute("UPDATE deposits SET status='credited' WHERE id=?", (identity,))
            else:
                db.execute("UPDATE deposits SET status='rejected' WHERE id=?", (identity,))
            return dict(row)


class BscDepositVerifier:
    def __init__(self, address=None, rpc_url=None, *, confirmations=15):
        self.address = _address(address or os.environ.get('DIGIBYTES_RESELLER_RECEIVING_ADDRESS')
                                or DEFAULT_RECEIVING_ADDRESS)
        self.rpc_url = rpc_url or os.environ.get('DIGIBYTES_BSC_RPC_URL', DEFAULT_RPC)
        parsed = urlparse(self.rpc_url)
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError('BSC RPC URL must be a trusted HTTPS endpoint.')
        self.confirmations = confirmations

    def rpc(self, method, params):
        body = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params}).encode()
        request = Request(self.rpc_url, data=body, headers={'Content-Type': 'application/json'})
        try:
            with urlopen(request, timeout=15) as response:
                result = json.loads(response.read(1_000_000))
        except Exception:
            raise RuntimeError('BSC verification service is temporarily unavailable. Try /confirmdeposit again later.') from None
        if not isinstance(result, dict) or result.get('error') or 'result' not in result:
            raise RuntimeError('BSC node returned an invalid verification response.')
        return result['result']

    def verify(self, deposit):
        self._ensure_chain()
        receipt = self.rpc('eth_getTransactionReceipt', [deposit['tx_hash']])
        if receipt is None:
            return 'pending', None
        if receipt.get('status') != '0x1' or receipt.get('transactionHash', '').lower() != deposit['tx_hash'].lower():
            return 'failed', None
        block = int(receipt.get('blockNumber', '0x0'), 16)
        head = int(self.rpc('eth_blockNumber', []), 16)
        if head - block + 1 < self.confirmations:
            return 'confirming', None
        receiver = _address(deposit.get('receiver') or self.address)
        target = '0x' + receiver[2:].rjust(64, '0')
        matching = []
        for log in receipt.get('logs', []):
            topics = log.get('topics', [])
            if (log.get('address', '').lower() == USDT_BEP20.lower() and len(topics) >= 3
                    and topics[0].lower() == TRANSFER_TOPIC
                    and topics[2].lower() == target.lower()):
                amount = int(log.get('data', '0x0'), 16)
                # Binance-Peg BSC-USD uses 18 decimals; the ledger deliberately
                # accepts six decimal places and rejects fractional micro-USDT.
                if amount % 10**12 == 0:
                    matching.append((amount // 10**12, int(log.get('logIndex', '0x0'), 16)))
        exact = [(micro, index) for micro, index in matching if micro == deposit['amount_micro']]
        if len(exact) != 1:
            return 'mismatch', None
        return 'confirmed', {'amount_micro': exact[0][0], 'log_index': exact[0][1], 'block_number': block}

    def current_block(self):
        self._ensure_chain()
        return int(self.rpc('eth_blockNumber', []), 16)

    def _ensure_chain(self):
        if int(self.rpc('eth_chainId', []), 16) != BSC_CHAIN_ID:
            raise RuntimeError('Configured RPC endpoint is not BNB Smart Chain mainnet (chain ID 56).')

    def transfer_logs(self, start_block, end_block, receiver=None):
        recipient = _address(receiver or self.address)
        recipient_topic = '0x' + recipient[2:].rjust(64, '0')
        result = self.rpc('eth_getLogs', [{'fromBlock': hex(start_block), 'toBlock': hex(end_block),
            'address': USDT_BEP20, 'topics': [TRANSFER_TOPIC, None, recipient_topic]}])
        if not isinstance(result, list):
            raise RuntimeError('BSC node returned invalid transfer logs.')
        return result


class ResellerService:
    def __init__(self, ledger=None, verifier=None, trading=None):
        self.ledger = ledger or ResellerLedger()
        self.verifier = verifier
        self.trading = trading or SupplierTrading(QuickDigiClient(), SupplierCredentials(),
                                                   SupplierJournal(data_directory() / 'quickdigi.sqlite3'))

    def deposit_verifier(self):
        if self.verifier is None:
            self.verifier = BscDepositVerifier()
        return self.verifier

    @staticmethod
    def deposit_options():
        return {
            'binance_bep20': {'label': 'Binance USDT BEP20',
                'address': os.environ.get('DIGIBYTES_RESELLER_RECEIVING_ADDRESS') or DEFAULT_RECEIVING_ADDRESS},
            'bybit_bep20': {'label': 'Bybit USDT BEP20',
                'address': os.environ.get('DIGIBYTES_BYBIT_BEP20_ADDRESS') or DEFAULT_BYBIT_BEP20_ADDRESS},
            'binance_id': {'label': 'Binance ID',
                'id': os.environ.get('DIGIBYTES_BINANCE_ID') or DEFAULT_BINANCE_ID},
            'bybit_id': {'label': 'Bybit ID', 'id': os.environ.get('DIGIBYTES_BYBIT_ID') or DEFAULT_BYBIT_ID},
        }

    def catalog(self):
        rows = []
        for item in self.trading.catalog():
            if not item['available']:
                continue
            margin = self.trading.journal.saved_margin(item['id'])
            if margin is None:
                margin = recommended_margin_minor(cents(item['unit_price_usdt']))
            retail = cents(item['unit_price_usdt']) + margin
            limits = item['quantity_limits']
            supplier_cost = cents(item['unit_price_usdt'])
            can_buy_one = (limits['minimum'] <= 1 <= limits['maximum']
                           and (item['stock'] is None or item['stock'] >= 1)
                           and supplier_cost < 1500)
            if supplier_cost >= 1500:
                purchase_block_reason = 'supplier_order_cap'
            elif limits['minimum'] > 1:
                purchase_block_reason = 'supplier_minimum_quantity'
            elif item['stock'] == 0:
                purchase_block_reason = 'out_of_stock'
            else:
                purchase_block_reason = ''
            rows.append({'id': item['id'], 'name': item['name'], 'description': item.get('description') or '',
                         'purchase_instructions': item.get('purchase_instructions') or '',
                         'type': item.get('type') or item.get('category') or 'Other',
                         'stock': item.get('stock'),
                         'price': price(retail), 'margin': price(margin),
                         'quantity_limits': limits, 'can_buy_one': can_buy_one,
                         'purchase_block_reason': purchase_block_reason})
        return rows

    def start_deposit(self, chat_id, amount, rail='binance_bep20'):
        verifier = self.deposit_verifier()
        options = self.deposit_options()
        option = options.get(rail)
        if not option or rail not in ('binance_bep20', 'bybit_bep20'):
            raise ValueError('Choose a BEP20 deposit method that has a configured receiving address.')
        receiver = _address(option['address'])
        identity, exact = self.ledger.new_deposit(chat_id, amount, verifier.current_block(), rail, receiver)
        return identity, exact, receiver

    def start_manual_deposit(self, chat_id, amount, rail):
        option = self.deposit_options().get(rail)
        if not option or not option.get('id'):
            raise ValueError('That platform ID has not been configured yet.')
        identity, exact = self.ledger.new_manual_deposit(chat_id, amount, rail, option['id'])
        return identity, exact, option['id']

    def confirm_deposit(self, chat_id, tx_hash):
        deposit = self.ledger.attach_tx(chat_id, tx_hash)
        state, proof = self.deposit_verifier().verify(deposit)
        if state == 'confirmed':
            amount = self.ledger.credit_deposit(deposit['id'], proof['log_index'], proof['block_number'], deposit['tx_hash'])
            return 'credited', amount
        if state in ('failed', 'mismatch'):
            self.ledger.mark_deposit_terminal(deposit['id'], state)
            return state, 0
        return state, 0

    def buy(self, chat_id, product_id, quantity, *, expected_price=None):
        item = self.trading.fresh(product_id)
        margin = self.trading.journal.saved_margin(item['id'])
        if margin is None:
            margin = recommended_margin_minor(cents(item['unit_price_usdt']))
        current_price = price(cents(item['unit_price_usdt']) + margin)
        if expected_price is not None and current_price != expected_price:
            raise SupplierError('The reseller price changed. Refresh the catalogue and review the new price before buying.')
        purchase_body(item, quantity)
        total_supplier = cents(item['unit_price_usdt']) * quantity
        retail_micro = (cents(item['unit_price_usdt']) + margin) * 10_000
        balance = self.ledger.balance(chat_id)
        if balance < retail_micro * quantity:
            raise ValueError('Insufficient reseller balance. Price: ' + _display(retail_micro * quantity) +
                             ' USDT; balance: ' + _display(balance) + ' USDT. Use /deposit.')
        self.trading.ready()
        # Create the idempotent supplier journal record before debiting the wallet.
        reference = 'tg-reseller-' + uuid.uuid4().hex
        body = purchase_body(item, quantity)
        supplier_record = self.trading.journal.prepare('order', body, reference,
            price((cents(item['unit_price_usdt']) + margin) * quantity), item['name'])
        order_id = self.ledger.prepare_order(chat_id, item, quantity, margin, supplier_record)
        try:
            record = self.trading.submit(supplier_record['identity'])
        except Exception:
            # Preserve the reserved balance if supplier outcome is unknown; the
            # durable idempotency identity is recoverable by the owner.
            self.ledger.update_order(order_id, status='supplier_review')
            raise
        snapshot = json.loads(record['snapshot'])
        status = snapshot.get('status') or record['state']
        self.ledger.update_order(order_id, status=status, supplier_order_id=record['remote_id'])
        order = self.ledger.order(order_id)
        if snapshot.get('delivery_ready'):
            order = self.refresh_order(order)
        return order, total_supplier, margin

    def refresh_order(self, order):
        record = self.trading.refresh(order['supplier_identity'])
        snapshot = json.loads(record['snapshot'])
        status = snapshot.get('status') or record['state']
        delivery = None
        if snapshot.get('delivery_ready'):
            delivery = self.trading.delivery(order['supplier_identity'])
            status = 'delivered'
        self.ledger.update_order(order['id'], status=status, supplier_order_id=record['remote_id'], delivery=delivery)
        return self.ledger.order(order['id'])

    def scan_deposits(self, *, max_blocks=5000):
        """Find exact requested transfers and credit once sufficiently confirmed."""
        verifier = self.deposit_verifier()
        head = verifier.current_block()
        safe_head = head - verifier.confirmations + 1
        if safe_head < 0:
            return []
        with self.ledger.db() as db:
            pending = [dict(row) for row in db.execute("SELECT * FROM deposits WHERE status IN ('pending','confirming') ORDER BY created")]
        credited = []
        for deposit in pending:
            if deposit['status'] == 'confirming' and deposit['tx_hash']:
                state, proof = verifier.verify(deposit)
                if state == 'confirmed':
                    amount = self.ledger.credit_deposit(deposit['id'], proof['log_index'],
                        proof['block_number'], deposit['tx_hash'])
                    credited.append((deposit['chat_id'], amount, deposit['tx_hash']))
                elif state in ('failed', 'mismatch'):
                    self.ledger.mark_deposit_terminal(deposit['id'], state)
                continue
            start = int(deposit['scan_block'])
            end = min(safe_head, start + max_blocks - 1)
            matched = False
            while start <= end:
                chunk_end = min(end, start + 1999)
                for item in verifier.transfer_logs(start, chunk_end, deposit['receiver'] or verifier.address):
                    try:
                        topics = item['topics']
                        if (len(topics) < 3 or topics[0].lower() != TRANSFER_TOPIC
                                or topics[2].lower() != ('0x' + (deposit['receiver'] or verifier.address)[2:].rjust(64, '0')).lower()):
                            continue
                        raw = int(item['data'], 16)
                        if raw % 10**12 or raw // 10**12 != deposit['amount_micro']:
                            continue
                        candidate = self.ledger.match_auto_deposit(deposit['id'], item['transactionHash'].lower(),
                            int(item['logIndex'], 16), int(item['blockNumber'], 16))
                        if not candidate:
                            continue
                        amount = self.ledger.credit_deposit(deposit['id'], candidate['log_index'],
                            candidate['block_number'], candidate['tx_hash'])
                        credited.append((deposit['chat_id'], amount, candidate['tx_hash']))
                        matched = True
                        break
                    except (KeyError, TypeError, ValueError):
                        continue
                if matched:
                    break
                start = chunk_end + 1
            self.ledger.advance_deposit_scan(deposit['id'], end + 1)
        return credited

    def poll_orders(self):
        completed = []
        for order in self.ledger.orders(limit=50):
            if order['status'] in ('failed', 'refunded') or json.loads(order['delivery']):
                continue
            try:
                had_delivery = bool(json.loads(order['delivery']))
                saved = self.trading.journal.record(order['supplier_identity'])
                if not saved['remote_id']:
                    saved = self.trading.submit(order['supplier_identity'])
                updated = self.refresh_order(order)
                if updated['status'] == 'delivered' and not had_delivery and json.loads(updated['delivery']):
                    completed.append(updated)
            except Exception:
                # The durable QuickDigi identity is retained for the next poll.
                continue
        return completed
