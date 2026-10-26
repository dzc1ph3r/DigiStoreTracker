"""Qt desktop workspace with English and native right-to-left Arabic layouts."""

import argparse
import csv
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
import json
import locale
from pathlib import Path
import queue
import sqlite3
import sys
import threading
import webbrowser

from PySide6.QtCore import QLibraryInfo, QLocale, QSize, Qt, QTimer, QTranslator
from PySide6.QtGui import QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QDialog, QFileDialog, QFrame,
    QGridLayout, QHBoxLayout, QHeaderView, QLineEdit, QMainWindow, QMessageBox,
    QListWidget, QListWidgetItem, QProgressBar, QPushButton, QScrollArea,
    QPlainTextEdit, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .forms import Form, label
from .google_sync import GoogleSync
from .i18n import error_text, tr
from .icons import icon
from .import_dialog import ImportDialog
from .rates import CONVERTED_PLATFORMS, RATE_URL, SOURCE, fetch_rate
from .store import Store, data_directory
from .supplier_workspace import SupplierWorkspace
from .payment_client import PaymentServiceCredentials, PaymentServiceError, PaymentServiceClient
from .binance_client import BinanceClient, BinanceCredentials, BinanceError
from .bybit_client import BybitClient, BybitCredentials, BybitError
from .theme import ACCENT, STYLES, apply_palette
from .ai_panel import CopilotPanel


PAGES = ('Overview', 'Inventory', 'Clients', 'Notes', 'Sales', 'Accounts', 'Expenses', 'Activity', 'AI', 'Settings')
SUBTITLES = {
    'AI': 'Business insights from your verified local records.',
    'Overview': 'A little clarity for your business.', 'Inventory': 'Your digital products, organized.',
    'Clients': 'Keep customer contact details together.',
    'Notes': 'Keep business ideas and reminders close at hand.',
    'Sales': 'Every sale, accounted for.', 'Accounts': 'All your balances in one place.',
    'Expenses': 'Know where your money goes.', 'Activity': 'The full story of your store.',
    'Settings': 'Make DigiBytes your own.',
}
TYPES = ('Sale', 'Expense', 'Stock purchase', 'Adjustment', 'Transfer out', 'Transfer in')
DATA_CATEGORIES = ('Overview', 'Inventory', 'Accounts', 'Transactions', 'Clients', 'Notes')
DEFAULT_DATA_CATEGORIES = ('Overview', 'Inventory', 'Accounts', 'Transactions', 'Notes')


class SortItem(QTableWidgetItem):
    def __init__(self, text, value=None):
        super().__init__(str(text))
        self.sort_value = str(text).casefold() if value is None else value

    def __lt__(self, other):
        if isinstance(self.sort_value, (int, float)) and isinstance(other.sort_value, (int, float)):
            return self.sort_value < other.sort_value
        return str(self.sort_value) < str(other.sort_value)


def clear_layout(layout):
    while layout.count():
        item = layout.takeAt(0)
        if item.widget():
            item.widget().hide()
            item.widget().deleteLater()
        elif item.layout():
            clear_layout(item.layout())


def card(parent=None):
    frame = QFrame()
    frame.setObjectName('card')
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(22, 19, 22, 19)
    layout.setSpacing(12)
    if parent is not None:
        parent.addWidget(frame)
    return frame, layout


