"""Desktop supplier catalogue, purchase recovery, delivery and deposit screens."""

import json
from pathlib import Path
import queue
import sqlite3
import threading
import uuid

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog,
    QDoubleSpinBox, QFileDialog, QHBoxLayout, QHeaderView, QLineEdit,
    QMessageBox, QPlainTextEdit, QPushButton, QSpinBox, QTableWidget,
    QTableWidgetItem, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget, QScrollArea,
)

from .forms import label
from .quickdigi import QuickDigiClient, SupplierCredentials, SupplierError
from .store import data_directory
from .supplier_dialog import SupplierDialog
from .supplier_trading import SupplierJournal, SupplierTrading, cents, payable_instructions, price, purchase_body


BINANCE_ID = '776061494'
BEP20_ADDRESS = '0xa255bef31abe666abc23e89a1c055fdceb5c24ba'


def table(headings, translate):
    widget = QTableWidget(0, len(headings))
    widget.setHorizontalHeaderLabels([translate(s) for s in headings])
    widget.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    widget.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    widget.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    widget.verticalHeader().hide()
    widget.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    widget.horizontalHeader().setStretchLastSection(True)
    widget.setAlternatingRowColors(True)
    return widget


class SupplierWorkspace(QDialog):
    def __init__(self, parent, *, client=None, credentials=None, journal=None):
        super().__init__(parent)
        self.owner, self.t, self.dialogs = parent, parent.t, parent.dialogs
        self.client = client or QuickDigiClient()
        self.credentials = credentials or SupplierCredentials()
        self.journal = journal or SupplierJournal(data_directory() / 'quickdigi.sqlite3')
        self.trading = SupplierTrading(self.client, self.credentials, self.journal)
        self.operation_pending = False
        self.results = queue.Queue()
        self.items = []
        self.child_dialogs = []
        self.setWindowTitle(self.t('QuickDigi supplier'))
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setLayoutDirection(parent.layoutDirection())
        self.resize(1120, 760)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(12)
        layout.addWidget(label(self.t('QuickDigi supplier'), 'formTitle'))
        layout.addWidget(label(self.t('Supplier payments use USDT. Resale prices use a 1:1 USD tracking estimate. Margins are before fees.'), 'muted', True))
        self.toolbar = QWidget()
        tools = QHBoxLayout(self.toolbar)
        tools.setContentsMargins(0, 0, 0, 0)
        self.add_button(tools, 'Connect QuickDigi', self.connect_supplier)
        self.add_button(tools, 'Refresh supplier', self.refresh_supplier)
        self.add_button(tools, 'Export supplier journal', self.export_journal)
        self.add_button(tools, 'Import supplier journal', self.import_journal)
        tools.addStretch()
        layout.addWidget(self.toolbar)
        self.status = label(self.t('Connect your key and refresh to load the supplier catalogue.'), 'muted', True)
        layout.addWidget(self.status)
        self.error = label('', 'error', True)
        self.error.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.error.hide()
        layout.addWidget(self.error)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        self.catalog_tab()
        self.orders_tab()
        self.wallet_tab()
        self.close_button = QPushButton(self.t('Close'))
        self.close_button.clicked.connect(self.reject)
        layout.addWidget(self.close_button)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(50)
        parent.dialogs.append(self)
        self.finished.connect(lambda _: parent.dialogs.remove(self) if self in parent.dialogs else None)
        self.finished.connect(self.timer.stop)
        self.load_operations()
        self.open()

    def add_button(self, layout, title, callback):
        button = QPushButton(self.t(title))
        button.clicked.connect(lambda checked=False: callback())
        layout.addWidget(button)
        return button

    def tab(self, title):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setSpacing(12)
        self.tabs.addTab(widget, self.t(title).replace('&', '&&'))
        return layout

    def catalog_tab(self):
        layout = self.tab('Supplier catalogue')
        self.search = QLineEdit()
        self.search.setPlaceholderText(self.t('Search products'))
        self.search.textChanged.connect(self.render_catalog)
        layout.addWidget(self.search)
        self.catalog_table = table(('Product name', 'Supplier price (USDT)', 'Margin (USD)', 'Selling price (USD)', 'Stock', 'Status'), self.t)
        self.catalog_table.itemSelectionChanged.connect(self.show_description)
        layout.addWidget(self.catalog_table, 1)
        self.description = label('', 'muted', True)
        layout.addWidget(self.description)
        row = QHBoxLayout()
        row.addWidget(label(self.t('Margin per unit (USD, minimum $4)')))
        self.margin = QDoubleSpinBox()
        self.margin.setRange(4, 1_000_000_000)
        self.margin.setDecimals(2)
        self.margin.setValue(4)
        row.addWidget(self.margin)
        self.add_button(row, 'Save product margin', self.save_margin)
        self.add_button(row, 'Add to inventory', self.add_inventory)
        self.add_button(row, 'Review purchase', self.review_purchase)
        layout.addLayout(row)
        layout.addWidget(label(self.t('Each product remembers its own margin. Increase it for higher-priced products. Supplier stock is not your owned stock.'), 'muted', True))

    def orders_tab(self):
        layout = self.tab('Orders & deposits')
        self.operations = table(('Type', 'Reference', 'Product name', 'Status', 'Supplier ID', 'Expected margin (USD)'), self.t)
        layout.addWidget(self.operations, 1)
        row = QHBoxLayout()
        self.add_button(row, 'Refresh operation', self.refresh_operation)
        self.add_button(row, 'Recover saved request', self.recover_operation)
        self.add_button(row, 'Private delivery', self.read_delivery)
        self.add_button(row, 'Deposit instructions', self.read_deposit)
        layout.addLayout(row)
        layout.addWidget(label(self.t('Recover retries the original request and identity. Failed, pending, or review status does not prove a refund. Never create a replacement purchase to check progress.'), 'muted', True))
        layout.addWidget(label(self.t('Expected margin is a quote before fees, not received profit. Record verified sales and expenses in the main ledger separately.'), 'muted', True))

    def wallet_tab(self):
        layout = self.tab('Wallet & deposits')
        self.wallet = label(self.t('Refresh supplier to read your wallet.'), 'sectionTitle', True)
        layout.addWidget(self.wallet)
        layout.addWidget(label(self.t('Deposits fund your QuickDigi supplier wallet. Creating instructions does not transfer money or credit the balance.'), 'muted', True))
        row = QHBoxLayout()
        self.add_button(row, 'Deposit USDT', self.review_deposit)
        self.add_button(row, 'Read active deposit', self.read_active_deposit)
        layout.addLayout(row)
        layout.addWidget(label(self.t('Customer payments & profits'), 'sectionTitle'))
        layout.addWidget(label(self.t('QuickDigi documents no withdrawal API. Your resale margin is collected with customer payments in your receiving account; it is not held as a separate QuickDigi profit balance.'), 'muted', True))
        for title, value in (('Binance ID', BINANCE_ID), ('USDT BEP20 address', BEP20_ADDRESS)):
            layout.addWidget(label(self.t(title)))
            row = QHBoxLayout()
            field = QLineEdit(value)
            field.setReadOnly(True)
            field.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
            row.addWidget(field)
            self.add_button(row, 'Copy', lambda text=value: QApplication.clipboard().setText(text))
            layout.addLayout(row)
        layout.addWidget(label(self.t('Verify customer payments yourself. Withdraw or transfer from Binance or your wallet using its own app. DigiBytes does not hold signing keys or execute withdrawals.'), 'muted', True))
        layout.addStretch()

    def connect_supplier(self):
        SupplierDialog(self, client=self.client, credentials=self.credentials, journal=self.journal)

    def work(self, action, done=None):
        if self.operation_pending:
            return
        self.operation_pending = True
        self.error.hide()
        self.status.setText(self.t('Working…'))
        self.tabs.setEnabled(False)
        self.toolbar.setEnabled(False)
        self.close_button.setEnabled(False)

        def run():
            try:
                self.results.put((action(), None, done))
            except SupplierError as exc:
                self.results.put((None, exc, done))
            except Exception:
                self.results.put((None, SupplierError('Operation could not be completed. Inspect saved operations before retrying.'), done))
        threading.Thread(target=run, daemon=True).start()

    def poll(self):
        try:
            result, error, done = self.results.get_nowait()
        except queue.Empty:
            return
        self.operation_pending = False
        self.tabs.setEnabled(True)
        self.toolbar.setEnabled(True)
        self.close_button.setEnabled(True)
        self.load_operations()
        if error:
            self.status.setText(self.t('Operation failed. Check the saved operation before retrying.'))
            self.show_error(error)
        else:
            self.status.setText(self.t('Done'))
            try:
                if done:
                    done(result)
            except (SupplierError, ValueError, OSError, sqlite3.Error) as exc:
                self.show_error(exc)

    def show_error(self, error):
        self.error.setText(error.describe(self.t) if isinstance(error, SupplierError) else self.t(str(error)))
        self.error.show()

    def refresh_supplier(self):
        def fetch():
            key = self.credentials.get()
            if not key:
                raise SupplierError('Connect your QuickDigi API key first.')
            return self.client.balance(key), self.trading.catalog()

        def done(result):
            balance, self.items = result
            self.wallet.setText(self.t('Available') + ': ' + balance['available_usdt'] + ' USDT\n'
                                + self.t('Reserved') + ': ' + balance['reserved_usdt'] + ' USDT')
            self.render_catalog()
        self.work(fetch, done)

    def render_catalog(self):
        selected = self.selected_product()
        selected_id = selected['id'] if selected else None
        needle = self.search.text().casefold()
        items = [item for item in self.items if needle in (item['name'] + ' ' + (item.get('description') or '')).casefold()]
        self.catalog_table.setRowCount(0)
        for index, item in enumerate(items):
            margin = self.journal.margin(item['id'])
            values = (item['name'], item['unit_price_usdt'], price(margin),
                      price(cents(item['unit_price_usdt']) + margin),
                      self.t('Unlimited') if item.get('stock') is None else str(item['stock']),
                      self.t('Available' if item['available'] else 'Unavailable'))
            self.catalog_table.insertRow(index)
            for col, value in enumerate(values):
                cell = QTableWidgetItem(value)
                cell.setData(Qt.ItemDataRole.UserRole, item['id'])
                self.catalog_table.setItem(index, col, cell)
        if items:
            self.catalog_table.selectRow(next((i for i, item in enumerate(items) if item['id'] == selected_id), 0))

    def selected_product(self):
        row = self.catalog_table.currentRow()
        cell = self.catalog_table.item(row, 0) if row >= 0 else None
        return next((p for p in self.items if cell and p['id'] == cell.data(Qt.ItemDataRole.UserRole)), None)

    def show_description(self):
        item = self.selected_product()
        self.description.setText((item.get('description') or '')[:2000] if item else '')
        if item:
            self.margin.setValue(self.journal.margin(item['id']) / 100)

    def save_margin(self):
        item = self.selected_product()
        if item:
            self.journal.set_margin(item['id'], round(self.margin.value() * 100))
            self.render_catalog()

    def add_inventory(self):
        item = self.selected_product()
        if item:
            try:
                margin = round(self.margin.value() * 100)
                self.owner.store.save_product(item['name'], 'QuickDigi', price(cents(item['unit_price_usdt']) + margin),
                    item['unit_price_usdt'], currency='USD', information=item.get('description') or '',
                    purchase_instructions=item.get('purchase_instructions') or '@QuickDigiBot · ' + item['id'])
                self.journal.set_margin(item['id'], margin)
                self.status.setText(self.t('Product added with zero owned stock.'))
            except (ValueError, sqlite3.Error) as exc:
                self.show_error(exc)

    def child(self, title):
        dialog = QDialog(self)
        dialog.setWindowTitle(self.t(title))
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setLayoutDirection(self.layoutDirection())
        dialog.resize(680, 650)
        outer = QVBoxLayout(dialog)
        outer.setContentsMargins(12, 12, 12, 12)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(12)
        scroll.setWidget(content)
        outer.addWidget(scroll)
        layout.addWidget(label(self.t(title), 'formTitle'))
        self.child_dialogs.append(dialog)
        dialog.finished.connect(lambda _: self.child_dialogs.remove(dialog) if dialog in self.child_dialogs else None)
        return dialog, layout

    def review_purchase(self):
        selected = self.selected_product()
        if selected:
            self.work(lambda: self.trading.fresh(selected['id']), self.purchase_form)

    def purchase_form(self, item):
        dialog, layout = self.child('Review purchase')
        layout.addWidget(label(item['name'], 'sectionTitle', True))
        layout.addWidget(label(item.get('description') or '', 'muted', True))
        layout.addWidget(label(self.t('Supplier price (USDT)') + ': ' + item['unit_price_usdt']))
        count = QSpinBox()
        count.setRange(1, 100)
        count.setValue(item['quantity_limits']['minimum'])
        layout.addWidget(label(self.t('Quantity')))
        layout.addWidget(count)
        margin = QDoubleSpinBox()
        margin.setRange(4, 1_000_000_000)
        margin.setDecimals(2)
        margin.setValue(self.journal.margin(item['id']) / 100)
        layout.addWidget(label(self.t('Margin per unit (USD, minimum $4)')))
        layout.addWidget(margin)
        reference = QLineEdit()
        reference.setMaxLength(200)
        layout.addWidget(label(self.t('Unique customer payment or stock purchase reference')))
        layout.addWidget(reference)
        totals = label('', 'sectionTitle', True)
        totals.setMinimumHeight(90)
        layout.addWidget(totals)

        def update():
            units, markup = count.value(), round(margin.value() * 100)
            cost = cents(item['unit_price_usdt']) * units
            totals.setText(self.t('Supplier wallet debit') + ': ' + price(cost) + ' USDT\n'
                + self.t('Customer total') + ': $' + price(cost + markup * units) + '\n'
                + self.t('Expected margin (USD)') + ': $' + price(markup * units))
        count.valueChanged.connect(update)
        margin.valueChanged.connect(update)
        update()
        consent = QCheckBox(self.t('I authorize this purchase from my funded QuickDigi wallet.'))
        layout.addWidget(consent)
        layout.addWidget(label(self.t('Verify any customer payment separately. Accepted orders may take time to deliver. Automatic supplier orders must total below 15 USDT.'), 'muted', True))
        error = label('', 'error', True)
        error.hide()
        layout.addWidget(error)

        def confirm():
            units, markup, receipt = count.value(), round(margin.value() * 100), reference.text().strip()
            try:
                purchase_body(item, units)
                if not consent.isChecked() or not receipt:
                    raise SupplierError('Authorize the supplier debit and enter a unique reference.')
            except SupplierError as exc:
                error.setText(exc.describe(self.t))
                error.show()
                return
            box = QMessageBox(QMessageBox.Icon.Question, self.t('Confirm paid supplier purchase'), totals.text(), parent=dialog)
            box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
            box.setDefaultButton(QMessageBox.StandardButton.Cancel)
            if box.exec() != QMessageBox.StandardButton.Yes:
                return
            dialog.accept()
            self.journal.set_margin(item['id'], markup)

            def buy():
                fresh = self.trading.fresh(item['id'])
                if (fresh['unit_price_usdt'] != item['unit_price_usdt']
                        or fresh['price_fingerprint'] != item['price_fingerprint']):
                    raise SupplierError('The supplier quote changed. Review the updated price and obtain buyer confirmation again.')
                purchase_body(fresh, units)
                self.trading.ready()
                return self.trading.buy(fresh, units, markup, receipt)
            self.work(buy, lambda _: self.tabs.setCurrentIndex(1))
        self.add_button(layout, 'Confirm paid supplier purchase', confirm)
        self.add_button(layout, 'Cancel', dialog.reject)
        dialog.open()

    def load_operations(self):
        records = self.journal.records()
        self.operations.setRowCount(len(records))
        for row, record in enumerate(records):
            snapshot = json.loads(record['snapshot'])
            body = json.loads(record['body'])
            margin = '' if record['kind'] == 'deposit' else price((cents(record['retail']) - cents(body['unit_price_usdt'])) * body['quantity'])
            values = (self.t('Purchase' if record['kind'] == 'order' else 'Deposit'), record['reference'], record['name'],
                      snapshot.get('status') or self.t(record['state']), record['remote_id'], margin)
            for col, value in enumerate(values):
                cell = QTableWidgetItem(str(value))
                cell.setData(Qt.ItemDataRole.UserRole, record['identity'])
                self.operations.setItem(row, col, cell)
        if records:
            self.operations.selectRow(0)

    def selected_operation(self):
        row = self.operations.currentRow()
        cell = self.operations.item(row, 0) if row >= 0 else None
        return self.journal.record(cell.data(Qt.ItemDataRole.UserRole)) if cell else None

    def refresh_operation(self):
        record = self.selected_operation()
        if record:
            self.work(lambda: self.trading.refresh(record['identity']))

    def recover_operation(self):
        record = self.selected_operation()
        if not record:
            return
        if record['remote_id']:
            self.refresh_operation()
            return
        box = QMessageBox(QMessageBox.Icon.Question, self.t('Recover saved request'),
            self.t('Retry the original request and idempotency key? This may complete the original purchase or deposit request.'), parent=self)
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if box.exec() == QMessageBox.StandardButton.Yes:
            self.work(lambda: self.trading.submit(record['identity']))

    def read_delivery(self):
        record = self.selected_operation()
        if record and record['kind'] == 'order':
            self.work(lambda: self.trading.delivery(record['identity']), self.delivery_form)

    def delivery_form(self, units):
        dialog, layout = self.child('Private delivery')
        layout.addWidget(label(self.t('Each unit is complete. Share it privately with your buyer without splitting or editing it.'), 'muted', True))
        choices = QComboBox()
        choices.addItems([self.t('Unit') + ' ' + str(i + 1) for i in range(len(units))])
        layout.addWidget(choices)
        content = QPlainTextEdit()
        content.setMinimumHeight(200)
        content.setReadOnly(True)
        content.setPlainText(units[0] if units else '')
        content.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        layout.addWidget(content, 1)
        choices.currentIndexChanged.connect(lambda index: content.setPlainText(units[index]))
        self.add_button(layout, 'Copy complete unit', lambda: QApplication.clipboard().setText(units[choices.currentIndex()]))

        def save():
            path, _ = QFileDialog.getSaveFileName(dialog, self.t('Save complete unit'), 'delivery.txt', 'Text (*.txt)')
            if path:
                try:
                    Path(path).write_bytes(units[choices.currentIndex()].encode('utf-8'))
                    Path(path).chmod(0o600)
                except OSError as exc:
                    self.show_error(exc)
        self.add_button(layout, 'Save complete unit', save)
        self.add_button(layout, 'Close', dialog.reject)
        dialog.open()

    def read_active_deposit(self):
        self.work(lambda: self.trading.request('GET', '/deposits/active'),
                  lambda data: self.deposit_form(data.get('deposit')))

    def read_deposit(self):
        record = self.selected_operation()
        if record and record['kind'] == 'deposit':
            self.work(lambda: self.trading.refresh(record['identity']),
                      lambda row: self.deposit_form(json.loads(row['snapshot'])))

    def review_deposit(self):
        self.work(lambda: self.trading.request('GET', '/payment-methods'), self.deposit_request_form)

    def deposit_request_form(self, methods):
        dialog, layout = self.child('Deposit USDT')
        layout.addWidget(label(self.t('Current payment methods and limits'), 'sectionTitle'))
        # Schema-neutral view of the provider's live method rules: never assume
        # historical minimums, enabled flags or instruction lifetimes.
        rules = QTreeWidget()
        rules.setHeaderLabels([self.t('Payment rule'), self.t('Value')])
        def add_rules(parent, value):
            entries = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
            for key, child in entries:
                title = str(key).replace('_', ' ').capitalize()
                node = QTreeWidgetItem([title, '' if isinstance(child, (dict, list)) else str(child)])
                if isinstance(parent, QTreeWidget):
                    parent.addTopLevelItem(node)
                else:
                    parent.addChild(node)
                add_rules(node, child)
        add_rules(rules, methods)
        rules.expandAll()
        rules.resizeColumnToContents(0)
        rules.setMaximumHeight(180)
        layout.addWidget(rules)
        amount = QDoubleSpinBox()
        amount.setRange(.01, 1_000_000_000)
        amount.setDecimals(2)
        amount.setValue(10)
        layout.addWidget(label(self.t('Base deposit amount (USDT)')))
        layout.addWidget(amount)
        method = QComboBox()
        method.addItem('USDT BEP20 (BSC)', 'usdt_bep20')
        method.addItem('Binance Pay', 'binance_pay_id')
        layout.addWidget(method)
        layout.addWidget(label(self.t('QuickDigi validates the selected method and amount. Use only the exact amount, receiver, network, and expiry returned in fresh payable instructions. No transfer is sent by DigiBytes.'), 'muted', True))

        def create():
            value, rail = price(round(amount.value() * 100)), method.currentData()
            dialog.accept()
            self.work(lambda: self.trading.deposit(value, rail, 'deposit-' + str(uuid.uuid4())),
                      lambda row: self.deposit_form(json.loads(row['snapshot'])))
        self.add_button(layout, 'Create deposit instructions', create)
        self.add_button(layout, 'Cancel', dialog.reject)
        dialog.open()

    def deposit_form(self, deposit):
        if not isinstance(deposit, dict):
            self.status.setText(self.t('No active deposit.'))
            return
        dialog, layout = self.child('Deposit instructions')
        layout.addWidget(label(self.t('Status') + ': ' + str(deposit.get('status', ''))))
        layout.addWidget(label(self.t('Supplier ID') + ': ' + str(deposit.get('id', ''))))
        instructions = label('', 'sectionTitle', True)
        instructions.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        instructions.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        layout.addWidget(instructions)
        layout.addWidget(label(self.t('Creating instructions does not credit funds. Read the active deposit and refresh your wallet after verification. Never send again just because monitoring is delayed.'), 'muted', True))

        def update():
            values = payable_instructions(deposit)
            instructions.setText((self.t('Send exact amount') + ': ' + values[0] + ' USDT\n'
                + self.t('Receiver') + ': ' + values[1] + '\n' + self.t('Network') + ': ' + values[2] + '\n'
                + self.t('Payment code') + ': ' + str(deposit.get('payment_code', '')) + '\n'
                + self.t('Expires at') + ': ' + str(deposit.get('expires_at', '')))
                if values else self.t('These instructions are not payable. Read the active deposit for current status.'))
            copy_amount.setEnabled(values is not None)
            copy_receiver.setEnabled(values is not None)

        def copy(index):
            values = payable_instructions(deposit)
            if values:
                QApplication.clipboard().setText(values[index])
        copy_amount = self.add_button(layout, 'Copy exact amount', lambda: copy(0))
        copy_receiver = self.add_button(layout, 'Copy receiver', lambda: copy(1))
        self.add_button(layout, 'Close', dialog.reject)
        expiry_timer = QTimer(dialog)
        expiry_timer.timeout.connect(update)
        expiry_timer.start(1000)
        dialog.finished.connect(expiry_timer.stop)
        update()
        dialog.open()

    def export_journal(self):
        path, _ = QFileDialog.getSaveFileName(self, self.t('Export supplier journal'), 'quickdigi-journal.json', 'JSON (*.json)')
        if path:
            try:
                self.journal.export(path)
                self.status.setText(self.t('Supplier journal exported. Export your main SQL data separately.'))
            except (ValueError, OSError, sqlite3.Error) as exc:
                self.show_error(exc)

    def import_journal(self):
        path, _ = QFileDialog.getOpenFileName(self, self.t('Import supplier journal'), '', 'JSON (*.json)')
        if not path:
            return
        box = QMessageBox(QMessageBox.Icon.Question, self.t('Import supplier journal'),
            self.t('Merge operations from this same QuickDigi account? Conflicts are rejected. Importing sends no purchases.'), parent=self)
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if box.exec() == QMessageBox.StandardButton.Yes:
            try:
                self.journal.merge(path)
                self.load_operations()
            except (SupplierError, ValueError, OSError, sqlite3.Error) as exc:
                self.show_error(exc)

    def reject(self):
        if not self.operation_pending:
            for child in list(self.child_dialogs):
                child.reject()
            super().reject()

    def closeEvent(self, event):
        if self.operation_pending:
            event.ignore()
        else:
            super().closeEvent(event)
