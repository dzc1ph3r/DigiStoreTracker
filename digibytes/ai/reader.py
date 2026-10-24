"""Bounded read-only ledger access. No Store construction, migrations or secrets."""

from contextlib import contextmanager
from pathlib import Path
import sqlite3
import time

from .schemas import CopilotError


READ_COLUMNS = {
    'products': frozenset(('id', 'name', 'category', 'currency', 'price', 'cost', 'stock', 'low_stock', 'information', 'purchase_instructions')),
    'accounts': frozenset(('id', 'name', 'currency', 'balance', 'active')),
    'transactions': frozenset(('id', 'created', 'kind', 'account_id', 'product_id', 'quantity', 'amount', 'cost', 'fee')),
    'settings': frozenset(('key', 'value')),
    'sqlite_master': frozenset(('name', 'type')),
}


def authorize(action, table, column, database, trigger):
    if action == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ:
        return (sqlite3.SQLITE_OK if database == 'main' and table in READ_COLUMNS
                and (column in READ_COLUMNS[table] or column == '') else sqlite3.SQLITE_DENY)
    if action == sqlite3.SQLITE_FUNCTION:
        return sqlite3.SQLITE_OK if (column or '').lower() in ('count', 'julianday') else sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_TRANSACTION and table in ('BEGIN', 'COMMIT', 'ROLLBACK'):
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


class ReadSnapshot:
    def __init__(self, connection, deadline):
        self._connection, self.deadline = connection, deadline

    def rows(self, sql, parameters=(), *, max_rows=10_000):
        """For trusted, fixed application queries only; never exposed as a tool."""
        if time.monotonic() > self.deadline:
            raise CopilotError('query_limit', 'Analysis time limit reached. Use a smaller date window.')
        rows = self._connection.execute(sql, parameters).fetchmany(max_rows + 1)
        if len(rows) > max_rows:
            raise CopilotError('query_limit', 'Too many records for one analysis. Narrow the requested window.')
        return [dict(row) for row in rows]

    def transactions(self, currency, start, end):
        invalid = self.rows('''SELECT count(*) AS invalid FROM transactions t
            JOIN accounts a ON a.id=t.account_id WHERE a.currency=? AND julianday(t.created) IS NULL''', (currency,))[0]['invalid']
        if invalid:
            raise CopilotError('invalid_ledger_data', 'Transactions contain invalid timestamps. Review ledger dates before analysis.')
        rows = self.rows('''SELECT t.id,t.kind,t.product_id,t.quantity,t.amount,t.cost,t.fee
            FROM transactions t JOIN accounts a ON a.id=t.account_id
            WHERE a.currency=? AND julianday(t.created)>=julianday(?) AND julianday(t.created)<julianday(?)
            ORDER BY t.id''', (currency, start, end), max_rows=50_000)
        kinds = ('Sale', 'Expense', 'Stock purchase', 'Adjustment', 'Transfer out', 'Transfer in')
        for row in rows:
            if (row['kind'] not in kinds or any(type(row[k]) is not int for k in ('id', 'quantity', 'amount', 'cost', 'fee'))
                    or row['quantity'] < 0 or row['cost'] < 0 or row['fee'] < 0
                    or (row['kind'] == 'Sale' and (row['quantity'] < 1 or row['amount'] < 0))):
                raise CopilotError('invalid_ledger_data', 'Transactions contain unsupported values. Review the ledger before analysis.')
        return rows

    def products(self, currency):
        rows = self.rows('''SELECT id,name,category,currency,price,cost,stock,low_stock
            FROM products WHERE currency=? ORDER BY id''', (currency,))
        for row in rows:
            if any(type(row[k]) is not int or row[k] < 0 for k in ('id', 'price', 'cost', 'stock', 'low_stock')):
                raise CopilotError('invalid_ledger_data', 'Inventory contains unsupported values. Review the ledger before analysis.')
        return rows

    def product(self, product_id):
        rows = self.rows('SELECT id,name,currency,price,cost FROM products WHERE id=?', (product_id,))
        if not rows:
            raise CopilotError('product_not_found', 'The product does not exist in this ledger.')
        row = rows[0]
        if row['currency'] not in ('USD', 'DZD') or any(type(row[k]) is not int or row[k] < 0 for k in ('price', 'cost')):
            raise CopilotError('invalid_ledger_data', 'The product has unsupported pricing values.')
        return row

    def inventory_product(self, product_id):
        rows = self.rows('''SELECT id,name,category,currency,price,cost,stock,low_stock,information,purchase_instructions
            FROM products WHERE id=?''', (product_id,))
        if not rows:
            raise CopilotError('product_not_found', 'The product does not exist in this ledger.')
        row = rows[0]
        if (row['currency'] not in ('USD', 'DZD') or
                any(type(row[key]) is not int or row[key] < 0 for key in ('price', 'cost', 'stock', 'low_stock'))):
            raise CopilotError('invalid_ledger_data', 'The product has unsupported inventory values.')
        return row

    def product_has_transactions(self, product_id):
        return bool(self.rows('SELECT id FROM transactions WHERE product_id=? LIMIT 1', (product_id,)))

    def sale_product(self, product_id):
        rows = self.rows('SELECT id,name,currency,price,cost,stock FROM products WHERE id=?', (product_id,))
        if not rows:
            raise CopilotError('product_not_found', 'The product does not exist in this ledger.')
        row = rows[0]
        if row['currency'] not in ('USD', 'DZD') or any(type(row[k]) is not int or row[k] < 0
                for k in ('price', 'cost', 'stock')):
            raise CopilotError('invalid_ledger_data', 'The product has unsupported values.')
        return row

    def accounts(self, currency):
        rows = self.rows('SELECT id,name,currency,balance FROM accounts WHERE active=1 AND currency=? ORDER BY id', (currency,))
        if any(type(row['balance']) is not int or row['balance'] < 0 for row in rows):
            raise CopilotError('invalid_ledger_data', 'An account has an unsupported balance.')
        return rows

    def account(self, account_id):
        rows = self.rows('SELECT id,currency,balance,active FROM accounts WHERE id=?', (account_id,))
        if not rows:
            raise CopilotError('account_not_found', 'The account does not exist in this ledger.')
        row = rows[0]
        if row['currency'] not in ('USD', 'DZD') or type(row['balance']) is not int:
            raise CopilotError('invalid_ledger_data', 'The account has unsupported values.')
        return row

    def rate(self):
        rows = self.rows("SELECT value FROM settings WHERE key='parallel_rate'")
        return rows[0]['value'] if rows else ''


