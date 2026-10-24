from pathlib import Path
import sqlite3
import tempfile
import unittest

from digibytes.store import Store, money, quantity


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'test.sqlite3'
        self.store = Store(self.path)
        self.usd = next(a['id'] for a in self.store.accounts() if a['name'] == 'Binance')
        self.dzd = next(a['id'] for a in self.store.accounts() if a['name'] == 'CCP')
        self.bybit = next(a['id'] for a in self.store.accounts() if a['name'] == 'Bybit')
        self.store.save_product('Game key', 'Games', '12.50', '5', '10')
        self.product = self.store.products()[0]['id']

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def balance(self, account):
        return next(a['balance'] for a in self.store.accounts() if a['id'] == account)

    def test_sale_changes_stock_balance_and_profit(self):
        self.store.sale(self.product, '2', '12.50', self.usd, '0.50', 'Customer A')
        self.assertEqual(self.balance(self.usd), 2450)
        self.assertEqual(self.store.product(self.product)['stock'], 8)
        self.assertEqual(self.store.summary()['profit'], 1450)
        self.assertEqual(self.store.summary()['spent'], 50)

    def test_duplicate_product_add_and_rename_do_not_change_existing_records(self):
        self.store.save_product('Another', '', '4', '1')
        another = next(p['id'] for p in self.store.products() if p['name'] == 'Another')
        before = tuple(self.store.db.iterdump())
        for product_id in (None, another):
            with self.assertRaisesRegex(ValueError, 'Edit it from Inventory'):
                self.store.save_product(' Game key ', '', '99', '90', product_id=product_id)
            self.assertEqual(tuple(self.store.db.iterdump()), before)
        self.store.save_product('Game key', '', '150', '50', currency='DZD')
        self.assertEqual(sum(p['currency'] == 'DZD' for p in self.store.products()), 1)

    def test_overselling_leaves_no_partial_writes(self):
        with self.assertRaises(ValueError):
            self.store.sale(self.product, '11', '12.50', self.usd)
        self.assertEqual(self.store.product(self.product)['stock'], 10)
        self.assertEqual(self.balance(self.usd), 0)
        self.assertEqual(self.store.transactions(), [])

    def test_product_currency_must_match_account(self):
        with self.assertRaises(ValueError):
            self.store.sale(self.product, '1', '12.50', self.dzd)
        self.assertEqual(self.store.product(self.product)['stock'], 10)

    def test_failed_expense_rolls_back(self):
        with self.assertRaises(ValueError):
            self.store.expense(self.usd, '1', 'Advertising')
        self.assertEqual(self.balance(self.usd), 0)
        self.assertEqual(self.store.transactions(), [])

    def test_opening_balance_is_neither_income_nor_spending(self):
        self.store.adjust_balance(self.usd, '100', 'Opening balance')
        summary = self.store.summary()
        self.assertEqual(summary['balance'], 10000)
        self.assertEqual(summary['profit'], 0)
        self.assertEqual(summary['spent'], 0)

    def test_expense_reduces_balance_and_profit(self):
        self.store.adjust_balance(self.usd, '100', 'Opening')
        self.store.expense(self.usd, '2.49', 'Hosting')
        self.assertEqual(self.balance(self.usd), 9751)
        self.assertEqual(self.store.summary()['profit'], -249)
        self.assertEqual(self.store.summary()['spent'], 249)

    def test_transfer_fee_counted_once(self):
        self.store.adjust_balance(self.usd, '100', 'Opening')
        self.store.transfer(self.usd, self.bybit, '20', '1')
        self.assertEqual(self.balance(self.usd), 7900)
        self.assertEqual(self.balance(self.bybit), 2000)
        self.assertEqual(self.store.summary()['balance'], 9900)
        self.assertEqual(self.store.summary()['spent'], 100)
        self.assertEqual(self.store.summary()['profit'], -100)

    def test_exchange_keeps_currencies_separate(self):
        self.store.adjust_balance(self.usd, '100', 'Opening')
        self.store.transfer(self.usd, self.dzd, '10', '1', '2400')
        self.assertEqual(self.store.summary('USD')['balance'], 8900)
        self.assertEqual(self.store.summary('DZD')['balance'], 240000)
        self.assertEqual(self.store.summary('DZD')['revenue'], 0)
        self.assertEqual(self.store.summary('USD')['fees'], 100)

    def test_exchange_requires_received_amount(self):
        self.store.adjust_balance(self.usd, '100', 'Opening')
        before = self.store.transactions()
        with self.assertRaises(ValueError):
            self.store.transfer(self.usd, self.dzd, '10')
        self.assertEqual(self.store.transactions(), before)
        self.assertEqual(self.balance(self.usd), 10000)

    def test_insufficient_transfer_rolls_back_both_accounts(self):
        with self.assertRaises(ValueError):
            self.store.transfer(self.usd, self.bybit, '1')
        self.assertEqual(self.balance(self.bybit), 0)
        self.assertEqual(self.store.transactions(), [])

    def test_restock_weighted_cost_and_spending(self):
        self.store.adjust_balance(self.usd, '100', 'Opening')
        self.store.restock(self.product, '10', '7', self.usd)
        self.assertEqual(self.store.product(self.product)['stock'], 20)
        self.assertEqual(self.store.product(self.product)['cost'], 600)
        self.assertEqual(self.balance(self.usd), 3000)
        self.assertEqual(self.store.summary()['spent'], 7000)
        self.assertEqual(self.store.summary()['profit'], 0)

    def test_failed_restock_keeps_stock_and_cost(self):
        with self.assertRaises(ValueError):
            self.store.restock(self.product, '10', '7', self.usd)
        self.assertEqual(self.store.product(self.product)['stock'], 10)
        self.assertEqual(self.store.product(self.product)['cost'], 500)

    def test_historical_sale_cost_survives_price_changes(self):
        self.store.sale(self.product, '1', '12.50', self.usd)
        self.store.save_product('Game key', 'Games', '20', '9', product_id=self.product)
        self.assertEqual(self.store.summary()['cogs'], 500)
        self.assertEqual(self.store.summary()['profit'], 750)

    def test_fee_cannot_exceed_revenue(self):
        with self.assertRaises(ValueError):
            self.store.sale(self.product, '1', '1', self.usd, '2')

    def test_reports_include_both_currencies(self):
        report = self.store.report()
        self.assertEqual(report['Overview'][0], ['Metric', 'USD', 'DZD'])
        self.assertEqual(len(report['Accounts']), 6)
        self.assertIn('Currency', report['Inventory'][0])

    def test_product_details_round_trip_and_export(self):
        information = 'Digital subscription\nRequires an existing account.'
        instructions = 'Visit https://supplier.example\nChoose the annual plan.'
        self.store.save_product('Subscription', 'Services', '20', '10', '3',
                                information=information, purchase_instructions=instructions)
        product = next(p for p in self.store.products() if p['name'] == 'Subscription')
        self.assertEqual(product['information'], information)
        self.assertEqual(product['purchase_instructions'], instructions)
        report = self.store.report()['Inventory']
        exported = next(row for row in report[1:] if row[0] == product['id'])
        self.assertEqual(exported[report[0].index('Product information')], information)
        self.assertEqual(exported[report[0].index('How to purchase')], instructions)
        reopened = Store(self.path)
        try:
            self.assertEqual(reopened.product(product['id'])['information'], information)
        finally:
            reopened.close()

    def test_product_details_can_be_edited_preserved_and_cleared(self):
        args = ('Game key', 'Games', '12.50', '5')
        self.store.save_product(*args, product_id=self.product,
                                information='Original', purchase_instructions='Supplier A')
        self.store.save_product(*args, product_id=self.product)
        self.assertEqual(self.store.product(self.product)['information'], 'Original')
        self.assertEqual(self.store.product(self.product)['purchase_instructions'], 'Supplier A')
        self.store.save_product(*args, product_id=self.product,
                                information='Updated', purchase_instructions='')
        self.assertEqual(self.store.product(self.product)['information'], 'Updated')
        self.assertEqual(self.store.product(self.product)['purchase_instructions'], '')

    def test_existing_database_upgrades_without_losing_inventory(self):
        legacy_path = Path(self.tmp.name) / 'legacy.sqlite3'
        with sqlite3.connect(legacy_path) as legacy:
            legacy.executescript('''CREATE TABLE products (
                id INTEGER PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL,
                currency TEXT NOT NULL, price INTEGER NOT NULL, cost INTEGER NOT NULL,
                stock INTEGER NOT NULL, low_stock INTEGER NOT NULL DEFAULT 3,
                UNIQUE(name,currency));
                INSERT INTO products VALUES (1,'Existing key','Games','DZD',150000,50000,7,3);
            ''')
        legacy.close()
        for _ in range(2):
            upgraded = Store(legacy_path)
            try:
                product = upgraded.product(1)
                self.assertEqual(product['stock'], 7)
                self.assertEqual(product['price'], 150000)
                self.assertEqual(product['information'], '')
                self.assertEqual(product['purchase_instructions'], '')
            finally:
                upgraded.close()

    def test_backup_and_persistence(self):
        self.store.sale(self.product, '1', '12.50', self.usd)
        backup_path = Path(self.tmp.name) / 'backup.sqlite3'
        self.store.backup(backup_path)
        other = Store(backup_path)
        try:
            self.assertEqual(other.summary(), self.store.summary())
            self.assertEqual(other.product(self.product)['stock'], 9)
        finally:
            other.close()

    def test_backup_rejects_active_database(self):
        with self.assertRaises(ValueError):
            self.store.backup(self.path)


class ValidationTests(unittest.TestCase):
    def test_money_uses_exact_decimal_conversion(self):
        self.assertEqual(money('0.29'), 29)
        self.assertEqual(money('1234.56'), 123456)

    def test_money_rejects_invalid_inputs(self):
        for value in ('NaN', 'Infinity', '-1', 'abc', '1.001', '', '1000000001'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                money(value)

    def test_quantity_rejects_nonpositive_and_fractional(self):
        for value in ('0', '-1', '1.5', 'NaN', '1000001'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                quantity(value)


if __name__ == '__main__':
    unittest.main()
