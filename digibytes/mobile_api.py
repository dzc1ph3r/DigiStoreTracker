"""Private HTTPS-proxied Android API for the VPS-hosted DigiBytes Copilot.

Bind only to loopback and terminate TLS in a reverse proxy. Device pairing is
approved by the already paired owner Telegram chat; API tokens are random and
stored as hashes on the server.
"""

import argparse
import asyncio
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
import logging
import os
from pathlib import Path
import secrets
import sqlite3
import threading
import time
import uuid

from .ai import Copilot, Policy, ProviderMode
from .ai.context import CloudConsent
from .ai.conversation import Conversation
from .ai.providers import OllamaProvider
from .store import Store, data_directory

LOG = logging.getLogger('digibytes.mobile_api')
MAX_BODY = 12_000


def auth_database_path(database):
    path = Path(database).expanduser().resolve()
    return path.with_name(path.stem + '.mobile-api.sqlite3')


def _digest(value):
    return hashlib.sha256(value.encode('ascii')).hexdigest()


class MobileAuthStore:
    """Pairing and per-device bearer-token registry, separate from the ledger."""

    def __init__(self, path):
        self.path = Path(path).expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self._connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS devices (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    token_hash TEXT NOT NULL UNIQUE,
                    pairing_hash TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL CHECK(status IN ('pending','active','revoked')),
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    last_used_at TEXT
                );
                CREATE INDEX IF NOT EXISTS mobile_devices_status ON devices(status);
            ''')
        try:
            self.path.chmod(0o600)
        except OSError:
            pass

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        return db

    def create_pairing(self, name):
        name = str(name or 'Android device').strip()[:80] or 'Android device'
        identity = uuid.uuid4().hex
        code = secrets.token_urlsafe(6).replace('-', '').replace('_', '')[:8].upper()
        token = secrets.token_urlsafe(32)
        now = datetime.now(timezone.utc)
        expires = now + timedelta(minutes=15)
        with self._connect() as db:
            db.execute("DELETE FROM devices WHERE status='pending' AND expires_at < ?", (now.isoformat(),))
            db.execute('''INSERT INTO devices(id,name,token_hash,pairing_hash,status,created_at,expires_at)
                          VALUES(?,?,?,?,?,?,?)''', (identity, name, _digest(token), _digest(code), 'pending',
                                                     now.isoformat(), expires.isoformat()))
        return dict(device_id=identity, pairing_code=code, token=token, expires_at=expires.isoformat())

    def approve_pairing(self, code):
        if not isinstance(code, str) or not code.isalnum() or not 6 <= len(code) <= 12:
            return None
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            row = db.execute("SELECT id,name FROM devices WHERE pairing_hash=? AND status='pending' AND expires_at>=?",
                             (_digest(code.upper()), now)).fetchone()
            if row is None:
                return None
            db.execute("UPDATE devices SET status='active' WHERE id=? AND status='pending'", (row['id'],))
            return dict(device_id=row['id'], name=row['name'])

    def authenticate(self, token):
        if not isinstance(token, str) or not 32 <= len(token) <= 128:
            return None
        with self._connect() as db:
            row = db.execute("SELECT id,name,status,expires_at FROM devices WHERE token_hash=?",
                             (_digest(token),)).fetchone()
            if row is None or row['status'] != 'active':
                return None
            now = datetime.now(timezone.utc).isoformat()
            db.execute('UPDATE devices SET last_used_at=? WHERE id=?', (now, row['id']))
            return dict(id=row['id'], name=row['name'])

    def status(self, token):
        if not isinstance(token, str) or not 32 <= len(token) <= 128:
            return None
        with self._connect() as db:
            row = db.execute('SELECT id,name,status,expires_at FROM devices WHERE token_hash=?',
                             (_digest(token),)).fetchone()
            if row is None:
                return None
            if row['status'] == 'pending' and row['expires_at'] < datetime.now(timezone.utc).isoformat():
                db.execute("UPDATE devices SET status='revoked' WHERE id=?", (row['id'],))
                return dict(status='expired')
            return dict(device_id=row['id'], device_name=row['name'], status=row['status'])

    def revoke(self, identity):
        with self._connect() as db:
            return db.execute("UPDATE devices SET status='revoked' WHERE id=? AND status!='revoked'",
                              (identity,)).rowcount == 1

    def revoke_token(self, token):
        with self._connect() as db:
            return db.execute("UPDATE devices SET status='revoked' WHERE token_hash=? AND status!='revoked'",
                              (_digest(token),)).rowcount == 1

    def devices(self):
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            rows = db.execute("""SELECT id,name,status,created_at,last_used_at FROM devices
                WHERE status='active' OR (status='pending' AND expires_at>=?)
                ORDER BY created_at DESC""", (now,)).fetchall()
            return [dict(row) for row in rows]


class MobileCopilotService:
    def __init__(self, database, *, model, endpoint, allow_cloud):
        self.database = Path(database).expanduser().resolve()
        self.model, self.endpoint, self.allow_cloud = model, endpoint, allow_cloud
        self.auth = MobileAuthStore(auth_database_path(self.database))
        self._sessions = {}
        self._locks = {}
        self._rate = {}
        self._pair_rate = {}
        self._guard = threading.Lock()

    def pairing_start(self, body, remote_address):
        name = body.get('device_name', 'Android device') if isinstance(body, dict) else 'Android device'
        now = time.monotonic()
        with self._guard:
            attempts = [stamp for stamp in self._pair_rate.get(remote_address, []) if now - stamp < 600]
            if len(attempts) >= 5:
                raise ApiError(429, 'pair_rate_limit', 'Too many pairing attempts. Try again later.')
            attempts.append(now)
            self._pair_rate[remote_address] = attempts
        if len(self.auth.devices()) >= 10:
            raise ApiError(403, 'device_limit', 'The owner must revoke a device before pairing another.')
        return self.auth.create_pairing(name)

    def _session(self, device_id):
        with self._guard:
            if device_id not in self._sessions:
                mode = ProviderMode.CLOUD_ONLY if self.allow_cloud else ProviderMode.AUTOMATIC
                policy = Policy(mode=mode, cloud_sharing_enabled=self.allow_cloud,
                    allow_balances=True, allow_labels=True, allow_drafts=True, allow_supplier=False)
                provider = OllamaProvider(self.model, self.endpoint, allow_cloud=self.allow_cloud)
                guidance = ('This is DigiBytes Android Copilot connected to the owner VPS database. '
                    'Use only advertised analytics and draft tools. Supplier operations, public prospect search, '
                    'report publication and money transfers are unavailable. All facts come from the VPS ledger, '
                    'not the Android device ledger. Never claim an action was applied before its explicit approval.')
                self._sessions[device_id] = Conversation(Copilot(self.database, policy=policy), (provider,),
                    consent=CloudConsent(conversation=self.allow_cloud, balances=self.allow_cloud,
                                         drafts=self.allow_cloud, labels=self.allow_cloud),
                    system_guidance=guidance)
                self._locks[device_id] = threading.Lock()
            return self._sessions[device_id], self._locks[device_id]

    def ask(self, device, body):
        question = body.get('question') if isinstance(body, dict) else None
        context = body.get('application_context', '') if isinstance(body, dict) else ''
        if not isinstance(question, str) or not question.strip() or len(question) > 4000:
            raise ValueError('Enter a question of at most 4000 characters.')
        if not isinstance(context, str) or len(context) > 40:
            context = ''
        now = time.monotonic()
        with self._guard:
            recent = [stamp for stamp in self._rate.get(device['id'], []) if now - stamp < 60]
            if len(recent) >= 12:
                raise ApiError(429, 'rate_limit', 'Too many AI requests. Try again in a minute.')
            recent.append(now)
            self._rate[device['id']] = recent
        conversation, lock = self._session(device['id'])
        if not lock.acquire(blocking=False):
            raise ApiError(409, 'busy', 'This device already has an AI request in progress.')
        try:
            answer = asyncio.run(conversation.ask(question, require_evidence=False,
                application_context=context or 'Android app'))
            return answer.to_dict()
        finally:
            lock.release()

    def decide(self, device, body):
        from .ai.schemas import CopilotError
        kind, identity = body.get('decision_type'), body.get('proposal_id')
        fingerprint, approve = body.get('operation_fingerprint'), body.get('approve')
        if not isinstance(identity, str) or not isinstance(fingerprint, str) or type(approve) is not bool:
            raise ApiError(400, 'invalid_approval', 'The proposal decision is incomplete.')
        conversation, lock = self._session(device['id'])
        if not lock.acquire(blocking=False):
            raise ApiError(409, 'busy', 'This device already has an AI request in progress.')
        store = Store(self.database)
        try:
            book = conversation.copilot.proposals
            if kind == 'price':
                from .ai_price_actions import decide_price
                outcome = decide_price(store, book, identity, fingerprint, approve=approve)
            elif kind == 'sale':
                from .ai_sale_actions import decide_sale
                outcome = decide_sale(store, book, identity, fingerprint, approve=approve)
            elif kind == 'expense':
                from .ai_expense_actions import decide_expense
                outcome = decide_expense(store, book, identity, fingerprint, approve=approve)
            elif kind == 'product':
                from .ai_product_actions import decide_product
                outcome = decide_product(store, book, identity, fingerprint, approve=approve)
            else:
                raise CopilotError('invalid_approval', 'This action is not available in the VPS Copilot.')
            return dict(outcome=outcome['outcome'], audit=outcome)
        finally:
            store.close()
            lock.release()


class ApiError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code = status, code


def make_handler(service):
    class Handler(BaseHTTPRequestHandler):
        server_version = 'DigiBytesAPI/1'
        sys_version = ''

        def log_message(self, fmt, *args):
            # Never log authorization headers, pairing codes, or request bodies.
            LOG.info('Mobile API %s %s', self.command, self.path.split('?', 1)[0])

        def _send(self, status, value):
            data = json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.end_headers()
            self.wfile.write(data)

        def _body(self):
            try:
                length = int(self.headers.get('Content-Length', '0'))
            except ValueError:
                raise ApiError(400, 'invalid_request', 'Invalid content length.') from None
            if not 1 <= length <= MAX_BODY:
                raise ApiError(413, 'body_too_large', 'Request body is empty or too large.')
            try:
                value = json.loads(self.rfile.read(length))
            except (ValueError, UnicodeError):
                raise ApiError(400, 'invalid_json', 'Request must contain valid JSON.') from None
            if not isinstance(value, dict):
                raise ApiError(400, 'invalid_request', 'Request body must be a JSON object.')
            return value

        def _device(self):
            header = self.headers.get('Authorization', '')
            scheme, _, token = header.partition(' ')
            if scheme.lower() != 'bearer':
                raise ApiError(401, 'unauthorized', 'Pair this device with the DigiBytes Telegram owner account.')
            status = service.auth.status(token)
            if status and status.get('status') == 'pending':
                raise ApiError(403, 'pairing_pending', 'Approve this device in the private DigiBytes Telegram bot.')
            device = service.auth.authenticate(token)
            if device is None:
                raise ApiError(401, 'unauthorized', 'Device token is invalid or revoked.')
            return device

        def do_GET(self):
            try:
                if self.path == '/health':
                    self._send(200, {'ok': True, 'service': 'digibytes-mobile-api'})
                    return
                if self.path == '/v1/device/status':
                    header = self.headers.get('Authorization', '')
                    scheme, _, token = header.partition(' ')
                    if scheme.lower() != 'bearer':
                        raise ApiError(401, 'unauthorized', 'Device token is invalid or revoked.')
                    status = service.auth.status(token)
                    if status is None:
                        raise ApiError(401, 'unauthorized', 'Device token is invalid or revoked.')
                    self._send(200, status)
                    return
                raise ApiError(404, 'not_found', 'Endpoint not found.')
            except ApiError as exc:
                self._send(exc.status, {'ok': False, 'code': exc.code, 'error': str(exc)})
            except Exception:
                LOG.exception('Mobile API GET failed')
                self._send(500, {'ok': False, 'code': 'internal_error', 'error': 'The request could not be completed.'})

        def do_POST(self):
            try:
                body = self._body()
                if self.path == '/v1/pair/start':
                    self._send(201, service.pairing_start(body, self.client_address[0]))
                    return
                if self.path == '/v1/device/revoke':
                    header = self.headers.get('Authorization', '')
                    scheme, _, token = header.partition(' ')
                    status = service.auth.status(token) if scheme.lower() == 'bearer' else None
                    if status is None:
                        raise ApiError(401, 'unauthorized', 'Device token is invalid or revoked.')
                    revoked = service.auth.revoke_token(token)
                    service._sessions.pop(status.get('device_id', ''), None)
                    self._send(200, {'ok': revoked})
                    return
                device = self._device()
                if self.path == '/v1/ai/ask':
                    self._send(200, {'ok': True, 'data': service.ask(device, body)})
                elif self.path == '/v1/ai/decide':
                    self._send(200, {'ok': True, 'data': service.decide(device, body)})
                else:
                    raise ApiError(404, 'not_found', 'Endpoint not found.')
            except ApiError as exc:
                self._send(exc.status, {'ok': False, 'code': exc.code, 'error': str(exc)})
            except ValueError as exc:
                self._send(400, {'ok': False, 'code': 'invalid_request', 'error': str(exc)})
            except Exception:
                LOG.exception('Mobile API POST failed')
                self._send(500, {'ok': False, 'code': 'internal_error', 'error': 'The request could not be completed.'})

        def do_PUT(self):
            self._send(405, {'ok': False, 'code': 'method_not_allowed', 'error': 'Use the documented API method.'})

    return Handler


class MobileApiServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    parser = argparse.ArgumentParser(description='Serve the authenticated DigiBytes Android Copilot API behind HTTPS.')
    parser.add_argument('--database', type=Path, help='VPS DigiBytes SQLite ledger.')
    parser.add_argument('--host', default=os.environ.get('DIGIBYTES_API_HOST', '127.0.0.1'))
    parser.add_argument('--port', type=int, default=int(os.environ.get('DIGIBYTES_API_PORT', '8765')))
    parser.add_argument('--model', default=os.environ.get('DIGIBYTES_AI_MODEL', 'gemma4:31b-cloud'))
    parser.add_argument('--endpoint', default=os.environ.get('DIGIBYTES_AI_ENDPOINT', 'http://127.0.0.1:11434'))
    parser.add_argument('--allow-cloud', action='store_true', help='Allow the configured Ollama model to use cloud inference.')
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    if args.host not in ('127.0.0.1', '::1', 'localhost'):
        parser.error('Bind only to loopback; terminate TLS with a reverse proxy.')
    if not 1024 <= args.port <= 65535:
        parser.error('Choose an unprivileged port between 1024 and 65535.')
    database = args.database or data_directory() / 'store.sqlite3'
    if not Path(database).is_file():
        parser.error('DigiBytes database not found: ' + str(database))
    service = MobileCopilotService(database, model=args.model, endpoint=args.endpoint, allow_cloud=args.allow_cloud)
    httpd = MobileApiServer((args.host, args.port), make_handler(service))
    LOG.info('DigiBytes mobile API listening on %s:%s (TLS must be provided by a reverse proxy)', args.host, args.port)
    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == '__main__':
    main()
