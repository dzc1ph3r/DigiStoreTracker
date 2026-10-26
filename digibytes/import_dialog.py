"""CSV preview dialog: validates first, then atomically imports new products."""

import sqlite3

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QHBoxLayout, QHeaderView,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from .forms import label
from .i18n import error_text
from .icons import icon
from .product_csv import CsvImportError, read_products


class ImportDialog(QDialog):
    def __init__(self, parent, path):
        super().__init__(parent)
        self.owner, self.path = parent, path
        self.preview = None
        self.setWindowTitle(parent.t('Import products from CSV'))
        self.setWindowIcon(icon('brand'))
        self.setLayoutDirection(parent.layoutDirection())
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(1020, 690)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(12)
        layout.addWidget(label(parent.t('Import products from CSV'), 'formTitle'))
        layout.addWidget(label(str(path), 'muted', True))
        layout.addWidget(label(parent.t('Supplier price becomes unit cost. Reseller price becomes sale price. Existing products are skipped.'), 'muted', True))
        row = QHBoxLayout()
        row.addWidget(label(parent.t('Default currency')))
        self.currency = QComboBox()
        self.currency.addItems(['USD', 'DZD'])
        self.currency.setCurrentText(parent.currency)
        self.currency.setAccessibleName(parent.t('Default currency'))
        row.addWidget(self.currency)
        reload_button = QPushButton(parent.t('Reload CSV'))
        reload_button.clicked.connect(self.reload)
        row.addWidget(reload_button)
        row.addStretch()
        layout.addLayout(row)
        layout.addWidget(label(parent.t('Stock defaults to zero. Optional columns: stock, category, currency. Opening stock does not debit an account.'), 'muted', True))
        self.summary = label('', 'muted', True)
        layout.addWidget(self.summary)
        self.table = QTableWidget()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(43)
        self.table.horizontalHeader().setMinimumSectionSize(60)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        layout.addWidget(self.table, 1)
        self.error = label('', 'error', True)
        self.error.hide()
        layout.addWidget(self.error)
        actions = QHBoxLayout()
        cancel = QPushButton(parent.t('Cancel'))
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        actions.addStretch()
        self.import_button = QPushButton(icon('download', '#ffffff'), parent.t('Import products'))
        self.import_button.setObjectName('primary')
        self.import_button.clicked.connect(self.import_products)
        actions.addWidget(self.import_button)
        layout.addLayout(actions)
        self.currency.currentTextChanged.connect(self.reload)
        parent.dialogs.append(self)
        self.finished.connect(lambda _: parent.dialogs.remove(self) if self in parent.dialogs else None)
        self.reload()
        self.open()

    def reload(self):
        self.preview = None
        self.import_button.setEnabled(False)
        self.error.hide()
        self.table.clear()
        self.table.setRowCount(0)
        try:
            self.preview = read_products(self.path, self.currency.currentText())
        except (CsvImportError, ValueError, OSError) as exc:
            self.error.setText(exc.translated(self.owner.language) if isinstance(exc, CsvImportError)
                               else error_text(self.owner.language, exc))
            self.error.show()
            self.summary.clear()
            return
        seen = {(p['name'].casefold(), p['currency']) for p in self.owner.store.products()}
        headings = ('Product name', "Supplier's price", 'Reseller price', 'Currency', 'Stock',
                    'Product description', 'Purchase guide', 'Status')
        self.table.setColumnCount(len(headings))
        self.table.setHorizontalHeaderLabels([self.owner.t(key) for key in headings])
        for column, width in enumerate((150, 130, 120, 75, 60, 150, 150, 125)):
            self.table.setColumnWidth(column, width)
        self.table.setRowCount(len(self.preview.rows))
        count, skipped = 0, 0
        for index, row in enumerate(self.preview.rows):
            key = (row.name.casefold(), row.currency)
            duplicate = key in seen
            seen.add(key)
            count += not duplicate
            skipped += duplicate
            values = (row.name, self.owner.fmt(row.cost, row.currency), self.owner.fmt(row.price, row.currency),
                      row.currency, row.stock, row.information, row.purchase_instructions,
                      self.owner.t('Skip duplicate' if duplicate else 'Ready to import'))
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setToolTip(str(value))
                self.table.setItem(index, column, item)
        self.summary.setText(self.owner.t('{count} new products; {skipped} duplicates; {errors} errors.',
            count=count, skipped=skipped, errors=len(self.preview.issues)))
        if self.preview.issues:
            messages = [self.owner.t('Row {row}: {message}', row=issue.line,
                        message=error_text(self.owner.language, issue.message)) for issue in self.preview.issues[:10]]
            self.error.setText(self.owner.t('Fix the CSV errors and reload before importing.') + '\n' + '\n'.join(messages))
            self.error.show()
        self.import_button.setEnabled(bool(count) and not self.preview.issues)

    def import_products(self):
        if self.preview is None or self.preview.issues:
            return
        self.import_button.setEnabled(False)
        try:
            count, skipped = self.owner.store.import_products(self.preview.rows)
        except (ValueError, sqlite3.Error) as exc:
            self.error.setText(error_text(self.owner.language, exc))
            self.error.show()
            self.import_button.setEnabled(True)
            return
        self.owner.search_text = ''
        self.owner.currency = self.currency.currentText()
        self.owner.store.set_setting('currency', self.owner.currency)
        self.owner.currency_combo.setCurrentText(self.owner.currency)
        self.owner.show_page('Inventory')
        self.owner.notify(self.owner.t('{count} products imported; {skipped} duplicates skipped.', count=count, skipped=skipped))
        self.accept()
