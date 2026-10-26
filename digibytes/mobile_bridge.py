"""JSON interface used by the Android UI; all accounting stays in Store."""

import csv
import asyncio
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


_MOBILE_AI = {'conversation': None, 'api_key': ''}
# Direct requests to ollama.com/v1 use the cloud API model ID (without the
# local Ollama CLI's -cloud suffix).
MOBILE_AI_MODEL = 'gemma4:31b'
MOBILE_AI_ENDPOINT = 'https://ollama.com/v1/chat/completions'
MOBILE_DATA_CATEGORIES = ('Overview', 'Inventory', 'Accounts', 'Transactions', 'Clients', 'Notes')
DEFAULT_MOBILE_DATA_CATEGORIES = ('Overview', 'Inventory', 'Accounts', 'Transactions', 'Notes')


def _ai_dispatch(root, action, data, api_key=''):
    """Process-local Copilot session; the API key arrives only from native storage."""
    if action == 'ai_reset':
        _MOBILE_AI.update(conversation=None, api_key='')
        return dict(reset=True)
    if action == 'ai_ask':
        from .ai import Copilot, Policy, ProviderMode
        from .ai.context import CloudConsent
        from .ai.conversation import Conversation
        from .ai.providers import CloudProvider
        question = data.get('question')
        if not isinstance(question, str) or not question.strip():
            raise ValueError('Enter a question for Copilot.')
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError('Add your Ollama Cloud API key to use Android Copilot.')
        _MOBILE_AI['api_key'] = api_key
        if _MOBILE_AI['conversation'] is None:
            policy = Policy(mode=ProviderMode.CLOUD_ONLY, cloud_sharing_enabled=True,
                allow_balances=True, allow_labels=True, allow_drafts=True, allow_supplier=False)
            copilot = Copilot(root / 'store.sqlite3', policy=policy)
            provider = CloudProvider(MOBILE_AI_MODEL, MOBILE_AI_ENDPOINT,
                key=lambda: _MOBILE_AI['api_key'], ollama_openai_compat=True)
            guidance = ('Android Copilot has access only to the local analytics and action tools advertised '
                'in this request. Public prospect search, QuickDigi supplier operations, report publication, '
                'and money transfers are not available in this Android session. Never claim to perform them.')
            _MOBILE_AI['conversation'] = Conversation(copilot, (provider,),
                consent=CloudConsent(conversation=True, balances=True, drafts=True, labels=True),
                system_guidance=guidance)
        answer = asyncio.run(_MOBILE_AI['conversation'].ask(question, require_evidence=False,
            application_context='Android AI assistant'))
        return answer.to_dict()
    if action == 'ai_decide':
        from .ai.schemas import CopilotError
        conversation = _MOBILE_AI.get('conversation')
        if conversation is None:
            raise CopilotError('proposal_not_found', 'This AI proposal belongs to an earlier app session. Ask again for a fresh proposal.')
        kind = data.get('decision_type')
        identity, fingerprint, approve = data.get('proposal_id'), data.get('operation_fingerprint'), data.get('approve')
        if not isinstance(identity, str) or not isinstance(fingerprint, str) or type(approve) is not bool:
            raise CopilotError('invalid_approval', 'The proposal decision is incomplete.')
        book = conversation.copilot.proposals
        store = Store(root / 'store.sqlite3')
        try:
            if kind == 'price':
                from .ai_price_actions import decide_price
                outcome = decide_price(store, book, identity, fingerprint, approve=approve)
            elif kind == 'sale':
                from .ai_sale_actions import decide_sale
                outcome = decide_sale(store, book, identity, fingerprint, approve=approve)
            elif kind == 'expense':
                from .ai_expense_actions import decide_expense
                outcome = decide_expense(store, book, identity, fingerprint, approve=approve)
            elif kind == 'product':
                from .ai_product_actions import decide_product
                outcome = decide_product(store, book, identity, fingerprint, approve=approve)
            else:
                raise CopilotError('invalid_approval', 'This action is not available in Android Copilot.')
            return dict(outcome=outcome['outcome'], audit=outcome)
        finally:
            store.close()
    raise ValueError('Unsupported AI command.')


def private_path(root, value):
    path = Path(value).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError('Choose a file from the app picker.')
    return path


