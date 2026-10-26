"""Supplier authentication regressions; no real credentials or network calls."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ['QT_QPA_PLATFORM'] = 'offscreen'

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLineEdit

from digibytes.app import App
from digibytes.quickdigi import (
    DENIED, REJECTED, STORAGE_ERROR, QuickDigiClient, SupplierCredentials,
    SupplierError, balance_http, normalize_key,
)
from digibytes.supplier_dialog import SupplierDialog


KEY = 'qd_rk_demo.ExampleSecret'
BALANCE = {'currency': 'USDT', 'available_usdt': '12.34000000', 'reserved_usdt': '0.00000000'}
APPLICATION = QApplication.instance() or QApplication([])


class AuthenticationTests(unittest.TestCase):
    def test_copy_cleanup_preserves_secret_case(self):
        for value in (KEY, f'\u200f X-API-Key: "{KEY}" \ufeff', f'`X-API-Key: {KEY}`'):
            self.assertEqual(normalize_key(value), KEY)

    def test_invalid_keys_never_make_requests(self):
        transport = Mock()
        client = QuickDigiClient(transport)
        for value in ('', 'rk_demo', 'qd_rk_demo', 'qd_rk_.secret', 'qd_rk_demo.',
                      'two keys', 'key\r\nheader:value', 'a' * 4097):
            with self.subTest(value=value[:24]), self.assertRaises(SupplierError):
                client.balance(value)
        transport.assert_not_called()

    def test_saved_formatted_keys_are_cleaned(self):
        transport = Mock(return_value=(200, BALANCE, None))
        self.assertEqual(QuickDigiClient(transport).balance(f'X-API-Key: "{KEY}"')['available_usdt'], '12.34000000')
        transport.assert_called_once_with(KEY)

    def test_401_and_403_are_actionable_and_keep_request_id(self):
        for status, message in ((401, REJECTED), (403, DENIED)):
            client = QuickDigiClient(lambda key: (status, {'error': {'request_id': 'req-123', 'message': KEY}}, None))
            with self.assertRaises(SupplierError) as caught:
                client.balance(KEY)
            self.assertEqual(str(caught.exception), message)
            self.assertIn('req-123', caught.exception.describe())
            self.assertNotIn(KEY, caught.exception.describe())

    def test_server_cannot_reflect_credentials_in_request_id(self):
        for request_id in (KEY, f'prefix{KEY}', '<b>unsafe</b>'):
            client = QuickDigiClient(lambda key: (401, {'error': {'request_id': request_id}}, None))
            with self.assertRaises(SupplierError) as caught:
                client.balance(KEY)
            self.assertIsNone(caught.exception.request_id)

    def test_invalid_balance_never_counts_as_authentication(self):
        for body in ({}, [], dict(BALANCE, currency='USD'), dict(BALANCE, available_usdt=12.34)):
            with self.assertRaises(SupplierError):
                QuickDigiClient(lambda key: (200, body, None)).balance(KEY)

    def test_http_request_is_read_only_and_disables_redirects(self):
        response = Mock()
        response.code = 200
        response.headers = {}
        response.read.return_value = b'{"currency":"USDT"}'
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        with patch('digibytes.quickdigi.build_opener') as build:
            build.return_value.open.return_value = response
            balance_http(KEY)
        request = build.return_value.open.call_args.args[0]
        self.assertEqual(request.get_method(), 'GET')
        self.assertEqual(request.full_url, 'https://api.quickdigi.store/api/v1/balance')
        self.assertEqual(request.get_header('X-api-key'), KEY)
        self.assertIsNone(build.call_args.args[0].redirect_request(None, None, 302, '', {}, 'https://other.example'))

    def test_plaintext_credential_backend_is_refused(self):
        with patch('keyring.get_keyring', return_value=Mock()):
            with self.assertRaises(SupplierError) as caught:
                SupplierCredentials().set(KEY)
        self.assertEqual(str(caught.exception), STORAGE_ERROR)

    def test_secure_backend_saves_canonical_secret_and_redacts_failures(self):
        credentials = SupplierCredentials()
        backend = Mock()
        with patch.object(credentials, '_backend', return_value=backend):
            credentials.set(f'X-API-Key: "{KEY}"')
            backend.set_password.assert_called_once_with(credentials.service, credentials.account, KEY)
            backend.get_password.side_effect = RuntimeError(KEY)
            with self.assertRaises(SupplierError) as caught:
                credentials.get()
            self.assertNotIn(KEY, str(caught.exception))


class SupplierDialogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {'XDG_DATA_HOME': self.tmp.name})
        self.environment.start()
        self.app = App(Path(self.tmp.name) / 'store.sqlite3', fetch_rates=False)
        self.credentials = Mock()
        self.credentials.get.return_value = KEY
        self.transport = Mock(return_value=(200, BALANCE, None))
        self.dialog = SupplierDialog(self.app, client=QuickDigiClient(self.transport), credentials=self.credentials)

    def tearDown(self):
        self.wait()
        self.dialog.reject()
        self.app.close()
        APPLICATION.processEvents()
        self.environment.stop()
        self.tmp.cleanup()

    def wait(self):
        deadline = time.monotonic() + 3
        while self.dialog.operation_pending and time.monotonic() < deadline:
            APPLICATION.processEvents()
            time.sleep(.01)
        self.assertFalse(self.dialog.operation_pending)

    def test_masked_input_and_canonical_save_after_read_only_probe(self):
        self.assertEqual(self.dialog.key.echoMode(), QLineEdit.EchoMode.Password)
        self.dialog.key.setText(f'\u200fX-API-Key: "{KEY}"')
        self.dialog.connect_key()
        self.wait()
        self.transport.assert_called_once_with(KEY)
        self.credentials.set.assert_called_once_with(KEY)
        self.assertIn('12.34000000 USDT', self.dialog.state.text())
        self.assertEqual(self.dialog.key.text(), '')

    def test_public_id_blocked_locally_and_401_keeps_old_key(self):
        self.dialog.key.setText('rk_demo')
        self.dialog.connect_key()
        self.wait()
        self.transport.assert_not_called()
        self.credentials.set.assert_not_called()
        self.transport.return_value = (401, {'error': {'request_id': 'req-42'}}, None)
        self.dialog.key.setText(KEY)
        self.dialog.connect_key()
        self.wait()
        self.assertIn('401', self.dialog.error.text())
        self.assertIn('req-42', self.dialog.error.text())
        self.assertTrue(self.dialog.isVisible())
        self.credentials.set.assert_not_called()

    def test_refresh_and_disconnect_use_system_store(self):
        self.dialog.refresh()
        self.wait()
        self.credentials.get.assert_called_once()
        self.credentials.set.assert_not_called()
        self.dialog.disconnect()
        self.wait()
        self.credentials.delete.assert_called_once()
        self.assertIn('disconnected', self.dialog.state.text())

    def test_429_blocks_repeat_requests(self):
        self.transport.return_value = (429, {}, None)
        self.dialog.refresh()
        self.wait()
        self.dialog.refresh()
        self.wait()
        self.transport.assert_called_once()

    def test_arabic_layout_and_error_message(self):
        self.dialog.reject()
        self.app.language = 'ar'
        self.app.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.dialog = SupplierDialog(self.app, client=QuickDigiClient(self.transport), credentials=self.credentials)
        self.assertEqual(self.dialog.layoutDirection(), Qt.LayoutDirection.RightToLeft)
        self.transport.return_value = (401, {}, None)
        self.dialog.key.setText(KEY)
        self.dialog.connect_key()
        self.wait()
        self.assertIn('رفض', self.dialog.error.text())


if __name__ == '__main__':
    unittest.main()
