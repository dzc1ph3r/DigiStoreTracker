"""Run both languages and all desktop flows without a display server or live Google."""

import os
from datetime import datetime, timezone
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

os.environ['QT_QPA_PLATFORM'] = 'offscreen'
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QApplication, QTabWidget

from digibytes.app import App, PAGES
from digibytes.rates import parse_response


def main():
    application = QApplication.instance() or QApplication([])
    application.setStyle('Fusion')
    with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {'XDG_DATA_HOME': temporary, 'LOCALAPPDATA': temporary}):
        app = App(Path(temporary) / 'ui.sqlite3', fetch_rates=False)
        app.show()
        application.processEvents()

        def form(open_dialog, values):
            dialog = open_dialog()
            application.processEvents()
            assert dialog is not None
            for key, value in values.items():
                dialog.variables[key].set(value)
            dialog.submit()
            assert not dialog.error.isVisible(), dialog.error.text()
            assert dialog not in app.dialogs
            application.processEvents()

        form(app.balance_dialog, {'Account': 'Binance · USD', 'Actual balance': '1000'})
        form(app.balance_dialog, {'Account': 'RedotPay · USD', 'Actual balance': '100'})
        form(app.balance_dialog, {'Account': 'CCP · DZD', 'Actual balance': '30000'})
        form(app.product_dialog, {'Name': 'Game key', 'Unit sale price': '15', 'Unit cost': '5', 'Opening stock': '5',
            'Product information': 'PC game\nGlobal activation.', 'How to purchase': 'Visit supplier.example\nChoose a global key.'})
        form(app.sale_dialog, {'Quantity': '2', 'Payment fee': '0.50'})
        form(app.expense_dialog, {'Description': 'Hosting', 'Amount': '3'})
        app.show_page('Inventory')
        product_id = app.store.products()[0]['id']
        app.select_id(app.product_table, product_id)
        form(app.edit_product, {'Unit sale price': '16'})
        assert app.store.product(product_id)['information'] == 'PC game\nGlobal activation.'
        app.select_id(app.product_table, product_id)
        form(app.restock_dialog, {'Quantity': '2', 'Unit purchase cost': '6'})
        form(app.transfer_dialog, {'From': 'Binance · USD', 'To': 'Bybit · USD',
            'Amount sent (source currency)': '10', 'Fee (source currency)': '1'})
        form(app.transfer_dialog, {'From': 'Binance · USD', 'To': 'CCP · DZD',
            'Amount sent (source currency)': '10', 'Amount received (destination currency)': '2400'})
        app.currency_combo.setCurrentText('DZD')
        app.language_combo.setCurrentIndex(1)
        application.processEvents()
        assert app.layoutDirection() == Qt.LayoutDirection.RightToLeft
        form(app.product_dialog, {'Name': 'اشتراك رقمي', 'Unit sale price': '١٥٠٠', 'Unit cost': '٥٠٠', 'Opening stock': '٤',
            'Product information': 'اشتراك لمدة سنة\nتفعيل فوري', 'How to purchase': 'تواصل مع المورد'})
        form(app.sale_dialog, {'Quantity': '١'})
        dialog = app.expense_dialog()
        dialog.variables['Description'].set('إعلان')
        dialog.variables['Amount'].set('٩٩٩٩٩٩٩٩')
        dialog.submit()
        assert dialog.error.text() == app.t('This account has insufficient funds.')
        dialog.reject()
        application.processEvents()

        for language_index in (0, 1):
            app.language_combo.setCurrentIndex(language_index)
            for currency in ('USD', 'DZD'):
                app.currency_combo.setCurrentText(currency)
                for page in PAGES:
                    app.show_page(page)
                    application.processEvents()
                    assert app.heading.text()
        backup = Path(temporary) / 'backup.sqlite3'
        with patch('digibytes.app.QFileDialog.getSaveFileName', return_value=(str(backup), '')):
            app.backup()
        assert backup.exists()
        with patch('digibytes.app.QFileDialog.getExistingDirectory', return_value=temporary):
            app.export_csv()
        assert len(list(Path(temporary).glob('digibytes-*/*.csv'))) == 4
        app.google.private_json(app.google.tokens, {'access_token': 'test-only'})
        with patch.object(app.google, 'publish', return_value='test-sheet-id'):
            app.sync()
            deadline = time.monotonic() + 5
            while app.busy and time.monotonic() < deadline:
                application.processEvents()
                time.sleep(.02)
            assert not app.busy
            assert app.store.setting('spreadsheet_id') == 'test-sheet-id'
        screenshot = os.environ.get('DIGIBYTES_SCREENSHOT_DIR')
        if screenshot:
            demo_quote = parse_response({'updatedAt': datetime.now(timezone.utc).isoformat(),
                'currencies': [{'code': 'USDT', 'buy': '250.00'}]})
            app.store.set_setting('parallel_rate', demo_quote.to_json())
            target = Path(screenshot)
            target.mkdir(parents=True, exist_ok=True)
            def settle_layout():
                for _ in range(3):
                    application.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                    application.processEvents()
            for index, name in ((0, 'en'), (1, 'ar')):
                app.language_combo.setCurrentIndex(index)
                app.currency_combo.setCurrentText('USD')
                app.resize(1380, 1080)
                app.show_page('Overview')
                settle_layout()
                app.grab().save(str(target / f'overview-{name}.png'))
                app.show_page('Inventory')
                settle_layout()
                app.grab().save(str(target / f'inventory-{name}.png'))
                app.show_page('Accounts')
                settle_layout()
                app.grab().save(str(target / f'accounts-{name}.png'))
                dialog = app.product_dialog()
                application.processEvents()
                dialog.findChild(QTabWidget).setCurrentIndex(1)
                settle_layout()
                dialog.grab().save(str(target / f'product-form-{name}.png'))
                dialog.reject()
                application.processEvents()
        assert app.store.summary('USD')['units'] == 2
        assert app.store.summary('DZD')['units'] == 1
        app.close()
        application.processEvents()
        print('UI smoke passed: English + Arabic, 28 page/currency combinations, all forms, validation, exports, and background sync.')


if __name__ == '__main__':
    main()
