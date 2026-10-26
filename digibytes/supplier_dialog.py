"""Shared Windows/Linux supplier connection UI with background validation."""

import queue
import threading
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLineEdit, QPushButton, QVBoxLayout, QMessageBox

from .forms import label
from .quickdigi import QuickDigiClient, SupplierCredentials, SupplierError, normalize_key


class SupplierDialog(QDialog):
    def __init__(self, parent, *, client=None, credentials=None, journal=None):
        super().__init__(parent)
        self.t = parent.t
        self.client = client or QuickDigiClient()
        self.credentials = credentials or SupplierCredentials()
        self.journal = journal
        self.operation_pending = False
        self.blocked_until = 0
        self.results = queue.Queue()
        self.setWindowTitle(self.t('QuickDigi supplier'))
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setLayoutDirection(parent.layoutDirection())
        self.resize(580, 470)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 25, 28, 22)
        layout.setSpacing(14)
        layout.addWidget(label(self.t('Connect QuickDigi'), 'formTitle'))
        layout.addWidget(label(self.t('Use Copy API Key in the private @QuickDigiBot API panel. Paste the complete secret, not its public key ID. Regenerate the key if the secret is lost or revoked.'), 'muted', True))
        caption = label(self.t('QuickDigi API key'))
        layout.addWidget(caption)
        self.key = QLineEdit()
        self.key.setObjectName('quickdigiKey')
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.key.setMaxLength(8192)
        caption.setBuddy(self.key)
        layout.addWidget(self.key)
        layout.addWidget(label(self.t('The key is checked before saving in the system credential store. It is excluded from SQL and CSV exports.'), 'muted', True))
        self.state = label(self.t('Connect a key or check your saved connection.'), 'muted', True)
        layout.addWidget(self.state)
        self.error = label('', 'error', True)
        self.error.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.error.hide()
        layout.addWidget(self.error)
        row = QHBoxLayout()
        self.connect_button = QPushButton(self.t('Connect QuickDigi'))
        self.connect_button.setObjectName('primary')
        self.connect_button.clicked.connect(self.connect_key)
        self.refresh_button = QPushButton(self.t('Check saved connection'))
        self.refresh_button.clicked.connect(self.refresh)
        self.disconnect_button = QPushButton(self.t('Disconnect QuickDigi'))
        self.disconnect_button.clicked.connect(self.disconnect)
        for button in (self.connect_button, self.refresh_button, self.disconnect_button):
            row.addWidget(button)
        layout.addLayout(row)
        layout.addWidget(label(self.t('This checks the supplier wallet only. It does not purchase products or transfer funds.'), 'muted', True))
        layout.addStretch()
        self.close_button = QPushButton(self.t('Close'))
        self.close_button.clicked.connect(self.reject)
        layout.addWidget(self.close_button)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(50)
        parent.dialogs.append(self)
        self.finished.connect(lambda _: parent.dialogs.remove(self) if self in parent.dialogs else None)
        self.finished.connect(self.timer.stop)
        self.open()
        self.key.setFocus()

    def work(self, callback):
        if self.operation_pending:
            return
        self.operation_pending = True
        self.error.hide()
        self.state.setText(self.t('Checking QuickDigi…'))
        for widget in self.controls:
            widget.setEnabled(False)

        def run():
            try:
                self.results.put((callback(), None))
            except SupplierError as exc:
                self.results.put((None, exc))
            except Exception:
                self.results.put((None, SupplierError('QuickDigi connection could not be completed. Try again.')))
        threading.Thread(target=run, daemon=True).start()

    @property
    def controls(self):
        return (self.key, self.connect_button, self.refresh_button,
                self.disconnect_button, self.close_button)

    def check_balance(self, key):
        if time.monotonic() < self.blocked_until:
            raise SupplierError('QuickDigi rate limit reached. Wait at least one minute before refreshing.')
        return self.client.balance(key)

    def connect_key(self):
        # Snapshot text on the UI thread; no widget access from workers.
        value = self.key.text()
        if self.journal is not None and self.journal.records():
            prompt = QMessageBox(QMessageBox.Icon.Question, self.t('Confirm supplier account'),
                self.t('This key must belong to the same QuickDigi account as your saved operations. Continue?'), parent=self)
            prompt.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
            prompt.setDefaultButton(QMessageBox.StandardButton.Cancel)
            if prompt.exec() != QMessageBox.StandardButton.Yes:
                self.error.setText(self.t('Confirm the same QuickDigi account before changing keys.'))
                self.error.show()
                return

        def connect():
            canonical = normalize_key(value)
            balance = self.check_balance(canonical)
            self.credentials.set(canonical)
            return balance
        self.work(connect)

    def refresh(self):
        def refresh():
            key = self.credentials.get()
            if not key:
                raise SupplierError('Connect your QuickDigi API key first.')
            return self.check_balance(key)
        self.work(refresh)

    def disconnect(self):
        def disconnect():
            self.credentials.delete()
            return None
        self.work(disconnect)

    def poll(self):
        try:
            result, error = self.results.get_nowait()
        except queue.Empty:
            return
        self.operation_pending = False
        for widget in self.controls:
            widget.setEnabled(True)
        if error:
            if error.status == 429:
                self.blocked_until = time.monotonic() + 61
            self.state.setText(self.t('Connection check failed.'))
            self.error.setText(error.describe(self.t))
            self.error.show()
            return
        self.key.clear()
        if result is None:
            self.state.setText(self.t('QuickDigi disconnected.'))
        else:
            self.state.setText(self.t('QuickDigi connected') + '\n'
                + self.t('Available') + ': ' + result['available_usdt'] + ' USDT\n'
                + self.t('Reserved') + ': ' + result['reserved_usdt'] + ' USDT')

    def reject(self):
        if not self.operation_pending:
            super().reject()

    def closeEvent(self, event):
        if self.operation_pending:
            event.ignore()
        else:
            super().closeEvent(event)