def snapshot(store):
    quote = store.rate_quote()
    accounts = store.accounts()
    usd_balance_total = sum(account['balance'] for account in accounts if account['currency'] == 'USD')
    for account in accounts:
        account['estimated_dzd'] = (account['balance'] if account['currency'] == 'DZD' else
            quote.convert(account['balance']) if quote and account['name'] in CONVERTED_PLATFORMS else None)
    try:
        exchange_snapshots = {key: json.loads(store.setting(key, '')) for key in
                              ('binance_spot_snapshot', 'bybit_unified_snapshot') if store.setting(key, '')}
    except (TypeError, ValueError):
        exchange_snapshots = {}
    try:
        selected_categories = json.loads(store.setting('data_categories', ''))
        if not isinstance(selected_categories, list):
            selected_categories = list(DEFAULT_MOBILE_DATA_CATEGORIES)
    except (TypeError, ValueError):
        selected_categories = list(DEFAULT_MOBILE_DATA_CATEGORIES)
    try:
        notifications = json.loads(store.setting('app_notifications', '[]'))
        if not isinstance(notifications, list):
            notifications = []
        notifications = [item for item in notifications[-100:]
                         if isinstance(item, dict) and isinstance(item.get('text'), str)]
    except (TypeError, ValueError):
        notifications = []
    return dict(products=store.products(), clients=store.clients(), notes=store.notes(), accounts=accounts,
        transactions=store.transactions(), notifications=notifications, exchange_snapshots=exchange_snapshots,
        data_categories=selected_categories,
        auto_sync=store.setting('auto_sync', '0') == '1',
        summary={c: store.summary(c) for c in ('USD', 'DZD')},
        currency=store.setting('currency', 'USD'), language=store.setting('language', 'en'),
        last_sync=store.setting('last_sync'), google_reauth_required=store.setting('google_reauth_required') == '1',
        rate=json.loads(quote.to_json()) | {'stale': quote.stale()} if quote else None,
        estimated_dzd_total=store.estimated_dzd_total(),
        usd_total_estimated_dzd=quote.convert(usd_balance_total) if quote else None,
        translations=AR)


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
    elif action == 'save_note':
        store.save_note(data.get('title', ''), data.get('body', ''), data.get('id'))
    elif action == 'delete_note':
        store.delete_note(data['id'])
    elif action == 'save_data_categories':
        values = data.get('categories')
        if not isinstance(values, list) or any(value not in MOBILE_DATA_CATEGORIES for value in values):
            raise ValueError('Select valid data categories.')
        selected = [value for value in MOBILE_DATA_CATEGORIES if value in values]
        store.set_setting('data_categories', json.dumps(selected, separators=(',', ':')))
    elif action == 'save_notifications':
        values = data.get('notifications')
        if not isinstance(values, list) or len(values) > 100:
            raise ValueError('Invalid notification history.')
        clean = []
        for item in values:
            if not isinstance(item, dict) or not isinstance(item.get('text'), str):
                raise ValueError('Invalid notification history.')
            clean.append({'text': item['text'][:2000], 'detail': str(item.get('detail', ''))[:4000],
                          'error': bool(item.get('error')), 'created_at': str(item.get('created_at', ''))[:64],
                          'read': bool(item.get('read'))})
        store.set_setting('app_notifications', json.dumps(clean, ensure_ascii=False, separators=(',', ':')))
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
        if (key, value) not in {('language','en'), ('language','ar'), ('currency','USD'), ('currency','DZD'),
                                ('auto_sync','0'), ('auto_sync','1')}:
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
    elif action == 'exchange_balance':
        exchange = data.get('exchange')
        credentials = data.get('_credentials')
        if exchange not in ('binance', 'bybit') or not isinstance(credentials, dict):
            raise ValueError('Connect a read-only exchange key first.')
        key, secret = credentials.get('api_key'), credentials.get('api_secret')
        if not isinstance(key, str) or not isinstance(secret, str):
            raise ValueError('Invalid exchange credentials.')
        if exchange == 'binance':
            from .binance_client import BinanceClient
            result = BinanceClient().spot_balances(key, secret)
            store.set_setting('binance_spot_snapshot', json.dumps(result, separators=(',', ':')))
        else:
            from .bybit_client import BybitClient
            result = BybitClient().combined_balance(key, secret)
            store.set_setting('bybit_unified_snapshot', json.dumps(result, separators=(',', ':')))
        return result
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
                selected = selected_categories(store)
                for name, rows in store.report().items():
                    if name not in selected:
                        continue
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
        categories = data.get('categories', selected_categories(store))
        if not isinstance(categories, list) or any(name not in MOBILE_DATA_CATEGORIES for name in categories):
            raise ValueError('Select valid data categories.')
        report = {name: rows for name, rows in store.report().items() if name in categories}
        if not report:
            raise ValueError('Select at least one data category to sync.')
        sheet = google.publish(report, store.setting('spreadsheet_id'),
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


def selected_categories(store):
    raw = store.setting('data_categories', '')
    if not raw:
        return list(DEFAULT_MOBILE_DATA_CATEGORIES)
    try:
        values = json.loads(raw)
    except (TypeError, ValueError):
        return list(DEFAULT_MOBILE_DATA_CATEGORIES)
    if not isinstance(values, list):
        return list(DEFAULT_MOBILE_DATA_CATEGORIES)
    return [category for category in MOBILE_DATA_CATEGORIES if category in values]


def dispatch(directory, request, ai_api_key='', exchange_credentials_json=''):
    store = None
    try:
        root = Path(directory).resolve()
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        payload = json.loads(request)
        action = payload['action']
        if isinstance(action, str) and action.startswith('ai_'):
            data = _ai_dispatch(root, action, payload.get('data', {}), ai_api_key)
            return json.dumps({'ok': True, 'data': data}, ensure_ascii=False)
        store = Store(root / 'store.sqlite3')
        values = payload.get('data', {})
        if action == 'exchange_balance':
            credentials = json.loads(exchange_credentials_json) if exchange_credentials_json else None
            if not isinstance(credentials, dict):
                raise ValueError('Connect a read-only exchange key first.')
            values = dict(values, _credentials=credentials)
        return json.dumps({'ok': True, 'data': execute(store, root, action, values)}, ensure_ascii=False)
    except (ValueError, OSError, sqlite3.Error, KeyError, TypeError) as exc:
        result = {'ok': False, 'error': str(exc)}
        if isinstance(exc, CsvImportError):
            result.update(errorKey=exc.key, errorValues=exc.values)
        return json.dumps(result, ensure_ascii=False)
    finally:
        if store:
            store.close()
