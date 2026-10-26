"""Portable SQL backups validated off-database before an atomic restore."""

from dataclasses import dataclass
from datetime import datetime
import hashlib
import os
from pathlib import Path
import sqlite3
import tempfile
import time


HEADER = '-- DigiBytes SQL backup v1\n'
LEGACY_TABLES = ('settings', 'accounts', 'products', 'transactions')
CLIENT_TABLES = (*LEGACY_TABLES, 'clients')
TABLES = (*CLIENT_TABLES, 'notes')
COPY_ORDER = ('accounts', 'products', 'transactions', 'clients', 'notes', 'settings')
MAX_BYTES = 50 * 1024 * 1024
MAX_SECONDS = 15


@dataclass(frozen=True)
class SqlPreview:
    digest: str
    products: int
    accounts: int
    archived_accounts: int
    transactions: int
    clients: int = 0
    notes: int = 0


def different_file(database, destination):
    if database == ':memory:':
        return
    target, active = Path(destination), Path(database)
    if target.resolve() == active.resolve() or (target.exists() and active.exists() and target.samefile(active)):
        raise ValueError('Choose a different file from the active database.')


def export_sql(store, destination):
    different_file(store.path, destination)
    target = Path(destination)
    snapshot = sqlite3.connect(':memory:')
    temporary = None
    try:
        store.db.backup(snapshot)
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', newline='\n',
                dir=target.parent, prefix='.digibytes-', suffix='.sql.tmp', delete=False) as output:
            temporary = Path(output.name)
            output.write(HEADER)
            output.write('-- Store records and preferences. Google sign-in credentials are stored separately.\n')
            for statement in snapshot.iterdump():
                output.write(statement + '\n')
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(target)
    finally:
        snapshot.close()
        if temporary:
            temporary.unlink(missing_ok=True)


def read_sql(path):
    with Path(path).open('rb') as source:
        data = source.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError('SQL backups must be 50 MB or smaller.')
    try:
        text = data.decode('utf-8-sig')
    except UnicodeDecodeError:
        raise ValueError('The SQL backup must use UTF-8 encoding.') from None
    if not text.startswith(HEADER):
        raise ValueError('Choose a SQL backup exported by DigiBytes.')
    return text, hashlib.sha256(data).hexdigest()


def authorize(action, first, second, database, context):
    if database not in (None, 'main') or context is not None:
        return sqlite3.SQLITE_DENY
    if action in (sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_SELECT):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_CREATE_TABLE and first in TABLES:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_CREATE_INDEX and first.startswith('sqlite_autoindex_') and second in TABLES:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_INSERT and first in (*TABLES, 'sqlite_master'):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ and first in (*TABLES, 'sqlite_master'):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_UPDATE and first == 'sqlite_master':
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def validate_values(db):
    """Reject values SQLite's flexible affinities would otherwise accept."""
    integer_fields = {
        'accounts': ('id', 'balance', 'active'),
        'products': ('id', 'price', 'cost', 'stock', 'low_stock'),
        'transactions': ('id', 'quantity', 'amount', 'cost', 'fee'),
        'notes': ('id',),
    }
    text_fields = {
        'settings': ('key', 'value'), 'accounts': ('name', 'currency'),
        'products': ('name', 'category', 'currency', 'information', 'purchase_instructions'),
        'transactions': ('created', 'kind', 'note'),
        'clients': ('name', 'social_media', 'telegram_id', 'email', 'phone', 'created_at', 'updated_at'),
        'notes': ('title', 'body', 'created_at', 'updated_at'),
    }
    integer_fields['clients'] = ('id',)
    for table, fields in integer_fields.items():
        condition = ' OR '.join(f'typeof("{field}") != \'integer\'' for field in fields)
        if db.execute(f'SELECT 1 FROM "{table}" WHERE {condition} LIMIT 1').fetchone():
            raise ValueError('The SQL backup contains invalid store records.')
    for table, fields in text_fields.items():
        condition = ' OR '.join(f'typeof("{field}") != \'text\'' for field in fields)
        if db.execute(f'SELECT 1 FROM "{table}" WHERE {condition} LIMIT 1').fetchone():
            raise ValueError('The SQL backup contains invalid store records.')
    checks = (
        "SELECT 1 FROM accounts WHERE id<=0 OR balance<0 OR active NOT IN (0,1) OR currency NOT IN ('USD','DZD') OR trim(name)='' LIMIT 1",
        "SELECT 1 FROM products WHERE id<=0 OR price<0 OR cost<0 OR stock<0 OR low_stock<0 OR currency NOT IN ('USD','DZD') OR trim(name)='' LIMIT 1",
        "SELECT 1 FROM transactions WHERE id<=0 OR quantity<0 OR cost<0 OR fee<0 OR kind NOT IN ('Sale','Expense','Stock purchase','Adjustment','Transfer out','Transfer in') LIMIT 1",
        "SELECT 1 FROM transactions WHERE (kind='Sale' AND (quantity=0 OR product_id IS NULL OR amount<fee)) OR (kind='Stock purchase' AND (quantity=0 OR product_id IS NULL OR amount>0)) OR (kind IN ('Expense','Transfer out') AND amount>0) OR (kind='Transfer in' AND amount<0) LIMIT 1",
        "SELECT 1 FROM clients WHERE id<=0 OR trim(name)='' OR length(name)>160 OR length(social_media)>500 OR length(telegram_id)>128 OR length(email)>254 OR length(phone)>64 LIMIT 1",
        "SELECT 1 FROM notes WHERE id<=0 OR trim(title)='' OR length(title)>200 OR length(body)>20000 LIMIT 1",
    )
    if any(db.execute(check).fetchone() for check in checks):
        raise ValueError('The SQL backup contains invalid store records.')
    if db.execute('PRAGMA foreign_key_check').fetchone():
        raise ValueError('The SQL backup contains broken account or product references.')
    expected = {('Binance', 'USD'), ('Bybit', 'USD'), ('PayPal', 'USD'), ('RedotPay', 'USD'), ('CCP', 'DZD')}
    accounts = {(r['name'], r['currency']) for r in db.execute('SELECT name,currency FROM accounts WHERE active=1')}
    if accounts != expected:
        raise ValueError('The SQL backup contains invalid active accounts.')
    settings = dict(db.execute('SELECT key,value FROM settings'))
    if settings.get('currency', 'USD') not in ('USD', 'DZD') or settings.get('language', 'en') not in ('en', 'ar'):
        raise ValueError('The SQL backup contains invalid preferences.')


