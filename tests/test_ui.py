"""Exercise real Qt widgets offscreen, including Arabic forms and financial flows."""

import os
from datetime import datetime, timezone
from pathlib import Path
from string import Formatter
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ['QT_QPA_PLATFORM'] = 'offscreen'

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QMessageBox, QPushButton, QTableWidget

from digibytes.app import App, PAGES
from digibytes.i18n import AR, error_text, tr
from digibytes.store import money, quantity
from digibytes.store import Store
from digibytes.rates import parse_response
from digibytes.import_dialog import ImportDialog


APPLICATION = QApplication.instance() or QApplication([])
APPLICATION.setStyle('Fusion')


class TranslationTests(unittest.TestCase):
    def test_all_translated_placeholders_match(self):
        def fields(text):
            return {key for _, key, _, _ in Formatter().parse(text) if key}
        for english, arabic in AR.items():
            with self.subTest(english=english):
                self.assertEqual(fields(english), fields(arabic))
                self.assertTrue(arabic)

    def test_interpolation_and_dynamic_errors(self):
        self.assertEqual(tr('ar', 'Restock {name}', name='مفتاح'), 'تزويد مخزون مفتاح')
        self.assertIn('403', error_text('ar', 'Google returned HTTP 403. Check authorization and Sheets API access.'))
        self.assertIn('Inventory', error_text('ar', 'The report tab Inventory was removed. Create a new report from Settings.'))
        self.assertEqual(error_text('ar', 'File {unknown} missing'), 'File {unknown} missing')

    def test_arabic_and_persian_numbers(self):
        self.assertEqual(money('١٬٢٣٤٫٥٦'), 123456)
        self.assertEqual(money('۱۲٫۵۰'), 1250)
        self.assertEqual(quantity('٣'), 3)
        for invalid in ('١٫٢٣٤', '؜-١', 'ليس رقمًا'):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                money(invalid)


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {'XDG_DATA_HOME': self.tmp.name, 'LOCALAPPDATA': self.tmp.name})
        self.environment.start()
        self.errors = []
        self.hook = patch.object(sys, 'excepthook', lambda *args: self.errors.append(args))
        self.hook.start()
        self.path = Path(self.tmp.name) / 'store.sqlite3'
        self.window = App(self.path, fetch_rates=False)
        self.window.show()
        APPLICATION.processEvents()

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        APPLICATION.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        APPLICATION.processEvents()
        self.environment.stop()
        self.hook.stop()
        self.tmp.cleanup()
        self.assertEqual(self.errors, [])

    def seed(self):
        self.window.store.adjust_balance(1, '100', 'Opening')
        self.window.store.save_product('مفتاح لعبة', 'Games', '12.50', '5', '3',
            information='تفعيل عالمي', purchase_instructions='https://supplier.example')

    def test_ai_panel_survives_navigation_currency_and_language_changes(self):
        self.window.show_page('AI')
        panel = self.window.ai_panel
        panel.model.setText('fictional-model')
        panel.question.setText('A pending question')
        self.window.show_page('Inventory')
        APPLICATION.processEvents()
        self.window.show_page('AI')
        self.assertIs(self.window.ai_panel, panel)
        self.assertEqual(panel.question.text(), 'A pending question')
        self.window.language_combo.setCurrentIndex(1)
        APPLICATION.processEvents()
        self.assertIs(self.window.ai_panel, panel)
        self.assertEqual(panel.send.text(), 'اسأل المساعد')
        self.assertEqual(panel.model.text(), 'fictional-model')
        self.window.currency_combo.setCurrentText('DZD')
        panel.suggest('Summarize my {currency} sales this month.')
        self.assertIn('DZD', panel.question.text())

    def test_ai_defaults_to_gemma_ollama_cloud_without_permission_controls(self):
        self.window.show_page('AI')
        panel = self.window.ai_panel
        self.assertEqual(panel.model.text(), 'gemma4:31b-cloud')
        self.assertEqual(panel.provider.currentIndex(), 1)
        self.assertEqual(panel.endpoint.text(), 'http://127.0.0.1:11434')
        self.assertFalse(hasattr(panel, 'consent'))
        self.assertFalse(hasattr(panel, 'allow_balances'))
        self.assertIsNone(panel.session)
        self.assertFalse(panel.busy)

    def test_desktop_pages_do_not_create_checkbox_widgets(self):
        from PySide6.QtWidgets import QCheckBox
        for page in PAGES:
            self.window.show_page(page)
            self.assertEqual(self.window.scroll.widget().findChildren(QCheckBox), [], page)

    def test_ai_assistant_shortcut_is_available_from_every_page(self):
        for page in PAGES:
            self.window.show_page(page)
            self.assertTrue(self.window.ai_shortcut.isVisible())
        self.window.show_page('Inventory')
        self.window.ai_shortcut.click()
        self.assertEqual(self.window.page, 'Inventory')
        self.assertEqual(self.window.ai_context_page, 'Inventory')
        self.assertTrue(self.window.ai_popup.isVisible())
        self.assertIsNotNone(self.window.ai_panel)

    def test_supplier_catalogue_is_in_inventory_and_refreshes_after_import(self):
        self.window.show_page('Settings')
        self.assertFalse(any(b.text() == self.window.t('Open supplier workspace')
                             for b in self.window.scroll.widget().findChildren(QPushButton)))
        self.window.show_page('Inventory')
        self.assertTrue(any(b.text() == self.window.t('Browse supplier catalogue')
                            for b in self.window.scroll.widget().findChildren(QPushButton)))
        workspace = self.window.supplier_dialog()
        self.seed()
        workspace.reject()
        APPLICATION.processEvents()
        self.assertEqual(self.window.page, 'Inventory')
        self.assertEqual(self.window.product_table.rowCount(), 1)

    def save_form(self, dialog, values):
        for key, value in values.items():
            dialog.variables[key].set(value)
        dialog.submit()
        self.assertFalse(dialog.error.isVisible(), dialog.error.text())
        self.assertNotIn(dialog, self.window.dialogs)
        APPLICATION.processEvents()

    def test_all_pages_empty_and_populated_in_both_languages(self):
        for populate in (False, True):
            if populate:
                self.seed()
            for index in (0, 1):
                self.window.language_combo.setCurrentIndex(index)
                for currency in ('USD', 'DZD'):
                    self.window.currency_combo.setCurrentText(currency)
                    for page in PAGES:
                        self.window.show_page(page)
                        APPLICATION.processEvents()
                        self.assertTrue(self.window.heading.text())
                        self.assertEqual(self.window.nav_buttons[page].text(), self.window.t(page))

    def test_language_switch_preserves_page_currency_and_data(self):
        self.seed()
        self.window.show_page('Inventory')
        self.window.language_combo.setCurrentIndex(1)
        APPLICATION.processEvents()
        self.assertEqual(self.window.layoutDirection(), Qt.LayoutDirection.RightToLeft)
        self.assertEqual(self.window.page, 'Inventory')
        self.assertEqual(self.window.store.setting('language'), 'ar')
        self.assertEqual(self.window.currency, 'USD')
        self.assertEqual(self.window.product_table.horizontalHeaderItem(0).text(), 'المنتج')
        self.assertFalse(self.window.nav_buttons['Inventory'].icon().isNull())
        self.assertEqual(self.window.store.products()[0]['stock'], 3)

    def test_language_preference_survives_restart(self):
        self.window.language_combo.setCurrentIndex(1)
        other = App(self.path, fetch_rates=False)
        try:
            self.assertEqual(other.language, 'ar')
            self.assertEqual(other.layoutDirection(), Qt.LayoutDirection.RightToLeft)
        finally:
            other.close()
            other.deleteLater()

    def test_arabic_product_notes_and_zero_stock(self):
        self.window.language_combo.setCurrentIndex(1)
        dialog = self.window.product_dialog()
        self.assertEqual(dialog.layoutDirection(), Qt.LayoutDirection.RightToLeft)
        self.assertEqual(dialog.variables['Name'].widget.accessibleName(), 'الاسم')
        self.save_form(dialog, {'Name': 'اشتراك', 'Unit sale price': '١٢٫٥٠', 'Unit cost': '٥',
            'Opening stock': '٠', 'Product information': 'السطر الأول\nالسطر الثاني',
            'How to purchase': 'اتصل بالمورد'})
        product = self.window.store.products()[0]
        self.assertEqual(product['price'], 1250)
        self.assertEqual(product['stock'], 0)
        self.assertEqual(product['information'], 'السطر الأول\nالسطر الثاني')
        self.assertEqual(product['purchase_instructions'], 'اتصل بالمورد')

    def test_sale_preview_matches_saved_amount(self):
        self.seed()
        dialog = self.window.sale_dialog()
        dialog.variables['Quantity'].set('2')
        dialog.variables['Payment fee'].set('0.50')
        self.assertIn('25.00 USD', dialog.preview.text())
        self.assertIn('24.50 USD', dialog.preview.text())
        self.save_form(dialog, {})
        self.assertEqual(self.window.store.summary()['balance'], 12450)
        self.assertEqual(self.window.store.products()[0]['stock'], 1)

    def test_arabic_validation_keeps_form_open_and_data_unchanged(self):
        self.window.language_combo.setCurrentIndex(1)
        dialog = self.window.expense_dialog()
        dialog.variables['Description'].set('استضافة')
        dialog.variables['Amount'].set('١٠')
        dialog.submit()
        self.assertIn(dialog, self.window.dialogs)
        self.assertEqual(dialog.error.text(), 'رصيد هذا الحساب غير كافٍ.')
        self.assertEqual(self.window.store.transactions(), [])
        dialog.reject()

    def test_inventory_search_includes_notes_and_preserves_selection(self):
        self.seed()
        self.window.show_page('Inventory')
        product = self.window.store.products()[0]
        self.window.select_id(self.window.product_table, product['id'])
        self.window.search_input.setText('supplier')
        APPLICATION.processEvents()
        self.assertEqual(self.window.product_table.rowCount(), 1)
        self.assertEqual(self.window.selected_id(self.window.product_table), product['id'])
        self.assertIn('https://supplier.example', self.window.product_details.text())
        self.window.search_input.setText('no match')
        APPLICATION.processEvents()
        self.assertEqual(self.window.product_table.rowCount(), 0)
        self.window.search_input.clear()
        APPLICATION.processEvents()
        self.assertEqual(self.window.product_table.rowCount(), 1)

    def test_sorting_uses_money_value_and_keeps_record_identity(self):
        self.seed()
        self.window.store.save_product('Cheaper', 'Games', '2', '1', '3')
        self.window.show_page('Inventory')
        table = self.window.product_table
        table.sortItems(2, Qt.SortOrder.AscendingOrder)
        self.assertEqual(table.item(0, 0).text(), 'Cheaper')
        self.assertEqual(table.item(0, 2).text(), '2.00 USD')
        table.selectRow(0)
        selected = self.window.selected_id(table)
        self.assertEqual(self.window.store.product(selected)['name'], 'Cheaper')

    def test_activity_filters_do_not_change_ledger(self):
        self.seed()
        self.window.store.expense(1, '3', 'Hosting')
        self.window.show_page('Activity')
        self.window.search_input.setText('Hosting')
        APPLICATION.processEvents()
        tables = [t for t in self.window.scroll.widget().findChildren(QTableWidget) if t.isVisible()]
        self.assertEqual(len(tables), 1)
        self.assertEqual(tables[0].rowCount(), 1)
        combos = self.window.scroll.widget().findChildren(QComboBox)
        types = next(c for c in combos if c.accessibleName() == self.window.t('Type'))
        types.setCurrentIndex(types.findData('Sale'))
        APPLICATION.processEvents()
        self.assertEqual(len(self.window.store.transactions()), 2)
        self.assertFalse(any(t.isVisible() for t in self.window.scroll.widget().findChildren(QTableWidget)))

    def test_exports_keep_arabic_notes_and_neutralize_formulas(self):
        self.seed()
        self.window.store.save_product('=example', 'Notes', '1', '0',
            information='معلومات المنتج', purchase_instructions='خطوات الشراء')
        with patch('digibytes.app.QFileDialog.getExistingDirectory', return_value=self.tmp.name):
            self.window.export_csv()
        path = next(Path(self.tmp.name).glob('digibytes-*/inventory.csv'))
        text = path.read_text(encoding='utf-8-sig')
        self.assertIn("'=example", text)
        self.assertIn('معلومات المنتج', text)
        self.assertIn('خطوات الشراء', text)

    def test_missing_google_connection_shows_setup(self):
        self.window.sync()
        self.assertEqual(self.window.page, 'Settings')
        self.assertFalse(self.window.busy)
        self.assertIn('Connect your Google account', self.window.toast.text())

    def test_background_sync_survives_language_change(self):
        self.window.google.private_json(self.window.google.tokens, {'access_token': 'mock'})
        with patch.object(self.window.google, 'publish', return_value='mock-sheet'):
            self.window.sync()
            self.assertTrue(self.window.busy)
            self.assertFalse(self.window.sync_button.isEnabled())
            self.window.language_combo.setCurrentIndex(1)
            deadline = time.monotonic() + 3
            while self.window.busy and time.monotonic() < deadline:
                APPLICATION.processEvents()
                time.sleep(.01)
        self.assertFalse(self.window.busy)
        self.assertEqual(self.window.store.setting('spreadsheet_id'), 'mock-sheet')
        self.assertIn(self.window.t('Google Sheets synced'), self.window.status.text())

    def test_google_sign_in_runs_browser_flow_and_clears_waiting_controls(self):
        self.window.google.private_json(self.window.google.credentials,
            {'installed': {'client_id': 'test', 'client_secret': 'test'}})
        def connect(on_authorization, cancelled, language):
            on_authorization('https://accounts.google.com/o/oauth2/v2/auth?state=test', False)
        with patch.object(self.window.google, 'connect', side_effect=connect) as sign_in:
            self.window.connect_google()
            deadline = time.monotonic() + 3
            while self.window.busy and time.monotonic() < deadline:
                APPLICATION.processEvents()
                time.sleep(.01)
        self.assertFalse(self.window.busy)
        self.assertFalse(self.window.auth_pending)
        self.assertEqual(self.window.auth_url, '')
        self.assertEqual(self.window.page, 'Settings')
        self.assertIn('Google connected', self.window.status.text())
        sign_in.assert_called_once()

    def test_google_sign_in_never_requests_a_json_file(self):
        with patch.dict(os.environ, {'DIGIBYTES_GOOGLE_CLIENT_ID': '', 'DIGIBYTES_GOOGLE_CLIENT_SECRET': ''}):
            self.window.google.credentials.unlink(missing_ok=True)
            self.window.show_page('Settings')
            APPLICATION.processEvents()
            texts = [button.text() for button in self.window.scroll.widget().findChildren(QPushButton)]
            self.assertIn('Sign in with Google', texts)
            self.assertNotIn('Configure Google app', texts)
            self.assertFalse(any('JSON' in text for text in texts))
            with patch('digibytes.app.QFileDialog.getOpenFileName') as choose_file:
                self.window.connect_google()
                choose_file.assert_not_called()
            self.assertFalse(self.window.busy)
            self.assertIn('app maintainer', self.window.toast.text())

    def test_configured_google_sign_in_uses_browser_without_file_dialog(self):
        self.window.google.credentials.unlink(missing_ok=True)
        with patch.dict(os.environ, {'DIGIBYTES_GOOGLE_CLIENT_ID': 'desktop-id', 'DIGIBYTES_GOOGLE_CLIENT_SECRET': 'desktop-secret'}):
            with patch('digibytes.app.QFileDialog.getOpenFileName') as choose_file, patch.object(
                    self.window.google, 'connect') as connect:
                self.window.connect_google()
                deadline = time.monotonic() + 3
                while self.window.busy and time.monotonic() < deadline:
                    APPLICATION.processEvents()
                    time.sleep(.01)
                choose_file.assert_not_called()
                connect.assert_called_once()

    def test_ccp_balance_form_uses_dzd_when_viewing_usd(self):
        self.assertEqual(self.window.currency, 'USD')
        dialog = self.window.balance_dialog('CCP')
        self.assertEqual(dialog.variables['Account'].get(), 'CCP · DZD')
        self.save_form(dialog, {'Actual balance': '25000'})
        self.assertEqual(self.window.store.summary('DZD')['balance'], 2500000)

    def test_edit_balance_prefills_current_amount_and_tracks_only_adjustment(self):
        self.seed()
        self.window.show_page('Accounts')
        button = self.window.scroll.widget().findChild(QPushButton, 'balance_Binance')
        button.click()
        dialog = self.window.dialogs[-1]
        self.assertEqual(dialog.variables['Actual balance'].get(), '100.00')
        self.save_form(dialog, {'Actual balance': '125.50', 'Reason': 'Balance correction'})
        self.assertEqual(self.window.store.summary()['balance'], 12550)
        self.assertEqual(self.window.store.summary()['revenue'], 0)
        self.assertEqual(self.window.store.summary()['profit'], 0)
        transaction = self.window.store.transactions()[0]
        self.assertEqual((transaction['kind'], transaction['amount']), ('Adjustment', 2550))
        dialog = self.window.balance_dialog('CCP')
        self.assertEqual(dialog.variables['Actual balance'].get(), '0.00')
        dialog.variables['Account'].set('Binance · USD')
        self.assertEqual(dialog.variables['Actual balance'].get(), '125.50')
        dialog.reject()

    def test_sql_export_action_creates_a_complete_backup(self):
        self.seed()
        path = Path(self.tmp.name) / 'all-data.sql'
        with patch('digibytes.app.QFileDialog.getSaveFileName', return_value=(str(path), '')):
            self.window.export_sql()
        preview = self.window.store.inspect_sql(path)
        self.assertEqual(preview.products, 1)
        self.assertEqual(preview.accounts, 5)
        self.assertIn('SQL backup exported', self.window.toast.text())

    def test_sql_import_confirmation_restores_preferences_and_requires_google_login(self):
        path = Path(self.tmp.name) / 'all-data.sql'
        source = Store(Path(self.tmp.name) / 'other-device.sqlite3')
        try:
            source.adjust_balance(1, '42.50', 'Opening')
            source.save_product('اشتراك', '', '20', '5', '2', information='تفاصيل')
            source.set_setting('language', 'ar')
            source.set_setting('currency', 'DZD')
            source.export_sql(path)
        finally:
            source.close()
        self.window.google.private_json(self.window.google.tokens, {'access_token': 'old-device-token'})
        def confirm(dialog):
            self.assertIn('1 products', dialog.text())
            for button in dialog.buttons():
                if dialog.buttonRole(button) == QMessageBox.ButtonRole.AcceptRole:
                    button.click()
                    return 0
        with patch('digibytes.app.QFileDialog.getOpenFileName', return_value=(str(path), '')), patch.object(QMessageBox, 'exec', confirm):
            self.window.import_sql()
        APPLICATION.processEvents()
        self.assertEqual(self.window.store.products()[0]['name'], 'اشتراك')
        self.assertEqual(self.window.language, 'ar')
        self.assertEqual(self.window.currency, 'DZD')
        self.assertFalse(self.window.google.tokens.exists())
        self.assertEqual(self.window.store.setting('google_reauth_required'), '1')
        self.assertFalse(self.window.restoring_data)
        self.assertTrue(list((Path(self.tmp.name) / 'backups').glob('*.sqlite3')))

    def test_sql_import_cancel_and_invalid_file_leave_current_store_intact(self):
        self.seed()
        before = self.window.store.products()
        path = Path(self.tmp.name) / 'all-data.sql'
        self.window.store.export_sql(path)
        with patch('digibytes.app.QFileDialog.getOpenFileName', return_value=(str(path), '')), patch.object(QMessageBox, 'exec', lambda dialog: 0):
            self.window.import_sql()
        self.assertEqual(self.window.store.products(), before)
        self.assertFalse((Path(self.tmp.name) / 'backups').exists())
        path.write_text('not SQL')
        with patch('digibytes.app.QFileDialog.getOpenFileName', return_value=(str(path), '')):
            self.window.import_sql()
        self.assertEqual(self.window.store.products(), before)
        self.assertIn('SQL import failed', self.window.toast.text())
        self.assertFalse(self.window.restoring_data)

    def test_csv_preview_imports_on_confirmation_only(self):
        path = Path(self.tmp.name) / 'products.csv'
        path.write_text("product name,supplier's price,reseller price,product description,purchase guide\nKey,5,12,Details,Guide\n")
        with patch('digibytes.app.QFileDialog.getOpenFileName', return_value=(str(path), '')):
            dialog = self.window.import_product_csv()
        self.assertIsInstance(dialog, ImportDialog)
        self.assertEqual(self.window.store.products(), [])
        self.assertTrue(dialog.import_button.isEnabled())
        dialog.import_products()
        APPLICATION.processEvents()
        self.assertEqual(self.window.store.products()[0]['purchase_instructions'], 'Guide')
        self.assertEqual(self.window.page, 'Inventory')

    def test_csv_validation_blocks_partial_import_and_cancel_is_safe(self):
        path = Path(self.tmp.name) / 'products.csv'
        path.write_text("product name,supplier's price,reseller price,product description,purchase guide\nGood,5,12,Details,Guide\nBad,-1,12,,\n")
        dialog = ImportDialog(self.window, path)
        APPLICATION.processEvents()
        self.assertFalse(dialog.import_button.isEnabled())
        self.assertIn('Row 3', dialog.error.text())
        dialog.import_products()
        self.assertEqual(self.window.store.products(), [])
        dialog.reject()
        self.assertEqual(self.window.store.products(), [])

    def test_csv_preview_supports_arabic_and_currency_selection(self):
        self.window.language_combo.setCurrentIndex(1)
        path = Path(self.tmp.name) / 'products.csv'
        path.write_text('اسم المنتج,سعر المورد,سعر الموزع,وصف المنتج,دليل الشراء\nاشتراك,٥٠٠,١٥٠٠,وصف,دليل\n', encoding='utf-8')
        dialog = ImportDialog(self.window, path)
        dialog.currency.setCurrentText('DZD')
        self.assertEqual(dialog.layoutDirection(), Qt.LayoutDirection.RightToLeft)
        self.assertTrue(dialog.import_button.isEnabled())
        dialog.import_products()
        APPLICATION.processEvents()
        self.assertEqual(self.window.store.products()[0]['currency'], 'DZD')
        self.assertEqual(self.window.store.products()[0]['price'], 150000)
        self.assertEqual(self.window.store.products()[0]['information'], 'وصف')

    def test_dzd_estimate_is_visible_for_each_requested_platform(self):
        self.seed()
        quote = parse_response({'updatedAt': datetime.now(timezone.utc).isoformat(),
            'currencies': [{'code': 'USDT', 'buy': '250'}]})
        self.window.store.set_setting('parallel_rate', quote.to_json())
        self.window.show_page('Accounts')
        APPLICATION.processEvents()
        for name in ('Binance', 'Bybit', 'PayPal', 'RedotPay'):
            estimate = self.window.scroll.widget().findChild(QLabel, 'dzdEstimate_' + name)
            self.assertIsNotNone(estimate)
            self.assertIn('DZD', estimate.text())
        self.assertIn('25,000.00', self.window.scroll.widget().findChild(QLabel, 'dzdEstimate_Binance').text())
        self.assertEqual(self.window.store.summary()['balance'], 10000)

    def test_platform_accounts_and_form_choices_are_usd_only(self):
        for currency in ('USD', 'DZD'):
            self.window.currency_combo.setCurrentText(currency)
            self.window.show_page('Accounts')
            APPLICATION.processEvents()
            choices = self.window.choices(currency)
            if currency == 'DZD':
                self.assertEqual(list(choices), ['CCP · DZD'])
            else:
                self.assertEqual(len(choices), 4)
                self.assertIn('RedotPay · USD', choices)

    def test_rate_refresh_caches_quote_and_failure_preserves_it(self):
        quote = parse_response({'updatedAt': datetime.now(timezone.utc).isoformat(),
            'currencies': [{'code': 'USDT', 'buy': '250'}]})
        def wait():
            deadline = time.monotonic() + 3
            while self.window.rate_busy and time.monotonic() < deadline:
                APPLICATION.processEvents()
                time.sleep(.01)
            self.assertFalse(self.window.rate_busy)
        with patch('digibytes.app.fetch_rate', return_value=quote):
            self.window.refresh_rate()
            wait()
        self.assertEqual(self.window.store.rate_quote(), quote)
        self.assertFalse(self.window.busy)
        with patch('digibytes.app.fetch_rate', side_effect=ValueError('Cannot refresh the parallel rate. Cached estimates remain available.')):
            self.window.refresh_rate()
            wait()
        self.assertEqual(self.window.store.rate_quote(), quote)
        self.assertTrue(self.window.rate_error)
        label = self.window.scroll.widget().findChild(QLabel, 'rateValue')
        self.assertIn('Cached', label.text())


if __name__ == '__main__':
    unittest.main()
