import json
import io
import os
from pathlib import Path
import tempfile
import time
import threading
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlparse

from digibytes.google_sync import GoogleSync


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.sync = GoogleSync(self.tmp.name)
        self.sync.private_json(self.sync.credentials, {'installed': {'client_id': 'example', 'client_secret': 'secret'}})
        self.sync.private_json(self.sync.tokens, {'access_token': 'token', 'refresh_token': 'refresh', 'expires_at': time.time() + 3600})

    def tearDown(self):
        self.tmp.cleanup()

    def test_sensitive_files_are_private(self):
        if os.name == 'nt':
            self.skipTest('Windows uses AppData ACLs rather than POSIX permission bits.')
        self.assertEqual(self.sync.tokens.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.sync.credentials.stat().st_mode & 0o777, 0o600)

    @patch('digibytes.google_sync.webbrowser.open')
    def test_unconfigured_app_reports_missing_registration_without_file_prompt(self, browser):
        self.sync.credentials.unlink()
        with patch.dict(os.environ, {'DIGIBYTES_GOOGLE_CLIENT_ID': '', 'DIGIBYTES_GOOGLE_CLIENT_SECRET': ''}):
            with self.assertRaisesRegex(ValueError, 'app maintainer'):
                self.sync.connect()
        browser.assert_not_called()

    @patch('digibytes.google_sync.request_json')
    def test_expired_tokens_refresh_and_keep_refresh_token(self, request):
        self.sync.private_json(self.sync.tokens, {'access_token': 'old', 'refresh_token': 'refresh', 'expires_at': 0})
        request.return_value = {'access_token': 'new', 'expires_in': 3600}
        self.assertEqual(self.sync.access_token(), 'new')
        self.assertEqual(json.loads(self.sync.tokens.read_text())['refresh_token'], 'refresh')
        self.assertEqual(request.call_args.kwargs, {'form': True})

    @patch('digibytes.google_sync.request_json')
    def test_publish_creates_sheet_and_uses_literal_text(self, request):
        request.side_effect = [
            {'spreadsheetId': 'sheet123', 'sheets': [{'properties': {'title': 'Inventory', 'sheetId': 0}}]}, {}]
        created = []
        result = self.sync.publish({'Inventory': [['Name', 'Stock'], ['=EVIL()', 3]]}, created=created.append)
        self.assertEqual(result, 'sheet123')
        self.assertEqual(created, ['sheet123'])
        body = request.call_args.args[1]
        cell = body['requests'][1]['updateCells']['rows'][1]['values'][0]
        self.assertEqual(cell['userEnteredValue'], {'stringValue': '=EVIL()'})
        self.assertEqual(body['requests'][1]['updateCells']['range'], {'sheetId': 0})

    @patch('digibytes.google_sync.request_json')
    def test_reuses_existing_spreadsheet(self, request):
        request.side_effect = [{'sheets': [{'properties': {'title': 'Overview', 'sheetId': 5}}]}, {}]
        self.sync.publish({'Overview': [['Metric', 'USD', 'DZD']]}, 'existing')
        self.assertIn('/existing?', request.call_args_list[0].args[0])
        self.assertIn('/existing:batchUpdate', request.call_args_list[1].args[0])

    @patch('digibytes.google_sync.request_json')
    def test_missing_tab_does_not_overwrite_unrelated_sheet(self, request):
        request.return_value = {'sheets': [{'properties': {'title': 'Personal', 'sheetId': 0}}]}
        with self.assertRaisesRegex(ValueError, 'report tab'):
            self.sync.publish({'Inventory': [['Name']]}, 'existing')
        self.assertEqual(request.call_count, 1)

    def test_disconnect_removes_token(self):
        self.sync.disconnect()
        self.assertFalse(self.sync.tokens.exists())
        with self.assertRaises(ValueError):
            self.sync.access_token()

    @patch('digibytes.google_sync.request_json')
    def test_new_id_is_preserved_before_publish_error(self, request):
        request.side_effect = [
            {'spreadsheetId': 'retained', 'sheets': [{'properties': {'title': 'Overview', 'sheetId': 0}}]},
            ValueError('Network unavailable')]
        created = []
        with self.assertRaises(ValueError):
            self.sync.publish({'Overview': [['Metric']]}, created=created.append)
        self.assertEqual(created, ['retained'])

    @patch('digibytes.google_sync.request_json')
    def test_oauth_uses_pkce_state_and_file_scope(self, request):
        opened = []
        responses = []

        class FakeServer:
            server_port = 54321

            def __init__(self, address, handler):
                self.handler = handler

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def handle_request(self):
                auth = parse_qs(urlparse(opened[0]).query)
                handler = self.handler.__new__(self.handler)
                handler.path = '/callback?code=authorization-code&state=' + auth['state'][0]
                handler.send_response = responses.append
                handler.send_header = lambda *args: None
                handler.end_headers = lambda: None
                handler.wfile = io.BytesIO()
                handler.do_GET()

        request.return_value = {'access_token': 'connected', 'refresh_token': 'fresh', 'expires_in': 3600}
        with patch('digibytes.google_sync.HTTPServer', FakeServer), patch(
                'digibytes.google_sync.webbrowser.open', side_effect=lambda url: opened.append(url) or True):
            self.sync.connect()
        auth = parse_qs(urlparse(opened[0]).query)
        self.assertEqual(auth['code_challenge_method'], ['S256'])
        self.assertEqual(auth['scope'], ['https://www.googleapis.com/auth/drive.file'])
        self.assertEqual(auth['redirect_uri'], ['http://127.0.0.1:54321/callback'])
        self.assertTrue(auth['state'][0])
        self.assertEqual(responses, [200])
        payload = request.call_args.args[1]
        self.assertIn('code_verifier', payload)
        self.assertEqual(payload['code'], 'authorization-code')
        self.assertEqual(json.loads(self.sync.tokens.read_text())['access_token'], 'connected')

    def test_environment_configures_browser_login_once(self):
        self.sync.credentials.unlink()
        with patch.dict(os.environ, {'DIGIBYTES_GOOGLE_CLIENT_ID': 'configured-id',
                                      'DIGIBYTES_GOOGLE_CLIENT_SECRET': 'configured-secret'}):
            self.assertTrue(self.sync.configure_from_environment())
        self.assertEqual(json.loads(self.sync.credentials.read_text())['installed']['client_id'], 'configured-id')
        self.assertTrue(self.sync.configure_from_environment())

    def test_missing_configuration_does_not_invent_a_client(self):
        self.sync.credentials.unlink()
        with patch.dict(os.environ, {'DIGIBYTES_GOOGLE_CLIENT_ID': '', 'DIGIBYTES_GOOGLE_CLIENT_SECRET': ''}):
            self.assertFalse(self.sync.configure_from_environment())
            self.assertFalse(self.sync.credentials.exists())

    def browser_flow(self, replies, browser_opened=True, cancelled=None):
        """Fake only the local HTTP server and browser; exercise real callback handling."""
        ready, responses, pages = [], [], []
        replies = iter(replies)

        class FakeServer:
            server_port = 54321

            def __init__(self, address, handler):
                self.handler = handler

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def handle_request(self):
                auth = parse_qs(urlparse(ready[0][0]).query)
                values = {'state': auth['state'][0], **next(replies)}
                handler = self.handler.__new__(self.handler)
                handler.path = '/callback?' + urlencode(values)
                handler.send_response = responses.append
                handler.send_error = responses.append
                handler.send_header = lambda *args: None
                handler.end_headers = lambda: None
                handler.wfile = io.BytesIO()
                handler.do_GET()
                pages.append(handler.wfile.getvalue())

        with patch('digibytes.google_sync.HTTPServer', FakeServer), patch(
                'digibytes.google_sync.webbrowser.open', return_value=browser_opened):
            self.sync.connect(on_authorization=lambda url, opened: ready.append((url, opened)),
                              cancelled=cancelled, language='ar')
        return ready, responses, pages

    @patch('digibytes.google_sync.request_json')
    def test_failed_browser_launch_allows_manual_link_and_callback(self, request):
        request.return_value = {'access_token': 'manual', 'refresh_token': 'refresh', 'expires_in': 3600}
        ready, responses, pages = self.browser_flow([{'code': 'approved'}], browser_opened=False)
        self.assertFalse(ready[0][1])
        self.assertTrue(ready[0][0].startswith('https://accounts.google.com/'))
        self.assertNotIn('client_secret', ready[0][0])
        self.assertEqual(responses, [200])
        self.assertIn('dir="rtl"', pages[0].decode())
        self.assertEqual(json.loads(self.sync.tokens.read_text())['access_token'], 'manual')

    @patch('digibytes.google_sync.request_json')
    def test_wrong_state_is_rejected_before_valid_callback(self, request):
        request.return_value = {'access_token': 'valid', 'expires_in': 3600}
        _, responses, _ = self.browser_flow([{'state': 'wrong-state', 'code': 'forged'}, {'code': 'valid'}])
        self.assertEqual(responses, [400, 200])
        self.assertEqual(request.call_args.args[1]['code'], 'valid')

    @patch('digibytes.google_sync.request_json')
    def test_declining_google_access_keeps_existing_token(self, request):
        original = self.sync.tokens.read_bytes()
        with self.assertRaisesRegex(ValueError, 'declined'):
            self.browser_flow([{'error': 'access_denied'}])
        request.assert_not_called()
        self.assertEqual(self.sync.tokens.read_bytes(), original)

    @patch('digibytes.google_sync.webbrowser.open')
    def test_cancelled_login_does_not_open_browser_or_replace_token(self, browser):
        original = self.sync.tokens.read_bytes()
        cancelled = threading.Event()
        cancelled.set()
        with self.assertRaisesRegex(ValueError, 'cancelled'):
            self.sync.connect(cancelled=cancelled)
        browser.assert_not_called()
        self.assertEqual(self.sync.tokens.read_bytes(), original)


if __name__ == '__main__':
    unittest.main()
