"""Google desktop OAuth with PKCE and atomic Sheets report publication."""

import base64
import hashlib
from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import secrets
import time
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode
from urllib.request import Request, urlopen
import webbrowser

from .i18n import tr


def request_json(url, data=None, token=None, form=False):
    headers = {}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    if data is not None:
        headers['Content-Type'] = 'application/x-www-form-urlencoded' if form else 'application/json'
        data = (urlencode(data) if form else json.dumps(data)).encode()
    try:
        with urlopen(Request(url, data=data, headers=headers), timeout=30) as response:
            return json.load(response)
    except HTTPError as exc:
        # Never expose token responses, credentials, or authorization headers.
        raise ValueError(f'Google returned HTTP {exc.code}. Check authorization and Sheets API access.') from None
    except URLError:
        raise ValueError('Cannot reach Google. Your local data is safe; retry when online.') from None


class GoogleSync:
    def __init__(self, directory, token_provider=None):
        self.directory = Path(directory)
        self.credentials = self.directory / 'google-client.json'
        self.tokens = self.directory / 'google-token.json'
        self.token_provider = token_provider

    @staticmethod
    def private_json(path, data):
        temporary = path.with_suffix('.tmp')
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as file:
            json.dump(data, file)
        temporary.chmod(0o600)
        temporary.replace(path)

    def configure_from_environment(self):
        """Allow an app distributor to configure browser sign-in once."""
        if self.credentials.exists():
            return True
        client_id = os.environ.get('DIGIBYTES_GOOGLE_CLIENT_ID', '').strip()
        client_secret = os.environ.get('DIGIBYTES_GOOGLE_CLIENT_SECRET', '').strip()
        if client_id and client_secret:
            self.private_json(self.credentials, {'installed': {
                'client_id': client_id, 'client_secret': client_secret}})
            return True
        return False

    def connect(self, on_authorization=None, cancelled=None, language='en'):
        if cancelled and cancelled.is_set():
            raise ValueError('Google sign-in cancelled.')
        self.configure_from_environment()
        if not self.credentials.exists():
            raise ValueError('Google sign-in is not configured for this installation. The app maintainer must register DigiBytes with Google.')
        client = json.loads(self.credentials.read_text())['installed']
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
        result = {}

        class Callback(BaseHTTPRequestHandler):
            def do_GET(self):
                params = parse_qs(self.path.partition('?')[2])
                if (self.path.partition('?')[0] != '/callback' or params.get('state') != [state]
                        or not (len(params.get('code', [])) == 1 or len(params.get('error', [])) == 1)):
                    self.send_error(400)
                    return
                result.update(params)
                approved = 'code' in params
                title = tr(language, 'Authorization received' if approved else 'Sign-in declined')
                message = tr(language, 'Return to DigiBytes to finish connecting. You can close this tab.'
                             if approved else 'Access was not granted. Return to DigiBytes and try again.')
                direction = 'rtl' if language == 'ar' else 'ltr'
                html = f'''<!doctype html><html lang="{language}" dir="{direction}">
                    <meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
                    <title>DigiBytes · {escape(title)}</title><style>
                    body{{background:#1e1e1e;color:#dadada;font:16px system-ui;margin:12vh auto;padding:24px;max-width:520px}}
                    main{{background:#272727;border:1px solid #3b3b3b;border-radius:14px;padding:32px}}
                    h1{{color:#c3a8ff;font-size:26px}}p{{line-height:1.7;color:#b8b8b8}}
                    </style><main><p>DigiBytes / Google Sheets</p><h1>{escape(title)}</h1>
                    <p>{escape(message)}</p></main></html>'''
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Referrer-Policy', 'no-referrer')
                self.send_header('Content-Security-Policy', "default-src 'none'; style-src 'unsafe-inline'")
                self.end_headers()
                self.wfile.write(html.encode())

            def log_message(self, *args):
                pass

        with HTTPServer(('127.0.0.1', 0), Callback) as server:
            redirect = f'http://127.0.0.1:{server.server_port}/callback'
            server.timeout = 1
            url = 'https://accounts.google.com/o/oauth2/v2/auth?' + urlencode({
                'client_id': client['client_id'], 'redirect_uri': redirect,
                'response_type': 'code', 'scope': 'https://www.googleapis.com/auth/drive.file',
                'access_type': 'offline', 'prompt': 'consent', 'state': state,
                'code_challenge': challenge, 'code_challenge_method': 'S256',
            })
            try:
                opened = webbrowser.open(url)
            except (webbrowser.Error, OSError):
                opened = False
            if on_authorization:
                on_authorization(url, opened)
            if not opened and not on_authorization:
                raise ValueError('Could not open your browser. Set a default browser and retry.')
            deadline = time.monotonic() + 180
            while not result and time.monotonic() < deadline:
                if cancelled and cancelled.is_set():
                    raise ValueError('Google sign-in cancelled.')
                server.handle_request()
        if cancelled and cancelled.is_set():
            raise ValueError('Google sign-in cancelled.')
        if 'error' in result:
            raise ValueError('Google access was declined. You can sign in again.')
        if 'code' not in result:
            raise ValueError('Google sign-in was cancelled or timed out. Try connecting again.')
        tokens = request_json('https://oauth2.googleapis.com/token', {
            'client_id': client['client_id'], 'client_secret': client['client_secret'],
            'redirect_uri': redirect, 'code': result['code'][0], 'code_verifier': verifier,
            'grant_type': 'authorization_code',
        }, form=True)
        if cancelled and cancelled.is_set():
            raise ValueError('Google sign-in cancelled.')
        tokens['expires_at'] = time.time() + tokens.get('expires_in', 3600)
        self.private_json(self.tokens, tokens)

    def access_token(self):
        if self.token_provider is not None:
            return self.token_provider()
        if not self.tokens.exists():
            raise ValueError('Connect your Google account first.')
        tokens = json.loads(self.tokens.read_text())
        if time.time() >= tokens.get('expires_at', 0) - 60:
            if not tokens.get('refresh_token'):
                raise ValueError('Google authorization expired. Connect again.')
            client = json.loads(self.credentials.read_text())['installed']
            fresh = request_json('https://oauth2.googleapis.com/token', {
                'client_id': client['client_id'], 'client_secret': client['client_secret'],
                'refresh_token': tokens['refresh_token'], 'grant_type': 'refresh_token',
            }, form=True)
            tokens.update(fresh)
            tokens['expires_at'] = time.time() + tokens.get('expires_in', 3600)
            self.private_json(self.tokens, tokens)
        return tokens['access_token']

    def publish(self, report, spreadsheet_id='', created=None):
        token = self.access_token()
        base = 'https://sheets.googleapis.com/v4/spreadsheets'
        if not spreadsheet_id:
            spreadsheet = request_json(base, {'properties': {'title': 'DigiBytes — Inventory & Finance'},
                'sheets': [{'properties': {'sheetId': i, 'title': name}}
                           for i, name in enumerate(report)]}, token)
            spreadsheet_id = spreadsheet['spreadsheetId']
            # Preserve the new ID even if publishing later fails.
            if created:
                created(spreadsheet_id)
        else:
            spreadsheet = request_json(base + '/' + spreadsheet_id + '?fields=sheets.properties', token=token)
        sheets = {s['properties']['title']: s['properties'] for s in spreadsheet['sheets']}
        requests = []
        for name in ('Clients', 'Notes'):
            if name not in report or name in sheets:
                continue
            sheet_id = max((props['sheetId'] for props in sheets.values()), default=0) + 1
            requests.append({'addSheet': {'properties': {'sheetId': sheet_id, 'title': name}}})
            sheets[name] = {'sheetId': sheet_id, 'gridProperties': {}}
        for name, rows in report.items():
            if name not in sheets:
                raise ValueError(f'The report tab {name} was removed. Create a new report from Settings.')
            sheet = sheets[name]
            grid = sheet.get('gridProperties', {})
            requests.append({'updateSheetProperties': {'properties': {'sheetId': sheet['sheetId'],
                'gridProperties': {'rowCount': max(len(rows), grid.get('rowCount', 1000)),
                                   'columnCount': max(len(rows[0]), grid.get('columnCount', 26)),
                                   'frozenRowCount': 1}}, 'fields': 'gridProperties'}})
            # A full range clears stale values after shorter reports. String values cannot execute formulas.
            requests.append({'updateCells': {'range': {'sheetId': sheet['sheetId']},
                'rows': [{'values': [{'userEnteredValue':
                    {'numberValue': value} if isinstance(value, (int, float)) else {'stringValue': str(value)}}
                    for value in row]} for row in rows], 'fields': 'userEnteredValue'}})
            requests.append({'repeatCell': {'range': {'sheetId': sheet['sheetId'], 'startRowIndex': 0,
                'endRowIndex': 1}, 'cell': {'userEnteredFormat': {'textFormat': {'bold': True},
                'backgroundColor': {'red': .82, 'green': .93, 'blue': .89}}}, 'fields': 'userEnteredFormat'}})
        request_json(base + '/' + spreadsheet_id + ':batchUpdate', {'requests': requests}, token)
        return spreadsheet_id

    def disconnect(self):
        self.tokens.unlink(missing_ok=True)
