from dataclasses import replace
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from digibytes.product_csv import CsvImportError, read_products
from digibytes.store import Store


HEADER = "product name,supplier's price,reseller price,product description,purchase guide\n"


class ProductCsvTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'products.csv'
        self.store = Store(Path(self.tmp.name) / 'store.sqlite3')

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def read(self, text, currency='USD'):
        self.path.write_text(text, encoding='utf-8')
        return read_products(self.path, currency)

    def test_requested_five_columns_map_to_existing_product_fields(self):
        preview = self.read(HEADER + 'Game key,5.00,12.50,Global activation,Visit supplier.example\n')
        self.assertEqual(preview.issues, [])
        self.assertEqual(self.store.products(), [])
        self.assertEqual(self.store.import_products(preview.rows), (1, 0))
        product = self.store.products()[0]
        self.assertEqual(product['name'], 'Game key')
        self.assertEqual(product['cost'], 500)
        self.assertEqual(product['price'], 1250)
        self.assertEqual(product['information'], 'Global activation')
        self.assertEqual(product['purchase_instructions'], 'Visit supplier.example')
        self.assertEqual(product['stock'], 0)
        self.assertEqual(self.store.transactions(), [])

    def test_utf8_bom_arabic_and_quoted_multiline_notes(self):
        text = '\ufeff' + HEADER + 'اشتراك,٥,١٢٫٥٠,"السطر الأول\nالسطر الثاني، وصف","خطوة 1, خطوة 2"\n'
        preview = self.read(text, 'DZD')
        self.assertEqual(preview.issues, [])
        row = preview.rows[0]
        self.assertEqual(row.currency, 'DZD')
        self.assertEqual(row.price, 1250)
        self.assertEqual(row.information, 'السطر الأول\nالسطر الثاني، وصف')
        self.assertEqual(row.purchase_instructions, 'خطوة 1, خطوة 2')

    def test_semicolon_csv_accepts_decimal_commas(self):
        preview = self.read("product name;supplier price;reseller price;description;purchase guide\nKey;5,25;12,50;;\n")
        self.assertEqual(preview.issues, [])
        self.assertEqual(preview.rows[0].cost, 525)
        self.assertEqual(preview.rows[0].price, 1250)

    def test_header_order_and_extra_optional_columns(self):
        text = ('currency,purchase guide,stock,reseller price,product name,category,supplier price,product description\n'
                'dzd,Supplier,3,1500,Key,Games,500,Description\n')
        preview = self.read(text)
        row = preview.rows[0]
        self.assertEqual((row.name, row.currency, row.stock, row.category), ('Key', 'DZD', 3, 'Games'))

    def test_arabic_headers(self):
        preview = self.read('اسم المنتج,سعر المورد,سعر الموزع,وصف المنتج,دليل الشراء\nاشتراك,10,20,وصف,دليل\n')
        self.assertEqual(preview.issues, [])
        self.assertEqual(preview.rows[0].name, 'اشتراك')

    def test_missing_and_ambiguous_columns_are_rejected(self):
        with self.assertRaisesRegex(CsvImportError, 'Missing CSV columns'):
            self.read('name,price\nKey,12\n')
        with self.assertRaisesRegex(CsvImportError, 'same product field'):
            self.read(HEADER.rstrip('\n') + ',price\nKey,1,2,desc,guide,2\n')

    def test_invalid_prices_report_row_and_do_not_write(self):
        preview = self.read(HEADER + 'Good,5,10,desc,guide\nBad,-1,20,desc,guide\n')
        self.assertEqual(len(preview.rows), 1)
        self.assertEqual(preview.issues[0].line, 3)
        self.assertEqual(self.store.products(), [])
        for price in ('NaN', 'Infinity', '1.001', ''):
            with self.subTest(price=price):
                preview = self.read(HEADER + f'Bad,5,{price},desc,guide\n')
                self.assertTrue(preview.issues)

    def test_wrong_field_count_and_blank_names(self):
        preview = self.read(HEADER + 'Too short,5,10\n,5,10,desc,guide\n')
        self.assertEqual(len(preview.issues), 2)
        self.assertEqual(preview.rows, [])

    def test_empty_and_malformed_csv_are_rejected(self):
        for text in ('', HEADER, HEADER + 'Key,5,10,"unclosed,guide\n'):
            with self.subTest(text=text), self.assertRaises(CsvImportError):
                self.read(text)

    def test_size_row_and_encoding_limits(self):
        with patch('digibytes.product_csv.MAX_BYTES', 10), self.assertRaises(CsvImportError):
            self.read(HEADER)
        with patch('digibytes.product_csv.MAX_ROWS', 1), self.assertRaises(CsvImportError):
            self.read(HEADER + 'One,1,2,,\nTwo,1,2,,\n')
        self.path.write_bytes(b'\xff\xfe\x00')
        with self.assertRaisesRegex(CsvImportError, 'UTF-8'):
            read_products(self.path)

    def test_duplicates_are_skipped_without_modifying_prices_or_stock(self):
        self.store.save_product('Existing', 'Games', '20', '10', '3', information='Keep this')
        preview = self.read(HEADER + 'existing,1,2,Changed,Changed\nNew,1,3,,\nNEW,4,9,,\n')
        self.assertEqual(self.store.import_products(preview.rows), (1, 2))
        original = next(p for p in self.store.products() if p['name'] == 'Existing')
        self.assertEqual((original['price'], original['stock'], original['information']), (2000, 3, 'Keep this'))

    def test_same_name_in_different_currencies_can_be_imported(self):
        self.store.save_product('Key', '', '10', '5', currency='USD')
        preview = self.read(HEADER + 'Key,500,1000,,\n', 'DZD')
        self.assertEqual(self.store.import_products(preview.rows), (1, 0))

    def test_database_failure_rolls_back_entire_batch(self):
        preview = self.read(HEADER + 'First,1,2,,\nSecond,1,2,,\n')
        self.store.db.execute("""CREATE TRIGGER reject_second BEFORE INSERT ON products
            WHEN NEW.name='Second' BEGIN SELECT RAISE(ABORT,'simulated failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.import_products(preview.rows)
        self.assertEqual(self.store.products(), [])

    def test_store_revalidates_preview_before_import(self):
        preview = self.read(HEADER + 'First,1,2,,\nSecond,1,2,,\n')
        rows = [preview.rows[0], replace(preview.rows[1], price=-1)]
        with self.assertRaises(ValueError):
            self.store.import_products(rows)
        self.assertEqual(self.store.products(), [])

    def test_inventory_export_can_be_reimported(self):
        import csv
        self.store.save_product('Existing', 'Games', '20', '10', '3', information='Details', purchase_instructions='Guide')
        with self.path.open('w', newline='', encoding='utf-8') as file:
            csv.writer(file).writerows(self.store.report()['Inventory'])
        preview = read_products(self.path)
        self.assertEqual(preview.issues, [])
        self.assertEqual(preview.rows[0].stock, 3)
        self.assertEqual(preview.rows[0].information, 'Details')


if __name__ == '__main__':
    unittest.main()