def prepare_sql(text):
    from .store import Store

    staging = sqlite3.connect(':memory:')
    staging.row_factory = sqlite3.Row
    canonical = None
    deadline = time.monotonic() + MAX_SECONDS
    try:
        staging.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
        staging.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_BYTES)
        staging.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, MAX_BYTES)
        staging.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 64)
        staging.execute('PRAGMA max_page_count=32768')
        staging.execute('PRAGMA trusted_schema=OFF')
        staging.set_authorizer(authorize)
        staging.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        staging.executescript(text)
        staging.set_authorizer(None)
        staging.set_progress_handler(None, 0)
        if staging.in_transaction:
            raise ValueError('The SQL backup is incomplete.')
        tables = {row[0] for row in staging.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if tables not in (set(LEGACY_TABLES), set(CLIENT_TABLES), set(TABLES)):
            raise ValueError('The SQL backup does not contain a complete DigiBytes store.')
        canonical = Store(':memory:')
        with canonical.atomic():
            for table in ('transactions', 'products', 'accounts', 'clients', 'notes', 'settings'):
                canonical.db.execute(f'DELETE FROM "{table}"')
            for table in COPY_ORDER:
                if table not in tables:
                    continue
                columns = [r['name'] for r in canonical.db.execute(f'PRAGMA table_info("{table}")')]
                imported = {r['name'] for r in staging.execute(f'PRAGMA table_info("{table}")')}
                if set(columns) != imported:
                    raise ValueError('The SQL backup has an unsupported database structure.')
                names = ','.join(f'"{name}"' for name in columns)
                placeholders = ','.join('?' for _ in columns)
                # Only data is copied into the app's trusted schema, never imported schema or triggers.
                canonical.db.executemany(f'INSERT INTO "{table}" ({names}) VALUES ({placeholders})',
                                        staging.execute(f'SELECT {names} FROM "{table}"'))
        validate_values(canonical.db)
        return canonical
    except sqlite3.Error:
        if canonical:
            canonical.close()
        raise ValueError('The SQL backup is invalid or contains unsupported SQL commands.') from None
    except Exception:
        if canonical:
            canonical.close()
        raise
    finally:
        staging.close()


def preview_for(store, digest):
    return SqlPreview(digest, len(store.products()), len(store.accounts()), len(store.archived_accounts()),
                      store.db.execute('SELECT count(*) FROM transactions').fetchone()[0],
                      store.db.execute('SELECT count(*) FROM clients').fetchone()[0],
                      store.db.execute('SELECT count(*) FROM notes').fetchone()[0])


def inspect_sql(path):
    text, digest = read_sql(path)
    restored = prepare_sql(text)
    try:
        return preview_for(restored, digest)
    finally:
        restored.close()


def import_sql(store, path, expected_digest=None):
    different_file(store.path, path)
    text, digest = read_sql(path)
    if expected_digest is not None and digest != expected_digest:
        raise ValueError('The SQL file changed after the preview. Select it again.')
    restored = prepare_sql(text)
    try:
        preview = preview_for(restored, digest)
        with restored.db:
            for key, value in (('auto_sync', '0'), ('spreadsheet_id', ''), ('last_sync', ''), ('google_reauth_required', '1')):
                restored.db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)', (key, value))
        directory = (Path(store.path).resolve().parent if store.path != ':memory:' else Path(tempfile.gettempdir()) / 'digibytes') / 'backups'
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, backup_name = tempfile.mkstemp(prefix='before-sql-import-' + datetime.now().strftime('%Y%m%d-%H%M%S') + '-',
                                          suffix='.sqlite3', dir=directory)
        os.close(fd)
        backup = Path(backup_name)
        try:
            store.backup(backup)
        except Exception:
            backup.unlink(missing_ok=True)
            raise
        restored.db.backup(store.db)
        store.db.execute('PRAGMA foreign_keys=ON')
        return preview, backup
    finally:
        restored.close()
