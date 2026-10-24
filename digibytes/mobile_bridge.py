"""JSON interface used by the Android UI; all accounting stays in Store."""

import csv
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import zipfile

from .google_sync import GoogleSync
from .i18n import AR
from .product_csv import CsvImportError, read_products
from .rates import CONVERTED_PLATFORMS, fetch_rate
from .store import Store


def private_path(root, value):
    path = Path(value).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError('Choose a file from the app picker.')
    return path


def snapshot(store):
    quote = store.rate_quote()
    accounts = store.accounts()
    for account in accounts:
        account['estimated_dzd'] = (account['balance'] if account['currency'] == 'DZD' else
            quote.convert(account['balance']) if quote and account['name'] in CONVERTED_PLATFORMS else None)
    return dict(products=store.products(), clients=store.clients(), accounts=accounts, transactions=store.transactions(),
        summary={c: store.summary(c) for c in ('USD', 'DZD')},
        currency=store.setting('currency', 'USD'), language=store.setting('language', 'en'),
        last_sync=store.setting('last_sync'), google_reauth_required=store.setting('google_reauth_required') == '1',
        rate=json.loads(quote.to_json()) | {'stale': quote.stale()} if quote else None,
        estimated_dzd_total=store.estimated_dzd_total(), translations=AR)


