import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from digibytes.google_sync import GoogleSync
from digibytes.mobile_bridge import dispatch
from digibytes.store import Store


class MobileBridgeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def call(self, action, **data):
        response = json.loads(dispatch(self.root, json.dumps(dict(action=action, data=data))))
        self.assertTrue(response['ok'], response)
        return response['data']

    def test_sales_balances_and_product_notes_use_shared_accounting(self):
        state = self.call('save_product', name='License', price='10.00', cost='4.00', stock='3',
                          information='One device', purchase_instructions='Send email')
        product = state['products'][0]
        account = state['accounts'][0]['id']
        self.assertEqual(product['information'], 'One device')
        state = self.call('sale', product=product['id'], account=account, quantity='2', price='10', fee='1')
        self.assertEqual(state['products'][0]['stock'], 1)
        self.assertEqual(state['summary']['USD']['balance'], 1900)
        self.assertEqual(state['summary']['USD']['profit'], 1100)
        state = self.call('balance', account=account, amount='42.35', note='Statement')
        self.assertEqual(state['accounts'][0]['balance'], 4235)
        self.assertEqual(state['transactions'][0]['note'], 'Statement')
        self.assertEqual(len(state['accounts']), 5)

    def test_sql_round_trip_restores_data_and_requires_new_google_authorization(self):
        self.call('save_product', name='Backup product', price='2', cost='1', stock='4')
        self.call('google_authorized')
        backup = Path(self.call('export_sql')['path'])
        preview = self.call('inspect_sql', path=str(backup))
        self.call('save_product', name='New product', price='3', cost='1')
        restored = self.call('import_sql', path=str(backup), digest=preview['digest'])
        self.assertTrue(Path(restored['recovery']).is_file())
        state = self.call('snapshot')
        self.assertEqual([p['name'] for p in state['products']], ['Backup product'])
        self.assertTrue(state['google_reauth_required'])

    def test_csv_preview_import_and_changed_file_detection(self):
        path = self.root / 'products.csv'
        path.write_text("product name,supplier's price,reseller price,product description,purchase guide\nLicense,2.50,5,Details,Guide\n", encoding='utf-8')
        preview = self.call('preview_csv', path=str(path))
        self.assertFalse(preview['issues'])
        self.assertEqual(self.call('import_csv', path=str(path), digest=preview['digest'])['imported'], 1)
        self.assertEqual(self.call('import_csv', path=str(path), digest=preview['digest'])['skipped'], 1)
        path.write_text(path.read_text() + 'Other,1,2,Description,Steps\n')
        response = json.loads(dispatch(self.root, json.dumps(dict(action='import_csv', data=dict(path=str(path), digest=preview['digest'])))))
        self.assertFalse(response['ok'])
        self.assertIn('changed after preview', response['error'])

    def test_exports_escape_spreadsheet_formulas(self):
        self.call('save_product', name='=FORMULA()', price='2', cost='1')
        path = self.call('export_csv')['path']
        with zipfile.ZipFile(path) as archive:
            self.assertIn("'=FORMULA()", archive.read('inventory.csv').decode('utf-8-sig'))

    def test_invalid_requests_are_errors_and_external_files_are_rejected(self):
        for request in ['{', '{}', '{"action":"unknown"}', '{"action":"sale","data":{}}']:
            self.assertFalse(json.loads(dispatch(self.root, request))['ok'])
        outside = self.root.parent / 'outside.sql'
        result = json.loads(dispatch(self.root, json.dumps(dict(action='inspect_sql', data=dict(path=str(outside))))))
        self.assertFalse(result['ok'])
        self.assertIn('app picker', result['error'])

    @patch('digibytes.google_sync.request_json')
    def test_android_token_provider_never_loads_desktop_credentials(self, request):
        sync = GoogleSync(self.root, token_provider=lambda: 'native-token')
        self.assertEqual(sync.access_token(), 'native-token')
        request.assert_not_called()
        self.assertFalse(sync.tokens.exists())
        self.assertFalse(sync.credentials.exists())

    @patch('digibytes.mobile_bridge.GoogleSync.publish', return_value='mobile-sheet')
    def test_google_sync_reuses_report_and_restore_gate(self, publish):
        self.call('google_authorized', new_account=True)
        self.call('google_publish', access_token='native-token')
        state = self.call('snapshot')
        self.assertTrue(state['last_sync'])
        self.call('google_authorized', new_account=False)
        self.call('google_publish', access_token='native-token')
        self.assertEqual(publish.call_args.args[1], 'mobile-sheet')
        store = Store(self.root / 'store.sqlite3')
        try:
            store.set_setting('google_reauth_required', '1')
        finally:
            store.close()
        result = json.loads(dispatch(self.root, json.dumps(dict(action='google_publish', data=dict(access_token='native-token')))))
        self.assertFalse(result['ok'])
