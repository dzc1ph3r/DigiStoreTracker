"""Private Telegram interface for the desktop DigiBytes Copilot.

Run this on the computer that stores DigiBytes' database; it polls Telegram and
uses the same local ledger. It is intentionally opt-in and ignores group chats.
"""

import argparse
import asyncio
import html
import json
import logging
import os
from pathlib import Path
import re
import secrets
import sys
import threading
import time
from decimal import Decimal
import urllib.error
import urllib.request

from .ai import Copilot, Policy, ProviderMode
from .ai.context import CloudConsent
from .ai.conversation import Conversation
from .ai.providers import OllamaProvider
from .ai.schemas import CopilotError
from .mobile_api import MobileAuthStore, auth_database_path
from .store import Store, data_directory

LOG = logging.getLogger('digibytes.telegram')
MAX_MESSAGE = 4000
USERNAME_RE = re.compile(r'^[A-Za-z0-9_]{1,32}$')
BUTTON_PROMPTS = {
    '📊 Sales summary': 'Summarize my {currency} sales this month.',
    '📦 Low stock': 'Which {currency} products need restocking?',
    '💰 Account balances': 'Show my USD and DZD account balances separately.',
    '➕ Record expense': 'Help me record an expense. Ask for any missing amount, currency, account, or description, then prepare a draft.',
    '🧾 Record sale': 'Help me record an inventory sale. Ask for any missing product, quantity, price, account, or payment confirmation, then prepare a draft.',
    '❔ Help': '/help',
    '👥 Manage access': '/users',
}
ARABIC_BUTTON_PROMPTS = {
    '📊 ملخص المبيعات': 'لخّص مبيعاتي بالدولار لهذا الشهر.',
    '📦 مخزون منخفض': 'ما هي منتجات الدولار التي تحتاج إلى إعادة تخزين؟',
    '💰 الأرصدة': 'اعرض أرصدتي بالدولار والدينار كلًّا على حدة.',
    '➕ تسجيل مصروف': 'ساعدني في تسجيل مصروف. اسألني عن المبلغ أو العملة أو الحساب أو الوصف الناقص، ثم جهّز مسودة للمراجعة.',
    '🧾 تسجيل بيع': 'ساعدني في تسجيل بيع مخزون. اسألني عن المنتج أو الكمية أو السعر أو الحساب أو تأكيد الدفع الناقص، ثم جهّز مسودة للمراجعة.',
    '❔ المساعدة': '/help',
    '👥 إدارة الوصول': '/users',
}


def reply_keyboard(language='en', *, admin=False):
    prompts = ARABIC_BUTTON_PROMPTS if language == 'ar' else BUTTON_PROMPTS
    labels = tuple(label for label in prompts if label != ('👥 Manage access' if language != 'ar' else '👥 إدارة الوصول'))
    keyboard = [list(labels[:2]), list(labels[2:4]), list(labels[4:])]
    if admin:
        keyboard.append(['👥 إدارة الوصول' if language == 'ar' else '👥 Manage access',
                         '🛍️ وضع البائع' if language == 'ar' else '🛍️ Reseller mode'])
    return {'keyboard': keyboard,
            'is_persistent': True, 'resize_keyboard': True,
            'input_field_placeholder': 'اسأل مساعد DigiBytes…' if language == 'ar' else 'Ask DigiBytes Copilot…'}


def reseller_keyboard(language='en', *, admin=False):
    if language == 'ar':
        buttons = [['🛍️ المنتجات', '💳 الإيداع'], ['💰 الرصيد المتاح', '🧩 أنواع المنتجات'],
                   ['🌐 اللغة', '📦 طلباتي'], ['🏠 القائمة الرئيسية', '❔ المساعدة']]
        if admin:
            buttons.append(['🔐 العودة إلى الإدارة'])
        placeholder = 'تصفّح المنتجات أو الرصيد'
    else:
        buttons = [['🛍️ Products', '💳 Deposit'], ['💰 Available balance', '🧩 Product types'],
                   ['🌐 Language', '📦 My orders'], ['🏠 Main menu', '❔ Help']]
        if admin:
            buttons.append(['🔐 Admin mode'])
        placeholder = 'Browse products or balance'
    return {'keyboard': buttons,
            'is_persistent': True, 'resize_keyboard': True,
            'input_field_placeholder': placeholder}


def _inline_markdown(text):
    """Render a small safe Markdown subset to Telegram HTML."""
    escaped = html.escape(text, quote=False)
    escaped = re.sub(r'\[([^\]\n]+)\]\((https?://[^)\s]+)\)',
        lambda match: '<a href="' + html.escape(html.unescape(match.group(2)), quote=True) + '">' +
                      match.group(1) + '</a>', escaped)
    escaped = re.sub(r'`([^`\n]+)`', r'<code>\1</code>', escaped)
    escaped = re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', escaped)
    escaped = re.sub(r'__(.+?)__', r'<b>\1</b>', escaped)
    escaped = re.sub(r'(?<!\*)\*([^*\n]+)\*(?!\*)', r'<i>\1</i>', escaped)
    escaped = re.sub(r'(?<!_)_([^_\n]+)_(?!_)', r'<i>\1</i>', escaped)
    lines = []
    for line in escaped.splitlines():
        heading = re.match(r'^#{1,6}\s+(.*)$', line)
        bullet = re.match(r'^\s*[-*+]\s+(.*)$', line)
        quote = re.match(r'^\s*&gt;\s?(.*)$', line)
        if heading:
            line = '<b>' + heading.group(1) + '</b>'
        elif bullet:
            line = '• ' + bullet.group(1)
        elif quote:
            line = '┃ ' + quote.group(1)
        lines.append(line)
    return '\n'.join(lines)


def markdown_to_telegram_html(text):
    """Convert Markdown replies without allowing model text to inject HTML."""
    blocks = re.split(r'```([^\n]*)\n([\s\S]*?)```', str(text))
    rendered = []
    index = 0
    while index < len(blocks):
        if index % 3 == 1:
            code = blocks[index + 1] if index + 1 < len(blocks) else ''
            rendered.append('<pre><code>' + html.escape(code, quote=False) + '</code></pre>')
            index += 3
        else:
            rendered.append(_inline_markdown(blocks[index]))
            index += 1
    return ''.join(rendered)


def _message_chunks(text):
    """Split formatted output at a safe size, closing generated tags per chunk."""
    def telegram_units(value):
        return len(value.encode('utf-16-le')) // 2

    pending = str(text)
    while pending:
        low, high, best = 1, min(len(pending), MAX_MESSAGE), 1
        while low <= high:
            middle = (low + high) // 2
            if telegram_units(markdown_to_telegram_html(pending[:middle])) <= MAX_MESSAGE - 100:
                best = middle
                low = middle + 1
            else:
                high = middle - 1
        # Prefer a nearby line boundary without risking an oversized entity.
        if best < len(pending):
            boundary = pending.rfind('\n', 0, best)
            if boundary > best // 2:
                best = boundary + 1
        yield markdown_to_telegram_html(pending[:best])
        pending = pending[best:]


class TelegramAPI:
    def __init__(self, token, *, timeout=35):
        if not isinstance(token, str) or len(token) > 512 or ':' not in token:
            raise ValueError('Set a valid bot token from @BotFather in DIGIBYTES_TELEGRAM_BOT_TOKEN.')
        self._url = 'https://api.telegram.org/bot' + token + '/'
        self.timeout = timeout

    def call(self, method, payload=None):
        started = time.monotonic()
        data = json.dumps(payload or {}).encode()
        request = urllib.request.Request(self._url + method, data=data,
            headers={'Content-Type': 'application/json'}, method='POST')
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                value = json.loads(response.read(1_000_000))
        except (OSError, ValueError, urllib.error.URLError):
            if method != 'getUpdates':
                LOG.warning('Telegram API %s failed after %.3fs', method, time.monotonic() - started)
            raise RuntimeError('Telegram API request failed; check connectivity and bot configuration.') from None
        finally:
            if method != 'getUpdates':
                LOG.info('Telegram API %s completed in %.3fs', method, time.monotonic() - started)
        if not isinstance(value, dict) or value.get('ok') is not True:
            raise RuntimeError('Telegram rejected the request; verify the bot token and polling state.')
        return value.get('result')

    def send(self, chat_id, text, *, keyboard=None, inline_keyboard=None):
        for index, part in enumerate(_message_chunks(str(text))):
            payload = {'chat_id': chat_id, 'text': part, 'parse_mode': 'HTML',
                       'disable_web_page_preview': True}
            if index == 0 and inline_keyboard is not None:
                payload['reply_markup'] = {'inline_keyboard': inline_keyboard}
            elif index == 0 and keyboard is not None:
                payload['reply_markup'] = keyboard
            self.call('sendMessage', payload)