def execute(store, root, action, data):
    if action == 'snapshot':
        return snapshot(store)
    if action == 'save_product':
        store.save_product(data['name'], data.get('category', ''), data['price'], data['cost'],
            data.get('stock', '0'), data.get('id'), data.get('currency', 'USD'),
            information=data.get('information', ''), purchase_instructions=data.get('purchase_instructions', ''))
    elif action == 'delete_product':
        store.delete_product(data['id'])
    elif action == 'save_client':
        store.save_client(data.get('name', ''), data.get('social_media', ''), data.get('telegram_id', ''),
            data.get('email', ''), data.get('phone', ''), data.get('id'))
    elif action == 'delete_client':
        store.delete_client(data['id'])
    elif action == 'record_supplier_sale':
        transaction_id = store.record_direct_supplier_sale(
            order_identity=data['order_identity'], supplier_order_id=data['supplier_order_id'],
            product_name=data['product_name'], quantity=data['quantity'],
            unit_cost=data['unit_cost'], unit_price=data['unit_price'],
            account_id=data['account_id'], payment_reference=data['payment_reference'],
            payment_confirmed=data.get('payment_confirmed'), delivery_ready=data.get('delivery_ready'),
            fee=data.get('fee', '0'))
        return dict(transaction_id=transaction_id)
    elif action == 'supplier_sale_status':
        return dict(recorded=store.has_direct_supplier_sale(data['supplier_order_id']))
    elif action == 'sale':
        store.sale(data['product'], data['quantity'], data['price'], data['account'], data.get('fee', '0'), data.get('note', ''))
    elif action == 'expense':
        store.expense(data['account'], data['amount'], data['note'])
    elif action == 'balance':
        store.adjust_balance(data['account'], data['amount'], data.get('note', 'Balance adjustment'))
    elif action == 'transfer':
        store.transfer(data['source'], data['destination'], data['amount'], data.get('fee', '0'), data.get('received'))
    elif action == 'restock':
        store.restock(data['product'], data['quantity'], data['cost'], data['account'])
    elif action == 'setting':
        key, value = data['key'], data['value']
        if (key, value) not in {('language','en'), ('language','ar'), ('currency','USD'), ('currency','DZD')}:
            raise ValueError('Choose a supported language or currency.')
        store.set_setting(key, value)
    elif action == 'refresh_rate':
        store.set_setting('parallel_rate', fetch_rate().to_json())
    elif action in ('preview_csv', 'import_csv'):
        path = private_path(root, data['path'])
        preview = read_products(path, data.get('currency', 'USD'))
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if action == 'preview_csv':
            return dict(rows=[asdict(row) for row in preview.rows], issues=[asdict(issue) for issue in preview.issues], digest=digest)
        if preview.issues:
            raise ValueError('Fix the CSV errors and reload before importing.')
        if data.get('digest') != digest:
            raise ValueError('The import file changed after preview. Select it again.')
        imported, skipped = store.import_products(preview.rows)
        return dict(imported=imported, skipped=skipped)
    elif action == 'inspect_sql':
        return asdict(store.inspect_sql(private_path(root, data['path'])))
    elif action == 'import_sql':
        preview, backup = store.import_sql(private_path(root, data['path']), data['digest'])
        return dict(preview=asdict(preview), recovery=str(backup))
    elif action == 'export_products_csv':
        directory = root / 'exports'
        directory.mkdir(exist_ok=True)
        path = directory / ('digibytes-products-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f') + '.csv')
        with path.open('w', newline='', encoding='utf-8-sig') as file:
            writer = csv.writer(file)
            writer.writerow(('product name', "supplier's price", 'reseller price',
                             'product description', 'purchase guide', 'currency', 'stock', 'category'))
            for item in store.products():
                values = (item['name'], f"{item['cost'] // 100}.{item['cost'] % 100:02d}",
                          f"{item['price'] // 100}.{item['price'] % 100:02d}",
                          item['information'], item['purchase_instructions'], item['currency'],
                          item['stock'], item['category'])
                writer.writerow(["'" + value if isinstance(value, str) and
                    value.lstrip().startswith(('=', '+', '-', '@')) else value for value in values])
        return dict(path=str(path))
    elif action in ('export_sql', 'export_csv'):
        directory = root / 'exports'
        directory.mkdir(exist_ok=True)
        stem = 'digibytes-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f')
        if action == 'export_sql':
            path = directory / (stem + '.sql')
            store.export_sql(path)
        else:
            import io
            path = directory / (stem + '.zip')
            with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
                for name, rows in store.report().items():
                    buffer = io.StringIO(newline='')
                    csv.writer(buffer).writerows([["'" + value if isinstance(value, str) and
                        value.lstrip().startswith(('=', '+', '-', '@')) else value for value in row] for row in rows])
                    archive.writestr(name.lower() + '.csv', buffer.getvalue().encode('utf-8-sig'))
        return dict(path=str(path))
    elif action == 'google_authorized':
        store.set_setting('google_reauth_required', '0')
        if data.get('new_account'):
            store.set_setting('spreadsheet_id', '')
            store.set_setting('last_sync', '')
    elif action == 'google_publish':
        token = data.get('access_token', '')
        if not token or store.setting('google_reauth_required') == '1':
            raise ValueError('Connect your Google account first.')
        # Android's native authorization SDK owns credentials. No desktop OAuth flow is used.
        google = GoogleSync(root, token_provider=lambda: token)
        sheet = google.publish(store.report(), store.setting('spreadsheet_id'),
                              created=lambda sheet_id: store.set_setting('spreadsheet_id', sheet_id))
        store.set_setting('spreadsheet_id', sheet)
        store.set_setting('last_sync', datetime.now(timezone.utc).isoformat(timespec='seconds'))
        return dict(url='https://docs.google.com/spreadsheets/d/' + sheet)
    elif action == 'open_sheet':
        sheet = store.setting('spreadsheet_id')
        if not sheet:
            raise ValueError('Connect Google and sync to create your spreadsheet.')
        return dict(url='https://docs.google.com/spreadsheets/d/' + sheet)
    else:
        raise ValueError('Unsupported mobile command.')
    return snapshot(store)


def dispatch(directory, request):
    store = None
    try:
        root = Path(directory).resolve()
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        payload = json.loads(request)
        store = Store(root / 'store.sqlite3')
        return json.dumps({'ok': True, 'data': execute(store, root, payload['action'], payload.get('data', {}))}, ensure_ascii=False)
    except (ValueError, OSError, sqlite3.Error, KeyError, TypeError) as exc:
        result = {'ok': False, 'error': str(exc)}
        if isinstance(exc, CsvImportError):
            result.update(errorKey=exc.key, errorValues=exc.values)
        return json.dumps(result, ensure_ascii=False)
    finally:
        if store:
            store.close()
