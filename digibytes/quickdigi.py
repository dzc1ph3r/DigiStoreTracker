"""Read-only QuickDigi authentication and desktop credential storage.

The supplier contract is documented in mobile/quickdigi-api-docs.html.
Never include credentials or arbitrary upstream error bodies in exceptions.
"""

import json
import re
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener


REJECTED = ('QuickDigi rejected this key (401). Copy a complete active API secret from '
            '@QuickDigiBot and reconnect. Regenerate it if it was lost or revoked.')
DENIED = ('QuickDigi denied access (403). Check the key permissions and account status '
          'in the private API panel.')
STORAGE_ERROR = ('Cannot access the system credential store. Unlock your keyring or '
                 'enable a Secret Service provider on Linux, then try again.')


class SupplierError(ValueError):
    def __init__(self, message, *, status=None, request_id=None):
        super().__init__(message)
        self.status = status
        self.request_id = request_id

    def describe(self, translate=lambda text: text):
        if str(self) == f'QuickDigi request failed (HTTP {self.status}).':
            text = translate('QuickDigi request failed (HTTP {status}).').format(status=self.status)
        else:
            text = translate(str(self))
        if self.request_id:
            text += '\n' + translate('Request ID') + ': ' + self.request_id
        return text


def normalize_key(value):
    value = re.sub('[\u200b\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]', '', value).strip()
    for _ in range(3):
        before = value
        value = re.sub(r'^X-API-Key\s*:\s*', '', value, flags=re.I).strip()
        if len(value) >= 2 and value[0] in '\"\'`' and value[-1] == value[0]:
            value = value[1:-1].strip()
        if value == before:
            break
    if not value:
        raise SupplierError('Enter your QuickDigi API key.')
    if len(value) > 4096 or not re.fullmatch(r'[\x21-\x7e]+', value):
        raise SupplierError('Paste one complete API key without spaces, line breaks, or surrounding messages.')
    prefix = next((p for p in ('qd_rk_', 'rk_') if value.startswith(p)), None)
    if prefix:
        if '.' not in value:
            raise SupplierError('This is a public key ID, not the API secret. Use Copy API Key in the private QuickDigi API panel.')
        if value.index('.') <= len(prefix) or value.endswith('.'):
            raise SupplierError('The API key is incomplete. Copy the complete secret from QuickDigi.')
    return value


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def balance_http(key):
    request = Request('https://api.quickdigi.store/api/v1/balance',
                      headers={'X-API-Key': key, 'Accept': 'application/json'})
    try:
        try:
            response = build_opener(NoRedirect()).open(request, timeout=20)
        except HTTPError as exc:
            response = exc
        with response:
            status = response.code
            raw = response.read(1024 * 1024 + 1)
            request_id = response.headers.get('x-request-id')
        if len(raw) > 1024 * 1024:
            raise SupplierError('QuickDigi response is too large.')
        try:
            body = json.loads(raw)
        except (ValueError, UnicodeError):
            if 200 <= status < 300:
                raise SupplierError('QuickDigi returned an invalid response.') from None
            body = {}
        return status, body, request_id
    except SupplierError:
        raise
    except Exception:
        raise SupplierError('Cannot reach QuickDigi. Check your internet connection and try again.') from None


class QuickDigiClient:
    def __init__(self, transport=balance_http):
        self.transport = transport

    def balance(self, value):
        key = normalize_key(value)
        status, body, header_id = self.transport(key)
        if not 200 <= status < 300:
            error = body.get('error') if isinstance(body, dict) else None
            raw_id = error.get('request_id', header_id) if isinstance(error, dict) else header_id
            request_id = (raw_id if isinstance(raw_id, str) and key not in raw_id
                          and re.fullmatch(r'[a-zA-Z0-9_.:-]{1,120}', raw_id) else None)
            message = {401: REJECTED, 403: DENIED,
                       429: 'QuickDigi rate limit reached. Wait at least one minute before refreshing.'}.get(
                           status, 'QuickDigi request failed (HTTP {status}).')
            if '{status}' in message:
                message = message.format(status=status)
            raise SupplierError(message, status=status, request_id=request_id)
        if (not isinstance(body, dict) or body.get('currency') != 'USDT'
                or any(not isinstance(body.get(field), str)
                       or not re.fullmatch(r'\d+\.\d{8}', body[field])
                       for field in ('available_usdt', 'reserved_usdt'))):
            raise SupplierError('QuickDigi returned an invalid wallet balance.')
        return {field: body[field] for field in ('available_usdt', 'reserved_usdt')}


class SupplierCredentials:
    """Only use OS credential backends; never fall back to plaintext files."""
    service = 'DigiBytes.QuickDigi'
    account = 'supplier-api-key'

    def _backend(self):
        try:
            import keyring
            backend = keyring.get_keyring()
            candidates = getattr(backend, 'backends', [backend])
            for candidate in candidates:
                if type(candidate).__module__ in (
                        'keyring.backends.Windows', 'keyring.backends.SecretService',
                        'keyring.backends.kwallet', 'keyring.backends.macOS'):
                    return candidate
        except Exception:
            pass
        raise SupplierError(STORAGE_ERROR)

    def _call(self, method, *args):
        try:
            return getattr(self._backend(), method)(self.service, self.account, *args)
        except Exception:
            raise SupplierError(STORAGE_ERROR) from None

    def get(self):
        return self._call('get_password')

    def set(self, value):
        self._call('set_password', normalize_key(value))

    def delete(self):
        if self.get() is not None:
            self._call('delete_password')
