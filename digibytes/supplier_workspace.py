"""Desktop supplier catalogue, purchase recovery, delivery and deposit screens."""

import json
from pathlib import Path
import queue
import sqlite3
import threading
import uuid

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QDialog,
    QDoubleSpinBox, QFileDialog, QHBoxLayout, QHeaderView, QLineEdit,
    QMessageBox, QPlainTextEdit, QPushButton, QSpinBox, QSplitter, QTableWidget,
    QTableWidgetItem, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget, QScrollArea,
)

from .forms import label
from .quickdigi import QuickDigiClient, SupplierCredentials, SupplierError
from .store import data_directory
from .supplier_dialog import SupplierDialog
from .supplier_trading import (SupplierJournal, SupplierTrading, cents, payable_instructions, price,
                               purchase_body, recommended_margin_minor, available_payment_methods)
from .supplier_reconciliation import (verify_delivered, prepare_reconciliation, apply_reconciliation,
                                      order_key, sale_key, record_customer_sale)
from .payment_client import (PaymentServiceClient, PaymentServiceCredentials,
                             PaymentServiceError)


BINANCE_ID = '776061494'
BEP20_ADDRESS = '0xa255bef31abe666abc23e89a1c055fdceb5c24ba'


def table(headings, translate):
    widget = QTableWidget(0, len(headings))
    widget.setHorizontalHeaderLabels([translate(s) for s in headings])
    widget.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    widget.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    widget.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    widget.verticalHeader().hide()
    widget.verticalHeader().setDefaultSectionSize(43)
    widget.setWordWrap(False)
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
        self.payment_credentials = PaymentServiceCredentials()
        self.payment_timer = QTimer(self)
        self.payment_timer.setInterval(5000)
        self.payment_timer.timeout.connect(self.poll_customer_payment)
        self.payment_intent = None
        self.payment_proof = None
        self.payment_product = None
        self.payment_dialog = None
        self.payment_retail_minor = 0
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
        self.catalog_table = table(('Product name', 'Supplier price (USDT)', 'Recommended margin (USD)',
            'Recommended resale price (USD)', 'Stock', 'Status', 'Markup rate'), self.t)
        self.catalog_table.horizontalHeader().setStretchLastSection(False)
        self.catalog_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.catalog_table.setMinimumHeight(180)
        self.catalog_table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.catalog_table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.catalog_table.itemSelectionChanged.connect(self.show_description)
        self.description = QPlainTextEdit()
        self.description.setObjectName('supplierDescription')
        self.description.setReadOnly(True)
        self.description.setAccessibleName(self.t('Product description'))
        self.description.setPlaceholderText(self.t('Select a product to read its description.'))
        self.description.setMinimumHeight(70)
        self.catalog_splitter = QSplitter(Qt.Orientation.Vertical)
        self.catalog_splitter.setObjectName('supplierCatalogSplitter')
        self.catalog_splitter.setChildrenCollapsible(False)
        self.catalog_splitter.setHandleWidth(8)
        self.catalog_splitter.addWidget(self.catalog_table)
        self.catalog_splitter.addWidget(self.description)
        self.catalog_splitter.setStretchFactor(0, 3)
        self.catalog_splitter.setStretchFactor(1, 1)
        self.catalog_splitter.setSizes([360, 120])
        layout.addWidget(self.catalog_splitter, 1)
        row = QHBoxLayout()
        row.addWidget(label(self.t('Margin per unit (USD)')))
        self.margin = QDoubleSpinBox()
        self.margin.setRange(4, 1_000_000_000)
        self.margin.setDecimals(2)
        self.margin.setValue(4)
        row.addWidget(self.margin)
        self.add_button(row, 'Save product margin', self.save_margin)
        self.add_button(row, 'Add to inventory', self.add_inventory)
        self.add_button(row, 'Review purchase', self.review_purchase)
        layout.addLayout(row)
        import_row = QHBoxLayout()
        self.add_button(import_row, 'Import full catalogue to inventory', self.import_catalogue)
        import_row.addStretch()
        layout.addLayout(import_row)
        layout.addWidget(label(self.t('Automatic suggestion: the greater of $4 or the price-tier percentage: 40% below $5, 30% from $5 to under $20, 25% from $20 to under $50, 20% from $50 to under $100, and 15% at $100 or more. Rounded up to cents. Saved product margins take precedence. Supplier stock is not your owned stock.'), 'muted', True))

    def orders_tab(self):
        layout = self.tab('Orders & deposits')
        self.operations = table(('Type', 'Reference', 'Product name', 'Status', 'Supplier ID', 'Expected margin (USD)', 'Ledger status'), self.t)
        layout.addWidget(self.operations, 1)
        row = QHBoxLayout()
        self.add_button(row, 'Refresh operation', self.refresh_operation)
        self.add_button(row, 'Recover saved request', self.recover_operation)
        self.add_button(row, 'Private delivery', self.read_delivery)
        self.add_button(row, 'Reconcile delivered order', self.reconcile_operation)
        self.add_button(row, 'Record customer sale', self.record_supplier_sale)
        self.add_button(row, 'Deposit instructions', self.read_deposit)
        layout.addLayout(row)
        layout.addWidget(label(self.t('Recover retries the original request and identity. Failed, pending, or review status does not prove a refund. Never create a replacement purchase to check progress.'), 'muted', True))
        layout.addWidget(label(self.t('Expected margin is not received profit. After the order is delivered and reconciled, use Record customer sale to credit an account only after you confirm payment.'), 'muted', True))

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
        with QSignalBlocker(self.catalog_table):
            self.catalog_table.setRowCount(0)
            for index, item in enumerate(items):
                saved_margin = self.journal.saved_margin(item['id'])
                cost = cents(item['unit_price_usdt'])
                margin = saved_margin if saved_margin is not None else recommended_margin_minor(cost)
                rate = f'{margin * 100 / cost:.1f}%' if cost else '—'
                values = (item['name'], item['unit_price_usdt'], price(margin),
                          price(cost + margin),
                          self.t('Unlimited') if item.get('stock') is None else str(item['stock']),
                          self.t('Available' if item['available'] else 'Unavailable'), rate)
                self.catalog_table.insertRow(index)
                for col, value in enumerate(values):
                    cell = QTableWidgetItem(value)
                    cell.setData(Qt.ItemDataRole.UserRole, item['id'])
                    if col == 0:
                        cell.setToolTip(item['name'])
                    self.catalog_table.setItem(index, col, cell)
            if items:
                index = next((i for i, item in enumerate(items) if item['id'] == selected_id), 0)
                self.catalog_table.setCurrentCell(index, 0)
        self.show_description()

    def selected_product(self):
        row = self.catalog_table.currentRow()
        cell = self.catalog_table.item(row, 0) if row >= 0 else None
        return next((p for p in self.items if cell and p['id'] == cell.data(Qt.ItemDataRole.UserRole)), None)

    def show_description(self):
        item = self.selected_product()
        self.description.setPlainText((item.get('description') or '') if item else '')
        if item:
            saved = self.journal.saved_margin(item['id'])
            suggestion = saved if saved is not None else recommended_margin_minor(cents(item['unit_price_usdt']))
            self.margin.setValue(suggestion / 100)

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
                self.error.hide()
                self.status.setText(self.t('Product added with zero owned stock.'))
            except (ValueError, sqlite3.Error) as exc:
                self.show_error(exc)

    def import_catalogue(self):
        if not self.items:
            self.status.setText(self.t('Refresh supplier to load products before importing.'))
            return
        box = QMessageBox(QMessageBox.Icon.Question, self.t('Import supplier catalogue'),
            self.t('Import all loaded supplier products into inventory with zero owned stock? Existing same-name USD products will be skipped.'), parent=self)
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if box.exec() != QMessageBox.StandardButton.Yes:
            return

        existing = {(row['name'].strip().casefold(), row['currency'])
                    for row in self.owner.store.products()}
        imported = skipped = failed = 0
        first_error = None
        for item in self.items:
            key = (item['name'].strip().casefold(), 'USD')
            if key in existing:
                skipped += 1
                continue
            try:
                cost = cents(item['unit_price_usdt'])
                saved_margin = self.journal.saved_margin(item['id'])
                margin = saved_margin if saved_margin is not None else recommended_margin_minor(cost)
                self.owner.store.save_product(item['name'], 'QuickDigi', price(cost + margin),
                    item['unit_price_usdt'], currency='USD', information=item.get('description') or '',
                    purchase_instructions=item.get('purchase_instructions') or '@QuickDigiBot · ' + item['id'])
                existing.add(key)
                imported += 1
            except (ValueError, sqlite3.Error, SupplierError) as exc:
                failed += 1
                if first_error is None:
                    first_error = exc

        self.render_catalog()
        self.status.setText(self.t('Catalogue import complete: {added} added, {skipped} already present, {failed} failed.').format(
            added=imported, skipped=skipped, failed=failed))
        if first_error is not None:
            self.show_error(first_error)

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

    def purchase_form(self, item, *, quantity=None, margin_minor=None):
        dialog, layout = self.child('Review purchase')
        layout.addWidget(label(item['name'], 'sectionTitle', True))
        layout.addWidget(label(item.get('description') or '', 'muted', True))
        layout.addWidget(label(self.t('Supplier price (USDT)') + ': ' + item['unit_price_usdt']))
        count = QSpinBox()
        count.setRange(1, 100)
        count.setValue(item['quantity_limits']['minimum'] if quantity is None else quantity)
        layout.addWidget(label(self.t('Quantity')))
        layout.addWidget(count)
        margin = QDoubleSpinBox()
        margin.setRange(4, 1_000_000_000)
        margin.setDecimals(2)
        saved = self.journal.saved_margin(item['id'])
        suggestion = saved if saved is not None else recommended_margin_minor(cents(item['unit_price_usdt']))
        margin.setValue(suggestion / 100 if margin_minor is None else margin_minor / 100)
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
        saved_intent = self.owner.store.setting('supplier_payment_intent:' + proof.remote_id)
        if saved_intent:
            self.payment_intent = {'id': saved_intent}
            self.payment_proof = proof
            self.payment_product = product
            self.payment_retail_minor = retail_minor
            self.payment_dialog = dialog
            self.payment_timer.start()
        layout.addWidget(label(self.t('Verify any customer payment separately. Accepted orders may take time to deliver. Automatic supplier orders must total below 15 USDT.'), 'muted', True))
        error = label('', 'error', True)
        error.hide()
        layout.addWidget(error)
        checkout_link = QLineEdit()
        checkout_link.setReadOnly(True)
        checkout_link.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        checkout_link.hide()
        layout.addWidget(checkout_link)
        copy_link = self.add_button(layout, 'Copy payment link', lambda: QApplication.clipboard().setText(checkout_link.text()))
        copy_link.setEnabled(False)

        def confirm():
            units, markup, receipt = count.value(), round(margin.value() * 100), reference.text().strip()
            try:
                purchase_body(item, units)
                if not receipt:
                    raise SupplierError('Enter a unique customer payment or stock purchase reference.')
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
            sale_recorded = bool(record['remote_id'] and self.owner.store.setting(sale_key(record['remote_id'])))
            reconciled = bool(record['remote_id'] and self.owner.store.setting(order_key(record['remote_id'])))
            ledger_state = ('Sold' if sale_recorded else 'Recorded' if reconciled else 'Not recorded')
            values = (self.t('Purchase' if record['kind'] == 'order' else 'Deposit'), record['reference'], record['name'],
                      snapshot.get('status') or self.t(record['state']), record['remote_id'], margin,
                      self.t(ledger_state) if record['kind'] == 'order' else '—')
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

    def reconcile_operation(self):
        record = self.selected_operation()
        if record and record['kind'] == 'order':
            self.work(lambda: verify_delivered(self.trading, record['identity']), self.reconciliation_form)

    def record_supplier_sale(self):
        record = self.selected_operation()
        if not record or record['kind'] != 'order' or not record['remote_id']:
            self.status.setText(self.t('Select an accepted supplier order first.'))
            return
        if not self.owner.store.setting(order_key(record['remote_id'])):
            self.status.setText(self.t('Reconcile the delivered order to inventory before recording its sale.'))
            return
        if self.owner.store.setting(sale_key(record['remote_id'])):
            self.status.setText(self.t('A sale has already been recorded for this supplier order.'))
            return
        self.work(lambda: verify_delivered(self.trading, record['identity']), self.customer_sale_form)

    def customer_sale_form(self, proof):
        operation = self.journal.record(proof.identity)
        reconciliation = json.loads(self.owner.store.setting(order_key(proof.remote_id)))
        product = self.owner.store.product(reconciliation['product_id'])
        retail_minor = cents(operation['retail'])
        gross = retail_minor * proof.quantity
        dialog, layout = self.child('Record customer sale')
        layout.addWidget(label(product['name'], 'sectionTitle', True))
        layout.addWidget(label(self.t('Delivered quantity') + ': ' + str(proof.quantity)))
        account = QComboBox()
        account.addItem(self.t('Select the receiving account'), None)
        for item in self.owner.store.accounts():
            if item['currency'] == 'USD':
                account.addItem(item['name'] + ' · ' + price(item['balance']) + ' USD', item['id'])
        layout.addWidget(label(self.t('Choose the platform account that received payment')))
        layout.addWidget(account)
        reference = QLineEdit(operation['reference'])
        reference.setMaxLength(200)
        layout.addWidget(label(self.t('Customer payment reference')))
        layout.addWidget(reference)
        fee = QDoubleSpinBox()
        fee.setRange(0, gross / 100)
        fee.setDecimals(2)
        layout.addWidget(label(self.t('Payment fee')))
        layout.addWidget(fee)
        preview = label('', 'sectionTitle', True)
        layout.addWidget(preview)
        layout.addWidget(label(self.t('Confirm that the customer payment was actually received. This credits the selected account and records revenue, cost of goods sold, and fees.'), 'muted', True))
        error = label('', 'error', True)
        error.hide()
        layout.addWidget(error)

        def update():
            fee_minor = round(fee.value() * 100)
            selected = next((row for row in self.owner.store.accounts()
                             if row['id'] == account.currentData()), None)
            balance = ('\n' + self.t('Account balance after recording') + ': '
                       + price(selected['balance'] + gross - fee_minor) + ' USD') if selected else ''
            preview.setText(self.t('Sale total') + ': ' + price(gross) + ' USD\n'
                + self.t('Payment fee') + ': ' + price(fee_minor) + ' USD\n'
                + self.t('Account credit') + ': ' + price(gross - fee_minor) + ' USD\n'
                + self.t('Estimated gross profit') + ': ' + price(gross - proof.quantity * product['cost'] - fee_minor) + ' USD'
                + balance)
        fee.valueChanged.connect(update)
        account.currentIndexChanged.connect(update)
        update()

        def create_checkout():
            try:
                base_url = self.owner.store.setting('payment_service_url')
                if not base_url or not self.payment_credentials.get():
                    raise PaymentServiceError('Connect the DigiBytes payment service from Settings first.')
                payment = PaymentServiceClient(base_url, self.payment_credentials)
                saved_id = self.owner.store.setting('supplier_payment_intent:' + proof.remote_id)
                intent = payment.status(saved_id) if saved_id else payment.create(
                    local_order_id=proof.identity, supplier_order_id=proof.remote_id,
                    product_name=product['name'], quantity=proof.quantity,
                    amount_minor=gross, cost_minor=proof.quantity * product['cost'],
                    provider='redotpay')
                if (intent.get('provider') != 'redotpay' or intent.get('account') != 'RedotPay'
                        or intent.get('amount_minor') != gross
                        or (intent.get('status') == 'pending' and
                            not str(intent.get('checkout_url', '')).startswith('https://'))):
                    raise PaymentServiceError('The payment service returned an invalid checkout request.')
                self.payment_intent = intent
                self.payment_proof = proof
                self.payment_product = product
                self.payment_retail_minor = retail_minor
                self.payment_dialog = dialog
                self.owner.store.set_setting('supplier_payment_intent:' + proof.remote_id, intent['id'])
                import webbrowser
                if intent.get('status') == 'paid':
                    self.handle_customer_payment_status(intent)
                    return
                checkout_link.setText(intent['checkout_url'])
                checkout_link.show()
                copy_link.setEnabled(True)
                opened = webbrowser.open(intent['checkout_url'])
                error.setText(self.t('Checkout opened. DigiBytes will record the sale after the provider confirms payment.')
                              if opened else self.t('Could not open checkout automatically. Copy the payment link and send it to the customer.'))
                error.setObjectName('muted')
                error.show()
                self.payment_timer.start()
            except (PaymentServiceError, ValueError) as exc:
                error.setObjectName('error')
                error.setText(self.t(str(exc)))
                error.show()

        self.add_button(layout, 'Create RedotPay payment link', create_checkout)

        def confirm():
            if account.currentData() is None or not reference.text().strip():
                error.setText(self.t('Select a receiving account and enter the customer payment reference.'))
                error.show()
                return
            summary = (product['name'] + '\n' + self.t('Credit sale proceeds to') + ': '
                      + account.currentText() + '\n' + preview.text() + '\n\n'
                      + self.t('Confirm that the customer payment was actually received.'))
            box = QMessageBox(QMessageBox.Icon.Question, self.t('Confirm customer payment'), summary, parent=dialog)
            box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
            box.setDefaultButton(QMessageBox.StandardButton.Cancel)
            if box.exec() != QMessageBox.StandardButton.Yes:
                return
            account_id = account.currentData()
            payment_reference = reference.text().strip()
            fee_minor = round(fee.value() * 100)
            dialog.accept()

            def done(fresh):
                record_customer_sale(self.owner.store, fresh, account_id=account_id,
                    unit_price_minor=retail_minor, fee_minor=fee_minor,
                    payment_reference=payment_reference, payment_confirmed=True)
                self.load_operations()
                self.status.setText(self.t('Customer sale recorded. Account balance and inventory were updated.'))
                self.tabs.setCurrentIndex(1)
                self.owner.show_page(self.owner.page)
            self.work(lambda: verify_delivered(self.trading, proof.identity), done)
        self.add_button(layout, 'Confirm payment received and record sale', confirm)
        self.add_button(layout, 'Cancel', dialog.reject)
        dialog.open()

    def poll_customer_payment(self):
        if not self.payment_intent or not self.payment_proof:
            self.payment_timer.stop()
            return
        try:
            client = PaymentServiceClient(self.owner.store.setting('payment_service_url'), self.payment_credentials)
            self.work(lambda: self._safe_payment_status(client, self.payment_intent['id']),
                      self.handle_customer_payment_status)
        except (PaymentServiceError, ValueError) as exc:
            self.status.setText(self.t(str(exc)))

    @staticmethod
    def _safe_payment_status(client, intent_id):
        try:
            return client.status(intent_id)
        except PaymentServiceError as exc:
            raise SupplierError(str(exc)) from None

    def handle_customer_payment_status(self, result):
        if result.get('status') == 'pending':
            return
        self.payment_timer.stop()
        if result.get('status') != 'paid':
            self.status.setText(self.t('Provider did not confirm a completed payment.'))
            return
        if not self.payment_proof or not self.payment_product:
            self.status.setText(self.t('Open the delivered supplier order to finish recording its verified payment.'))
            return
        if (result.get('provider') != 'redotpay' or result.get('account') != 'RedotPay'
                or result.get('amount_minor') != self.payment_retail_minor * self.payment_proof.quantity
                or result.get('supplier_order_id') != self.payment_proof.remote_id):
            self.status.setText(self.t('Verified payment does not match this supplier sale.'))
            return
        proof = self.payment_proof
        product = self.payment_product
        retail_minor = self.payment_retail_minor
        intent_id = self.payment_intent['id']

        def done(fresh):
            account = next((row for row in self.owner.store.accounts()
                            if row['name'] == 'RedotPay' and row['currency'] == 'USD'), None)
            if account is None:
                self.status.setText(self.t('RedotPay account is unavailable. Payment remains recorded by the provider.'))
                return
            record_customer_sale(self.owner.store, fresh, account_id=account['id'],
                unit_price_minor=retail_minor, fee_minor=result.get('fee_minor') or 0,
                payment_reference=result.get('provider_transaction_id') or intent_id,
                payment_confirmed=True)
            self.owner.store.set_setting('supplier_payment_intent:' + fresh.remote_id, '')
            self.load_operations()
            self.status.setText(self.t('Provider confirmed payment. Sale recorded automatically to RedotPay.'))
            self.tabs.setCurrentIndex(1)
            self.owner.show_page(self.owner.page)
            self.payment_intent = self.payment_proof = self.payment_product = None
            if self.payment_dialog:
                self.payment_dialog.accept()
                self.payment_dialog = None
        self.work(lambda: verify_delivered(self.trading, proof.identity), done)

    def reconciliation_form(self, proof):
        dialog, layout = self.child('Reconcile delivered order')
        dialog.resize(780, 820)
        layout.addWidget(label(proof.name, 'sectionTitle', True))
        layout.addWidget(label(self.t('Delivered quantity') + ': ' + str(proof.quantity) + '\n'
            + self.t('Confirmed supplier cost') + ': ' + price(proof.total) + ' USDT', 'muted', True))
        layout.addWidget(label(self.t('USD uses a 1:1 USDT tracking estimate. This records local stock and costs; it does not transfer money or record a sale.'), 'muted', True))
        layout.addWidget(label(self.t('New purchases are dated when recorded (UTC). Link an existing purchase to preserve its original accounting date.'), 'muted', True))
        products = QComboBox()
        products.addItem(self.t('Select a USD inventory product'), None)
        for item in self.owner.store.products():
            if item['currency'] == 'USD':
                products.addItem(item['name'], item['id'])
        layout.addWidget(label(self.t('Product')))
        layout.addWidget(products)
        mode = QComboBox()
        mode.addItem(self.t('Record a new stock purchase'), 'new')
        mode.addItem(self.t('Link an existing stock purchase'), 'link')
        layout.addWidget(mode)
        accounts = QComboBox()
        accounts.addItem(self.t('Select the account to debit'), None)
        for account in self.owner.store.accounts():
            if account['currency'] == 'USD':
                accounts.addItem(account['name'] + ' · ' + price(account['balance']) + ' USD', account['id'])
        layout.addWidget(accounts)
        transactions = QComboBox()
        layout.addWidget(transactions)
        layout.addWidget(label(self.t('Avoid double counting: if you already recorded this purchase, link that stock purchase. Do not debit the funding account again for an already-recorded supplier-wallet payment.'), 'muted', True))
        effect = label('', 'sectionTitle', True)
        layout.addWidget(effect)
        error = label('', 'error', True)
        error.hide()
        layout.addWidget(error)

        def update():
            transactions.clear()
            transactions.addItem(self.t('Select a matching stock purchase'), None)
            product_id = products.currentData()
            for tx in self.owner.store.rows('''SELECT t.id,t.created FROM transactions t JOIN accounts a ON a.id=t.account_id
                    WHERE t.kind='Stock purchase' AND t.product_id=? AND t.quantity=? AND t.amount=?
                    AND t.cost=? AND t.fee=0 AND a.currency='USD' ORDER BY t.id DESC''',
                    (product_id, proof.quantity, -proof.total, proof.total)):
                transactions.addItem('#' + str(tx['id']) + ' · ' + tx['created'], tx['id'])
            linking = mode.currentData() == 'link'
            accounts.setVisible(not linking)
            transactions.setVisible(linking)
            effect.setText(self.t('Link only: stock and balances stay unchanged.' if linking else
                                 'New purchase: add delivered units, debit the selected account, and record the actual stock cost.'))
        products.currentIndexChanged.connect(update)
        mode.currentIndexChanged.connect(update)
        update()

        def confirm():
            try:
                if products.currentData() is None:
                    raise ValueError('Check the reconciliation details and choose a product first.')
                if mode.currentData() == 'link' and transactions.currentData() is None:
                    raise ValueError('Select a matching stock purchase.')
                plan = prepare_reconciliation(self.owner.store, proof, products.currentData(),
                    account_id=accounts.currentData() if mode.currentData() == 'new' else None,
                    transaction_id=transactions.currentData() if mode.currentData() == 'link' else None)
                detail = transactions.currentText()
                if plan.mode == 'new':
                    item = self.owner.store.product(plan.product_id)
                    account = self.owner.store.rows('SELECT name,balance FROM accounts WHERE id=?', (plan.account_id,))[0]
                    detail = account['name'] + '\n' + self.t('Stock after recording') + ': '
                    detail += str(item['stock']) + ' → ' + str(item['stock'] + proof.quantity)
                    detail += '\n' + self.t('Account balance after recording') + ': ' + price(account['balance'])
                    detail += ' → ' + price(account['balance'] - proof.total) + ' USD'
                box = QMessageBox(QMessageBox.Icon.Question, self.t('Confirm ledger reconciliation'),
                    products.currentText() + '\n' + self.t('Delivered quantity') + ': ' + str(proof.quantity)
                    + '\n' + self.t('Confirmed supplier cost') + ': ' + price(proof.total) + ' USD'
                    + '\n' + effect.text() + '\n' + detail, parent=dialog)
                box.setTextFormat(Qt.TextFormat.PlainText)
                box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
                box.setDefaultButton(QMessageBox.StandardButton.Cancel)
                if box.exec() != QMessageBox.StandardButton.Yes:
                    return
            except (ValueError, SupplierError) as exc:
                error.setText(self.t(str(exc)))
                error.show()
                return
            dialog.accept()

            def apply(fresh):
                apply_reconciliation(self.owner.store, plan, fresh)
                self.load_operations()
                self.status.setText(self.t('Supplier order reconciled. Expected margin is not recorded as profit.'))
            self.work(lambda: verify_delivered(self.trading, proof.identity), apply)
        self.add_button(layout, 'Confirm ledger reconciliation', confirm)
        self.add_button(layout, 'Cancel', dialog.reject)
        dialog.open()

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
        options = available_payment_methods(methods)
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
        for identity, title in options:
            method.addItem(self.t(title), identity)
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
