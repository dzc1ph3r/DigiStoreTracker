from pathlib import Path
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from digibytes.sql_backup import HEADER
from digibytes.store import Store


class SqlBackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.source = Store(self.root / 'source.sqlite3')
        self.target = Store(self.root / 'target.sqlite3')
        self.file = self.root / 'move-store.sql'
        self.source.adjust_balance(1, '100', 'Opening balance')
        self.source.save_product("اشتراك 'خاص'", 'Digital', '12.50', '5', '10',
            information='سطر أول\nسطر ثانٍ', purchase_instructions='Order, then activate.')
        self.source.sale(self.source.products()[0]['id'], '2', '12.50', 1, '.50', "Customer's note")
        ccp = next(a['id'] for a in self.source.accounts() if a['name'] == 'CCP')
        self.source.adjust_balance(ccp, '30000', 'Opening DZD')
        self.source.expense(ccp, '100', 'Hosting')
        self.source.set_setting('language', 'ar')
        self.source.set_setting('currency', 'DZD')
        self.source.set_setting('spreadsheet_id', 'old-device-sheet')
        self.source.set_setting('auto_sync', '1')
        self.source.set_setting('last_sync', '2026-10-23')
        self.source.export_sql(self.file)

    def tearDown(self):
        self.source.close()
        self.target.close()
        self.tmp.cleanup()

    def snapshot(self):
        return (self.target.products(), self.target.accounts(include_archived=True),
                self.target.transactions(), self.target.rows('SELECT * FROM settings ORDER BY key'))

    def test_export_is_standard_utf8_sql_and_private(self):
        text = self.file.read_text(encoding='utf-8')
        self.assertTrue(text.startswith(HEADER))
        self.assertIn('اشتراك', text)
        self.assertIn("Customer''s note", text)
        if os.name != 'nt':
            self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        database = sqlite3.connect(':memory:')
        try:
            database.executescript(text)
            self.assertEqual(database.execute('SELECT count(*) FROM products').fetchone()[0], 1)
        finally:
            database.close()

    def test_preview_counts_without_modifying_current_data(self):
        before = self.snapshot()
        preview = self.target.inspect_sql(self.file)
        self.assertEqual((preview.products, preview.accounts, preview.archived_accounts, preview.transactions), (1, 5, 0, 4))
        self.assertEqual(self.snapshot(), before)
        self.assertFalse((self.root / 'backups').exists())

    def test_move_to_another_device_restores_complete_business_data(self):
        self.target.save_product('Old device product', '', '1', '0')
        self.target.adjust_balance(1, '50', 'Current balance')
        before = self.snapshot()
        preview = self.target.inspect_sql(self.file)
        _, recovery = self.target.import_sql(self.file, preview.digest)
        self.assertEqual(self.target.products(), self.source.products())
        self.assertEqual(self.target.accounts(include_archived=True), self.source.accounts(include_archived=True))
        self.assertEqual(self.target.transactions(), self.source.transactions())
        self.assertEqual(self.target.summary('USD'), self.source.summary('USD'))
        self.assertEqual(self.target.summary('DZD'), self.source.summary('DZD'))
        self.assertEqual(self.target.setting('language'), 'ar')
        self.assertEqual(self.target.setting('currency'), 'DZD')
        self.assertEqual(self.target.setting('auto_sync'), '0')
        self.assertEqual(self.target.setting('spreadsheet_id'), '')
        self.assertEqual(self.target.setting('last_sync'), '')
        self.assertEqual(self.target.setting('google_reauth_required'), '1')
        if os.name != 'nt':
            self.assertEqual(recovery.stat().st_mode & 0o777, 0o600)
        saved = Store(recovery)
        try:
            self.assertEqual((saved.products(), saved.accounts(include_archived=True), saved.transactions(),
                saved.rows('SELECT * FROM settings ORDER BY key')), before)
        finally:
            saved.close()

    def test_archived_accounts_and_history_survive(self):
        with self.source.db:
            cursor = self.source.db.execute("INSERT INTO accounts(name,currency,balance,active) VALUES ('Binance','DZD',12345,0)")
            legacy_id = cursor.lastrowid
            self.source._record('Adjustment', legacy_id, 12345, 'Legacy')
        self.source.export_sql(self.file)
        self.target.import_sql(self.file)
        self.assertEqual(self.target.archived_accounts(), self.source.archived_accounts())
        self.assertEqual(self.target.transactions(), self.source.transactions())

    def test_export_rejects_active_database_and_hard_link(self):
        with self.assertRaises(ValueError):
            self.source.export_sql(self.source.path)
        hard_link = self.root / 'alias.sql'
        hard_link.hardlink_to(self.source.path)
        with self.assertRaises(ValueError):
            self.source.export_sql(hard_link)

    def test_source_changed_after_confirmation_is_rejected(self):
        before = self.snapshot()
        preview = self.target.inspect_sql(self.file)
        with self.file.open('a') as file:
            file.write('\n-- changed\n')
        with self.assertRaisesRegex(ValueError, 'changed after'):
            self.target.import_sql(self.file, preview.digest)
        self.assertEqual(self.snapshot(), before)

    def test_wrong_format_encoding_and_size_leave_data_unchanged(self):
        before = self.snapshot()
        for content in (b'not a backup', b'\xff\xfe', HEADER.encode() + b'CREATE TABLE stranger (x);'):
            self.file.write_bytes(content)
            with self.assertRaises(ValueError):
                self.target.import_sql(self.file)
            self.assertEqual(self.snapshot(), before)
        self.source.export_sql(self.file)
        with patch('digibytes.sql_backup.MAX_BYTES', 100), self.assertRaisesRegex(ValueError, '50 MB'):
            self.target.import_sql(self.file)

    def test_incomplete_dump_is_rejected(self):
        self.file.write_text(self.file.read_text().replace('COMMIT;', ''), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'incomplete'):
            self.target.import_sql(self.file)

    def test_foreign_key_corruption_is_rejected(self):
        self.file.write_text(self.file.read_text().replace("COMMIT;", "INSERT INTO transactions VALUES (999,'2026-10-23','Adjustment',999,NULL,0,100,0,0,'broken');\nCOMMIT;"))
        before = self.snapshot()
        with self.assertRaises(ValueError):
            self.target.import_sql(self.file)
        self.assertEqual(self.snapshot(), before)

    def test_invalid_preferences_are_rejected(self):
        text = self.file.read_text().replace("'currency','DZD'", "'currency','XXX'")
        self.file.write_text(text)
        with self.assertRaisesRegex(ValueError, 'preferences'):
            self.target.import_sql(self.file)

    def test_arbitrary_sql_cannot_touch_external_files_or_current_store(self):
        original = self.file.read_text()
        external = self.root / 'outside.sqlite3'
        commands = (
            f"ATTACH DATABASE '{external}' AS outside;",
            "PRAGMA writable_schema=ON;",
            "SELECT load_extension('anything');",
            "DROP TABLE products;",
            "CREATE TRIGGER bad AFTER INSERT ON products BEGIN DELETE FROM transactions; END;",
            "CREATE VIRTUAL TABLE bad USING fts5(value);",
        )
        before = self.snapshot()
        for command in commands:
            with self.subTest(command=command):
                self.file.write_text(original + command)
                with self.assertRaises(ValueError):
                    self.target.import_sql(self.file)
                self.assertEqual(self.snapshot(), before)
                self.assertFalse(external.exists())

    def test_imported_schema_is_not_installed_into_live_database(self):
        text = self.file.read_text().replace('CHECK(stock >= 0)', 'CHECK(stock >= -100)')
        self.file.write_text(text)
        self.target.import_sql(self.file)
        schema = self.target.db.execute("SELECT sql FROM sqlite_master WHERE name='products'").fetchone()[0]
        self.assertIn('CHECK(stock >= 0)', schema)
        self.assertNotIn('CHECK(stock >= -100)', schema)

    def test_failed_replacement_keeps_current_data_and_recovery_backup(self):
        self.target.adjust_balance(1, '50', 'Current balance')
        before = self.snapshot()
        self.target.db.close()
        self.target.db = sqlite3.connect((self.root / 'target.sqlite3').as_uri() + '?mode=ro', uri=True)
        self.target.db.row_factory = sqlite3.Row
        with self.assertRaises(sqlite3.Error):
            self.target.import_sql(self.file)
        self.assertEqual(self.snapshot(), before)
        backups = list((self.root / 'backups').glob('*.sqlite3'))
        self.assertEqual(len(backups), 1)
        saved = Store(backups[0])
        try:
            self.assertEqual(saved.accounts(), self.target.accounts())
        finally:
            saved.close()


if __name__ == '__main__':
    unittest.main()