class App(QMainWindow):
    def __init__(self, database=None, *, fetch_rates=True):
        super().__init__()
        directory = data_directory()
        self.store = Store(database or directory / 'store.sqlite3')
        try:
            loaded_notifications = json.loads(self.store.setting('app_notifications', '[]'))
            self.notifications = loaded_notifications if isinstance(loaded_notifications, list) else []
            self.notifications = [item for item in self.notifications[-100:]
                                  if isinstance(item, dict) and isinstance(item.get('text'), str)]
        except (TypeError, ValueError):
            self.notifications = []
        self.notifications_dialog = None
        self.google = GoogleSync(directory)
        self.payment_credentials = PaymentServiceCredentials()
        self.binance_credentials = BinanceCredentials()
        self.binance_tasks = queue.Queue()
        self.binance_busy = False
        self.binance_error = ''
        try:
            self.binance_snapshot = json.loads(self.store.setting('binance_spot_snapshot', '')) or None
        except (TypeError, ValueError):
            self.binance_snapshot = None
        self.bybit_credentials = BybitCredentials()
        self.bybit_tasks = queue.Queue()
        self.bybit_busy = False
        self.bybit_error = ''
        try:
            self.bybit_snapshot = json.loads(self.store.setting('bybit_unified_snapshot', '')) or None
        except (TypeError, ValueError):
            self.bybit_snapshot = None
        default = 'ar' if (locale.getlocale()[0] or '').startswith('ar') else 'en'
        self.language = self.store.setting('language', default)
        if self.language not in ('en', 'ar'):
            self.language = 'en'
        self.currency = self.store.setting('currency', 'USD')
        self.page = 'Overview'
        self.ai_context_page = self.page
        self.ai_popup = None
        self.search_text = self.transaction_search = self.type_filter = self.account_filter = ''
        self.dialogs = []
        self.tasks = queue.Queue()
        self.rate_tasks = queue.Queue()
        self.rate_busy = False
        self.rate_error = ''
        self.busy = self.quiet_task = self.closed = False
        self.restoring_data = False
        self.auth_cancel = threading.Event()
        self.auth_url = ''
        self.auth_pending = False
        self.ai_panel = None
        self.google.configure_from_environment()
        self.setWindowIcon(icon('brand', ACCENT, 64))
        self.setWindowTitle('DigiBytes · ' + self.t('Store Manager'))
        self.resize(1380, 940)
        self.setMinimumSize(1020, 720)
        apply_palette(QApplication.instance())
        self.setStyleSheet(STYLES)
        self.create_shell()
        self.show_page('Overview')
        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self.poll_tasks)
        self.poll_timer.start(100)
        self.telegram_notice_seen = self.store.setting('ai_telegram_pairing_notice')
        self.telegram_notice_timer = QTimer(self)
        self.telegram_notice_timer.timeout.connect(self.poll_telegram_pairing_notice)
        self.telegram_notice_timer.start(1500)
        self.sync_timer = QTimer(self)
        self.sync_timer.timeout.connect(self.auto_sync)
        self.sync_timer.start(60_000)
        self.rate_timer = QTimer(self)
        self.rate_timer.timeout.connect(self.refresh_rate)
        self.binance_timer = QTimer(self)
        self.binance_timer.timeout.connect(self.refresh_connected_exchange_balances)
        self.binance_timer.start(60_000)
        QTimer.singleShot(0, self.refresh_connected_exchange_balances)
        if fetch_rates:
            self.rate_timer.start(300_000)
            QTimer.singleShot(0, self.refresh_rate)
        self.shortcuts = []
        for sequence, callback in (('Ctrl+N', self.product_dialog), ('Ctrl+F', self.focus_search),
                                   ('Ctrl+R', self.sync), ('Ctrl+1', lambda: self.show_page('Overview'))):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.activated.connect(lambda cb=callback: cb() if not self.dialogs else None)
            self.shortcuts.append(shortcut)

    @property
    def rtl(self):
        return self.language == 'ar'

    def t(self, text, **values):
        return tr(self.language, text, **values)

    def button(self, text, callback, image=None, primary=False, ghost=False):
        result = QPushButton(self.t(text))
        if image:
            result.setIcon(icon(image, '#ffffff' if primary else ACCENT))
            result.setIconSize(QSize(17, 17))
        result.setCursor(Qt.CursorShape.PointingHandCursor)
        if primary or ghost:
            result.setObjectName('primary' if primary else 'ghost')
        result.clicked.connect(lambda checked=False: callback())
        return result

    def create_shell(self):
        if self.notifications_dialog is not None:
            self.notifications_dialog.close()
            self.notifications_dialog = None
        if self.ai_popup is not None:
            self.ai_popup.hide()
        if self.ai_panel is not None:
            self.ai_panel.setParent(None)
        application = QApplication.instance()
        translator = getattr(application, '_digibytes_translator', None)
        if translator is not None:
            application.removeTranslator(translator)
        if self.rtl:
            translator = QTranslator(application)
            if translator.load('qtbase_ar', QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
                application.installTranslator(translator)
            application._digibytes_translator = translator
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft if self.rtl else Qt.LayoutDirection.LeftToRight)
        root = QWidget()
        root.setObjectName('workspace')
        shell = QHBoxLayout(root)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)
        sidebar = QWidget()
        sidebar.setObjectName('sidebar')
        sidebar.setFixedWidth(224)
        nav = QVBoxLayout(sidebar)
        nav.setContentsMargins(16, 30, 16, 22)
        nav.setSpacing(6)
        brand = QHBoxLayout()
        mark = label('')
        mark.setPixmap(icon('brand', '#bda4ff', 30).pixmap(30, 30))
        brand.addWidget(mark)
        brand.addWidget(label('DigiBytes', 'brand'))
        brand.addStretch()
        nav.addLayout(brand)
        nav.addWidget(label(self.t('Store Manager'), 'muted'))
        nav.addSpacing(34)
        nav.addWidget(label(self.t('Workspace'), 'navCaption'))
        nav.addSpacing(7)
        self.nav_buttons = {}
        for page in PAGES:
            button = QPushButton(icon(page.lower(), '#999999'), self.t(page))
            button.setObjectName('nav')
            button.setProperty('rtl', self.rtl)
            button.setCheckable(True)
            button.setIconSize(QSize(20, 20))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda checked=False, name=page: self.show_page(name))
            nav.addWidget(button)
            self.nav_buttons[page] = button
        nav.addStretch()
        footer = QFrame()
        footer.setObjectName('navFooter')
        footer_layout = QVBoxLayout(footer)
        footer_layout.setContentsMargins(13, 15, 13, 15)
        footer_layout.addWidget(label('●  ' + self.t('Local workspace')))
        footer_layout.addWidget(label(self.t('Offline ready') + ' · USD / DZD', 'muted'))
        nav.addWidget(footer)
        shell.addWidget(sidebar)
        main_widget = QWidget()
        main = QVBoxLayout(main_widget)
        main.setContentsMargins(30, 26, 30, 16)
        main.setSpacing(15)
        top = QHBoxLayout()
        self.breadcrumb = label('', 'eyebrow')
        top.addWidget(self.breadcrumb)
        top.addStretch()
        self.language_combo = QComboBox()
        self.language_combo.addItem('English', 'en')
        self.language_combo.addItem('العربية', 'ar')
        self.language_combo.setCurrentIndex(1 if self.rtl else 0)
        self.language_combo.setAccessibleName(self.t('Language'))
        self.language_combo.setToolTip(self.t('Language'))
        self.language_combo.currentIndexChanged.connect(self.change_language)
        top.addWidget(self.language_combo)
        self.currency_combo = QComboBox()
        self.currency_combo.addItems(['USD', 'DZD'])
        self.currency_combo.setCurrentText(self.currency)
        self.currency_combo.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.currency_combo.setAccessibleName(self.t('Currency'))
        self.currency_combo.currentTextChanged.connect(self.change_currency)
        top.addWidget(self.currency_combo)
        self.notification_button = QPushButton(icon('bell', '#c3a8ff'), '')
        self.notification_button.setObjectName('notificationBell')
        self.notification_button.setIconSize(QSize(18, 18))
        self.notification_button.setFixedSize(54, 40)
        self.notification_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.notification_button.clicked.connect(self.open_notifications)
        self.notification_button.setAccessibleName(self.t('Notifications'))
        top.addWidget(self.notification_button)
        self.update_notification_bell()
        self.sync_button = self.button('Sync to Sheets', self.sync, 'sync')
        self.sync_button.setEnabled(not self.busy)
        self.sync_button.setToolTip('Ctrl+R')
        top.addWidget(self.sync_button)
        self.ai_shortcut = self.button('Ask AI', self.open_ai_assistant, 'ai')
        top.addWidget(self.ai_shortcut)
        main.addLayout(top)
        headings = QVBoxLayout()
        headings.setSpacing(5)
        self.heading, self.subtitle = label('', 'heading'), label('', 'muted', True)
        headings.addWidget(self.heading)
        headings.addWidget(self.subtitle)
        row = QHBoxLayout()
        row.addLayout(headings, 1)
        self.period_badge = label(self.t('All-time totals'), 'pill')
        row.addWidget(self.period_badge)
        main.addLayout(row)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setVisible(self.busy)
        main.addWidget(self.progress)
        self.toast = label('', 'toast', True)
        self.toast.hide()
        main.addWidget(self.toast)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        main.addWidget(self.scroll, 1)
        bottom = QHBoxLayout()
        self.status = label(self.t('Saved locally') + ' · ' + self.t('Ready'), 'muted')
        bottom.addWidget(self.status, 1)
        bottom.addWidget(label('DigiBytes / 0.2', 'muted'))
        main.addLayout(bottom)
        shell.addWidget(main_widget, 1)
        old = self.takeCentralWidget()
        self.setCentralWidget(root)
        if old:
            old.deleteLater()

    def change_language(self, index):
        language = self.language_combo.itemData(index)
        if language != self.language:
            self.language = language
            self.store.set_setting('language', language)
            self.setWindowTitle('DigiBytes · ' + self.t('Store Manager'))
            self.create_shell()
            if self.ai_panel is not None:
                self.ai_panel.retranslate()
            self.show_page(self.page)

    def change_currency(self, currency):
        self.currency = currency
        self.store.set_setting('currency', currency)
        self.show_page(self.page)

    def fmt(self, amount, currency=None):
        value = (QLocale(QLocale.Language.Arabic, QLocale.Country.Algeria).toString(amount / 100, 'f', 2)
                 if self.rtl else f'{amount / 100:,.2f}')
        return f'{value} {currency or self.currency}'

    def show_page(self, page):
        if page != 'AI':
            self.ai_context_page = page
        if self.ai_popup is not None and self.ai_popup.isVisible():
            self.ai_popup.hide()
        if self.ai_panel is not None:
            self.ai_panel.setParent(None)
        self.page = page
        for name, button in self.nav_buttons.items():
            button.setChecked(name == page)
            button.setIcon(icon(name.lower(), '#c3a8ff' if name == page else '#999999'))
        self.breadcrumb.setText('DIGIBYTES  /  ' + self.t(page))
        self.heading.setText(self.t('Your store, at a glance.' if page == 'Overview' else page))
        self.subtitle.setText(self.t(SUBTITLES[page]))
        self.period_badge.setVisible(page != 'AI')
        body = QWidget()
        self.body = QVBoxLayout(body)
        self.body.setContentsMargins(0, 3, 5, 8)
        self.body.setSpacing(18)
        old = self.scroll.takeWidget()
        self.scroll.setWidget(body)
        if old:
            old.deleteLater()
        self.search_input = None
        getattr(self, 'render_' + page.lower())()
        self.body.addStretch()

    def open_ai_assistant(self):
        if self.page != 'AI':
            self.ai_context_page = self.page
        if self.ai_panel is None:
            self.ai_panel = CopilotPanel(self)
        if self.ai_popup is None:
            self.ai_popup = QDialog(self)
            self.ai_popup.setWindowTitle(self.t('DigiBytes AI Copilot'))
            self.ai_popup.setWindowModality(Qt.WindowModality.NonModal)
            popup_layout = QVBoxLayout(self.ai_popup)
            popup_layout.setContentsMargins(18, 16, 18, 16)
        self.ai_popup.setWindowTitle(self.t('DigiBytes AI Copilot'))
        screen = self.screen() or QApplication.primaryScreen()
        if screen is not None:
            available = screen.availableGeometry()
            self.ai_popup.resize(min(920, available.width() - 40), min(820, available.height() - 40))
        if self.ai_panel.parentWidget() is not self.ai_popup:
            self.ai_panel.setParent(None)
            self.ai_popup.layout().addWidget(self.ai_panel)
        self.ai_popup.show()
        self.ai_popup.raise_()
        self.ai_popup.activateWindow()
        self.ai_panel.question.setFocus()

    def render_ai(self):
        if self.ai_panel is None:
            self.ai_panel = CopilotPanel(self)
        self.body.addWidget(self.ai_panel)
        self.ai_panel.show()

    def notify(self, text, error=False, detail=''):
        notification = {
            'text': str(text),
            'detail': str(detail),
            'error': bool(error),
            'created_at': datetime.now().astimezone().isoformat(timespec='seconds'),
            'read': False,
        }
        self.notifications.append(notification)
        self.notifications = self.notifications[-100:]
        self.store.set_setting('app_notifications', json.dumps(self.notifications, ensure_ascii=False,
                                                               separators=(',', ':')))
        self.update_notification_bell()
        self.status.setText(text)
        self.status.setToolTip(detail or text)
        self.toast.setText(text + ('\n' + detail if detail else ''))
        self.toast.setProperty('error', error)
        self.toast.style().unpolish(self.toast)
        self.toast.style().polish(self.toast)
        self.toast.show()
        if hasattr(self, 'toast_timer'):
            self.toast_timer.stop()
        self.toast_timer = QTimer(self)
        self.toast_timer.setSingleShot(True)
        self.toast_timer.timeout.connect(self.toast.hide)
        self.toast_timer.start(12000 if error else 6000)

    def update_notification_bell(self):
        if not hasattr(self, 'notification_button'):
            return
        unread = sum(1 for item in self.notifications if not item.get('read', False))
        self.notification_button.setText(str(unread) if unread else '')
        accessible_name = (self.t('Notifications ({count} unread)', count=unread) if unread
                           else self.t('Notifications'))
        self.notification_button.setToolTip(accessible_name)
        self.notification_button.setAccessibleName(accessible_name)

    def open_notifications(self):
        if self.notifications_dialog is not None and self.notifications_dialog.isVisible():
            self.notifications_dialog.raise_()
            self.notifications_dialog.activateWindow()
            return
        for item in self.notifications:
            item['read'] = True
        self.store.set_setting('app_notifications', json.dumps(self.notifications, ensure_ascii=False,
                                                               separators=(',', ':')))
        self.update_notification_bell()

        dialog = QDialog(self)
        self.notifications_dialog = dialog
        dialog.setWindowTitle(self.t('Notifications'))
        dialog.setWindowModality(Qt.WindowModality.NonModal)
        dialog.resize(520, 460)
        dialog.setLayoutDirection(self.layoutDirection())
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(18, 16, 18, 16)
        title_row = QHBoxLayout()
        title_row.addWidget(label(self.t('Recent notifications'), 'formTitle'), 1)
        clear_button = QPushButton(self.t('Clear all'))
        clear_button.setObjectName('ghost')
        title_row.addWidget(clear_button)
        layout.addLayout(title_row)
        items = QListWidget()
        items.setWordWrap(True)
        items.setSpacing(5)
        if not self.notifications:
            items.addItem(QListWidgetItem(self.t('No notifications yet.')))
        else:
            for item in reversed(self.notifications):
                try:
                    stamp = datetime.fromisoformat(item.get('created_at', '')).astimezone().strftime('%b %d, %H:%M')
                except (TypeError, ValueError):
                    stamp = ''
                prefix = '⚠  ' if item.get('error') else '•  '
                row = QListWidgetItem(prefix + stamp + '\n' + item['text'])
                row.setToolTip(item.get('detail') or item['text'])
                items.addItem(row)
        layout.addWidget(items, 1)
        close_button = QPushButton(self.t('Close'))
        close_button.clicked.connect(dialog.accept)
        layout.addWidget(close_button, alignment=Qt.AlignmentFlag.AlignRight)

        def clear_notifications():
            self.notifications = []
            self.store.set_setting('app_notifications', '[]')
            self.update_notification_bell()
            items.clear()
            items.addItem(QListWidgetItem(self.t('No notifications yet.')))

        clear_button.clicked.connect(clear_notifications)
        dialog.finished.connect(lambda _result: setattr(self, 'notifications_dialog', None)
                                if self.notifications_dialog is dialog else None)
        dialog.show()

    def actions(self, actions, parent=None):
        row = QHBoxLayout()
        row.setSpacing(9)
        buttons = []
        for index, (text, callback, image) in enumerate(actions):
            button = self.button(text, callback, image, primary=index == 0)
            row.addWidget(button)
            buttons.append(button)
        row.addStretch()
        (parent if parent is not None else self.body).addLayout(row)
        return buttons

    def section_heading(self, layout, title, callback=None):
        row = QHBoxLayout()
        row.addWidget(label(self.t(title), 'sectionTitle'), 1)
        if callback:
            row.addWidget(self.button('View all', callback, ghost=True))
        layout.addLayout(row)

    def empty(self, layout, title, description, image='inventory', action=None):
        container = QWidget()
        inner = QVBoxLayout(container)
        inner.setContentsMargins(20, 24, 20, 24)
        inner.setAlignment(Qt.AlignmentFlag.AlignCenter)
        graphic = label('')
        graphic.setPixmap(icon(image, '#a18abd', 42).pixmap(42, 42))
        inner.addWidget(graphic, alignment=Qt.AlignmentFlag.AlignHCenter)
        inner.addWidget(label(self.t(title), 'sectionTitle'), alignment=Qt.AlignmentFlag.AlignHCenter)
        subtitle = label(self.t(description), 'muted', True)
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        inner.addWidget(subtitle)
        if action:
            inner.addWidget(self.button(action[0], action[1], 'plus', primary=True), alignment=Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(container)

    def table(self, columns, rows, layout, compact=False, empty_kind='Activity', searching=False):
        if not rows:
            if searching:
                self.empty(layout, 'No matching results', 'Try another search or clear the filters.', 'search')
            elif empty_kind == 'Inventory':
                self.empty(layout, 'Add your first product', 'Start with a product, its price, and your available stock.',
                           action=('Add product', self.product_dialog))
            elif empty_kind == 'low_stock':
                self.empty(layout, 'All stocked up', 'No low-stock products in this currency.', 'check')
            else:
                descriptions = {'Sales': 'Sales will appear here when you record your first sale.',
                    'Expenses': 'Keep track of hosting, subscriptions, and other store costs.',
                    'Activity': 'Your sales, purchases, and transfers will appear here.',
                    'Clients': 'Add a client to save their contact details here.'}
                self.empty(layout, 'Nothing here yet', descriptions[empty_kind], empty_kind.lower())
        table = QTableWidget(len(rows), len(columns))
        table.setHorizontalHeaderLabels([self.t(name) for name in columns])
        table.setAccessibleName(self.t(self.page))
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setAlternatingRowColors(True)
        table.setShowGrid(False)
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(47)
        table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignRight if self.rtl else Qt.AlignmentFlag.AlignLeft)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.horizontalHeader().setMinimumSectionSize(75)
        table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        table.setMinimumHeight(40 + min(len(rows), 4 if compact else 7) * 47)
        table.setMaximumHeight(40 + (4 if compact else 12) * 47)
        numeric = {'Price', 'Unit cost', 'Stock', 'Available', 'Unit price', 'Units', 'Revenue', 'Fee',
                   'Balance', 'Amount spent', 'Amount'}
        for row_index, (record_id, values) in enumerate(rows):
            for column, value in enumerate(values):
                item = SortItem(*value) if isinstance(value, tuple) else SortItem(value)
                item.setToolTip(item.text())
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, record_id)
                if columns[column] in numeric:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if columns[column] == 'Status':
                    item.setForeground(QColor('#ddb67a' if value != self.t('In stock') else ACCENT))
                table.setItem(row_index, column, item)
        table.setSortingEnabled(True)
        layout.addWidget(table)
        table.setVisible(bool(rows))
        if not compact:
            layout.addWidget(label(self.t('{count} records', count=len(rows)), 'muted'))
        return table

    def render_overview(self):
        summary = self.store.summary(self.currency)
        products = [p for p in self.store.products() if p['currency'] == self.currency]
        hero = QFrame()
        hero.setObjectName('hero')
        hero_row = QHBoxLayout(hero)
        hero_row.setContentsMargins(22, 18, 22, 18)
        hero_text = QVBoxLayout()
        hero_text.addWidget(label(self.t('Your digital products, organized.'), 'heroTitle'))
        hero_text.addWidget(label(self.t('{count} products', count=len(products)) + '  ·  '
            + self.t('Units sold') + f": {summary['units']}  ·  " + self.t('Inventory value') + ': ' + self.fmt(summary['inventory']), wrap=True))
        hero_row.addLayout(hero_text, 1)
        hero_row.addWidget(self.button('Record sale', self.sale_dialog, 'plus', primary=True))
        self.body.addWidget(hero)
        self.render_rate_card(self.body)
        stats = QHBoxLayout()
        stats.setSpacing(13)
        specs = (('Available balance', 'balance', 'accounts', 'Across your accounts', '#29303c', '#94b3e5'),
                 ('Sales revenue', 'revenue', 'sales', 'Before payment fees', '#28352e', '#8abf9e'),
                 ('Net profit', 'profit', 'trend', 'After costs and fees', '#342b45', '#b69ae5'),
                 ('Total spent', 'spent', 'expenses', 'Purchases, expenses & fees', '#383128', '#d2b486'))
        for title, key, image, caption, tint, color in specs:
            frame, layout = card()
            top = QHBoxLayout()
            top.addWidget(label(self.t(title), 'statLabel', True), 1)
            graphic = label('')
            graphic.setPixmap(icon(image, color, 21).pixmap(21, 21))
            graphic.setStyleSheet(f'background: {tint}; border-radius: 8px; padding: 8px;')
            top.addWidget(graphic)
            layout.addLayout(top)
            number = label(self.fmt(summary[key]).rsplit(' ', 1)[0], 'statValue')
            if key == 'profit' and summary[key] < 0:
                number.setStyleSheet('color: #bd594c;')
            layout.addWidget(number)
            layout.addWidget(label(self.currency + '  ·  ' + self.t(caption), 'muted', True))
            stats.addWidget(frame, 1)
        self.body.addLayout(stats)
        middle = QHBoxLayout()
        middle.setSpacing(16)
        spending_card, spending = card()
        self.section_heading(spending, 'Spending breakdown')
        values = [('Stock purchases', summary['spent'] - summary['expenses'] - summary['fees'], '#a88bfa'),
                  ('Operating expenses', summary['expenses'], '#8388b4'), ('Fees', summary['fees'], '#b79b78')]
        for title, value, color in values:
            row = QHBoxLayout()
            row.addWidget(label(self.t(title), 'muted'), 1)
            row.addWidget(label(self.fmt(value)))
            spending.addLayout(row)
            bar = QProgressBar()
            bar.setRange(0, 1000)
            bar.setValue(round(value / summary['spent'] * 1000) if summary['spent'] else 0)
            bar.setTextVisible(False)
            bar.setStyleSheet(f'QProgressBar::chunk {{ background: {color}; }}')
            spending.addWidget(bar)
        account_card, accounts = card()
        self.section_heading(accounts, 'Your accounts', lambda: self.show_page('Accounts'))
        for account in self.store.accounts():
            if account['currency'] == self.currency:
                row = QHBoxLayout()
                dot = label('●')
                dot.setStyleSheet('color: #b19bcf;')
                row.addWidget(dot)
                account_name = label(account['name'])
                account_name.setAlignment((Qt.AlignmentFlag.AlignRight if self.rtl else Qt.AlignmentFlag.AlignLeft)
                                          | Qt.AlignmentFlag.AlignVCenter)
                row.addWidget(account_name, 1)
                balance_text = self.fmt(account['balance'])
                quote = self.store.rate_quote()
                if quote and account['currency'] == 'USD' and account['name'] in CONVERTED_PLATFORMS:
                    balance_text += '\n≈ ' + self.fmt(quote.convert(account['balance']), 'DZD')
                row.addWidget(label(balance_text, wrap=True))
                accounts.addLayout(row)
        accounts.addStretch()
        middle.addWidget(spending_card, 1)
        middle.addWidget(account_card, 1)
        self.body.addLayout(middle)
        _, low_layout = card(self.body)
        self.section_heading(low_layout, 'Stock needs attention', lambda: self.show_page('Inventory'))
        low = [p for p in products if p['stock'] <= p['low_stock']]
        self.table(('Product', 'Available', 'Unit price', 'Status'),
            [(p['id'], (p['name'], p['stock'], (self.fmt(p['price']), p['price']),
                         self.t('Out of stock' if not p['stock'] else 'Low stock'))) for p in low[:4]],
            low_layout, compact=True, empty_kind='low_stock')
        _, recent = card(self.body)
        self.section_heading(recent, 'Recent activity', lambda: self.show_page('Activity'))
        self.transaction_table(self.filtered_transactions()[:4], recent, compact=True)
        self.body.addWidget(label(self.t('Net profit = revenue − sold inventory cost − operating expenses − fees.')
            + '\n' + self.t('USD and DZD stay separate. Transfers do not count as sales or spending.'), 'muted', True))

    def render_inventory(self):
        _, supplier = card(self.body)
        self.section_heading(supplier, 'QuickDigi supplier')
        supplier.addWidget(label(self.t('Browse products, set resale margins, buy from QuickDigi, and fund your supplier wallet.'), 'muted', True))
        self.actions([('Browse supplier catalogue', self.supplier_dialog, 'globe')], supplier)
        buttons = self.actions([('Add product', self.product_dialog, 'plus'),
            ('Edit selected', self.edit_product, 'edit'), ('Remove selected', self.remove_product, 'close'),
            ('Restock selected', self.restock_dialog, 'inventory'),
            ('Import CSV', self.import_product_csv, 'download'),
            ('Export products', self.export_products_csv, 'download')])
        for button in buttons[1:4]:
            button.setEnabled(False)
        self.search_input = QLineEdit(self.search_text)
        self.search_input.setPlaceholderText(self.t('Search products, categories, or notes…'))
        self.search_input.addAction(icon('search'), QLineEdit.ActionPosition.LeadingPosition)
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setAccessibleName(self.t('Search'))
        self.body.addWidget(self.search_input)
        _, layout = card(self.body)
        self.section_heading(layout, 'Products')
        holder = QVBoxLayout()
        layout.addLayout(holder)
        self.product_details = label('', 'muted', True)
        self.product_details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.product_details)
        self.product_table = None

        def populate():
            self.search_text = self.search_input.text()
            selected = self.selected_id(self.product_table) if self.product_table else None
            clear_layout(holder)
            products = [p for p in self.store.products() if p['currency'] == self.currency and
                self.search_text.casefold() in ' '.join((p['name'], p['category'], p['information'], p['purchase_instructions'])).casefold()]
            self.product_table = self.table(('Product', 'Category', 'Price', 'Unit cost', 'Stock', 'Status'),
                [(p['id'], (p['name'], p['category'], (self.fmt(p['price']), p['price']),
                            (self.fmt(p['cost']), p['cost']), p['stock'], self.t('Out of stock' if not p['stock'] else
                            'Low stock' if p['stock'] <= p['low_stock'] else 'In stock'))) for p in products],
                holder, empty_kind='Inventory', searching=bool(self.search_text))
            self.product_details.clear()
            for button in buttons[1:4]:
                button.setEnabled(False)

            def selection():
                product_id = self.selected_id(self.product_table)
                for button in buttons[1:4]:
                    button.setEnabled(product_id is not None)
                if product_id:
                    product = self.store.product(product_id)
                    self.product_details.setText(self.t('Product information') + ': ' + (product['information'] or '—')
                        + '\n' + self.t('How to purchase') + ': ' + (product['purchase_instructions'] or '—'))
            self.product_table.itemSelectionChanged.connect(selection)
            self.product_table.itemDoubleClicked.connect(lambda *_: self.edit_product())
            if selected:
                self.select_id(self.product_table, selected)
        self.search_input.textChanged.connect(lambda _: populate())
        populate()

    def render_clients(self):
        buttons = self.actions([('Add client', self.client_dialog, 'plus'),
            ('Edit selected', self.edit_client, 'edit'), ('Remove selected', self.remove_client, 'close')])
        buttons[1].setEnabled(False)
        buttons[2].setEnabled(False)
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText(self.t('Search clients…'))
        self.search_input.addAction(icon('search'), QLineEdit.ActionPosition.LeadingPosition)
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setAccessibleName(self.t('Search clients…'))
        self.body.addWidget(self.search_input)
        _, layout = card(self.body)
        self.section_heading(layout, 'Client directory')
        holder = QVBoxLayout()
        layout.addLayout(holder)

        def populate():
            query = self.search_input.text().strip().casefold()
            selected = self.selected_id(self.client_table) if getattr(self, 'client_table', None) else None
            clients = [client for client in self.store.clients()
                if query in ' '.join(client[key] for key in
                    ('name', 'social_media', 'telegram_id', 'email', 'phone')).casefold()]
            clear_layout(holder)
            self.client_table = self.table(('Client', 'Social media', 'Telegram ID', 'Email', 'Phone'),
                [(client['id'], (client['name'], client['social_media'] or '—', client['telegram_id'] or '—',
                    client['email'] or '—', client['phone'] or '—')) for client in clients],
                holder, empty_kind='Clients', searching=bool(query))

            def selection():
                enabled = self.selected_id(self.client_table) is not None
                buttons[1].setEnabled(enabled)
                buttons[2].setEnabled(enabled)
            self.client_table.itemSelectionChanged.connect(selection)
            self.client_table.itemDoubleClicked.connect(lambda *_: self.edit_client())
            if selected is not None:
                self.select_id(self.client_table, selected)
        self.search_input.textChanged.connect(lambda _: populate())
        self.client_table = None
        populate()

    def selected_client(self):
        client_id = self.selected_id(self.client_table) if getattr(self, 'client_table', None) else None
        if client_id is None:
            self.notify(self.t('Select a client in the table first.'), error=True)
            return None
        return next((client for client in self.store.clients() if client['id'] == client_id), None)

    def client_dialog(self, client=None):
        client = client or {}
        fields = [('Client name', client.get('name', ''), None),
            ('Social media', client.get('social_media', ''), None),
            ('Telegram ID', client.get('telegram_id', ''), None),
            ('Email', client.get('email', ''), None),
            ('Phone number', client.get('phone', ''), None)]
        return Form(self, self.t('Edit client' if client else 'Add client'), fields,
            self.saved(lambda values: self.store.save_client(values['Client name'], values['Social media'],
                values['Telegram ID'], values['Email'], values['Phone number'], client.get('id'))),
            self.t('Only the client name is required. Other contact details are optional.'))

    def edit_client(self):
        client = self.selected_client()
        return self.client_dialog(client) if client else None

    def remove_client(self):
        client = self.selected_client()
        if client is None:
            return None
        prompt = QMessageBox(QMessageBox.Icon.Warning, self.t('Remove client'),
            self.t('Remove {name} from your client directory?').format(name=client['name']), parent=self)
        prompt.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        prompt.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if prompt.exec() != QMessageBox.StandardButton.Yes:
            return None
        try:
            removed = self.store.delete_client(client['id'])
            self.show_page('Clients')
            self.notify(self.t('Client removed'), detail=removed['name'])
        except (ValueError, sqlite3.Error) as exc:
            self.notify(self.t(str(exc)), error=True)

    def render_notes(self):
        buttons = self.actions([('New note', self.note_dialog, 'plus'),
            ('Edit selected', self.edit_note, 'edit'), ('Delete selected', self.remove_note, 'close')])
        buttons[1].setEnabled(False)
        buttons[2].setEnabled(False)
        self.notes_search = QLineEdit()
        self.notes_search.setPlaceholderText(self.t('Search notes…'))
        self.notes_search.addAction(icon('search'), QLineEdit.ActionPosition.LeadingPosition)
        self.notes_search.setClearButtonEnabled(True)
        self.notes_search.setAccessibleName(self.t('Search notes…'))
        self.body.addWidget(self.notes_search)
        _, layout = card(self.body)
        self.section_heading(layout, 'Business notes')
        holder = QVBoxLayout()
        layout.addLayout(holder)
        self.note_preview = QPlainTextEdit()
        self.note_preview.setReadOnly(True)
        self.note_preview.setPlaceholderText(self.t('Select a note to preview it.'))
        self.note_preview.setMaximumHeight(180)
        layout.addWidget(self.note_preview)
        self.notes_table = None

        def populate():
            query = self.notes_search.text().casefold()
            selected = self.selected_id(self.notes_table) if self.notes_table else None
            clear_layout(holder)
            rows = [note for note in self.store.notes()
                    if query in (note['title'] + ' ' + note['body']).casefold()]
            self.notes_table = self.table(('Title', 'Updated'),
                [(note['id'], (note['title'], note['updated_at'].replace('T', ' ')[:19])) for note in rows],
                holder, empty_kind='Notes', searching=bool(query))
            self.note_preview.clear()
            for button in buttons[1:]:
                button.setEnabled(False)

            def selection():
                note_id = self.selected_id(self.notes_table)
                for button in buttons[1:]:
                    button.setEnabled(note_id is not None)
                note = next((item for item in self.store.notes() if item['id'] == note_id), None)
                if note:
                    self.note_preview.setPlainText(note['body'])

            self.notes_table.itemSelectionChanged.connect(selection)
            self.notes_table.itemDoubleClicked.connect(lambda *_: self.edit_note())
            if selected:
                self.select_id(self.notes_table, selected)

        self.notes_search.textChanged.connect(lambda _text: populate())
        populate()

    def selected_note(self):
        note_id = self.selected_id(self.notes_table) if getattr(self, 'notes_table', None) else None
        if note_id is None:
            self.notify(self.t('Select a note in the table first.'), error=True)
            return None
        return next((note for note in self.store.notes() if note['id'] == note_id), None)

    def note_dialog(self, note=None):
        note = note or {}
        dialog = QDialog(self)
        dialog.setWindowTitle(self.t('Edit note' if note else 'New note'))
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.setLayoutDirection(self.layoutDirection())
        dialog.resize(560, 480)
        layout = QVBoxLayout(dialog)
        layout.addWidget(label(self.t('Title'), 'fieldLabel'))
        title = QLineEdit(note.get('title', ''))
        title.setMaxLength(200)
        title.setPlaceholderText(self.t('Note title'))
        layout.addWidget(title)
        layout.addWidget(label(self.t('Note'), 'fieldLabel'))
        body = QPlainTextEdit()
        body.setPlainText(note.get('body', ''))
        body.setPlaceholderText(self.t('Write your note here…'))
        layout.addWidget(body, 1)
        error = label('', 'error', True)
        error.hide()
        layout.addWidget(error)
        actions = QHBoxLayout()
        cancel = QPushButton(self.t('Cancel'))
        save = QPushButton(self.t('Save note'))
        save.setObjectName('primary')
        actions.addWidget(cancel)
        actions.addStretch()
        actions.addWidget(save)
        layout.addLayout(actions)
        cancel.clicked.connect(dialog.reject)

        def commit():
            try:
                self.store.save_note(title.text(), body.toPlainText(), note.get('id'))
                dialog.accept()
                self.show_page('Notes')
                self.notify(self.t('Note saved'))
            except (ValueError, sqlite3.Error) as exc:
                error.setText(self.t(str(exc)))
                error.show()

        save.clicked.connect(commit)
        self.dialogs.append(dialog)
        dialog.finished.connect(lambda _result: self.dialogs.remove(dialog) if dialog in self.dialogs else None)
        dialog.open()
        return dialog

    def edit_note(self):
        note = self.selected_note()
        return self.note_dialog(note) if note else None

    def remove_note(self):
        note = self.selected_note()
        if note is None:
            return None
        prompt = QMessageBox(QMessageBox.Icon.Warning, self.t('Delete note'),
            self.t('Delete the note “{name}”?').format(name=note['title']), parent=self)
        prompt.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        prompt.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if prompt.exec() != QMessageBox.StandardButton.Yes:
            return None
        try:
            self.store.delete_note(note['id'])
            self.show_page('Notes')
            self.notify(self.t('Note deleted'), detail=note['title'])
        except (ValueError, sqlite3.Error) as exc:
            self.notify(self.t(str(exc)), error=True)

    def import_product_csv(self):
        path, _ = QFileDialog.getOpenFileName(self, self.t('Import products from CSV'), '', 'CSV (*.csv);;All files (*)')
        if path:
            return ImportDialog(self, path)
        return None

    def export_products_csv(self):
        filename = 'digibytes-products-' + datetime.now().strftime('%Y%m%d-%H%M%S') + '.csv'
        path, _ = QFileDialog.getSaveFileName(self, self.t('Export products'), filename, 'CSV (*.csv)')
        if not path:
            return
        path = Path(path)
        if path.suffix.lower() != '.csv':
            path = path.with_suffix('.csv')
        try:
            products = self.store.products()
            with path.open('w', newline='', encoding='utf-8-sig') as file:
                writer = csv.writer(file)
                writer.writerow(('product name', "supplier's price", 'reseller price',
                                 'product description', 'purchase guide', 'currency', 'stock', 'category'))
                for item in products:
                    values = (item['name'], f"{item['cost'] // 100}.{item['cost'] % 100:02d}",
                              f"{item['price'] // 100}.{item['price'] % 100:02d}",
                              item['information'], item['purchase_instructions'], item['currency'],
                              item['stock'], item['category'])
                    writer.writerow(["'" + value if isinstance(value, str) and
                        value.lstrip().startswith(('=', '+', '-', '@')) else value for value in values])
            self.notify(self.t('Product CSV exported'), detail=str(path))
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.notify(self.t('Export failed'), error=True, detail=str(exc))

    def transaction_filters(self):
        row = QHBoxLayout()
        self.search_input = QLineEdit(self.transaction_search)
        self.search_input.setPlaceholderText(self.t('Search transactions…'))
        self.search_input.addAction(icon('search'), QLineEdit.ActionPosition.LeadingPosition)
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setAccessibleName(self.t('Search'))
        row.addWidget(self.search_input, 1)
        platform = QComboBox()
        platform.addItem(self.t('All platforms'), '')
        for name in ('Binance', 'Bybit', 'PayPal', 'RedotPay', 'CCP'):
            platform.addItem(self.t(name), name)
        platform.setCurrentIndex(max(0, platform.findData(self.account_filter)))
        platform.setAccessibleName(self.t('Platform'))
        row.addWidget(platform)
        kind = None
        if self.page == 'Activity':
            kind = QComboBox()
            kind.addItem(self.t('All types'), '')
            for name in TYPES:
                kind.addItem(self.t(name), name)
            kind.setCurrentIndex(max(0, kind.findData(self.type_filter)))
            kind.setAccessibleName(self.t('Type'))
            row.addWidget(kind)
        self.body.addLayout(row)
        return platform, kind

    def render_sales(self):
        self.render_transactions('Sales')

    def render_expenses(self):
        self.render_transactions('Expenses')

    def render_activity(self):
        self.render_transactions('Activity')

    def render_transactions(self, page):
        actions = {'Sales': [('Record sale', self.sale_dialog, 'plus')],
            'Expenses': [('Add expense', self.expense_dialog, 'plus')],
            'Activity': [('Export CSV', self.export_csv, 'download'), ('Back up database', self.backup, 'shield')]}
        self.actions(actions[page])
        platform, kind = self.transaction_filters()
        _, layout = card(self.body)
        holder = QVBoxLayout()
        layout.addLayout(holder)
        kinds = {'Sales': {'Sale'}, 'Expenses': {'Expense', 'Stock purchase'}, 'Activity': None}[page]

        def populate():
            self.transaction_search = self.search_input.text()
            self.account_filter = platform.currentData()
            if kind:
                self.type_filter = kind.currentData()
            tx = [t for t in self.filtered_transactions(kinds) if
                  (not self.account_filter or t['account'] == self.account_filter) and
                  (page != 'Activity' or not self.type_filter or t['kind'] == self.type_filter) and
                  self.transaction_search.casefold() in ' '.join(str(t.get(k) or '') for k in
                    ('note', 'product', 'account', 'created')).casefold()]
            clear_layout(holder)
            self.transaction_table(tx, holder, page=page, searching=bool(self.transaction_search or
                self.account_filter or (page == 'Activity' and self.type_filter)))
        self.search_input.textChanged.connect(lambda _: populate())
        platform.currentIndexChanged.connect(lambda _: populate())
        if kind:
            kind.currentIndexChanged.connect(lambda _: populate())
        populate()

    def transaction_table(self, tx, layout, page='Activity', compact=False, searching=False):
        if page == 'Sales':
            columns = ('Date', 'Product', 'Units', 'Revenue', 'Fee', 'Account')
            rows = [(t['id'], (t['created'][:10], t['product'], t['quantity'], (self.fmt(t['amount']), t['amount']),
                               (self.fmt(t['fee']), t['fee']), t['account'])) for t in tx]
        elif page == 'Expenses':
            columns = ('Date', 'Type', 'Description', 'Amount spent', 'Account')
            rows = [(t['id'], (t['created'][:10], self.t(t['kind']), t['note'] or t['product'],
                               (self.fmt(-t['amount']), -t['amount']), t['account'])) for t in tx]
        else:
            columns = ('Date (UTC)', 'Type', 'Account', 'Amount', 'Fee', 'Details')
            rows = [(t['id'], (t['created'][:16].replace('T', ' '), self.t(t['kind']), t['account'],
                               (self.fmt(t['amount']), t['amount']), (self.fmt(t['fee']), t['fee']),
                               t['note'] or t['product'] or '—')) for t in tx]
        return self.table(columns, rows, layout, compact, page, searching)

    def render_rate_card(self, parent):
        _, layout = card(parent)
        row = QHBoxLayout()
        row.addWidget(label(self.t('Parallel USDT/DZD'), 'sectionTitle'), 1)
        refresh = self.button('Refresh rate', self.refresh_rate, 'sync')
        refresh.setEnabled(not self.rate_busy)
        refresh.setObjectName('refreshRate')
        row.addWidget(refresh)
        layout.addLayout(row)
        quote = self.store.rate_quote()
        if quote:
            status = self.t('Cached quote') if self.rate_error else self.t('Stale quote' if quote.stale() else 'Current quote')
            rate_label = label(f"1 USD ≈ 1 USDT = {quote.rate} DZD  ·  {status}")
            rate_label.setObjectName('rateValue')
            layout.addWidget(rate_label)
            layout.addWidget(label(self.t('Source updated: {time} UTC',
                time=quote.updated_at.strftime('%Y-%m-%d %H:%M')) + '  ·  ' + SOURCE, 'muted', True))
            layout.addWidget(label(self.t('Last fetched: {time} UTC',
                time=quote.fetched_at.strftime('%Y-%m-%d %H:%M')), 'muted'))
            total_row = QHBoxLayout()
            total_row.addWidget(label(self.t('Estimated total in DZD')), 1)
            total = label(self.fmt(self.store.estimated_dzd_total(), 'DZD'), 'sectionTitle')
            total.setObjectName('estimatedDzdTotal')
            total_row.addWidget(total)
            layout.addLayout(total_row)
            if quote.stale():
                layout.addWidget(label(self.t('The source quote is older than 30 minutes. These are stale estimates.'), 'muted', True))
        else:
            layout.addWidget(label(self.t('Rate unavailable. Refresh online to see DZD estimates.'), 'muted', True))
        layout.addWidget(label(self.t('Estimates include all four USD wallets converted to DZD, plus your CCP balance.'), 'muted', True))
        layout.addWidget(label(self.t('USD uses a 1:1 USDT proxy. PayPal cash-out rates may differ. Balances are unchanged.'), 'muted', True))
        if self.rate_error:
            layout.addWidget(label(error_text(self.language, self.rate_error), 'muted', True))

    def render_accounts(self):
        connected = self.binance_is_connected()
        bybit_connected = self.bybit_is_connected()
        self.actions([('Edit balance', self.balance_dialog, 'edit'),
                      ('Transfer / exchange', self.transfer_dialog, 'transfer'),
                      ('Refresh Binance' if connected else 'Connect Binance',
                       self.refresh_binance_balance if connected else self.configure_binance,
                       'sync' if connected else 'link'),
                      ('Refresh Bybit' if bybit_connected else 'Connect Bybit',
                       self.refresh_bybit_balance if bybit_connected else self.configure_bybit,
                       'sync' if bybit_connected else 'link')])
        self.render_rate_card(self.body)
        totals = {currency: sum(a['balance'] for a in self.store.accounts()
                                if a['currency'] == currency) for currency in ('USD', 'DZD')}
        quote = self.store.rate_quote()
        total_frame, total_layout = card()
        total_row = QHBoxLayout()
        for currency in ('USD', 'DZD'):
            item = QVBoxLayout()
            item.addWidget(label(self.t('Total {currency} balance', currency=currency), 'muted'))
            item.addWidget(label(self.fmt(totals[currency], currency), 'sectionTitle'))
            if currency == 'USD':
                estimate = self.fmt(quote.convert(totals['USD']), 'DZD') if quote else self.t('DZD estimate unavailable')
                item.addWidget(label(self.t('Estimated USD total in DZD') + ': ' + estimate, 'muted'))
            total_row.addLayout(item, 1)
        total_layout.addLayout(total_row)
        self.body.addWidget(total_frame)
        grid = QGridLayout()
        grid.setSpacing(18)
        accounts = self.store.accounts()
        colors = {'Binance': '#d7b953', 'Bybit': '#e0b46c', 'PayPal': '#81ace0',
                  'RedotPay': '#dd9399', 'CCP': '#9dbb8b'}
        for i, (name, color) in enumerate(colors.items()):
            frame, layout = card()
            row = QHBoxLayout()
            graphic = label('')
            graphic.setPixmap(icon('accounts', color, 25).pixmap(25, 25))
            row.addWidget(graphic)
            row.addWidget(label(self.t(name), 'sectionTitle'), 1)
            layout.addLayout(row)
            for account in (a for a in accounts if a['name'] == name):
                balance_row = QHBoxLayout()
                balance_row.addWidget(label(account['currency'], 'muted'), 1)
                balance = self.button(self.fmt(account['balance'], account['currency']),
                                      lambda n=name: self.balance_dialog(n), ghost=True)
                balance.setToolTip(self.t('Click to edit balance'))
                balance.setAccessibleName(self.t('Edit balance') + ' · ' + name)
                balance.setObjectName('balance_' + name)
                balance.setStyleSheet('font-size: 21px; font-weight: 650; padding: 0;')
                balance_row.addWidget(balance)
                layout.addLayout(balance_row)
                quote = self.store.rate_quote()
                if account['currency'] == 'USD' and name in CONVERTED_PLATFORMS:
                    estimate = ('≈ ' + self.fmt(quote.convert(account['balance']), 'DZD') if quote
                                else self.t('DZD estimate unavailable'))
                    equivalent = label(estimate, 'muted')
                    equivalent.setObjectName('dzdEstimate_' + name)
                    layout.addWidget(equivalent)
            if name == 'Binance':
                self.render_binance_spot(layout, connected)
            if name == 'Bybit':
                self.render_bybit_unified(layout, bybit_connected)
            if name == 'PayPal':
                layout.addWidget(label(self.t('PayPal cash-out rates may differ.'), 'muted', True))
            layout.addWidget(self.button('Edit balance', lambda n=name: self.balance_dialog(n), 'edit', ghost=True))
            grid.addWidget(frame, i // 2, i % 2)
        self.body.addLayout(grid)
        self.body.addWidget(label(self.t('Manual balances remain separate from the live Binance Spot snapshot.') + '\n'
            + self.t('USD and DZD stay separate. Transfers do not count as sales or spending.'), 'muted', True))
        if connected and self.binance_snapshot is None and not self.binance_busy:
            QTimer.singleShot(0, lambda: self.refresh_binance_balance(notify=False))
        if bybit_connected and self.bybit_snapshot is None and not self.bybit_busy:
            QTimer.singleShot(0, lambda: self.refresh_bybit_balance(notify=False))

    def bybit_is_connected(self):
        try:
            return self.bybit_credentials.exists()
        except BybitError:
            return False

    def render_bybit_unified(self, layout, connected):
        layout.addWidget(label(self.t('Live Bybit Unified and Funding · read only'), 'muted'))
        if not connected:
            layout.addWidget(label(self.t('Connect a read-only Bybit API key to see live Unified balances.'), 'muted', True))
            return
        snapshot = self.bybit_snapshot
        if snapshot is None:
            layout.addWidget(label(self.t('Loading live Bybit balances…') if self.bybit_busy
                                   else self.t('No Bybit balance snapshot yet.'), 'muted', True))
        else:
            equity = Decimal(snapshot['total_equity_usd'])
            wallet = Decimal(snapshot['total_wallet_balance_usd'])
            equity_minor = int((equity * 100).quantize(Decimal('1'), rounding=ROUND_HALF_UP))
            wallet_minor = int((wallet * 100).quantize(Decimal('1'), rounding=ROUND_HALF_UP))
            layout.addWidget(label(self.t('Unified account equity') + ': ' + self.fmt(equity_minor, 'USD'), 'sectionTitle'))
            layout.addWidget(label(self.t('Wallet balance') + ': ' + self.fmt(wallet_minor, 'USD'), 'muted'))
            quote = self.store.rate_quote()
            if quote:
                layout.addWidget(label(self.t('Approximate DZD') + ': ' + self.fmt(quote.convert(equity_minor), 'DZD'), 'muted'))
            balances = snapshot.get('balances', [])
            for row in balances[:10]:
                layout.addWidget(label(row['asset'] + ' · ' + row['equity'] +
                    '  (≈ ' + row['usd_value'] + ' USD, ' + self.t('Wallet balance') + ' ' + row['wallet_balance'] +
                    ', ' + self.t('Locked') + ' ' + row['locked'] + ')', 'muted'))
            if len(balances) > 10:
                layout.addWidget(label(self.t('{count} more assets', count=len(balances) - 10), 'muted'))
            funding_balances = snapshot.get('funding_balances', [])
            layout.addWidget(label(self.t('Funding wallet'), 'sectionTitle'))
            if funding_balances:
                for row in funding_balances[:10]:
                    layout.addWidget(label(row['asset'] + ' · ' + row['wallet_balance'], 'muted'))
                if len(funding_balances) > 10:
                    layout.addWidget(label(self.t('{count} more assets', count=len(funding_balances) - 10), 'muted'))
            elif snapshot.get('funding_error'):
                layout.addWidget(label(self.t(snapshot['funding_error']), 'error', True))
            else:
                layout.addWidget(label(self.t('No Funding wallet balances.'), 'muted'))
            try:
                fetched = datetime.fromisoformat(snapshot['fetched_at'].replace('Z', '+00:00')).astimezone()
                fetched_text = fetched.strftime('%Y-%m-%d %H:%M:%S %Z')
            except (KeyError, TypeError, ValueError):
                fetched_text = snapshot.get('fetched_at', '')
            layout.addWidget(label(self.t('Last Bybit update') + ': ' + fetched_text, 'muted'))
        if self.bybit_error:
            layout.addWidget(label(self.t(self.bybit_error), 'error', True))
        layout.addWidget(self.button('Disconnect Bybit', self.disconnect_bybit, 'close', ghost=True))

    def binance_is_connected(self):
        try:
            return self.binance_credentials.exists()
        except BinanceError:
            return False

    def refresh_connected_exchange_balances(self):
        """Refresh saved exchange connections in the background without prompting."""
        if self.closed or self.restoring_data:
            return
        try:
            if self.binance_credentials.get() is not None:
                self.refresh_binance_balance(notify=False)
        except BinanceError:
            pass
        try:
            if self.bybit_credentials.get() is not None:
                self.refresh_bybit_balance(notify=False)
        except BybitError:
            pass

    def render_binance_spot(self, layout, connected):
        layout.addWidget(label(self.t('Live Binance Spot · read only'), 'muted'))
        if not connected:
            layout.addWidget(label(self.t('Connect a read-only Binance API key to see live Spot balances.'), 'muted', True))
            return
        snapshot = self.binance_snapshot
        if snapshot is None:
            layout.addWidget(label(self.t('Loading live Binance balances…') if self.binance_busy
                                   else self.t('No Binance balance snapshot yet.'), 'muted', True))
        else:
            balances = snapshot.get('balances', [])
            usdt = sum((Decimal(row['total']) for row in balances if row['asset'] == 'USDT'), Decimal(0))
            usdt_minor = int((usdt * 100).quantize(Decimal('1'), rounding=ROUND_HALF_UP))
            layout.addWidget(label(self.t('Spot USDT total') + ': ' + self.fmt(usdt_minor, 'USDT'), 'sectionTitle'))
            quote = self.store.rate_quote()
            if quote:
                layout.addWidget(label(self.t('Approximate DZD') + ': ' + self.fmt(quote.convert(usdt_minor), 'DZD'), 'muted'))
            other_assets = [row for row in balances if row['asset'] != 'USDT']
            for row in other_assets[:10]:
                layout.addWidget(label(row['asset'] + ' · ' + row['total'] +
                    '  (' + self.t('Available') + ' ' + row['free'] + ', ' + self.t('Locked') + ' ' + row['locked'] + ')', 'muted'))
            if len(other_assets) > 10:
                layout.addWidget(label(self.t('{count} more assets', count=len(other_assets) - 10), 'muted'))
            try:
                fetched = datetime.fromisoformat(snapshot['fetched_at'].replace('Z', '+00:00')).astimezone()
                fetched_text = fetched.strftime('%Y-%m-%d %H:%M:%S %Z')
            except (KeyError, TypeError, ValueError):
                fetched_text = snapshot.get('fetched_at', '')
            layout.addWidget(label(self.t('Last Binance update') + ': ' + fetched_text, 'muted'))
        if self.binance_error:
            layout.addWidget(label(self.t(self.binance_error), 'error', True))
        layout.addWidget(self.button('Disconnect Binance', self.disconnect_binance, 'close', ghost=True))

    def configure_binance(self):
        dialog = QDialog(self)
        dialog.setWindowTitle(self.t('Connect Binance read only'))
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.setLayoutDirection(self.layoutDirection())
        layout = QVBoxLayout(dialog)
        layout.addWidget(label(self.t('Use an API key with reading permission only. DigiBytes will query Spot balances; it cannot trade or withdraw.'), 'muted', True))
        api_key = QLineEdit()
        api_key.setPlaceholderText(self.t('Binance API key'))
        secret = QLineEdit()
        secret.setEchoMode(QLineEdit.EchoMode.Password)
        secret.setPlaceholderText(self.t('Binance API secret'))
        layout.addWidget(label(self.t('Binance API key')))
        layout.addWidget(api_key)
        layout.addWidget(label(self.t('Binance API secret')))
        layout.addWidget(secret)
        error = label('', 'error', True)
        error.hide()
        layout.addWidget(error)
        buttons = QHBoxLayout()
        cancel = QPushButton(self.t('Cancel'))
        connect = QPushButton(self.t('Connect'))
        buttons.addWidget(cancel)
        buttons.addStretch()
        buttons.addWidget(connect)
        layout.addLayout(buttons)
        cancel.clicked.connect(dialog.reject)

        def submit():
            key, secret_value = api_key.text().strip(), secret.text().strip()
            if not key or not secret_value:
                error.setText(self.t('Enter the complete Binance API key and secret.'))
                error.show()
                return
            if self.binance_busy:
                return
            self.binance_busy = True
            connect.setEnabled(False)
            error.hide()
            self.status.setText(self.t('Checking Binance read-only access…'))
            def run():
                try:
                    snapshot = BinanceClient(self.binance_credentials).spot_balances(key, secret_value)
                    self.binance_credentials.set(key, secret_value)
                    self.binance_tasks.put((snapshot, '', True))
                except Exception as exc:
                    self.binance_tasks.put((None, str(exc), True))
            threading.Thread(target=run, daemon=True).start()
            api_key.clear()
            secret.clear()
            dialog.accept()
        connect.clicked.connect(submit)
        self.dialogs.append(dialog)
        dialog.finished.connect(lambda _: self.dialogs.remove(dialog) if dialog in self.dialogs else None)
        dialog.open()

    def refresh_binance_balance(self, *, notify=True):
        if self.binance_busy:
            return
        try:
            credentials = self.binance_credentials.get()
        except BinanceError as exc:
            self.binance_error = str(exc)
            if notify:
                self.notify(self.t(str(exc)), error=True)
            if self.page == 'Accounts':
                self.show_page('Accounts')
            return
        if credentials is None:
            self.configure_binance()
            return
        self.binance_busy = True
        self.binance_error = ''
        def run():
            try:
                snapshot = BinanceClient(self.binance_credentials).spot_balances(*credentials)
                self.binance_tasks.put((snapshot, '', notify))
            except Exception as exc:
                self.binance_tasks.put((None, str(exc), notify))
        threading.Thread(target=run, daemon=True).start()

    def disconnect_binance(self):
        box = QMessageBox(QMessageBox.Icon.Question, self.t('Disconnect Binance'),
                          self.t('Remove the saved read-only Binance key from this device?'), parent=self)
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if box.exec() == QMessageBox.StandardButton.Yes:
            try:
                self.binance_credentials.delete()
            except BinanceError as exc:
                self.notify(self.t(str(exc)), error=True)
                return
            self.binance_snapshot = None
            self.binance_error = ''
            self.store.set_setting('binance_spot_snapshot', '')
            self.show_page('Accounts')

    def configure_bybit(self):
        dialog = QDialog(self)
        dialog.setWindowTitle(self.t('Connect Bybit read only'))
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.setLayoutDirection(self.layoutDirection())
        layout = QVBoxLayout(dialog)
        layout.addWidget(label(self.t('Use a system-generated HMAC API key set to Read-Only with access to account balance information. DigiBytes reads Unified and Funding balances only; it cannot trade, transfer, or withdraw.'), 'muted', True))
        api_key = QLineEdit()
        api_key.setPlaceholderText(self.t('Bybit API key'))
        secret = QLineEdit()
        secret.setEchoMode(QLineEdit.EchoMode.Password)
        secret.setPlaceholderText(self.t('Bybit API secret'))
        layout.addWidget(label(self.t('Bybit API key')))
        layout.addWidget(api_key)
        layout.addWidget(label(self.t('Bybit API secret')))
        layout.addWidget(secret)
        error = label('', 'error', True)
        error.hide()
        layout.addWidget(error)
        buttons = QHBoxLayout()
        cancel = QPushButton(self.t('Cancel'))
        connect = QPushButton(self.t('Connect'))
        buttons.addWidget(cancel)
        buttons.addStretch()
        buttons.addWidget(connect)
        layout.addLayout(buttons)
        cancel.clicked.connect(dialog.reject)

        def submit():
            key, secret_value = api_key.text().strip(), secret.text().strip()
            if not key or not secret_value:
                error.setText(self.t('Enter the complete Bybit API key and secret.'))
                error.show()
                return
            if self.bybit_busy:
                return
            self.bybit_busy = True
            connect.setEnabled(False)
            error.hide()
            self.status.setText(self.t('Checking Bybit read-only access…'))
            def run():
                try:
                    snapshot = BybitClient(self.bybit_credentials).combined_balance(key, secret_value)
                    self.bybit_credentials.set(key, secret_value)
                    self.bybit_tasks.put((snapshot, '', True))
                except Exception as exc:
                    self.bybit_tasks.put((None, str(exc), True))
            threading.Thread(target=run, daemon=True).start()
            api_key.clear()
            secret.clear()
            dialog.accept()
        connect.clicked.connect(submit)
        self.dialogs.append(dialog)
        dialog.finished.connect(lambda _: self.dialogs.remove(dialog) if dialog in self.dialogs else None)
        dialog.open()

    def refresh_bybit_balance(self, *, notify=True):
        if self.bybit_busy:
            return
        try:
            credentials = self.bybit_credentials.get()
        except BybitError as exc:
            self.bybit_error = str(exc)
            if notify:
                self.notify(self.t(str(exc)), error=True)
            if self.page == 'Accounts':
                self.show_page('Accounts')
            return
        if credentials is None:
            self.configure_bybit()
            return
        self.bybit_busy = True
        self.bybit_error = ''
        def run():
            try:
                snapshot = BybitClient(self.bybit_credentials).combined_balance(*credentials)
                self.bybit_tasks.put((snapshot, '', notify))
            except Exception as exc:
                self.bybit_tasks.put((None, str(exc), notify))
        threading.Thread(target=run, daemon=True).start()

    def disconnect_bybit(self):
        box = QMessageBox(QMessageBox.Icon.Question, self.t('Disconnect Bybit'),
                          self.t('Remove the saved read-only Bybit key from this device?'), parent=self)
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if box.exec() == QMessageBox.StandardButton.Yes:
            try:
                self.bybit_credentials.delete()
            except BybitError as exc:
                self.notify(self.t(str(exc)), error=True)
                return
            self.bybit_snapshot = None
            self.bybit_error = ''
            self.store.set_setting('bybit_unified_snapshot', '')
            self.show_page('Accounts')

    def filtered_transactions(self, kinds=None):
        return [t for t in self.store.transactions() if t['currency'] == self.currency and
                (kinds is None or t['kind'] in kinds)]

    def focus_search(self):
        if self.search_input:
            self.search_input.setFocus()
            self.search_input.selectAll()

    def saved(self, callback):
        def save(values):
            callback(values)
            self.show_page(self.page)
            self.notify(self.t('Saved successfully') + ' · ' + datetime.now().strftime('%H:%M'))
        return save

    def choices(self, currency=None):
        return {f"{a['name']} · {a['currency']}": a['id'] for a in self.store.accounts()
                if currency is None or a['currency'] == currency}

    @staticmethod
    def selected_id(table):
        selected = table.selectionModel().selectedRows()
        return table.item(selected[0].row(), 0).data(Qt.ItemDataRole.UserRole) if selected else None

    @staticmethod
    def select_id(table, record_id):
        for row in range(table.rowCount()):
            if table.item(row, 0).data(Qt.ItemDataRole.UserRole) == record_id:
                table.selectRow(row)
                break

    def selected_product(self):
        product_id = self.selected_id(self.product_table) if self.product_table else None
        if product_id is None:
            self.notify(self.t('Select a product in the inventory table first.'), error=True)
            return None
        return dict(self.store.product(product_id))

    def product_dialog(self, product=None):
        p = product or {}
        fields = [('Name', p.get('name', ''), None), ('Category', p.get('category', ''), None),
                  ('Unit sale price', f"{p.get('price', 0)/100:.2f}", None),
                  ('Unit cost', f"{p.get('cost', 0)/100:.2f}", None)]
        if not product:
            fields += [('Opening stock', '0', None)]
        fields += [('Product information', p.get('information', ''), 'multiline'),
                   ('How to purchase', p.get('purchase_instructions', ''), 'multiline')]
        return Form(self, self.t('Edit product' if product else 'Add product') + ' · ' + self.currency, fields,
            self.saved(lambda v: self.store.save_product(v['Name'], v['Category'], v['Unit sale price'],
                v['Unit cost'], v.get('Opening stock', '0'), p.get('id'), self.currency,
                information=v['Product information'], purchase_instructions=v['How to purchase'])),
            self.t('Cost edits apply to future sales. Past sales keep their original cost.' if product else
                'Opening stock is inventory you already own. Use Restock for new purchases.'))

    def edit_product(self):
        product = self.selected_product()
        return self.product_dialog(product) if product else None

    def remove_product(self):
        product = self.selected_product()
        if product is None:
            return None
        box = QMessageBox(QMessageBox.Icon.Warning, self.t('Remove product'),
            self.t('Remove {name} and its {stock} remaining units? This cannot be undone. Products with transaction history cannot be removed.').format(
                name=product['name'], stock=product['stock']), parent=self)
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if box.exec() != QMessageBox.StandardButton.Yes:
            return None
        try:
            removed = self.store.delete_product(product['id'])
            self.show_page(self.page)
            self.notify(self.t('Product removed'), detail=removed['name'])
        except (ValueError, sqlite3.Error) as exc:
            self.notify(self.t(str(exc)), error=True)

    def sale_dialog(self):
        products = {self.t('{name} · {count} available', name=p['name'], count=p['stock']): p
                    for p in self.store.products() if p['currency'] == self.currency and p['stock'] > 0}
        if not products:
            self.notify(self.t('Add or restock a product in this currency before recording a sale.'), error=True)
            self.show_page('Inventory')
            return None
        accounts = self.choices(self.currency)
        first = next(iter(products))
        dialog = Form(self, self.t('Record sale') + ' · ' + self.currency, [
            ('Product', first, list(products)), ('Quantity', '1', None),
            ('Unit sale price', f"{products[first]['price']/100:.2f}", None),
            ('Receive into', next(iter(accounts)), list(accounts)), ('Payment fee', '0', None), ('Customer / note', '', None)],
            self.saved(lambda v: self.store.sale(products[v['Product']]['id'], v['Quantity'], v['Unit sale price'],
                accounts[v['Receive into']], v['Payment fee'], v['Customer / note'])), preview='sale')
        dialog.variables['Product'].changed(lambda: dialog.variables['Unit sale price'].set(
            f"{products[dialog.variables['Product'].get()]['price']/100:.2f}"))
        return dialog

    def expense_dialog(self):
        accounts = self.choices(self.currency)
        return Form(self, self.t('Add expense') + ' · ' + self.currency,
            [('Description', '', None), ('Amount', '', None), ('Pay from', next(iter(accounts)), list(accounts))],
            self.saved(lambda v: self.store.expense(accounts[v['Pay from']], v['Amount'], v['Description'])))

    def balance_dialog(self, platform=None):
        accounts = self.choices()
        selected = f'{platform} · {self.currency}' if platform else next(iter(self.choices(self.currency)))
        if platform and selected not in accounts:
            selected = next(key for key in accounts if key.startswith(platform + ' · '))
        balances = {a['id']: a['balance'] for a in self.store.accounts()}
        def amount(key):
            value = balances[accounts[key]]
            return f'{value // 100}.{value % 100:02d}'
        dialog = Form(self, self.t('Edit balance'), [('Account', selected, list(accounts)),
            ('Actual balance', amount(selected), None), ('Reason', self.t('Balance adjustment'), None)],
            self.saved(lambda v: self.store.adjust_balance(accounts[v['Account']], v['Actual balance'], v['Reason'])),
            self.t('Adjustments update balances without changing sales or expenses.'))
        dialog.variables['Account'].changed(lambda: dialog.variables['Actual balance'].set(amount(dialog.variables['Account'].get())))
        return dialog

    def transfer_dialog(self):
        accounts = self.choices()
        return Form(self, self.t('Transfer / exchange'), [('From', list(accounts)[0], list(accounts)),
            ('To', list(accounts)[1], list(accounts)), ('Amount sent (source currency)', '', None),
            ('Fee (source currency)', '0', None), ('Amount received (destination currency)', '', None)],
            self.saved(lambda v: self.store.transfer(accounts[v['From']], accounts[v['To']],
                v['Amount sent (source currency)'], v['Fee (source currency)'],
                v['Amount received (destination currency)'] or None)),
            self.t('For currency exchange, enter the actual amount received. Same-currency transfers receive the sent amount. Fees are charged separately.'))

    def restock_dialog(self):
        product = self.selected_product()
        if not product:
            return None
        accounts = self.choices(product['currency'])
        return Form(self, self.t('Restock {name}', name=product['name']), [('Quantity', '1', None),
            ('Unit purchase cost', f"{product['cost']/100:.2f}", None), ('Pay from', next(iter(accounts)), list(accounts))],
            self.saved(lambda v: self.store.restock(product['id'], v['Quantity'], v['Unit purchase cost'], accounts[v['Pay from']])),
            self.t('Purchases debit the selected account and update the weighted average unit cost.'), preview='purchase')

    def render_settings(self):
        _, appearance = card(self.body)
        self.section_heading(appearance, 'Appearance & language')
        appearance.addWidget(label(self.t('English or Arabic. Your choice is saved on this device.'), 'muted'))
        appearance.addWidget(label('Ctrl+N · ' + self.t('New product') + '     Ctrl+F · ' + self.t('Search')
            + '     Ctrl+R · ' + self.t('Sync now'), 'muted'))
        _, payments = card(self.body)
        self.section_heading(payments, 'Automatic customer payments')
        configured = bool(self.store.setting('payment_service_url'))
        try:
            configured = configured and bool(self.payment_credentials.get())
        except PaymentServiceError:
            configured = False
        payments.addWidget(label(self.t('Create hosted payment links and record a sale to the matching platform after its verified payment notification.'), 'muted', True))
        payments.addWidget(label(self.t('RedotPay checkout is the first connected provider. Binance Pay, Bybit Pay and PayPal require their merchant API adapters. CCP remains manual.'), 'muted', True))
        payments.addWidget(label(self.t('Payment API token is stored in the operating system credential store; provider secrets stay on the backend.'), 'muted', True))
        self.payment_controls = self.actions([
            ('Connect payment backend' if not configured else 'Update payment backend', self.configure_payment_service, 'globe'),
            ('Disconnect payment backend', self.disconnect_payment_service, 'close'),
        ], payments)
        self.payment_controls[1].setEnabled(configured)
        _, cloud = card(self.body)
        row = QHBoxLayout()
        row.addWidget(label(self.t('Google Sheets'), 'sectionTitle'), 1)
        connected = self.google.tokens.exists() and self.store.setting('google_reauth_required') != '1'
        row.addWidget(label(self.t('Connected' if connected else 'Not connected'), 'pill'))
        cloud.addLayout(row)
        cloud.addWidget(label(self.t('Publish a read-only mirror of your business records, including notes. Edits in Sheets are overwritten, not imported.'), 'muted', True))
        cloud.addWidget(label(self.t('Sign in securely in your web browser. Approve Google Sheets access, then return to DigiBytes.'), 'muted', True))
        cloud.addWidget(label(self.t('Choose which categories are included in Google Sheets sync and CSV report export. SQL backups always include the complete store.'), 'muted', True))
        self.data_selection_summary = label('', 'muted', True)
        cloud.addWidget(self.data_selection_summary)
        self.update_data_selection_summary()
        self.actions([('Choose data to sync/export', self.choose_data_selection, 'edit')], cloud)
        cloud.addWidget(label(self.t('Unselected categories are not sent. Existing Sheets tabs are left unchanged.'), 'muted', True))
        self.google_controls = self.actions([('Sign in with Google', self.connect_google, 'globe'),
            ('Sync now', self.sync, 'sync')], cloud)
        if not self.google.credentials.exists():
            cloud.addWidget(label(self.t('Google sign-in is not configured for this installation. The app maintainer must register DigiBytes with Google.'), 'muted', True))
        if self.auth_pending:
            cloud.addWidget(label(self.t('Waiting for browser approval. This window updates automatically when you finish.'), 'muted', True))
            auth_actions = QHBoxLayout()
            open_browser = self.button('Open sign-in page', lambda: webbrowser.open(self.auth_url), 'globe')
            open_browser.setEnabled(bool(self.auth_url))
            auth_actions.addWidget(open_browser)
            copy_link = self.button('Copy sign-in link', lambda: QApplication.clipboard().setText(self.auth_url), 'link')
            copy_link.setEnabled(bool(self.auth_url))
            auth_actions.addWidget(copy_link)
            cancel = self.button('Cancel sign-in', self.auth_cancel.set, 'close')
            auth_actions.addWidget(cancel)
            cloud.addLayout(auth_actions)
        cloud.addWidget(label(self.t('Last sync: {time}', time=self.store.setting('last_sync', self.t('Never'))), 'muted'))
        auto = QPushButton()

        def auto_title():
            auto.setText(self.t('Disable automatic sync' if self.store.setting('auto_sync') == '1' else 'Enable automatic sync'))

        def toggle_auto():
            self.store.set_setting('auto_sync', '0' if self.store.setting('auto_sync') == '1' else '1')
            auto_title()
        auto.clicked.connect(toggle_auto)
        auto_title()
        cloud.addWidget(auto)
        self.google_controls += self.actions([('Open spreadsheet', self.open_sheet, 'link'),
            ('New report', self.new_report, 'plus'), ('Disconnect', self.disconnect_google, 'close')], cloud)
        for control in self.google_controls:
            control.setEnabled(not self.busy)
        _, backup = card(self.body)
        self.section_heading(backup, 'Local data & backups')
        backup.addWidget(label(self.t('Backups contain your store data. Keep a copy somewhere safe.'), 'muted', True))
        path = label(self.store.path, 'muted', True)
        path.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        backup.addWidget(path)
        self.actions([('Back up database', self.backup, 'shield'), ('Export CSV', self.export_csv, 'download')], backup)
        backup.addWidget(label(self.t('Move your complete store to another device with a SQL export. Google sign-in credentials are not included.'), 'muted', True))
        self.actions([('Export all data (.sql)', self.export_sql, 'download'),
                      ('Import data (.sql)', self.import_sql, 'inventory')], backup)
        archived = self.store.archived_accounts()
        if archived:
            _, legacy = card(self.body)
            self.section_heading(legacy, 'Archived DZD accounts')
            legacy.addWidget(label(self.t('Old platform DZD accounts are read-only. Their balances and history are preserved in exports and excluded from current totals.'), 'muted', True))
            for account in archived:
                legacy.addWidget(label(account['name'] + ' · ' + self.fmt(account['balance'], 'DZD')))

    def supplier_dialog(self):
        workspace = SupplierWorkspace(self)
        workspace.finished.connect(lambda _: self.show_page('Inventory')
                                   if not self.closed and self.page == 'Inventory' else None)
        return workspace

    def set_busy(self, busy):
        self.busy = busy
        self.progress.setVisible(busy)
        self.sync_button.setEnabled(not busy)
        if self.page == 'Settings':
            for control in self.google_controls:
                control.setEnabled(not busy)

    def background(self, work, done, message, quiet=False):
        if self.busy:
            return
        self.set_busy(True)
        self.quiet_task = quiet
        self.status.setText(self.t(message))
        def run():
            try:
                self.tasks.put((done, work(), None))
            except Exception as exc:
                self.tasks.put((done, None, str(exc)))
        threading.Thread(target=run, daemon=True).start()

    def poll_tasks(self):
        if self.restoring_data:
            return
        while not self.binance_tasks.empty():
            snapshot, error, notify_user = self.binance_tasks.get_nowait()
            self.binance_busy = False
            self.binance_error = error or ''
            if snapshot is not None:
                self.binance_snapshot = snapshot
                self.store.set_setting('binance_spot_snapshot', json.dumps(snapshot, separators=(',', ':')))
                self.binance_error = ''
                if notify_user:
                    self.notify(self.t('Binance Spot balance updated.'))
            elif notify_user:
                self.notify(self.t(error), error=True)
            if self.page == 'Accounts':
                self.show_page('Accounts')
        while not self.bybit_tasks.empty():
            snapshot, error, notify_user = self.bybit_tasks.get_nowait()
            self.bybit_busy = False
            self.bybit_error = error or ''
            if snapshot is not None:
                self.bybit_snapshot = snapshot
                self.store.set_setting('bybit_unified_snapshot', json.dumps(snapshot, separators=(',', ':')))
                self.bybit_error = ''
                if notify_user:
                    self.notify(self.t('Bybit balances updated.'))
            elif notify_user:
                self.notify(self.t(error), error=True)
            if self.page == 'Accounts':
                self.show_page('Accounts')
        while not self.rate_tasks.empty():
            quote, error = self.rate_tasks.get_nowait()
            self.rate_busy = False
            self.rate_error = error or ''
            if quote is not None:
                self.store.set_setting('parallel_rate', quote.to_json())
            if self.page in ('Overview', 'Accounts'):
                self.show_page(self.page)
        while not self.tasks.empty():
            callback, result, error = self.tasks.get_nowait()
            if callback == 'created':
                self.store.set_setting('spreadsheet_id', result)
                continue
            if callback == 'authorization':
                self.auth_url, opened = result
                if self.page == 'Settings':
                    self.show_page('Settings')
                if not opened:
                    self.notify(self.t('Open the sign-in page or copy the link into your browser.'))
                continue
            was_auth = self.auth_pending
            self.auth_pending = False
            self.auth_url = ''
            self.set_busy(False)
            if was_auth and self.page == 'Settings':
                self.show_page('Settings')
            if error:
                message = error_text(self.language, error)
                title = self.t('Google connection' if was_auth else 'Sync failed')
                self.status.setText(title + ' · ' + message)
                if not self.quiet_task:
                    self.notify(title, error=True, detail=message)
            else:
                callback(result)

    def poll_telegram_pairing_notice(self):
        notice = self.store.setting('ai_telegram_pairing_notice')
        if not notice or notice == self.telegram_notice_seen:
            return
        self.telegram_notice_seen = notice
        try:
            value = json.loads(notice)
        except (TypeError, ValueError):
            return
        event = value.get('event')
        if event == 'paired':
            self.notify(self.t('A Telegram chat was paired with DigiBytes.'))
        elif event == 'blocked_attempt':
            self.notify(self.t('A new Telegram pairing attempt was blocked.'), error=True,
                        detail='Chat ID: ' + str(value.get('chat_id', '')))
        elif event == 'disconnected':
            self.notify(self.t('Telegram access was disconnected.'))

    def refresh_rate(self):
        if self.rate_busy or self.closed or self.restoring_data:
            return
        self.rate_busy = True
        for button in self.findChildren(QPushButton, 'refreshRate'):
            button.setEnabled(False)
        def run():
            try:
                self.rate_tasks.put((fetch_rate(), None))
            except Exception as exc:
                self.rate_tasks.put((None, str(exc)))
        threading.Thread(target=run, daemon=True).start()

    def connect_google(self):
        if self.busy or self.restoring_data:
            return
        if not self.google.configure_from_environment():
            self.show_page('Settings')
            self.notify(self.t('Google sign-in is not configured for this installation. The app maintainer must register DigiBytes with Google.'), error=True)
            return
        self.auth_cancel.clear()
        self.auth_url = ''
        self.auth_pending = True
        self.show_page('Settings')
        language = self.language
        self.background(lambda: self.google.connect(
            on_authorization=lambda url, opened: self.tasks.put(('authorization', (url, opened), None)),
            cancelled=self.auth_cancel, language=language),
            lambda _: self.connected(), 'Waiting for Google sign-in in your browser…')

    def configure_payment_service(self):
        dialog = QDialog(self)
        dialog.setWindowTitle(self.t('Connect payment backend'))
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.setLayoutDirection(self.layoutDirection())
        layout = QVBoxLayout(dialog)
        layout.addWidget(label(self.t('Enter the deployed HTTPS backend URL and its access token. The token is saved only in your operating system credential store.'), 'muted', True))
        url = QLineEdit(self.store.setting('payment_service_url'))
        url.setPlaceholderText('https://your-payment-api.example')
        layout.addWidget(label(self.t('Payment backend URL')))
        layout.addWidget(url)
        token = QLineEdit()
        token.setEchoMode(QLineEdit.EchoMode.Password)
        token.setPlaceholderText(self.t('Payment API token'))
        layout.addWidget(label(self.t('Payment API token')))
        layout.addWidget(token)
        error = label('', 'error', True)
        error.hide()
        layout.addWidget(error)
        buttons = QHBoxLayout()
        cancel = QPushButton(self.t('Cancel'))
        save = QPushButton(self.t('Connect'))
        buttons.addWidget(cancel)
        buttons.addStretch()
        buttons.addWidget(save)
        layout.addLayout(buttons)
        cancel.clicked.connect(dialog.reject)

        def save_settings():
            try:
                if not token.text():
                    raise PaymentServiceError('Enter the complete payment API token.')
                PaymentServiceClient(url.text(), self.payment_credentials)
                self.payment_credentials.set(token.text())
                self.store.set_setting('payment_service_url', url.text().strip().rstrip('/'))
                dialog.accept()
                self.show_page('Settings')
                self.notify(self.t('Payment backend connected.'))
            except (PaymentServiceError, ValueError) as exc:
                error.setText(self.t(str(exc)))
                error.show()
        save.clicked.connect(save_settings)
        self.dialogs.append(dialog)
        dialog.finished.connect(lambda _: self.dialogs.remove(dialog) if dialog in self.dialogs else None)
        dialog.open()

    def disconnect_payment_service(self):
        box = QMessageBox(QMessageBox.Icon.Question, self.t('Disconnect payment backend'),
                          self.t('Automatic customer payment verification will stop on this device.'), parent=self)
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if box.exec() == QMessageBox.StandardButton.Yes:
            self.payment_credentials.delete()
            self.store.set_setting('payment_service_url', '')
            self.show_page('Settings')

    def connected(self):
        self.store.set_setting('google_reauth_required', '0')
        self.show_page('Settings')
        self.notify(self.t('Google connected. Ready to sync.'))

    def sync(self, quiet=False):
        if self.busy or self.restoring_data:
            return
        if not self.google.tokens.exists() or self.store.setting('google_reauth_required') == '1':
            self.show_page('Settings')
            self.notify(self.t('Connect your Google account first.'), error=True)
            return
        selected = self.selected_data_categories()
        if not selected:
            if not quiet:
                self.notify(self.t('Select at least one data category to sync.'), error=True)
            return
        report = {name: rows for name, rows in self.store.report().items() if name in selected}
        spreadsheet_id = self.store.setting('spreadsheet_id')
        self.background(lambda: self.google.publish(report, spreadsheet_id,
            lambda new_id: self.tasks.put(('created', new_id, None))), self.synced,
            'Publishing reports to Google Sheets…', quiet)

    def synced(self, spreadsheet_id):
        self.store.set_setting('spreadsheet_id', spreadsheet_id)
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        self.store.set_setting('last_sync', now)
        if self.page == 'Settings':
            self.show_page('Settings')
        if self.quiet_task:
            self.status.setText(self.t('Google Sheets synced') + ' · ' + now)
        else:
            self.notify(self.t('Google Sheets synced') + ' · ' + now)

    def auto_sync(self):
        if (not self.busy and not self.restoring_data and self.google.tokens.exists()
                and self.store.setting('google_reauth_required') != '1' and self.store.setting('auto_sync') == '1'
                and self.selected_data_categories()):
            self.sync(quiet=True)

    def selected_data_categories(self):
        raw = self.store.setting('data_categories', '')
        if not raw:
            return DEFAULT_DATA_CATEGORIES
        try:
            values = json.loads(raw)
        except (TypeError, ValueError):
            return DEFAULT_DATA_CATEGORIES
        if not isinstance(values, list):
            return DEFAULT_DATA_CATEGORIES
        return tuple(name for name in DATA_CATEGORIES if name in values)

    def update_data_selection_summary(self):
        if hasattr(self, 'data_selection_summary'):
            selected = self.selected_data_categories()
            text = ', '.join(self.t(name) for name in selected) if selected else self.t('None selected')
            self.data_selection_summary.setText(self.t('Selected categories: {categories}', categories=text))

    def choose_data_selection(self):
        dialog = QDialog(self)
        dialog.setWindowTitle(self.t('Choose data to sync/export'))
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.setLayoutDirection(self.layoutDirection())
        dialog.resize(460, 470)
        layout = QVBoxLayout(dialog)
        layout.addWidget(label(self.t('Select the business data to include in Google Sheets sync and CSV report export.'), 'muted', True))
        items = QListWidget()
        selected = set(self.selected_data_categories())
        for category in DATA_CATEGORIES:
            item = QListWidgetItem(self.t(category))
            item.setData(Qt.ItemDataRole.UserRole, category)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if category in selected else Qt.CheckState.Unchecked)
            items.addItem(item)
        layout.addWidget(items, 1)
        controls = QHBoxLayout()
        select_all = QPushButton(self.t('Select all'))
        clear = QPushButton(self.t('Clear selection'))
        controls.addWidget(select_all)
        controls.addWidget(clear)
        controls.addStretch()
        layout.addLayout(controls)
        actions = QHBoxLayout()
        cancel = QPushButton(self.t('Cancel'))
        save = QPushButton(self.t('Save selection'))
        save.setObjectName('primary')
        actions.addWidget(cancel)
        actions.addStretch()
        actions.addWidget(save)
        layout.addLayout(actions)
        select_all.clicked.connect(lambda: [items.item(i).setCheckState(Qt.CheckState.Checked)
                                            for i in range(items.count())])
        clear.clicked.connect(lambda: [items.item(i).setCheckState(Qt.CheckState.Unchecked)
                                       for i in range(items.count())])
        cancel.clicked.connect(dialog.reject)

        def save_selection():
            values = [items.item(i).data(Qt.ItemDataRole.UserRole)
                      for i in range(items.count())
                      if items.item(i).checkState() == Qt.CheckState.Checked]
            self.store.set_setting('data_categories', json.dumps(values, separators=(',', ':')))
            dialog.accept()
            self.update_data_selection_summary()
            self.notify(self.t('Data selection saved'))

        save.clicked.connect(save_selection)
        self.dialogs.append(dialog)
        dialog.finished.connect(lambda _result: self.dialogs.remove(dialog) if dialog in self.dialogs else None)
        dialog.open()
        return dialog

    def open_sheet(self):
        sheet = self.store.setting('spreadsheet_id')
        if sheet:
            webbrowser.open('https://docs.google.com/spreadsheets/d/' + sheet)
        else:
            self.notify(self.t('Connect Google and sync to create your spreadsheet.'))

    def new_report(self):
        if self.busy:
            return
        prompt = QMessageBox(self)
        prompt.setWindowTitle(self.t('New report'))
        prompt.setTextFormat(Qt.TextFormat.PlainText)
        prompt.setText(self.t('Keep the existing spreadsheet and create a new one on the next sync?'))
        confirm = prompt.addButton(self.t('New report'), QMessageBox.ButtonRole.AcceptRole)
        cancel = prompt.addButton(self.t('Cancel'), QMessageBox.ButtonRole.RejectRole)
        prompt.setDefaultButton(cancel)
        prompt.exec()
        if prompt.clickedButton() == confirm:
            self.store.set_setting('spreadsheet_id', '')
            self.notify(self.t('Next sync will create a new spreadsheet.'))

    def disconnect_google(self):
        if not self.busy:
            self.google.disconnect()
            self.store.set_setting('auto_sync', '0')
            self.store.set_setting('spreadsheet_id', '')
            self.show_page('Settings')
            self.notify(self.t('Disconnected locally. You can revoke access in your Google Account.'))

    def backup(self):
        filename = 'digibytes-' + datetime.now().strftime('%Y%m%d-%H%M%S') + '.sqlite3'
        path, _ = QFileDialog.getSaveFileName(self, self.t('Back up database'), filename, 'SQLite (*.sqlite3)')
        if path:
            try:
                self.store.backup(path)
                self.notify(self.t('Database backup saved'), detail=path)
            except (OSError, ValueError, sqlite3.Error) as exc:
                self.notify(self.t('Backup failed'), error=True, detail=error_text(self.language, exc))

    def export_csv(self):
        directory = QFileDialog.getExistingDirectory(self, self.t('Choose a folder for CSV reports'))
        if directory:
            try:
                selected = self.selected_data_categories()
                if not selected:
                    self.notify(self.t('Select at least one data category to export.'), error=True)
                    return
                folder = Path(directory) / ('digibytes-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
                folder.mkdir()
                for name, rows in self.store.report().items():
                    if name not in selected:
                        continue
                    with (folder / (name.lower() + '.csv')).open('w', newline='', encoding='utf-8-sig') as file:
                        csv.writer(file).writerows([["'" + v if isinstance(v, str) and
                            v.lstrip().startswith(('=', '+', '-', '@')) else v for v in row] for row in rows])
                self.notify(self.t('CSV reports saved'), detail=str(folder))
            except OSError as exc:
                self.notify(self.t('Export failed'), error=True, detail=str(exc))

    def export_sql(self):
        filename = 'digibytes-' + datetime.now().strftime('%Y%m%d-%H%M%S') + '.sql'
        path, _ = QFileDialog.getSaveFileName(self, self.t('Export all data (.sql)'), filename, 'SQL (*.sql)')
        if not path:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self.store.export_sql(path)
            self.notify(self.t('SQL backup exported'), detail=path)
        except (ValueError, OSError, sqlite3.Error) as exc:
            self.notify(self.t('Export failed'), error=True, detail=error_text(self.language, exc))
        finally:
            QApplication.restoreOverrideCursor()

    def import_sql(self):
        if self.busy or self.restoring_data or (self.ai_panel is not None and self.ai_panel.busy):
            self.notify(self.t('Finish the current operation before importing data.'), error=True)
            return
        self.restoring_data = True
        try:
            path, _ = QFileDialog.getOpenFileName(self, self.t('Import data (.sql)'), '', 'SQL (*.sql)')
            if not path:
                return
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                preview = self.store.inspect_sql(path)
            finally:
                QApplication.restoreOverrideCursor()
            prompt = QMessageBox(self)
            prompt.setWindowTitle(self.t('Replace current store?'))
            prompt.setTextFormat(Qt.TextFormat.PlainText)
            prompt.setIcon(QMessageBox.Icon.Warning)
            prompt.setText(self.t('Import {products} products, {accounts} accounts, {archived} archived accounts, {transactions} transactions, {clients} clients and {notes} notes?',
                products=preview.products, accounts=preview.accounts, archived=preview.archived_accounts,
                transactions=preview.transactions, clients=preview.clients, notes=preview.notes))
            prompt.setInformativeText(self.t('This replaces your current store. A recovery backup is created first. You will need to sign in to Google again.'))
            restore = prompt.addButton(self.t('Replace and import'), QMessageBox.ButtonRole.AcceptRole)
            cancel = prompt.addButton(self.t('Cancel'), QMessageBox.ButtonRole.RejectRole)
            prompt.setDefaultButton(cancel)
            prompt.exec()
            if prompt.clickedButton() != restore:
                return
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                _, recovery = self.store.import_sql(path, preview.digest)
                if self.ai_panel is not None:
                    self.ai_panel.reset_session()
            finally:
                QApplication.restoreOverrideCursor()
            try:
                self.google.disconnect()
            except OSError:
                # The restored reauthorization flag still blocks stale tokens from syncing.
                pass
            self.currency = self.store.setting('currency', 'USD')
            self.language = self.store.setting('language', 'en')
            self.search_text = self.transaction_search = self.type_filter = self.account_filter = ''
            self.create_shell()
            self.setWindowTitle('DigiBytes · ' + self.t('Store Manager'))
            self.show_page('Settings')
            self.notify(self.t('SQL data imported. Sign in to Google again to sync.'),
                        detail=self.t('Recovery backup: {path}', path=str(recovery)))
        except (ValueError, OSError, sqlite3.Error) as exc:
            self.notify(self.t('SQL import failed'), error=True, detail=error_text(self.language, exc))
        finally:
            self.restoring_data = False

    def closeEvent(self, event):
        if any(getattr(dialog, 'operation_pending', False) for dialog in self.dialogs):
            event.ignore()
            return
        if self.restoring_data:
            event.ignore()
            return
        if self.busy:
            if self.auth_pending:
                self.auth_cancel.set()
            self.notify(self.t('Wait for the current Google operation to finish before closing.'), error=True)
            event.ignore()
            return
        for dialog in list(self.dialogs):
            dialog.reject()
        self.closed = True
        if self.ai_panel is not None:
            self.ai_panel.shutdown()
            self.ai_panel.deleteLater()
        self.poll_timer.stop()
        self.telegram_notice_timer.stop()
        self.sync_timer.stop()
        self.rate_timer.stop()
        self.store.close()
        event.accept()


def main():
    parser = argparse.ArgumentParser(description='DigiBytes desktop store manager')
    parser.add_argument('--database', type=Path, help='Use a separate SQLite database')
    args = parser.parse_args()
    application = QApplication.instance() or QApplication(sys.argv[:1])
    application.setApplicationName('DigiBytes')
    application.setOrganizationName('DigiBytes')
    application.setStyle('Fusion')
    window = App(args.database)
    window.show()
    return application.exec()
