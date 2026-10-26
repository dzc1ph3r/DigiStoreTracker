"""SQLite business rules. Monetary values are integer minor units."""

from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import os
from pathlib import Path
import re
import sqlite3

from .rates import CONVERTED_PLATFORMS, RATE_URL, SOURCE, cached_quote
from .platform_paths import app_data_path


def normalize_number(value):
    """Accept Arabic decimal/thousands separators without changing stored values."""
    digits = str.maketrans('٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹', '01234567890123456789')
    return str(value).strip().translate(digits).replace('\u066b', '.').replace('\u066c', '')


def money(value):
    try:
        amount = Decimal(normalize_number(value))
        if not amount.is_finite() or amount < 0 or amount > Decimal('1000000000'):
            raise ValueError('Enter an amount between 0 and 1,000,000,000.')
        if amount * 100 != (amount * 100).to_integral_value():
            raise ValueError('Use at most two decimal places.')
        return int(amount * 100)
    except InvalidOperation:
        raise ValueError('Enter a valid monetary amount.') from None


def quantity(value):
    try:
        result = int(normalize_number(value))
    except ValueError:
        raise ValueError('Quantity must be a whole number.') from None
    if not 1 <= result <= 1_000_000:
        raise ValueError('Quantity must be between 1 and 1,000,000.')
    return result


def data_directory():
    path = app_data_path()
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def transaction_metrics(transactions):
    """Shared deterministic period metrics for the store and read-only Copilot.

    Inventory purchases affect spending, while sold inventory's historical cost
    affects profit. Transfer principal and opening balances are not revenue.
    """
    tx = list(transactions)
    sales = [t for t in tx if t['kind'] == 'Sale']
    revenue = sum(t['amount'] for t in sales)
    expenses = -sum(t['amount'] for t in tx if t['kind'] == 'Expense')
    fees = sum(t['fee'] for t in tx)
    cogs = sum(t['cost'] for t in sales)
    purchases = -sum(t['amount'] for t in tx if t['kind'] == 'Stock purchase')
    return dict(revenue=revenue, expenses=expenses, fees=fees,
                profit=revenue - cogs - expenses - fees,
                spent=expenses + purchases + fees, cogs=cogs,
                units=sum(t['quantity'] for t in sales))