class LedgerReader:
    def __init__(self, path):
        self.path = Path(path).expanduser().resolve()

    def validate(self):
        """Check the ledger and required columns before sending a model prompt."""
        with self.snapshot() as db:
            for table in ('products', 'accounts', 'transactions', 'settings'):
                columns = ','.join(sorted(READ_COLUMNS[table]))
                db.rows(f'SELECT {columns} FROM {table} LIMIT 0')

    @contextmanager
    def snapshot(self):
        connection = None
        try:
            if not self.path.is_file():
                raise CopilotError('ledger_not_found', 'Ledger file not found. Omit --database to use the standard app ledger, or select the actual file shown in DigiBytes Settings. /path/to/store.sqlite3 is only an example placeholder.')
            connection = sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True, timeout=1)
            connection.row_factory = sqlite3.Row
            connection.execute('PRAGMA query_only=ON')
            connection.execute('PRAGMA trusted_schema=OFF')
            connection.enable_load_extension(False)
            connection.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1024 * 1024)
            deadline = time.monotonic() + 2
            connection.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
            connection.set_authorizer(authorize)
            connection.execute('BEGIN')
            reader = ReadSnapshot(connection, deadline)
            tables = reader.rows("SELECT name,type FROM sqlite_master WHERE name IN ('products','accounts','transactions','settings')")
            if len(tables) != 4 or any(row['type'] != 'table' for row in tables):
                raise CopilotError('invalid_ledger', 'Use an existing DigiBytes ledger with the supported schema.')
            yield reader
        except sqlite3.Error:
            raise CopilotError('ledger_unavailable', 'Cannot read the ledger safely. Check access, schema, and query limits.') from None
        finally:
            if connection is not None:
                connection.close()
