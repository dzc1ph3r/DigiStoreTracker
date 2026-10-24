"""Real offscreen Qt supplier flows with mocked network and credential storage."""

import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ['QT_QPA_PLATFORM'] = 'offscreen'

from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication, QDoubleSpinBox, QLabel, QLineEdit,
    QMessageBox, QPushButton, QSpinBox,
)

from digibytes.app import App
from digibytes.quickdigi import QuickDigiClient
from digibytes.supplier_dialog import SupplierDialog
from digibytes.supplier_trading import SupplierJournal, purchase_body
from digibytes.supplier_workspace import SupplierWorkspace
from digibytes.ai.supplier import SupplierTools
from digibytes.supplier_reconciliation import DeliveredOrder
from datetime import datetime, timezone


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
        return dialog

    def test_catalog_margin_price_and_zero_stock_import(self):
        self.assertEqual(self.window.catalog_table.item(0, 2).text(), '4.00')
        self.assertEqual(self.window.catalog_table.item(0, 3).text(), '6.50')
        self.window.margin.setValue(7.25)
        self.window.save_margin()
        self.assertEqual(self.window.catalog_table.item(0, 3).text(), '9.75')
        self.window.add_inventory()
        saved = self.app.store.products()[0]
        self.assertEqual((saved['price'], saved['cost'], saved['stock']), (975, 250, 0))
        self.transport.assert_not_called()

    def test_catalog_suggests_margin_from_higher_supplier_cost_without_ai_prompt(self):
        self.window.items = [dict(offer(), unit_price_usdt='30.00')]
        self.window.render_catalog()
        self.assertEqual(self.window.catalog_table.item(0, 2).text(), '7.50')
        self.assertEqual(self.window.catalog_table.item(0, 3).text(), '37.50')
        self.assertEqual(self.window.margin.value(), 7.5)
        self.assertEqual(self.transport.call_count, 0)

    def test_supplier_forms_have_no_checkbox_or_permission_selector_widgets(self):
        from PySide6.QtWidgets import QCheckBox
        self.window.purchase_form(offer())
        dialog = self.window.child_dialogs[-1]
        self.assertEqual(dialog.findChildren(QCheckBox), [])
        dialog.reject()

    def preview_from_copilot(self):
        client = Mock()
        client.request.return_value = offer()
        tools = SupplierTools(client, self.credentials)
        draft = tools.prepare_supplier_purchase({'supplier_product_id': 'P_demo', 'quantity': 2, 'margin_per_unit_minor': 475})
        self.app.show_page('AI')
        panel = self.app.ai_panel
        panel.session = SimpleNamespace(copilot=SimpleNamespace(supplier=tools))
        panel.add_supplier_preview(draft['proposal_id'])
        return panel, draft

    def test_copilot_handoff_prefills_review_without_authorizing_or_placing_order(self):
        panel, draft = self.preview_from_copilot()
        with (patch.object(self.app, 'supplier_dialog', return_value=self.window),
              patch.object(self.window.trading, 'fresh', return_value=offer()) as fresh):
            panel.review_supplier_preview(draft['proposal_id'])
            self.wait()
            panel.review_supplier_preview(draft['proposal_id'])
            fresh.assert_called_once_with('P_demo')
        dialog = self.window.child_dialogs[-1]
        self.assertEqual(dialog.findChild(QSpinBox).value(), 2)
        self.assertEqual(dialog.findChild(QDoubleSpinBox).value(), 4.75)
        self.assertEqual(dialog.findChild(QLineEdit).text(), '')
        self.assertEqual(self.journal.records(), [])
        self.transport.assert_not_called()
        dialog.reject()

    def test_copilot_changed_supplier_quote_does_not_open_purchase_form(self):
        panel, draft = self.preview_from_copilot()
        with (patch.object(self.app, 'supplier_dialog', return_value=self.window),
              patch.object(self.window.trading, 'fresh', return_value=dict(offer(), unit_price_usdt='2.51'))):
            panel.review_supplier_preview(draft['proposal_id'])
            self.wait()
        self.assertEqual(self.window.child_dialogs, [])
        self.assertIn('quote changed', self.window.error.text())
        self.assertEqual(self.journal.records(), [])

    def reconciliation_dialog(self, *, existing=False):
        self.app.store.save_product('Example', 'QuickDigi', '6.50', '2.50', '0')
        self.app.store.adjust_balance(1, '20', 'Opening')
        product_id = self.app.store.products()[0]['id']
        if existing:
            self.app.store.restock(product_id, '2', '2.50', 1)
        proof = DeliveredOrder('request-demo', 'QD-demo', 'P_demo', 'Example', 2, 250, datetime.now(timezone.utc).isoformat())
        self.window.reconciliation_form(proof)
        dialog = self.window.child_dialogs[-1]
        from PySide6.QtWidgets import QComboBox
        products, mode, accounts, transactions = dialog.findChildren(QComboBox)
        products.setCurrentIndex(1)
        if existing:
            mode.setCurrentIndex(1)
            transactions.setCurrentIndex(1)
        else:
            accounts.setCurrentIndex(1)
        return proof, dialog, product_id

    def test_reconciliation_confirmation_updates_local_ledger_without_supplier_purchase(self):
        proof, dialog, product_id = self.reconciliation_dialog()
        with patch.object(QMessageBox, 'exec', return_value=QMessageBox.StandardButton.Cancel):
            self.button(dialog, 'Confirm ledger reconciliation').click()
        self.assertEqual(self.app.store.product(product_id)['stock'], 0)
        with (patch.object(QMessageBox, 'exec', return_value=QMessageBox.StandardButton.Yes),
              patch('digibytes.supplier_workspace.verify_delivered', return_value=proof) as verify):
            self.button(dialog, 'Confirm ledger reconciliation').click()
            self.wait()
            verify.assert_called_once_with(self.window.trading, 'request-demo')
        self.assertEqual(self.app.store.product(product_id)['stock'], 2)
        self.assertEqual(self.app.store.accounts()[0]['balance'], 1500)
        self.assertEqual(self.app.store.summary()['profit'], 0)
        self.assertIn('reconciled', self.window.status.text())
        self.transport.assert_not_called()

    def test_reconciliation_link_ui_does_not_debit_or_restock_twice(self):
        proof, dialog, product_id = self.reconciliation_dialog(existing=True)
        before_accounts, before_transactions = self.app.store.accounts(), self.app.store.transactions()
        with (patch.object(QMessageBox, 'exec', return_value=QMessageBox.StandardButton.Yes),
              patch('digibytes.supplier_workspace.verify_delivered', return_value=proof)):
            self.button(dialog, 'Confirm ledger reconciliation').click()
            self.wait()
        self.assertEqual(self.app.store.product(product_id)['stock'], 2)
        self.assertEqual(self.app.store.accounts(), before_accounts)
        self.assertEqual(self.app.store.transactions(), before_transactions)

    def test_duplicate_catalog_import_preserves_existing_product_and_explains_edit(self):
        self.window.add_inventory()
        before = tuple(self.app.store.products()[0])
        self.window.margin.setValue(12)
        self.window.add_inventory()
        self.assertEqual(len(self.app.store.products()), 1)
        self.assertEqual(tuple(self.app.store.products()[0]), before)
        self.assertIn('Edit it from Inventory', self.window.error.text())
        self.assertNotIn('UNIQUE constraint', self.window.error.text())
        self.transport.assert_not_called()

    def test_long_descriptions_do_not_collapse_catalogue_or_block_navigation(self):
        description = ('Product details and activation instructions. تفاصيل التفعيل\n' * 100)
        self.window.items = [dict(offer(), id=f'P_{i}', name=f'Product {i}', description=description)
                             for i in range(60)]
        self.window.render_catalog()
        self.window.resize(1120, 700)
        APPLICATION.processEvents()
        table = self.window.catalog_table
        self.assertGreaterEqual(table.viewport().height(), 120)
        self.assertEqual(self.window.description.toPlainText(), description)
        self.assertGreater(self.window.description.verticalScrollBar().maximum(), 0)
        self.assertGreater(table.verticalScrollBar().maximum(), 0)
        table.setFocus()
        QTest.keyClick(table, Qt.Key.Key_End, Qt.KeyboardModifier.ControlModifier)
        APPLICATION.processEvents()
        self.assertEqual(self.window.selected_product()['id'], 'P_59')
        self.assertTrue(table.viewport().rect().intersects(table.visualItemRect(table.item(59, 0))))
        self.assertGreater(table.verticalScrollBar().value(), 0)
        self.transport.assert_not_called()
        self.assertEqual(self.journal.records(), [])

    def test_description_scroll_and_catalogue_search_work_in_arabic(self):
        self.window.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        description = 'تعليمات شراء طويلة\n' * 150
        self.window.items = [dict(offer(), id='P_1', name='الأول', description=description),
                             dict(offer(), id='P_2', name='الثاني', description='الوصف الثاني')]
        self.window.render_catalog()
        APPLICATION.processEvents()
        self.window.description.verticalScrollBar().setValue(self.window.description.verticalScrollBar().maximum())
        self.assertGreater(self.window.description.verticalScrollBar().value(), 0)
        self.window.search.setText('الثاني')
        APPLICATION.processEvents()
        self.assertEqual(self.window.catalog_table.rowCount(), 1)
        self.assertEqual(self.window.selected_product()['id'], 'P_2')
        self.assertEqual(self.window.description.toPlainText(), 'الوصف الثاني')
        self.assertGreaterEqual(self.window.catalog_table.viewport().height(), 120)

    def test_purchase_requires_unique_reference_and_final_confirmation(self):
        dialog = self.form()
        reference = dialog.findChild(QLineEdit)
        reference.setText('')
        self.button(dialog, 'Confirm paid supplier purchase').click()
        reference.setText('customer-1')
        self.transport.assert_not_called()
        self.assertEqual(self.journal.records(), [])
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
        with patch.object(QMessageBox, 'exec', return_value=QMessageBox.StandardButton.Cancel):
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