class Store:
    def __init__(self, path):
        self.path = str(path)
        self.db = sqlite3.connect(self.path)
        if self.path != ':memory:':
            Path(self.path).chmod(0o600)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA foreign_keys = ON')
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL,
                currency TEXT NOT NULL CHECK(currency IN ('USD','DZD')),
                price INTEGER NOT NULL CHECK(price >= 0), cost INTEGER NOT NULL CHECK(cost >= 0),
                stock INTEGER NOT NULL CHECK(stock >= 0), low_stock INTEGER NOT NULL DEFAULT 3,
                UNIQUE(name,currency));
            CREATE TABLE IF NOT EXISTS accounts (
                id INTEGER PRIMARY KEY, name TEXT NOT NULL, currency TEXT NOT NULL,
                balance INTEGER NOT NULL DEFAULT 0 CHECK(balance >= 0), UNIQUE(name,currency));
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY, created TEXT NOT NULL, kind TEXT NOT NULL,
                account_id INTEGER REFERENCES accounts(id),
                product_id INTEGER REFERENCES products(id), quantity INTEGER NOT NULL DEFAULT 0,
                amount INTEGER NOT NULL, cost INTEGER NOT NULL DEFAULT 0,
                fee INTEGER NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '');
            CREATE TABLE IF NOT EXISTS clients (
                id INTEGER PRIMARY KEY, name TEXT NOT NULL,
                social_media TEXT NOT NULL DEFAULT '', telegram_id TEXT NOT NULL DEFAULT '',
                email TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS notes (
                id INTEGER PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        ''')
        with self.db:
            columns = {row['name'] for row in self.db.execute('PRAGMA table_info(products)')}
            for column in ('information', 'purchase_instructions'):
                if column not in columns:
                    self.db.execute(f"ALTER TABLE products ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
            for name in ('Binance', 'Bybit', 'PayPal', 'RedotPay'):
                self.db.execute("INSERT OR IGNORE INTO accounts(name,currency) VALUES (?,'USD')", (name,))
            self.db.execute("INSERT OR IGNORE INTO accounts(name,currency) VALUES ('CCP','DZD')")
            account_columns = {row['name'] for row in self.db.execute('PRAGMA table_info(accounts)')}
            if 'active' not in account_columns:
                self.db.execute('ALTER TABLE accounts ADD COLUMN active INTEGER NOT NULL DEFAULT 1')
            # Retain IDs, balances, and foreign-key history; never move real money implicitly.
            self.db.execute("""UPDATE accounts SET active=0 WHERE currency='DZD'
                AND name IN ('Binance','Bybit','PayPal','RedotPay')""")
            self.db.execute("INSERT OR IGNORE INTO settings VALUES ('currency', 'USD')")

    def rows(self, query, args=()):
        return [dict(row) for row in self.db.execute(query, args)]

    def setting(self, key, default=''):
        row = self.db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
        return row[0] if row else default

    def set_setting(self, key, value):
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)', (key, str(value)))

    @contextmanager
    def atomic(self):
        try:
            self.db.execute('BEGIN IMMEDIATE')
            yield
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def products(self):
        return self.rows('SELECT * FROM products ORDER BY name COLLATE NOCASE')

    def accounts(self, include_archived=False):
        return self.rows('SELECT * FROM accounts' + ('' if include_archived else ' WHERE active=1') + ' ORDER BY id')

    def archived_accounts(self):
        return self.rows('SELECT * FROM accounts WHERE active=0 ORDER BY id')

    def clients(self):
        return self.rows('SELECT * FROM clients ORDER BY name COLLATE NOCASE, id')

    def notes(self):
        return self.rows('SELECT * FROM notes ORDER BY updated_at DESC, id DESC')

    def save_note(self, title, body='', note_id=None):
        if not isinstance(title, str) or not isinstance(body, str):
            raise ValueError('Note title and content must be text.')
        title = title.strip()
        if not title:
            raise ValueError('Enter a title for this note.')
        if len(title) > 200 or len(body) > 20000:
            raise ValueError('The note exceeds the allowed length.')
        if any(not character.isprintable() and character not in '\n\t' for character in title + body):
            raise ValueError('Notes must not contain control characters.')
        now = datetime.now(timezone.utc).isoformat(timespec='seconds')
        with self.atomic():
            if note_id is None:
                cursor = self.db.execute('INSERT INTO notes(title,body,created_at,updated_at) VALUES (?,?,?,?)',
                                         (title, body, now, now))
                note_id = cursor.lastrowid
            else:
                if type(note_id) is not int or note_id <= 0:
                    raise ValueError('Select a valid note.')
                if self.db.execute('SELECT 1 FROM notes WHERE id=?', (note_id,)).fetchone() is None:
                    raise ValueError('Select a note.')
                self.db.execute('UPDATE notes SET title=?,body=?,updated_at=? WHERE id=?',
                                (title, body, now, note_id))
        return note_id

    def delete_note(self, note_id):
        with self.atomic():
            row = self.db.execute('SELECT * FROM notes WHERE id=?', (note_id,)).fetchone()
            if row is None:
                raise ValueError('Select a note.')
            self.db.execute('DELETE FROM notes WHERE id=?', (note_id,))
        return dict(row)

    def save_client(self, name, social_media='', telegram_id='', email='', phone='', client_id=None):
        values = [name, social_media, telegram_id, email, phone]
        if any(not isinstance(value, str) for value in values):
            raise ValueError('Client details must be text.')
        name, social_media, telegram_id, email, phone = (value.strip() for value in values)
        if not name:
            raise ValueError('Client name is required.')
        if any(not all(character.isprintable() for character in value) for value in values):
            raise ValueError('Client details must not contain control characters.')
        if client_id is not None and (type(client_id) is not int or client_id <= 0):
            raise ValueError('Select a valid client.')
        limits = ((name, 160), (social_media, 500), (telegram_id, 128), (email, 254), (phone, 64))
        if any(len(value) > limit for value, limit in limits):
            raise ValueError('One or more client fields exceed their allowed length.')
        if email and (not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', email) or len(email) > 254):
            raise ValueError('Enter a valid email address or leave it blank.')
        now = datetime.now(timezone.utc).isoformat(timespec='seconds')
        with self.atomic():
            if client_id is None:
                cursor = self.db.execute('''INSERT INTO clients
                    (name,social_media,telegram_id,email,phone,created_at,updated_at)
                    VALUES (?,?,?,?,?,?,?)''', (name, social_media, telegram_id, email, phone, now, now))
                client_id = cursor.lastrowid
            else:
                if self.db.execute('SELECT 1 FROM clients WHERE id=?', (client_id,)).fetchone() is None:
                    raise ValueError('Select a client.')
                self.db.execute('''UPDATE clients SET name=?,social_media=?,telegram_id=?,email=?,phone=?,updated_at=?
                    WHERE id=?''', (name, social_media, telegram_id, email, phone, now, client_id))
        return client_id

    def delete_client(self, client_id):
        with self.atomic():
            row = self.db.execute('SELECT * FROM clients WHERE id=?', (client_id,)).fetchone()
            if row is None:
                raise ValueError('Select a client.')
            self.db.execute('DELETE FROM clients WHERE id=?', (client_id,))
            return dict(row)

    def rate_quote(self):
        return cached_quote(self.setting('parallel_rate'))

    def estimated_dzd_total(self):
        quote = self.rate_quote()
        if quote is None:
            return None
        return sum(a['balance'] if a['currency'] == 'DZD' else quote.convert(a['balance'])
                   for a in self.accounts() if a['currency'] == 'DZD' or a['name'] in CONVERTED_PLATFORMS)

    def product(self, product_id):
        row = self.db.execute('SELECT * FROM products WHERE id=?', (product_id,)).fetchone()
        if not row:
            raise ValueError('Select a product.')
        return row

    def save_product(self, name, category, price, cost, stock='0', product_id=None, currency='USD',
                     information=None, purchase_instructions=None):
        if currency not in ('USD', 'DZD'):
            raise ValueError('Choose USD or DZD.')
        name = name.strip()
        if not name:
            raise ValueError('Product name is required.')
        price, cost = money(price), money(cost)
        with self.atomic():
            item = self.product(product_id) if product_id else None
            effective_currency = item['currency'] if item is not None else currency
            duplicate = self.db.execute('SELECT id FROM products WHERE name=? AND currency=? AND id!=?',
                                        (name, effective_currency, product_id or 0)).fetchone()
            if duplicate is not None:
                raise ValueError('A product with this name and currency already exists. Edit it from Inventory instead of adding it again.')
            if product_id:
                information = item['information'] if information is None else information.strip()
                purchase_instructions = (item['purchase_instructions'] if purchase_instructions is None
                                         else purchase_instructions.strip())
                self.db.execute('''UPDATE products SET name=?, category=?, price=?, cost=?,
                                information=?, purchase_instructions=? WHERE id=?''',
                                (name, category.strip(), price, cost, information, purchase_instructions, product_id))
            else:
                stock = 0 if normalize_number(stock) == '0' else quantity(stock)
                self.db.execute('''INSERT INTO products
                                (name,category,price,cost,stock,currency,information,purchase_instructions)
                                VALUES (?,?,?,?,?,?,?,?)''',
                                (name, category.strip(), price, cost, stock, currency,
                                 (information or '').strip(), (purchase_instructions or '').strip()))

    def delete_product(self, product_id):
        """Remove a product only when no transaction depends on its identity."""
        with self.atomic():
            item = self.product(product_id)
            if self.db.execute('SELECT 1 FROM transactions WHERE product_id=? LIMIT 1',
                               (product_id,)).fetchone():
                raise ValueError('Products with transaction history cannot be removed.')
            self.db.execute('DELETE FROM products WHERE id=?', (product_id,))
            return dict(item)

    def record_direct_supplier_sale(self, *, order_identity, supplier_order_id, product_name,
                                    quantity, unit_cost, unit_price, account_id, payment_reference,
                                    payment_confirmed, delivery_ready, fee='0'):
        """Record a confirmed QuickDigi sale once, without adding owned stock."""
        if (not isinstance(order_identity, str) or not order_identity or len(order_identity) > 200
                or not isinstance(supplier_order_id, str) or not supplier_order_id or len(supplier_order_id) > 200
                or not isinstance(product_name, str) or not product_name.strip() or len(product_name) > 200
                or type(quantity) is not int or not 1 <= quantity <= 100
                or type(account_id) is not int or account_id <= 0
                or not isinstance(payment_reference, str) or not payment_reference.strip()
                or len(payment_reference.strip()) > 200
                or payment_confirmed is not True or delivery_ready is not True):
            raise ValueError('Confirm customer payment and supplier delivery before recording the sale.')
        unit_cost, unit_price, fee = money(unit_cost), money(unit_price), money(fee)
        if unit_price - unit_cost < 400:
            raise ValueError('Supplier resale margin must be at least $4 per unit.')
        revenue, cogs = quantity * unit_price, quantity * unit_cost
        if fee > revenue:
            raise ValueError('Fee cannot exceed the sale total.')
        key = 'quickdigi_sale:' + hashlib.sha256(supplier_order_id.encode('utf-8')).hexdigest()
        with self.atomic():
            if self.db.execute('SELECT 1 FROM settings WHERE key=?', (key,)).fetchone():
                raise ValueError('A sale has already been recorded for this supplier order.')
            account = self.db.execute('SELECT currency,active FROM accounts WHERE id=?',
                                      (account_id,)).fetchone()
            if account is None or account['currency'] != 'USD' or not account['active']:
                raise ValueError('Select an active USD receiving account.')
            self._balance(account_id, revenue - fee)
            note = (f"QuickDigi sale {supplier_order_id} · {product_name.strip()} · payment "
                    f"{payment_reference.strip()}")
            transaction_id = self._record('Sale', account_id, revenue, note,
                                          units=quantity, cost=cogs, fee=fee)
            self.db.execute('INSERT INTO settings(key,value) VALUES (?,?)', (key, str(transaction_id)))
        return transaction_id

    def has_direct_supplier_sale(self, supplier_order_id):
        if not isinstance(supplier_order_id, str) or not supplier_order_id or len(supplier_order_id) > 200:
            return False
        key = 'quickdigi_sale:' + hashlib.sha256(supplier_order_id.encode('utf-8')).hexdigest()
        return self.db.execute('SELECT 1 FROM settings WHERE key=?', (key,)).fetchone() is not None

    def _balance(self, account, delta):
        row = self.db.execute('SELECT balance,active FROM accounts WHERE id=?', (account,)).fetchone()
        if row is None:
            raise ValueError('Select an account.')
        if not row['active']:
            raise ValueError('This account is archived. Choose an active account.')
        if row[0] + delta < 0:
            raise ValueError('This account has insufficient funds.')
        self.db.execute('UPDATE accounts SET balance=balance+? WHERE id=?', (delta, account))

    def import_products(self, products):
        """Import a validated preview atomically; never overwrite existing products."""
        prepared = []
        for product in products:
            if not product.name.strip():
                raise ValueError('Product name is required.')
            if product.currency not in ('USD', 'DZD'):
                raise ValueError('Choose USD or DZD.')
            cost = money(Decimal(product.cost) / 100)
            price = money(Decimal(product.price) / 100)
            stock = 0 if product.stock == 0 else quantity(product.stock)
            prepared.append((product.name.strip(), product.category.strip(), price, cost,
                stock, product.currency, product.information.strip(), product.purchase_instructions.strip()))
        imported = skipped = 0
        with self.atomic():
            seen = {(p['name'].casefold(), p['currency']) for p in self.products()}
            for record in prepared:
                key = (record[0].casefold(), record[5])
                if key in seen:
                    skipped += 1
                    continue
                self.db.execute('''INSERT INTO products
                    (name,category,price,cost,stock,currency,information,purchase_instructions)
                    VALUES (?,?,?,?,?,?,?,?)''', record)
                seen.add(key)
                imported += 1
        return imported, skipped

    def _record(self, kind, account, amount, note='', product=None, units=0, cost=0, fee=0):
        return self.db.execute('''INSERT INTO transactions
            (created,kind,account_id,product_id,quantity,amount,cost,fee,note)
            VALUES (?,?,?,?,?,?,?,?,?)''',
            (datetime.now(timezone.utc).isoformat(timespec='seconds'), kind, account,
             product, units, amount, cost, fee, note.strip())).lastrowid

    def sale(self, product, units, price, account, fee='0', note=''):
        units, price, fee = quantity(units), money(price), money(fee)
        if fee > units * price:
            raise ValueError('Fee cannot exceed the sale total.')
        with self.atomic():
            item = self.product(product)
            if item['stock'] < units:
                raise ValueError('Not enough stock for this sale.')
            self._same_currency(item, account)
            self._balance(account, units * price - fee)
            self.db.execute('UPDATE products SET stock=stock-? WHERE id=?', (units, product))
            self._record('Sale', account, units * price, note, product, units, units * item['cost'], fee)

    def expense(self, account, amount, note):
        amount = money(amount)
        if not amount or not note.strip():
            raise ValueError('Enter a positive amount and an expense description.')
        with self.atomic():
            self._balance(account, -amount)
            self._record('Expense', account, -amount, note)

    def adjust_balance(self, account, target, note):
        target = money(target)
        if not note.strip():
            raise ValueError('Explain the balance adjustment.')
        with self.atomic():
            row = self.db.execute('SELECT balance FROM accounts WHERE id=?', (account,)).fetchone()
            if row is None:
                raise ValueError('Select an account.')
            delta = target - row[0]
            self._balance(account, delta)
            self._record('Adjustment', account, delta, note)

    def transfer(self, source, destination, amount, fee='0', received=None):
        amount, fee = money(amount), money(fee)
        if source == destination or amount == 0:
            raise ValueError('Choose different accounts and a positive amount.')
        with self.atomic():
            src = self.db.execute('SELECT currency FROM accounts WHERE id=?', (source,)).fetchone()
            dst = self.db.execute('SELECT currency FROM accounts WHERE id=?', (destination,)).fetchone()
            if src is None or dst is None:
                raise ValueError('Select valid accounts.')
            incoming = amount
            if src[0] != dst[0]:
                if received is None:
                    raise ValueError('Enter the actual amount received for currency conversion.')
                incoming = money(received)
                if incoming == 0:
                    raise ValueError('Received amount must be positive.')
            self._balance(source, -amount - fee)
            self._balance(destination, incoming)
            self._record('Transfer out', source, -amount, f'To account #{destination}', fee=fee)
            self._record('Transfer in', destination, incoming, f'From account #{source}')

    def restock(self, product, units, unit_cost, account):
        units, unit_cost = quantity(units), money(unit_cost)
        with self.atomic():
            self._restock_record(product, units, unit_cost, account)

    def _restock_record(self, product, units, unit_cost, account, note=''):
        """Trusted callers must validate integer amounts and own a write transaction."""
        item = self.product(product)
        self._same_currency(item, account)
        total = units * unit_cost
        self._balance(account, -total)
        count = item['stock'] + units
        cost = (item['cost'] * item['stock'] + total + count // 2) // count
        self.db.execute('UPDATE products SET stock=?, cost=? WHERE id=?', (count, cost, product))
        return self._record('Stock purchase', account, -total, note, product, units, total)

    def _same_currency(self, item, account):
        row = self.db.execute('SELECT currency FROM accounts WHERE id=?', (account,)).fetchone()
        if row is None or row[0] != item['currency']:
            raise ValueError('Product and account currencies must match.')

    def transactions(self):
        return self.rows('''SELECT t.*, a.name AS account, a.currency AS currency, p.name AS product FROM transactions t
            LEFT JOIN accounts a ON a.id=t.account_id LEFT JOIN products p ON p.id=t.product_id
            ORDER BY t.id DESC''')

    def summary(self, currency='USD'):
        tx = [t for t in self.transactions() if t['currency'] == currency]
        return dict(balance=sum(a['balance'] for a in self.accounts() if a['currency'] == currency),
                    **transaction_metrics(tx),
                    inventory=sum(p['stock'] * p['cost'] for p in self.products() if p['currency'] == currency))

    def report(self):
        products = [[p['id'], p['name'], p['category'], p['currency'], p['price']/100,
                     p['cost']/100, p['stock'], p['information'], p['purchase_instructions']]
                    for p in self.products()]
        transactions = [[t['id'], t['created'], t['kind'], t['account'], t['currency'],
                         t['product'] or '', t['quantity'], t['amount']/100,
                         t['cost']/100, t['fee']/100, t['note']]
                        for t in reversed(self.transactions())]
        notes = [[n['id'], n['title'], n['body'], n['created_at'], n['updated_at']]
                 for n in self.notes()]
        clients = [[c['id'], c['name'], c['social_media'], c['telegram_id'], c['email'], c['phone'],
                    c['created_at'], c['updated_at']] for c in self.clients()]
        overview = [['Metric', 'USD', 'DZD']]
        usd, dzd = self.summary('USD'), self.summary('DZD')
        overview += [[k, usd[k] if k == 'units' else usd[k]/100,
                      dzd[k] if k == 'units' else dzd[k]/100] for k in usd]
        quote = self.rate_quote()
        account_rows = []
        for account in self.accounts(include_archived=True):
            converted = account['currency'] == 'USD' and account['name'] in CONVERTED_PLATFORMS
            estimate = (quote.convert(account['balance']) / 100 if converted and quote else
                        account['balance'] / 100 if account['currency'] == 'DZD' else '')
            account_rows.append([account['name'], account['currency'], account['balance']/100, estimate,
                str(quote.rate) if converted and quote else '',
                quote.updated_at.isoformat() if converted and quote else '',
                ('Stale' if quote.stale() else 'Current') if converted and quote else '',
                SOURCE if converted and quote else '', RATE_URL if converted and quote else '',
                'Active' if account['active'] else 'Archived'])
        return {
            'Overview': overview,
            'Inventory': [['ID', 'Product', 'Category', 'Currency', 'Price', 'Unit cost', 'Stock',
                           'Product information', 'How to purchase'], *products],
            'Accounts': [['Account', 'Currency', 'Balance', 'Estimated DZD', 'DZD per USD (USDT proxy)',
                          'Source updated UTC', 'Quote status', 'Rate source', 'Rate URL', 'Account status'], *account_rows],
            'Transactions': [['ID', 'UTC date', 'Type', 'Account', 'Currency', 'Product',
                              'Quantity', 'Amount', 'Cost', 'Fee', 'Note'], *transactions],
            'Clients': [['ID', 'Name', 'Social media', 'Telegram ID', 'Email', 'Phone',
                         'Created UTC', 'Updated UTC'], *clients],
            'Notes': [['ID', 'Title', 'Note', 'Created UTC', 'Updated UTC'], *notes],
        }

    def backup(self, destination):
        if Path(destination).resolve() == Path(self.path).resolve():
            raise ValueError('Choose a different file from the active database.')
        target = sqlite3.connect(destination)
        try:
            self.db.backup(target)
        finally:
            target.close()

    def export_sql(self, destination):
        from .sql_backup import export_sql
        return export_sql(self, destination)

    def inspect_sql(self, source):
        from .sql_backup import inspect_sql
        return inspect_sql(source)

    def import_sql(self, source, expected_digest=None):
        from .sql_backup import import_sql
        return import_sql(self, source, expected_digest)

    def close(self):
        self.db.close()
