"""Real offscreen Qt supplier flows with mocked network and credential storage."""

import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

os.environ['QT_QPA_PLATFORM'] = 'offscreen'

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDoubleSpinBox, QLabel, QLineEdit,
    QMessageBox, QPushButton, QSpinBox,
)

from digibytes.app import App
from digibytes.quickdigi import QuickDigiClient
from digibytes.supplier_dialog import SupplierDialog
from digibytes.supplier_trading import SupplierJournal, purchase_body
from digibytes.supplier_workspace import SupplierWorkspace


APPLICATION = QApplication.instance() or QApplication([])


def offer():
    return dict(id='P_demo', name='Example', description='Activation information',
                currency='USDT', unit_price_usdt='2.50', price_fingerprint='a'*64,
                available=True, stock=5, quantity_limits={'minimum': 1, 'maximum': 5}, required_inputs={})


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {'XDG_DATA_HOME': self.tmp.name})
        self.env.start()
        self.app = App(Path(self.tmp.name) / 'store.sqlite3', fetch_rates=False)
        self.journal = SupplierJournal(Path(self.tmp.name) / 'supplier.sqlite3')
        self.transport = Mock()
        self.credentials = Mock()
        self.credentials.get.return_value = 'qd_rk_demo.ExampleSecret'
        self.window = SupplierWorkspace(self.app,
            client=QuickDigiClient(api_transport=self.transport),
            journal=self.journal, credentials=self.credentials)
        self.window.items = [offer()]
        self.window.render_catalog()
        APPLICATION.processEvents()

    def tearDown(self):
        self.wait()
        self.window.reject()
        self.app.close()
        APPLICATION.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        APPLICATION.processEvents()
        self.env.stop()
        self.tmp.cleanup()

    def wait(self):
        deadline = time.monotonic() + 3
        while self.window.operation_pending and time.monotonic() < deadline:
            APPLICATION.processEvents()
            time.sleep(.01)
        self.assertFalse(self.window.operation_pending)

    def button(self, dialog, text):
        return next(button for button in dialog.findChildren(QPushButton) if button.text() == self.app.t(text))

    def form(self):
        self.window.purchase_form(offer())
        dialog = self.window.child_dialogs[-1]
        dialog.findChild(QSpinBox).setValue(2)
        dialog.findChild(QLineEdit).setText('customer-1')
        dialog.findChild(QCheckBox).setChecked(True)
        return dialog

    def test_catalog_margin_price_and_zero_stock_import(self):
        self.assertEqual(self.window.catalog_table.item(0, 3).text(), '6.50')
        self.window.margin.setValue(7.25)
        self.window.save_margin()
        self.assertEqual(self.window.catalog_table.item(0, 3).text(), '9.75')
        self.window.add_inventory()
        saved = self.app.store.products()[0]
        self.assertEqual((saved['price'], saved['cost'], saved['stock']), (975, 250, 0))
        self.transport.assert_not_called()

    def test_purchase_requires_consent_and_final_confirmation(self):
        dialog = self.form()
        dialog.findChild(QCheckBox).setChecked(False)
        self.button(dialog, 'Confirm paid supplier purchase').click()
        self.transport.assert_not_called()
        self.assertEqual(self.journal.records(), [])
        dialog.findChild(QCheckBox).setChecked(True)
        with patch.object(QMessageBox, 'exec', return_value=QMessageBox.StandardButton.Cancel):
            self.button(dialog, 'Confirm paid supplier purchase').click()
        self.assertEqual(self.journal.records(), [])
        self.assertTrue(dialog.isVisible())
        self.transport.assert_not_called()

    def test_confirmed_purchase_fetches_fresh_quote_and_debits_supplier_cost(self):
        remote = dict(id='QD-demo', status='paid', currency='USDT', total_usdt='5.00',
            product={'id': 'P_demo', 'quantity': 2, 'unit_price_usdt': '2.50'}, delivery={'ready': False})
        self.transport.side_effect = [(200, offer(), None),
            (200, {'status': 'ready', 'purchasing_enabled': True}, None),
            (202, {'order': remote}, None)]
        dialog = self.form()
        with patch.object(QMessageBox, 'exec', return_value=QMessageBox.StandardButton.Yes):
            self.button(dialog, 'Confirm paid supplier purchase').click()
        self.wait()
        self.assertEqual(self.transport.call_args.args[:2], ('POST', '/orders'))
        self.assertEqual(json.loads(self.transport.call_args.args[3])['unit_price_usdt'], '2.50')
        self.assertEqual(self.journal.records()[0]['retail'], '6.50')
        self.assertEqual(self.window.tabs.currentIndex(), 1)

    def test_changed_quote_stops_purchase_before_paid_request(self):
        changed = offer()
        changed['unit_price_usdt'] = '3.00'
        self.transport.return_value = (200, changed, None)
        dialog = self.form()
        with patch.object(QMessageBox, 'exec', return_value=QMessageBox.StandardButton.Yes):
            self.button(dialog, 'Confirm paid supplier purchase').click()
        self.wait()
        self.assertIn('quote changed', self.window.error.text())
        self.assertEqual(self.journal.records(), [])
        self.assertEqual(self.transport.call_count, 1)

    def test_delivery_export_is_exact_utf8_without_bom_or_added_newline(self):
        unit = ' user | password | inner|payload\n\tآخر '
        self.window.delivery_form([unit])
        dialog = self.window.child_dialogs[-1]
        path = Path(self.tmp.name) / 'unit.txt'
        with patch('digibytes.supplier_workspace.QFileDialog.getSaveFileName', return_value=(str(path), '')):
            self.button(dialog, 'Save complete unit').click()
        self.assertEqual(path.read_bytes(), unit.encode('utf-8'))

    def test_expired_deposit_hides_receiver_and_disables_copy(self):
        self.window.deposit_form(dict(id='wdi-demo', status='awaiting_payment', payable=True,
            exact_amount_usdt='10.0007', expires_at='2000-01-01T00:00:00+00:00',
            payment_method='usdt_bep20', instructions={'address': '0x'+'1'*40, 'network': 'BSC', 'send_exact_amount': True}))
        dialog = self.window.child_dialogs[-1]
        self.assertFalse(self.button(dialog, 'Copy receiver').isEnabled())
        self.assertFalse(any('0x'+'1'*40 in field.text() for field in dialog.findChildren(QLabel)))

    def test_key_change_requires_same_account_confirmation_with_saved_orders(self):
        self.journal.prepare('order', purchase_body(offer(), 2), 'customer-1', '6.50', 'Example')
        dialog = SupplierDialog(self.window, credentials=self.credentials, journal=self.journal)
        dialog.key.setText('qd_rk_rotated.NewSecret')
        dialog.connect_key()
        self.assertFalse(dialog.operation_pending)
        self.assertIn('same QuickDigi account', dialog.error.text())
        self.credentials.set.assert_not_called()
        dialog.reject()

    def test_arabic_workspace_is_rtl_and_core_actions_are_translated(self):
        self.window.reject()
        APPLICATION.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.language = 'ar'
        self.app.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.window = SupplierWorkspace(self.app, credentials=self.credentials,
                                       journal=self.journal, client=QuickDigiClient(api_transport=self.transport))
        self.assertEqual(self.window.layoutDirection(), Qt.LayoutDirection.RightToLeft)
        self.assertEqual(self.window.tabs.tabText(0), 'منتجات المورد')
        self.assertIn('إيداع', self.button(self.window, 'Deposit USDT').text())


if __name__ == '__main__':
    unittest.main()