class TelegramCopilot:
    def __init__(self, database, api, pairing_code, provider, *, allow_cloud):
        self.database = Path(database).resolve()
        self.mobile_auth = MobileAuthStore(auth_database_path(self.database))
        self.api = api
        self.pairing_code = pairing_code
        self.provider = provider
        self.allow_cloud = allow_cloud
        self.conversations = {}
        self.pending = {}
        self.busy = threading.Lock()
        self.stop_event = threading.Event()
        self.offset = 0
        self.last_reseller_poll = 0.0
        self.roles = {}
        self.catalog_cache = {}
        self.catalog_filters = {}
        self.product_tokens = {}

    def _paired_chat(self):
        store = Store(self.database)
        try:
            value = store.setting('ai_telegram_chat_id', '')
            return value if value.isdigit() else ''
        finally:
            store.close()

    def _allowed_chats(self):
        store = Store(self.database)
        try:
            try:
                values = json.loads(store.setting('ai_telegram_allowed_chats', '[]'))
            except (TypeError, ValueError):
                values = []
            return {str(value) for value in values if isinstance(value, (str, int)) and str(value).isdigit()}
        finally:
            store.close()

    def _is_authorized(self, chat_id):
        return bool(chat_id) and (str(chat_id) == self._paired_chat() or str(chat_id) in self._allowed_chats())

    def _role(self, chat_id):
        if str(chat_id) != self._paired_chat():
            return 'reseller'
        if str(chat_id) in self.roles:
            return self.roles[str(chat_id)]
        store = Store(self.database)
        try:
            value = store.setting('ai_telegram_role_' + str(chat_id), 'admin')
            return value if value in ('admin', 'reseller') else 'admin'
        finally:
            store.close()

    def _set_role(self, chat_id, role):
        if role not in ('admin', 'reseller') or str(chat_id) != self._paired_chat():
            return False
        self.roles[str(chat_id)] = role
        store = Store(self.database)
        try:
            store.set_setting('ai_telegram_role_' + str(chat_id), role)
        finally:
            store.close()
        return True

    def _save_allowed_chats(self, values):
        store = Store(self.database)
        try:
            store.set_setting('ai_telegram_allowed_chats', json.dumps(sorted(set(values)), separators=(',', ':')))
        finally:
            store.close()

    def _remember_username(self, chat_id, message):
        sender = message.get('from', {})
        username = sender.get('username') if isinstance(sender, dict) else None
        if not isinstance(username, str) or not USERNAME_RE.fullmatch(username):
            return
        store = Store(self.database)
        try:
            try:
                known = json.loads(store.setting('ai_telegram_usernames', '{}'))
            except (TypeError, ValueError):
                known = {}
            if not isinstance(known, dict):
                known = {}
            # Drop stale aliases when Telegram reports a renamed username.
            known = {name: identity for name, identity in known.items()
                     if str(identity) != str(chat_id)}
            known[username.casefold()] = str(chat_id)
            if len(known) > 500:
                known = dict(list(known.items())[-500:])
            store.set_setting('ai_telegram_usernames', json.dumps(known, separators=(',', ':')))
        finally:
            store.close()

    def _known_usernames(self):
        store = Store(self.database)
        try:
            try:
                known = json.loads(store.setting('ai_telegram_usernames', '{}'))
            except (TypeError, ValueError):
                known = {}
            if not isinstance(known, dict):
                return {}
            return {name: str(identity) for name, identity in known.items()
                    if isinstance(name, str) and str(identity).isdigit()}
        finally:
            store.close()

    def _resolve_user(self, value):
        value = value.strip()
        if value.startswith('@'):
            username = value[1:].casefold()
            if not USERNAME_RE.fullmatch(username):
                return '', 'Enter a valid @username.'
            known = self._known_usernames()
            if not str(known.get(username, '')).isdigit():
                return '', 'I have not seen @' + username + ' in a private chat yet. Ask them to open this bot and send /start, then try again.'
            return str(known[username]), ''
        if value.isdigit() and len(value) <= 16:
            return value, ''
        return '', 'Use a Telegram @username or numeric user ID.'

    def _username_label(self, identity):
        name = next((name for name, user_id in self._known_usernames().items()
                     if user_id == str(identity)), '')
        return '@' + name if name else str(identity)

    def _record_pairing_notice(self, event, chat_id):
        store = Store(self.database)
        try:
            notice = json.dumps({'id': str(time.time_ns()), 'event': event,
                                 'chat_id': str(chat_id)}, separators=(',', ':'))
            store.set_setting('ai_telegram_pairing_notice', notice)
        finally:
            store.close()

    def _send(self, chat_id, text, *, force_keyboard=False):
        keyboard = None
        authorized = self._is_authorized(str(chat_id))
        if force_keyboard or authorized:
            store = Store(self.database)
            try:
                if str(chat_id) != self._paired_chat():
                    from .reseller import ResellerLedger
                    keyboard = reseller_keyboard(ResellerLedger().language(chat_id))
                elif self._role(str(chat_id)) == 'reseller':
                    from .reseller import ResellerLedger
                    keyboard = reseller_keyboard(ResellerLedger().language(chat_id), admin=True)
                else:
                    keyboard = reply_keyboard(store.setting('language', 'en'), admin=True)
            finally:
                store.close()
        self.api.send(chat_id, text, keyboard=keyboard)

    def _configure_bot(self):
        public_commands = [
            {'command': 'start', 'description': 'Open DigiBytes Copilot'},
            {'command': 'help', 'description': 'Show help'},
            {'command': 'pair', 'description': 'Pair this private chat'},
        ]
        requests = (
            ('setMyName', {'name': 'DigiBytes Copilot'}),
            ('setMyDescription', {'description': 'Private AI assistant for your DigiBytes inventory, sales, expenses, and tracked account balances.'}),
            ('setMyShortDescription', {'short_description': 'Ask about your DigiBytes business and prepare reviewed actions.'}),
            ('setMyCommands', {'commands': public_commands, 'scope': {'type': 'all_private_chats'}}),
            ('setChatMenuButton', {'menu_button': {'type': 'commands'}}),
        )
        for method, payload in requests:
            try:
                self.api.call(method, payload)
            except RuntimeError:
                LOG.warning('Could not configure Telegram bot menu method %s.', method)

    def _configure_chat_commands(self, chat_id, *, admin):
        if admin:
            commands = [
                {'command': 'start', 'description': 'Open DigiBytes Copilot'},
                {'command': 'help', 'description': 'Show help and buttons'},
                {'command': 'ask', 'description': 'Ask Copilot a question'},
                {'command': 'status', 'description': 'Show connection status'},
                {'command': 'binancebalance', 'description': 'Read live Binance Spot balances'},
                {'command': 'bybitbalance', 'description': 'Read live Bybit Unified balances'},
                {'command': 'approve', 'description': 'Approve an exact draft by ID'},
                {'command': 'reject', 'description': 'Reject a draft by ID'},
                {'command': 'disconnect', 'description': 'Remove this chat access'},
                {'command': 'pairapp', 'description': 'Approve Android VPS pairing code'},
                {'command': 'apps', 'description': 'List paired Android devices'},
                {'command': 'unpairapp', 'description': 'Revoke an Android device ID'},
            ]
            commands.extend(({'command': 'users', 'description': 'List approved private chats'},
                             {'command': 'allow', 'description': 'Allow a Telegram user ID'},
                             {'command': 'revoke', 'description': 'Revoke a Telegram user ID'},
                             {'command': 'resellerorders', 'description': 'Review reseller orders'},
                             {'command': 'resellerdeposits', 'description': 'Review reseller ID deposits'},
                             {'command': 'approve_reseller_deposit', 'description': 'Approve a verified ID transfer'},
                             {'command': 'reject_reseller_deposit', 'description': 'Reject an ID transfer'}))
        else:
            commands = [
                {'command': 'start', 'description': 'Open reseller menu'},
                {'command': 'help', 'description': 'Show seller commands'},
                {'command': 'catalog', 'description': 'Browse products and reseller prices'},
                {'command': 'deposit', 'description': 'Request a minimum $5 USDT deposit'},
                {'command': 'confirmdeposit', 'description': 'Verify a BSC deposit transaction'},
                {'command': 'depositmethods', 'description': 'Show deposit options'},
                {'command': 'claimdeposit', 'description': 'Claim an ID transfer for review'},
                {'command': 'balance', 'description': 'Show your reseller balance'},
                {'command': 'buy', 'description': 'Buy a catalogue product'},
                {'command': 'orders', 'description': 'View and refresh your orders'},
                {'command': 'disconnect', 'description': 'Remove this chat access'},
            ]
        try:
            self.api.call('setMyCommands', {'commands': commands,
                'scope': {'type': 'chat', 'chat_id': int(chat_id)}})
        except RuntimeError:
            LOG.warning('Could not configure the private Telegram command menu for a chat.')

    def _pair(self, chat_id, code):
        if not secrets.compare_digest(code, self.pairing_code):
            self._send(chat_id, 'Pairing code is invalid. Generate a new code by restarting DigiBytes Telegram control.')
            return
        store = Store(self.database)
        try:
            store.set_setting('ai_telegram_chat_id', str(chat_id))
            notice = json.dumps({'id': str(time.time_ns()), 'event': 'paired',
                                 'chat_id': str(chat_id)}, separators=(',', ':'))
            store.set_setting('ai_telegram_pairing_notice', notice)
        finally:
            store.close()
        self.pairing_code = secrets.token_urlsafe(32)
        self._configure_chat_commands(chat_id, admin=True)
        self._send(chat_id, 'DigiBytes Copilot paired. Use the persistent buttons or type any question; /start is not needed again. Use /help to see commands.', force_keyboard=True)
        LOG.info('A private Telegram chat was paired with this local DigiBytes database.')

    def _new_conversation(self):
        mode = ProviderMode.CLOUD_ONLY if self.allow_cloud else ProviderMode.AUTOMATIC
        policy = Policy(mode=mode, cloud_sharing_enabled=self.allow_cloud,
            allow_balances=True, allow_labels=True, allow_drafts=True, allow_supplier=False)
        return Conversation(Copilot(self.database, policy=policy), (self.provider,),
            consent=CloudConsent(conversation=self.allow_cloud, balances=self.allow_cloud,
                                 drafts=self.allow_cloud, labels=self.allow_cloud),
            system_guidance=('This is a private Telegram session with the DigiBytes desktop application. '
                'Use only the same advertised analytics and draft tools. Supplier purchases, money transfers, '
                'public prospect search, and report publication are unavailable. Do not claim actions have '
                'been applied until an explicit Telegram approval command completes them. In this channel, '
                'the bot sends the exact structured draft preview and a unique draft ID; /approve ID after '
                'that preview is explicit approval. Do not say the user must switch to the DigiBytes UI.'))

    def _proposal_message(self, chat_id, result):
        data = result.data
        identity = data.get('proposal_id')
        fingerprint = data.get('operation_fingerprint')
        if not isinstance(identity, str) or not isinstance(fingerprint, str):
            return ''
        self.pending.setdefault(str(chat_id), {})[identity] = (result.name, fingerprint)
        preview = {key: value for key, value in data.items() if key != 'operation_fingerprint'}
        return ('\n\n**Draft preview (not applied):**\n```json\n' +
                json.dumps(preview, ensure_ascii=False, indent=2) + '\n```' +
                '\n**Review this exact draft**, then send `/approve ' + identity +
                ' to apply it, or /reject ' + identity + '.')

    def _approve(self, chat_id, identity, approve):
        pending = self.pending.get(str(chat_id), {}).get(identity)
        if pending is None:
            self._send(chat_id, 'That draft is unknown, expired, or already decided. Ask Copilot for a fresh draft.')
            return
        name, fingerprint = pending
        conversation = self.conversations.get(str(chat_id))
        if conversation is None:
            self._send(chat_id, 'This draft belongs to an earlier Telegram session. Request a fresh draft.')
            return
        store = Store(self.database)
        try:
            book = conversation.copilot.proposals
            if name == 'prepare_price_change':
                from .ai_price_actions import decide_price
                decide_price(store, book, identity, fingerprint, approve=approve)
            elif name == 'prepare_sale':
                from .ai_sale_actions import decide_sale
                decide_sale(store, book, identity, fingerprint, approve=approve)
            elif name == 'prepare_expense':
                from .ai_expense_actions import decide_expense
                decide_expense(store, book, identity, fingerprint, approve=approve)
            elif name in ('prepare_product_create', 'prepare_product_update', 'prepare_product_delete'):
                from .ai_product_actions import decide_product
                decide_product(store, book, identity, fingerprint, approve=approve)
            else:
                self._send(chat_id, 'This draft type cannot be applied from Telegram.')
                return
            del self.pending[str(chat_id)][identity]
            self._send(chat_id, 'Draft ' + ('applied.' if approve else 'rejected.') +
                ' DigiBytes revalidated it and recorded the outcome in the local audit.')
        except (CopilotError, ValueError) as exc:
            self.pending.get(str(chat_id), {}).pop(identity, None)
            self._send(chat_id, 'Draft was not applied: ' + str(exc))
        finally:
            store.close()

    def _show_binance_balance(self, chat_id):
        if str(chat_id) != self._paired_chat():
            self._send(chat_id, 'Only the paired owner can read the connected Binance account.')
            return
        from .binance_client import BinanceClient, BinanceError
        try:
            snapshot = BinanceClient().spot_balances()
        except BinanceError as exc:
            self._send(chat_id, 'Could not read Binance Spot balances: ' + str(exc))
            return
        balances = snapshot['balances']
        usdt = sum((Decimal(row['total']) for row in balances if row['asset'] == 'USDT'), Decimal(0))
        lines = ['**Live Binance Spot balances · read only**', f'USDT total: **{usdt:.8f}**']
        others = [row for row in balances if row['asset'] != 'USDT']
        lines.extend(f"{row['asset']}: {row['total']} (free {row['free']}, locked {row['locked']})"
                     for row in others[:20])
        if len(others) > 20:
            lines.append(f'…and {len(others) - 20} more assets.')
        lines.append('Updated: ' + snapshot['fetched_at'])
        lines.append('Balances are read directly from Binance Spot. DigiBytes cannot trade or withdraw.')
        self._send(chat_id, '\n'.join(lines))

    def _show_bybit_balance(self, chat_id):
        if str(chat_id) != self._paired_chat():
            self._send(chat_id, 'Only the paired owner can read the connected Bybit account.')
            return
        from .bybit_client import BybitClient, BybitError
        try:
            snapshot = BybitClient().combined_balance()
        except BybitError as exc:
            self._send(chat_id, 'Could not read Bybit balances: ' + str(exc))
            return
        lines = ['**Live Bybit balances · read only**',
                 'Account equity: **' + snapshot['total_equity_usd'] + ' USD**',
                 'Wallet balance: **' + snapshot['total_wallet_balance_usd'] + ' USD**']
        balances = snapshot['balances']
        lines.extend(f"{row['asset']}: {row['equity']} (≈ {row['usd_value']} USD, wallet {row['wallet_balance']}, locked {row['locked']})"
                     for row in balances[:20])
        if len(balances) > 20:
            lines.append(f'…and {len(balances) - 20} more assets.')
        funding = snapshot.get('funding_balances', [])
        lines.append('**Funding wallet**')
        lines.extend(f"{row['asset']}: {row['wallet_balance']}" for row in funding[:20])
        if not funding:
            if snapshot.get('funding_error'):
                lines.append('Funding wallet could not be read: ' + snapshot['funding_error'])
            else:
                lines.append('No Funding wallet balances.')
        if len(funding) > 20:
            lines.append(f'…and {len(funding) - 20} more Funding assets.')
        lines.append('Updated: ' + snapshot['fetched_at'])
        lines.append('Balances are read directly from Bybit. DigiBytes cannot trade, transfer, or withdraw.')
        self._send(chat_id, '\n'.join(lines))

    def _handle(self, update):
        callback = update.get('callback_query') if isinstance(update, dict) else None
        if isinstance(callback, dict):
            self._handle_callback(callback)
            return
        message = update.get('message') if isinstance(update, dict) else None
        if not isinstance(message, dict) or not isinstance(message.get('text'), str):
            return
        chat = message.get('chat', {})
        if chat.get('type') != 'private':
            return
        chat_id = str(chat.get('id', ''))
        text = message['text'].strip()
        if not chat_id.isdigit() or len(text) > 4000:
            return
        self._remember_username(chat_id, message)
        if text.startswith('/pair '):
            paired_chat = self._paired_chat()
            if not paired_chat:
                self._pair(chat_id, text[6:].strip())
            elif chat_id == paired_chat:
                self._send(chat_id, 'This Telegram account is already paired with DigiBytes. All devices using the same Telegram account share this chat.')
            else:
                self._record_pairing_notice('blocked_attempt', chat_id)
                self._send(paired_chat, 'Security notice: a different Telegram chat tried to pair with DigiBytes. The attempt was blocked. Chat ID: ' + chat_id)
                self._send(chat_id, 'This DigiBytes controller is already paired. The existing paired chat was notified; ask its owner to disconnect before pairing another chat.')
            return
        if not self._is_authorized(chat_id):
            if text == '/start':
                owner = self._paired_chat()
                if owner:
                    sender = message.get('from', {})
                    username = sender.get('username') if isinstance(sender, dict) else None
                    identity = '@' + username if isinstance(username, str) else chat_id
                    self._send(chat_id, 'This bot is private. Ask its owner to allow ' + identity + '. After being added, send /start once or type a message.')
                else:
                    self._send(chat_id, 'This bot is private. Pair the owner chat using /pair CODE from the DigiBytes terminal.')
            return
        if chat_id == self._paired_chat() and text.startswith('/pairapp'):
            code = text.partition(' ')[2].strip()
            paired = self.mobile_auth.approve_pairing(code)
            if paired is None:
                self._send(chat_id, 'That Android pairing code is invalid or expired. Start pairing again in DigiBytes.')
            else:
                self._send(chat_id, 'Android device paired: ' + paired['name'] + '\nDevice ID: `' + paired['device_id'] + '`\nUse `/apps` to view paired devices or `/unpairapp ' + paired['device_id'] + '` to revoke it.')
            return
        if chat_id == self._paired_chat() and text == '/apps':
            devices = self.mobile_auth.devices()
            if not devices:
                self._send(chat_id, 'No Android devices are paired.')
            else:
                self._send(chat_id, '**Paired Android devices**\n' + '\n'.join(
                    '• `' + row['id'] + '` · ' + row['name'] + ' · ' + row['status']
                    for row in devices))
            return
        if chat_id == self._paired_chat() and text.startswith('/unpairapp '):
            identity = text.partition(' ')[2].strip()
            if not re.fullmatch(r'[a-f0-9]{32}', identity):
                self._send(chat_id, 'Use `/unpairapp DEVICE_ID` with an ID from `/apps`.')
            else:
                self._send(chat_id, 'Android device revoked.' if self.mobile_auth.revoke(identity)
                           else 'No active Android device matched that ID.')
            return
        role_button = {'🛍️ Reseller mode': '/resellermode', '🛍️ وضع البائع': '/resellermode',
                       '🏠 Main menu': '/home', '🏠 القائمة الرئيسية': '/home',
                       '💳 Deposit': '/depositmethods', '💳 الإيداع': '/depositmethods',
                       '💰 Available balance': '/balance', '💰 الرصيد المتاح': '/balance',
                       '🧩 Product types': '/types', '🧩 أنواع المنتجات': '/types',
                       '🌐 Language': '/language', '🌐 اللغة': '/language',
                       '📦 My orders': '/orders', '📦 طلباتي': '/orders',
                       '🛍️ Products': '/catalog', '🛍️ المنتجات': '/catalog',
                       '❔ Help': '/help', '❔ المساعدة': '/help'}
        role_button.update({'🔐 Admin mode': '/adminmode', '🔐 العودة إلى الإدارة': '/adminmode'})
        text = role_button.get(text, text)
        if chat_id == self._paired_chat() and text in ('/resellermode', '/adminmode'):
            role = 'reseller' if text == '/resellermode' else 'admin'
            self._set_role(chat_id, role)
            if role == 'reseller':
                self._send(chat_id, 'Reseller mode enabled.', force_keyboard=True)
                self._send_reseller_home(chat_id)
            else:
                self._send_admin_home(chat_id)
            return
        if chat_id == self._paired_chat() and text in ('/home', '/mainmenu'):
            if self._role(chat_id) == 'reseller':
                self._send_reseller_home(chat_id)
            else:
                self._send_admin_home(chat_id)
            return
        if chat_id != self._paired_chat() or self._role(chat_id) == 'reseller':
            self._handle_reseller(chat_id, text)
            return
        if text == '/resellerorders':
            self._show_reseller_orders(chat_id)
            return
        if text == '/resellerdeposits':
            self._show_reseller_deposits(chat_id)
            return
        if text.startswith('/approve_reseller_deposit ') or text.startswith('/reject_reseller_deposit '):
            self._decide_reseller_deposit(chat_id, text.partition(' ')[2].strip(),
                                          text.startswith('/approve_'))
            return
        if text == '/ask' or text.startswith('/ask '):
            _, _, question = text.partition(' ')
            if not question.strip():
                self._send(chat_id, 'Usage: /ask your question. You can also type a question directly without a command.')
                return
            text = question.strip()
        else:
            button_prompt = BUTTON_PROMPTS.get(text) or ARABIC_BUTTON_PROMPTS.get(text)
            if button_prompt:
                if '{currency}' in button_prompt:
                    store = Store(self.database)
                    try:
                        button_prompt = button_prompt.format(currency=store.setting('currency', 'USD'))
                    finally:
                        store.close()
                text = button_prompt
        if text in ('/start', '/help'):
            owner = chat_id == self._paired_chat()
            commands = '/ask <question>, /status, /binancebalance, /bybitbalance, /approve <draft_id>, /reject <draft_id>, /pairapp CODE, /apps, /unpairapp ID, /disconnect'
            if owner:
                commands += ', /users, /allow @username, /revoke @username'
            self._send(chat_id, 'DigiBytes AI Copilot\nUse the persistent keyboard for common tasks or type any question directly; you do not need /start for each message. Commands: ' + commands + '. Draft actions require an explicit approval.', force_keyboard=True)
        elif text == '/status':
            self._send(chat_id, 'Connected to the local DigiBytes ledger. Cloud inference: ' + ('enabled for this session.' if self.allow_cloud else 'not enabled.'))
        elif text == '/binancebalance':
            self._show_binance_balance(chat_id)
        elif text == '/bybitbalance':
            self._show_bybit_balance(chat_id)
        elif text == '/users':
            if chat_id != self._paired_chat():
                self._send(chat_id, 'Only the paired owner can manage bot access.')
            else:
                users = sorted(self._allowed_chats())
                self._send(chat_id, 'Owner: ' + self._username_label(chat_id) + '\nAllowed users: ' +
                    (', '.join(self._username_label(user) + ' (' + user + ')' for user in users if user != chat_id) or 'none') +
                    '\nAdd with /allow @username. Remove with /revoke @username.')
        elif text.startswith('/allow '):
            target = text.partition(' ')[2].strip()
            if chat_id != self._paired_chat():
                self._send(chat_id, 'Only the paired owner can add users.')
            elif not target.isdigit() or len(target) > 16:
                target, resolution_error = self._resolve_user(target)
                if resolution_error:
                    self._send(chat_id, resolution_error)
                    return
                display_name = self._username_label(target)
            else:
                display_name = self._username_label(target)
            if target == chat_id:
                self._send(chat_id, 'The owner already has access.')
            else:
                users = self._allowed_chats()
                users.add(target)
                self._save_allowed_chats(users)
                self._configure_chat_commands(target, admin=False)
                self._send(chat_id, 'Allowed ' + display_name + ' (' + target + '). They must open this bot and send /start once; Telegram does not let bots start a private chat first.')
        elif text.startswith('/revoke '):
            target, resolution_error = self._resolve_user(text.partition(' ')[2])
            if chat_id != self._paired_chat():
                self._send(chat_id, 'Only the paired owner can remove other users.')
            elif resolution_error:
                self._send(chat_id, resolution_error)
            elif target == chat_id:
                self._send(chat_id, 'Use /disconnect to unpair the owner chat.')
            else:
                users = self._allowed_chats()
                users.discard(target)
                self._save_allowed_chats(users)
                self.conversations.pop(target, None)
                self.pending.pop(target, None)
                try:
                    self.api.call('deleteMyCommands', {'scope': {'type': 'chat', 'chat_id': int(target)}})
                except RuntimeError:
                    LOG.warning('Could not remove the revoked chat command menu.')
                try:
                    self.api.send(target, 'Your DigiBytes Telegram access was revoked.',
                                  keyboard={'remove_keyboard': True})
                except RuntimeError:
                    LOG.info('Revoked Telegram user has not opened the bot chat yet.')
                self._send(chat_id, 'Revoked access for Telegram user ID ' + target + '.')
        elif text == '/disconnect':
            is_owner = chat_id == self._paired_chat()
            if is_owner:
                revoked_users = self._allowed_chats()
                for revoked in revoked_users | {chat_id}:
                    try:
                        self.api.call('deleteMyCommands', {'scope': {'type': 'chat', 'chat_id': int(revoked)}})
                    except RuntimeError:
                        LOG.warning('Could not reset a private Telegram command menu during disconnect.')
            store = Store(self.database)
            try:
                if is_owner:
                    store.set_setting('ai_telegram_chat_id', '')
                    store.set_setting('ai_telegram_allowed_chats', '[]')
                else:
                    users = self._allowed_chats()
                    users.discard(chat_id)
                    store.set_setting('ai_telegram_allowed_chats', json.dumps(sorted(users), separators=(',', ':')))
                notice = json.dumps({'id': str(time.time_ns()), 'event': 'disconnected',
                                     'chat_id': chat_id}, separators=(',', ':'))
                store.set_setting('ai_telegram_pairing_notice', notice)
            finally:
                store.close()
            if is_owner:
                self.conversations.clear()
                self.pending.clear()
            else:
                self.conversations.pop(chat_id, None)
                self.pending.pop(chat_id, None)
            self.api.send(chat_id, 'Telegram access was disconnected from this DigiBytes database.',
                          keyboard={'remove_keyboard': True})
        elif text.startswith('/approve ') or text.startswith('/reject '):
            command, _, identity = text.partition(' ')
            if identity.strip():
                self._approve(chat_id, identity.strip(), command == '/approve')
            else:
                self._send(chat_id, 'Include the draft ID, for example /approve <draft_id>.')
        elif text.startswith('/'):
            self._send(chat_id, 'Unknown command. Use /help.')
        else:
            if not self.busy.acquire(blocking=False):
                self._send(chat_id, 'Copilot is still working on the previous request. Please wait.')
                return
            try:
                conversation = self.conversations.get(chat_id)
                if conversation is None:
                    conversation = self.conversations[chat_id] = self._new_conversation()
                answer = asyncio.run(conversation.ask(text, require_evidence=False,
                    application_context='Private Telegram control'))
                response = answer.text
                for result in answer.verified_results:
                    response += self._proposal_message(chat_id, result)
                if not answer.verified_results:
                    response += '\n\nGeneral answer · not verified against your local store.'
                self._send(chat_id, response or 'Copilot returned an empty response.')
            except CopilotError as exc:
                self._send(chat_id, 'Copilot could not complete this request (' + exc.code + '): ' + str(exc))
            except Exception:
                LOG.exception('Telegram Copilot request failed')
                self._send(chat_id, 'Copilot could not complete this request. Check the local DigiBytes log.')
            finally:
                self.busy.release()

    def _handle_reseller(self, chat_id, text):
        """Serve reseller commands without exposing the owner Copilot or ledger."""
        aliases = {'🛍️ Browse products': '/catalog', '💳 Deposit': '/depositmethods',
                   '💰 My balance': '/balance', '📦 My orders': '/orders', '❔ Help': '/help'}
        aliases.update({'🛍️ Products': '/catalog', '🛍️ المنتجات': '/catalog',
                        '💳 الإيداع': '/depositmethods', '💰 Available balance': '/balance',
                        '💰 الرصيد المتاح': '/balance', '🧩 Product types': '/types',
                        '🧩 أنواع المنتجات': '/types', '🌐 Language': '/language',
                        '🌐 اللغة': '/language', '📦 طلباتي': '/orders',
                        '🏠 Main menu': '/home', '🏠 القائمة الرئيسية': '/home',
                        '❔ المساعدة': '/help'})
        text = aliases.get(text.strip(), text.strip())
        if text in ('/start', '/help'):
            self._send(chat_id, 'DigiBytes reseller account\n\nBrowse your saved-price catalogue, deposit at least $5, and buy with QuickDigi fulfillment. BEP20 transfers verify automatically; ID transfers require owner review. Supplier costs and owner data are private.', force_keyboard=True)
            self._send_reseller_home(chat_id)
            return
        try:
            from .reseller import ResellerService
            from .quickdigi import SupplierError
            service = ResellerService()
            parts = text.split()
            command = parts[0].split('@', 1)[0].lower() if parts else ''
            if command in ('/catalog', '/products'):
                self._show_catalog(chat_id, refresh=True)
            elif command == '/types':
                self._show_product_types(chat_id)
            elif command == '/language':
                self._show_language_picker(chat_id)
            elif command in ('/home', '/mainmenu'):
                self._send_reseller_home(chat_id)
            elif command == '/depositmethods':
                methods = service.deposit_options()
                output = ['**Deposit methods** · minimum $5 USDT']
                for key in ('binance_bep20', 'bybit_bep20', 'binance_id', 'bybit_id'):
                    option = methods[key]
                    destination = option.get('address') or option.get('id')
                    if destination:
                        mode = 'automatic BSC verification' if key.endswith('_bep20') else 'owner verifies transfer manually'
                        output.append(f"\n**{option['label']}** · {mode}\n`{destination}`")
                output.append('\nStart with `/deposit binance 5`, `/deposit bybit 5`, `/deposit binance_id 5`, or `/deposit bybit_id 5`.')
                self._reseller_reply(chat_id, '\n'.join(output))
            elif command == '/deposit':
                if len(parts) not in (2, 3):
                    self._send(chat_id, 'Usage: /deposit [binance|bybit|binance_id|bybit_id] 5. See /depositmethods.')
                    return
                pending = service.ledger.pending_deposit(chat_id)
                if pending:
                    self._send(chat_id, f"You already have a deposit request for **{pending['amount_micro'] / 1_000_000:.6f} USDT** using {pending['rail']}. Complete or claim that request first.")
                    return
                rail_alias = {'binance': 'binance_bep20', 'bybit': 'bybit_bep20'}
                rail = rail_alias.get(parts[1].lower(), parts[1].lower()) if len(parts) == 3 else 'binance_bep20'
                amount_text = parts[2] if len(parts) == 3 else parts[1]
                if rail.endswith('_id'):
                    identity, amount, platform_id = service.start_manual_deposit(chat_id, amount_text, rail)
                    self._reseller_reply(chat_id, f"**ID transfer request created**\nSend exactly **{amount / 1_000_000:.2f} USDT** using the platform's internal transfer to ID `{platform_id}`. Then claim it with `/claimdeposit {identity}`. The owner must verify the transfer in their platform account before crediting your balance.")
                else:
                    _, amount, address = service.start_deposit(chat_id, amount_text, rail)
                    self._reseller_reply(chat_id, '**Deposit request created**\nSend exactly **' + f'{amount / 1_000_000:.6f}' + ' USDT** on BSC (BEP20) to:\n`' + address + '`\nThe bot detects this exact transfer automatically and credits it after 15 BSC confirmations. Only the configured Binance-Peg BSC-USD token is accepted.')
            elif command == '/claimdeposit':
                if len(parts) != 2:
                    self._send(chat_id, 'Usage: /claimdeposit REQUEST_ID')
                    return
                service.ledger.claim_manual_deposit(chat_id, parts[1])
                self._reseller_reply(chat_id, 'Transfer claim sent to the owner for manual verification. Balance credit follows owner approval.')
            elif command == '/confirmdeposit':
                if len(parts) != 2:
                    self._send(chat_id, 'Usage: /confirmdeposit 0x<transaction_hash>')
                    return
                state, amount = service.confirm_deposit(chat_id, parts[1])
                if state == 'credited':
                    self._reseller_reply(chat_id, '**Deposit verified:** ' + f'{amount / 1_000_000:.6f}' + ' USDT\nBalance: ' + f'{service.ledger.balance(chat_id) / 1_000_000:.6f}' + ' USDT.')
                elif state in ('pending', 'confirming'):
                    self._send(chat_id, 'The transaction is not confirmed on BSC yet. Retry `/confirmdeposit TX_HASH` shortly.')
                elif state == 'failed':
                    self._send(chat_id, 'The transaction failed on chain and was not credited.')
                else:
                    self._send(chat_id, 'No exact matching transfer was found. Nothing was credited; check chain, token, recipient, and requested amount.')
            elif command == '/balance':
                balance = f'{service.ledger.balance(chat_id) / 1_000_000:.6f}'
                title = '**الرصيد المتاح:** ' if self._reseller_language(chat_id) == 'ar' else '**Available reseller balance:** '
                self._reseller_reply(chat_id, title + balance + ' USDT.')
            elif command == '/buy':
                if len(parts) not in (2, 3):
                    self._send(chat_id, 'Usage: /buy PRODUCT_ID [quantity]')
                    return
                quantity = int(parts[2]) if len(parts) == 3 and parts[2].isdigit() else (1 if len(parts) == 2 else 0)
                if quantity < 1:
                    self._send(chat_id, 'Quantity must be a positive whole number.')
                    return
                self._send(chat_id, 'Checking the live quote and submitting your QuickDigi order…')
                order, _, _ = service.buy(chat_id, parts[1], quantity)
                response = ('**Order submitted**\nProduct: ' + order['product_name'] + '\nQuantity: ' + str(quantity) +
                    '\nCharged: **' + f"{order['total_micro'] / 1_000_000:.6f}" + ' USDT**\nOrder: `' + order['id'] + '`\nStatus: ' + order['status'] +
                    '\nBalance: ' + f'{service.ledger.balance(chat_id) / 1_000_000:.6f}' + ' USDT.')
                delivery = json.loads(order['delivery'])
                if delivery:
                    response += '\n\n**Delivery**\n' + '\n'.join('• `' + str(value) + '`' for value in delivery)
                else:
                    response += '\nUse /orders to refresh status and receive delivery as soon as QuickDigi makes it available.'
                self._reseller_reply(chat_id, response)
            elif command == '/orders':
                rows = service.ledger.orders(chat_id)
                if not rows:
                    self._reseller_reply(chat_id, 'No reseller orders yet.')
                    return
                output = ['**Your orders**']
                for row in rows:
                    if row['status'] not in ('failed', 'refunded') and not json.loads(row['delivery']):
                        try:
                            row = service.refresh_order(row)
                        except SupplierError:
                            pass
                    output.append(f"\n`{row['id']}` · **{row['product_name']}** × {row['quantity']}\nCharged: {row['total_micro'] / 1_000_000:.6f} USDT · Status: {row['status']}")
                    delivery = json.loads(row['delivery'])
                    if delivery:
                        output.append('Delivery: ' + ', '.join('`' + str(value) + '`' for value in delivery))
                self._reseller_reply(chat_id, '\n'.join(output))
            elif command == '/disconnect':
                store = Store(self.database)
                try:
                    allowed = self._allowed_chats()
                    allowed.discard(chat_id)
                    store.set_setting('ai_telegram_allowed_chats', json.dumps(sorted(allowed), separators=(',', ':')))
                finally:
                    store.close()
                self.api.send(chat_id, 'Reseller access disconnected.', keyboard={'remove_keyboard': True})
            elif command.startswith('/'):
                self._send(chat_id, 'Unknown seller command. Use /help.')
            else:
                self._send(chat_id, 'Use /catalog, /deposit, /balance, /buy, or /orders. This private seller bot does not expose the owner AI assistant.')
        except (ValueError, SupplierError, RuntimeError) as exc:
            self._send(chat_id, 'Reseller request failed: ' + str(exc))
        except Exception:
            LOG.exception('Telegram reseller request failed')
            self._send(chat_id, 'Reseller request could not be completed. Check the local DigiBytes log.')

    def _show_reseller_orders(self, chat_id):
        from .reseller import ResellerLedger
        rows = ResellerLedger().orders(limit=30)
        if not rows:
            self._send(chat_id, 'No reseller orders recorded.')
        else:
            self._send(chat_id, '**Recent reseller orders**\n' + '\n'.join(
                f"`{row['id']}` · {self._username_label(row['chat_id'])} · {row['product_name']} × {row['quantity']} · {row['total_micro'] / 1_000_000:.6f} USDT retail · {row['margin_micro'] / 1_000_000:.6f} USDT configured margin · {row['status']}"
                for row in rows))

    def _reseller_language(self, chat_id):
        from .reseller import ResellerLedger
        return ResellerLedger().language(chat_id)

    def _reseller_text(self, chat_id, english, arabic):
        return arabic if self._reseller_language(chat_id) == 'ar' else english

    def _inline(self, chat_id, text, rows):
        self.api.send(chat_id, text, inline_keyboard=rows)

    def _reseller_reply(self, chat_id, text):
        label = '🏠 القائمة الرئيسية' if self._reseller_language(chat_id) == 'ar' else '🏠 Main menu'
        self._inline(chat_id, text, [[{'text': label, 'callback_data': 'menu:home'}]])

    def _send_admin_home(self, chat_id):
        self._send(chat_id, 'DigiBytes Admin menu. Your admin controls and Copilot remain available. Switch to reseller mode to browse and buy from the catalogue.', force_keyboard=True)
        self._inline(chat_id, '**Admin menu**', [[{'text': '🛍️ Switch to reseller mode', 'callback_data': 'role:reseller'}],
            [{'text': '👥 Manage resellers', 'callback_data': 'menu:resellers'},
             {'text': '📦 Reseller orders', 'callback_data': 'menu:adminorders'}]])

    def _send_reseller_home(self, chat_id):
        language = self._reseller_language(chat_id)
        if language == 'ar':
            text = '**متجر DigiBytes للبائعين**\nاختر منتجًا أو أدر رصيدك وطلباتك.'
            rows = [[{'text': '🛍️ كتالوج المنتجات', 'callback_data': 'menu:catalog'}],
                    [{'text': '💳 الإيداع', 'callback_data': 'menu:deposit'},
                     {'text': '💰 الرصيد المتاح', 'callback_data': 'menu:balance'}],
                    [{'text': '🧩 أنواع المنتجات', 'callback_data': 'menu:types'},
                     {'text': '🌐 اللغة', 'callback_data': 'menu:language'}],
                    [{'text': '📦 طلباتي', 'callback_data': 'menu:orders'}]]
            admin_text = '🔐 العودة إلى الإدارة'
        else:
            text = '**DigiBytes reseller store**\nBrowse products, deposits, and your orders.'
            rows = [[{'text': '🛍️ Product catalogue', 'callback_data': 'menu:catalog'}],
                    [{'text': '💳 Deposit', 'callback_data': 'menu:deposit'},
                     {'text': '💰 Available balance', 'callback_data': 'menu:balance'}],
                    [{'text': '🧩 Product types', 'callback_data': 'menu:types'},
                     {'text': '🌐 Language', 'callback_data': 'menu:language'}],
                    [{'text': '📦 My orders', 'callback_data': 'menu:orders'}]]
            admin_text = '🔐 Return to admin'
        if chat_id == self._paired_chat():
            rows.append([{'text': admin_text, 'callback_data': 'role:admin'}])
        self._inline(chat_id, text, rows)

    @staticmethod
    def _product_icon(product):
        value = (str(product.get('type', '')) + ' ' + str(product.get('name', ''))).casefold()
        for keys, icon in ((('game', 'gaming', 'steam', 'playstation', 'xbox'), '🎮'),
                           (('vpn', 'privacy', 'security'), '🛡️'),
                           (('music', 'spotify', 'audio'), '🎵'),
                           (('video', 'stream', 'netflix', 'youtube'), '📺'),
                           (('office', 'software', 'windows', 'license'), '💻'),
                           (('gift', 'card', 'wallet'), '🎁'),
                           (('ai', 'chatgpt', 'gemini'), '🤖')):
            if any(key in value for key in keys):
                return icon
        return '📦'

    def _show_catalog(self, chat_id, *, page=0, category=None, refresh=False):
        from .reseller import ResellerService
        if refresh or chat_id not in self.catalog_cache:
            self.catalog_cache[chat_id] = ResellerService().catalog()
            self.product_tokens[chat_id] = {}
            for item in self.catalog_cache[chat_id]:
                token = secrets.token_hex(4)
                self.product_tokens[chat_id][token] = item
        elif chat_id not in self.product_tokens:
            self.product_tokens[chat_id] = {}
            for item in self.catalog_cache[chat_id]:
                self.product_tokens[chat_id][secrets.token_hex(4)] = item
        items = self.catalog_cache[chat_id]
        self.catalog_filters[chat_id] = category
        indexed = [(index, item) for index, item in enumerate(items)
                   if category is None or str(item['type']) == category]
        if not indexed:
            self._inline(chat_id, self._reseller_text(chat_id, 'No products are available in this category.',
                          'لا توجد منتجات متاحة في هذا النوع.'),
                         [[{'text': '🧩 Product types' if self._reseller_language(chat_id) == 'en' else '🧩 أنواع المنتجات', 'callback_data': 'menu:types'},
                           {'text': '🏠 Main menu' if self._reseller_language(chat_id) == 'en' else '🏠 القائمة الرئيسية', 'callback_data': 'menu:home'}]])
            return
        start = max(0, page) * 8
        selected = indexed[start:start + 8]
        buttons = []
        for offset in range(0, len(selected), 2):
            row = []
            for index, item in selected[offset:offset + 2]:
                stock_label = 'Stock ?' if item['stock'] is None else f"Stock {item['stock']}"
                title = f"{self._product_icon(item)} {item['name']} · ${item['price']} · {stock_label}"
                token = next(key for key, value in self.product_tokens[chat_id].items() if value is item)
                row.append({'text': title[:60], 'callback_data': f'product:{token}'})
            buttons.append(row)
        navigation = []
        if page > 0:
            navigation.append({'text': '⬅️ Previous' if self._reseller_language(chat_id) == 'en' else '⬅️ السابق', 'callback_data': f'page:{page - 1}'})
        if start + 8 < len(indexed):
            navigation.append({'text': 'Next ➡️' if self._reseller_language(chat_id) == 'en' else 'التالي ➡️', 'callback_data': f'page:{page + 1}'})
        if navigation:
            buttons.append(navigation)
        english = self._reseller_language(chat_id) == 'en'
        buttons.append([{'text': '🧩 Types' if english else '🧩 الأنواع', 'callback_data': 'menu:types'},
                        {'text': '🏠 Main menu' if english else '🏠 القائمة الرئيسية', 'callback_data': 'menu:home'}])
        title = ('**Product catalogue**' if english else '**كتالوج المنتجات**') + (f" · {category}" if category else '')
        details = 'Choose a product to view its details and purchase guide.' if english else 'اختر منتجًا لعرض تفاصيله وطريقة شرائه.'
        self._inline(chat_id, title + '\n' + details, buttons)

    def _show_product_types(self, chat_id):
        from .reseller import ResellerService
        if chat_id not in self.catalog_cache:
            self.catalog_cache[chat_id] = ResellerService().catalog()
        types = sorted({str(item['type']) for item in self.catalog_cache[chat_id]})
        buttons = [[{'text': '📦 ' + value[:48], 'callback_data': f'type:{index}'}]
                   for index, value in enumerate(types)]
        self.product_types = getattr(self, 'product_types', {})
        self.product_types[chat_id] = types
        english = self._reseller_language(chat_id) == 'en'
        buttons.append([{'text': '📚 All products' if english else '📚 كل المنتجات', 'callback_data': 'menu:catalog'},
                        {'text': '🏠 Main menu' if english else '🏠 القائمة الرئيسية', 'callback_data': 'menu:home'}])
        title = '**Product types**\nChoose a category to filter the catalogue.' if english else '**أنواع المنتجات**\nاختر نوعًا لتصفية الكتالوج.'
        self._inline(chat_id, title, buttons)

    def _show_language_picker(self, chat_id):
        self._inline(chat_id, '**Choose language / اختر اللغة**', [
            [{'text': 'English', 'callback_data': 'lang:en'},
             {'text': 'العربية', 'callback_data': 'lang:ar'}],
            [{'text': '🏠 Main menu', 'callback_data': 'menu:home'}]])

    def _show_deposit_menu(self, chat_id):
        from .reseller import ResellerService
        methods = ResellerService.deposit_options()
        buttons = []
        for key in ('binance_bep20', 'bybit_bep20', 'binance_id', 'bybit_id'):
            option = methods[key]
            if option.get('address') or option.get('id'):
                buttons.append([{'text': ('🔗 ' if key.endswith('_bep20') else '🪪 ') + option['label'],
                                 'callback_data': 'deposit:' + key}])
        buttons.append([{'text': '🏠 Main menu', 'callback_data': 'menu:home'}])
        title = ('**Choose a deposit method**\nMinimum deposit: $5 USDT. BEP20 is verified automatically; exchange ID transfers need owner review.'
                 if self._reseller_language(chat_id) == 'en' else
                 '**اختر طريقة الإيداع**\nالحد الأدنى 5 USDT. يتم التحقق تلقائيًا من BEP20، بينما تتطلب التحويلات عبر المعرّف مراجعة المالك.')
        self._inline(chat_id, title, buttons)

    def _complete_inline_purchase(self, chat_id, item):
        from .reseller import ResellerService
        from .quickdigi import SupplierError
        service = ResellerService()
        try:
            order, _, _ = service.buy(chat_id, item['id'], 1, expected_price=item['price'])
        except (ValueError, SupplierError, RuntimeError) as exc:
            self._reseller_reply(chat_id, 'Purchase was not placed: ' + str(exc))
            return
        response = (f"**Order submitted**\n{order['product_name']} × 1\n"
                    f"Charged: **{order['total_micro'] / 1_000_000:.6f} USDT**\n"
                    f"Status: {order['status']}\n"
                    f"Available reseller balance: {service.ledger.balance(chat_id) / 1_000_000:.6f} USDT")
        delivery = json.loads(order['delivery'])
        if delivery:
            response += '\n\n**Delivery**\n' + '\n'.join('• `' + str(value) + '`' for value in delivery)
        self._reseller_reply(chat_id, response)

    def _handle_callback(self, callback):
        query_id = callback.get('id')
        message = callback.get('message', {})
        chat = message.get('chat', {})
        chat_id = str(chat.get('id', ''))
        data = callback.get('data', '')
        try:
            if query_id:
                self.api.call('answerCallbackQuery', {'callback_query_id': query_id})
            if chat.get('type') != 'private' or not self._is_authorized(chat_id):
                return
            if data.startswith('role:'):
                if chat_id != self._paired_chat():
                    return
                role = data.split(':', 1)[1]
                if role not in ('admin', 'reseller'):
                    return
                self._set_role(chat_id, role)
                if role == 'admin':
                    self._send_admin_home(chat_id)
                else:
                    self._send(chat_id, 'Reseller role enabled. Your reseller balance is separate from tracked exchange balances.', force_keyboard=True)
                    self._send_reseller_home(chat_id)
                return
            if chat_id == self._paired_chat() and self._role(chat_id) == 'admin':
                if data == 'menu:resellers':
                    self._send(chat_id, 'Manage reseller access with `/allow @username`, `/revoke @username`, and `/users`.')
                elif data == 'menu:adminorders':
                    self._show_reseller_orders(chat_id)
                else:
                    self._send_admin_home(chat_id)
                return
            if data == 'menu:home':
                self._send_reseller_home(chat_id)
            elif data == 'menu:catalog':
                self._show_catalog(chat_id, refresh=True)
            elif data == 'menu:types':
                self._show_product_types(chat_id)
            elif data == 'menu:deposit':
                self._show_deposit_menu(chat_id)
            elif data == 'menu:balance':
                self._handle_reseller(chat_id, '/balance')
            elif data == 'menu:orders':
                self._handle_reseller(chat_id, '/orders')
            elif data == 'menu:language':
                self._show_language_picker(chat_id)
            elif data.startswith('lang:'):
                from .reseller import ResellerLedger
                ResellerLedger().set_language(chat_id, data.split(':', 1)[1])
                self._send(chat_id, 'Language updated.' if data.endswith('en') else 'تم تحديث اللغة.', force_keyboard=True)
                self._send_reseller_home(chat_id)
            elif data.startswith('deposit:'):
                rail = data.split(':', 1)[1]
                self._handle_reseller(chat_id, '/deposit ' + rail + ' 5')
            elif data.startswith('type:'):
                types = getattr(self, 'product_types', {}).get(chat_id, [])
                index = int(data.split(':', 1)[1])
                if 0 <= index < len(types):
                    self._show_catalog(chat_id, category=types[index])
            elif data.startswith('page:'):
                self._show_catalog(chat_id, page=int(data.split(':', 1)[1]),
                                   category=self.catalog_filters.get(chat_id))
            elif data.startswith('product:'):
                token = data.split(':', 1)[1]
                item = self.product_tokens.get(chat_id, {}).get(token)
                if item is None:
                    self._send(chat_id, 'This catalogue button expired. Open the catalogue again.')
                    return
                icon = self._product_icon(item)
                english = self._reseller_language(chat_id) == 'en'
                type_label = 'Type' if english else 'النوع'
                price_label = 'Reseller price' if english else 'سعر البائع'
                stock_label = 'Supplier stock' if english else 'مخزون المورد'
                stock_value = str(item['stock']) if item['stock'] is not None else ('Not provided' if english else 'غير متوفر')
                description = item['description'] or ('No product description provided.' if english else 'لا يوجد وصف للمنتج.')
                guide_label = 'Purchase guide' if english else 'طريقة الشراء'
                guide = item['purchase_instructions'] or ('No special purchase steps.' if english else 'لا توجد خطوات شراء خاصة.')
                can_buy = item.get('can_buy_one', True)
                block_reasons = {
                    'supplier_order_cap': ('This product cannot be fulfilled as a single-unit purchase: QuickDigi requires each supplier order to total less than $15 USDT.',
                                           'لا يمكن تنفيذ شراء وحدة واحدة من هذا المنتج: يشترط QuickDigi أن تقل قيمة طلب المورد عن 15 USDT.'),
                    'supplier_minimum_quantity': ('This product requires a supplier minimum quantity greater than one, so single-unit checkout is unavailable.',
                                                  'يتطلب هذا المنتج حدًا أدنى من المورد أكبر من وحدة واحدة، لذلك لا يتوفر الشراء الفردي.'),
                    'out_of_stock': ('This product is currently out of stock at the supplier.',
                                     'هذا المنتج غير متوفر حاليًا لدى المورد.'),
                }
                blocked_text = block_reasons.get(item.get('purchase_block_reason'), ('', ''))[0 if english else 1]
                product_text = (f"{icon} **{item['name']}**\n\n{type_label}: {item['type']}\n{price_label}: **${item['price']} USDT**\n{stock_label}: **{stock_value}**\n\n" +
                        description + '\n\n' + guide_label + ': ' + guide + f"\n\nProduct ID: `{item['id']}`" +
                        ('\n\n⚠️ ' + blocked_text if not can_buy else ''))
                buy_label = f"🛒 Buy 1 · ${item['price']}" if english else f"🛒 شراء 1 · ${item['price']}"
                back_label = '⬅️ Back to catalogue' if english else '⬅️ العودة للكتالوج'
                home_label = '🏠 Main menu' if english else '🏠 القائمة الرئيسية'
                rows = [[{'text': buy_label, 'callback_data': f'buy:{token}'}]] if can_buy else []
                rows.append([{'text': back_label, 'callback_data': 'menu:catalog'},
                             {'text': home_label, 'callback_data': 'menu:home'}])
                self._inline(chat_id, product_text, rows)
            elif data.startswith('buy:'):
                token = data.split(':', 1)[1]
                item = self.product_tokens.get(chat_id, {}).get(token)
                if item is None:
                    self._send(chat_id, 'This catalogue button expired. Open the catalogue again.')
                    return
                if not item.get('can_buy_one', True):
                    self._send(chat_id, 'This product is not eligible for single-unit supplier checkout. Open its details for the purchase limit.')
                    return
                self._inline(chat_id, f"Confirm purchase of 1 × **{item['name']}** for **${item['price']} USDT**?", [
                    [{'text': '✅ Confirm purchase', 'callback_data': f'buyconfirm:{token}'},
                     {'text': 'Cancel', 'callback_data': f'product:{token}'}]])
            elif data.startswith('buyconfirm:'):
                token = data.split(':', 1)[1]
                item = self.product_tokens.get(chat_id, {}).get(token)
                if item is None:
                    self._send(chat_id, 'This purchase preview expired. Open the catalogue and confirm again.')
                    return
                if not item.get('can_buy_one', True):
                    self._send(chat_id, 'This product is not eligible for single-unit supplier checkout. Open its details for the purchase limit.')
                    return
                self._complete_inline_purchase(chat_id, item)
            else:
                self._send(chat_id, 'Menu expired. Open /home to refresh it.')
        except Exception:
            LOG.exception('Telegram menu callback failed')
            self._send(chat_id, 'That menu action could not be completed. Open /home and try again.')

    def _show_reseller_deposits(self, chat_id):
        from .reseller import ResellerLedger
        rows = ResellerLedger().manual_deposits()
        if not rows:
            self._send(chat_id, 'No reseller ID transfers are waiting for review.')
            return
        self._send(chat_id, '**Reseller ID transfers**\n' + '\n'.join(
            f"`{row['id']}` · {self._username_label(row['chat_id'])} · {row['rail']} · {row['amount_micro'] / 1_000_000:.2f} USDT · {row['status']}"
            for row in rows) + '\n\nAfter verifying the payment in the platform account, use `/approve_reseller_deposit REQUEST_ID`; otherwise use `/reject_reseller_deposit REQUEST_ID`.')

    def _decide_reseller_deposit(self, owner_chat_id, identity, approve):
        if not identity:
            self._send(owner_chat_id, 'Include a request ID from /resellerdeposits.')
            return
        from .reseller import ResellerLedger
        ledger = ResellerLedger()
        try:
            row = ledger.decide_manual_deposit(identity, approve)
        except ValueError as exc:
            self._send(owner_chat_id, str(exc))
            return
        self._send(owner_chat_id, ('Approved and credited ' if approve else 'Rejected ') +
            f"{row['amount_micro'] / 1_000_000:.2f} USDT for {self._username_label(row['chat_id'])}.")
        try:
            if approve:
                self._send(row['chat_id'], '**Deposit verified by the owner:** ' +
                    f"{row['amount_micro'] / 1_000_000:.2f} USDT\nBalance: {ledger.balance(row['chat_id']) / 1_000_000:.6f} USDT.")
            else:
                self._send(row['chat_id'], 'The owner could not verify that ID transfer. No balance was credited.')
        except Exception:
            LOG.info('Could not notify reseller about manual deposit decision.')

    def run(self):
        self.api.call('getMe')
        self._configure_bot()
        owner = self._paired_chat()
        if owner:
            self._configure_chat_commands(owner, admin=True)
        for user_id in self._allowed_chats() - ({owner} if owner else set()):
            self._configure_chat_commands(user_id, admin=False)
        LOG.info('Telegram polling started. Pair with /pair %s from a private chat.', self.pairing_code)
        print('DigiBytes Telegram pairing code: ' + self.pairing_code, flush=True)
        while not self.stop_event.is_set():
            try:
                updates = self.api.call('getUpdates', {'offset': self.offset, 'timeout': 25,
                    'allowed_updates': ['message', 'callback_query']})
                for update in updates or ():
                    self.offset = max(self.offset, int(update.get('update_id', 0)) + 1)
                    update_kind = 'callback_query' if isinstance(update.get('callback_query'), dict) else 'message'
                    update_started = time.monotonic()
                    try:
                        self._handle(update)
                    except Exception:
                        LOG.exception('Could not handle Telegram update')
                    finally:
                        LOG.info('Telegram %s update handled in %.3fs', update_kind,
                                 time.monotonic() - update_started)
                # Deposit detection and asynchronous delivery continue without
                # requiring a reseller to send another command.
                if self._allowed_chats() and time.monotonic() - self.last_reseller_poll >= 60:
                    self.last_reseller_poll = time.monotonic()
                    try:
                        from .reseller import ResellerService
                        service = ResellerService()
                        for chat_id, amount, _tx_hash in service.scan_deposits():
                            self._send(chat_id, '**Deposit verified automatically:** ' + f'{amount / 1_000_000:.6f}' +
                                ' USDT\nAvailable balance: ' + f'{service.ledger.balance(chat_id) / 1_000_000:.6f}' + ' USDT.')
                        for order in service.poll_orders():
                            if not self._is_authorized(order['chat_id']):
                                continue
                            delivery = json.loads(order['delivery'])
                            self._send(order['chat_id'], '**QuickDigi delivery ready**\n' + order['product_name'] +
                                ' × ' + str(order['quantity']) + '\n\n' + '\n'.join('• `' + str(value) + '`' for value in delivery))
                    except Exception:
                        LOG.exception('Automatic reseller deposit/order polling failed')
            except KeyboardInterrupt:
                break
            except Exception:
                LOG.exception('Telegram polling failed; retrying in 5 seconds')
                self.stop_event.wait(5)


def main():
    parser = argparse.ArgumentParser(description='Control the local DigiBytes Copilot from a paired Telegram private chat.')
    parser.add_argument('--database', type=Path, help='DigiBytes SQLite database (defaults to the app data directory).')
    parser.add_argument('--model', default=os.environ.get('DIGIBYTES_AI_MODEL', 'gemma4:31b-cloud'))
    parser.add_argument('--endpoint', default=os.environ.get('DIGIBYTES_AI_ENDPOINT', 'http://127.0.0.1:11434'))
    parser.add_argument('--allow-cloud', action='store_true', help='Explicitly allow business context to use a cloud model.')
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    token = os.environ.get('DIGIBYTES_TELEGRAM_BOT_TOKEN', '')
    try:
        database = args.database or data_directory() / 'store.sqlite3'
        if not Path(database).is_file():
            parser.error('DigiBytes database not found: ' + str(database))
        api = TelegramAPI(token)
        provider = OllamaProvider(args.model, args.endpoint, allow_cloud=args.allow_cloud)
        pairing_code = secrets.token_urlsafe(8)
        TelegramCopilot(database, api, pairing_code, provider, allow_cloud=args.allow_cloud).run()
    except (ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == '__main__':
    sys.exit(main())
