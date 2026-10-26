"""Authenticated client for the built-in DigiBytes Copilot VPS."""

import json
import platform
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .ai.schemas import CopilotError


ENDPOINT = 'https://ai.digibytes.ink:8443'


class VpsTokenStore:
    """Keep device bearer tokens in a supported OS credential store only."""

    service = 'DigiBytes.VPS'
    account = 'device-token'

    @staticmethod
    def _backend():
        try:
            import keyring
            backend = keyring.get_keyring()
            for candidate in getattr(backend, 'backends', (backend,)):
                if type(candidate).__module__ in (
                    'keyring.backends.Windows', 'keyring.backends.SecretService',
                    'keyring.backends.kwallet', 'keyring.backends.macOS',
                ):
                    return candidate
        except Exception:
            pass
        raise CopilotError('credential_store_unavailable',
                           'Unlock a supported system credential store to pair this device.')

    def get(self):
        try:
            return self._backend().get_password(self.service, self.account)
        except CopilotError:
            raise
        except Exception:
            raise CopilotError('credential_store_unavailable',
                               'Could not read the VPS device token from the system credential store.') from None

    def set(self, token):
        if not isinstance(token, str) or not 32 <= len(token) <= 128:
            raise CopilotError('invalid_token', 'The VPS returned an invalid device token.')
        try:
            self._backend().set_password(self.service, self.account, token)
        except CopilotError:
            raise
        except Exception:
            raise CopilotError('credential_store_unavailable',
                               'Could not securely save the VPS device token.') from None

    def delete(self):
        try:
            backend = self._backend()
            if backend.get_password(self.service, self.account) is not None:
                backend.delete_password(self.service, self.account)
        except CopilotError:
            raise
        except Exception:
            raise CopilotError('credential_store_unavailable',
                               'Could not remove the VPS device token.') from None


class VpsCopilotClient:
    def __init__(self, token_store=None, transport=None):
        self.tokens = token_store or VpsTokenStore()
        self.transport = transport or self._transport

    @staticmethod
    def _transport(method, path, body=None, token=None):
        headers = {'Accept': 'application/json', 'Cache-Control': 'no-store'}
        if token:
            headers['Authorization'] = 'Bearer ' + token
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode('utf-8')
            headers['Content-Type'] = 'application/json; charset=utf-8'
        request = Request(ENDPOINT + path, data=data, headers=headers, method=method)
        try:
            with urlopen(request, timeout=130) as response:
                raw = response.read(2_000_001)
        except HTTPError as exc:
            raw = exc.read(64_001)
            try:
                payload = json.loads(raw.decode('utf-8'))
                message = payload.get('error', 'VPS request failed.')
                code = payload.get('code', 'vps_request_failed')
            except (ValueError, AttributeError):
                message, code = 'VPS request failed.', 'vps_request_failed'
            raise CopilotError(str(code), str(message)) from None
        except (URLError, TimeoutError, OSError):
            raise CopilotError('vps_unavailable',
                               'Cannot reach the DigiBytes VPS. Check your internet connection and try again.') from None
        if len(raw) > 2_000_000:
            raise CopilotError('vps_response_too_large', 'The DigiBytes VPS response exceeded its size limit.')
        try:
            value = json.loads(raw.decode('utf-8'))
        except (ValueError, UnicodeError):
            raise CopilotError('invalid_vps_response', 'The DigiBytes VPS returned invalid JSON.') from None
        if not isinstance(value, dict):
            raise CopilotError('invalid_vps_response', 'The DigiBytes VPS returned an invalid response.')
        return value

    def start_pairing(self):
        device_name = 'DigiBytes ' + platform.system()
        result = self.transport('POST', '/v1/pair/start', {'device_name': device_name})
        token = result.get('token')
        self.tokens.set(token)
        return result

    def status(self):
        token = self.tokens.get()
        if not token:
            return {'status': 'not_paired'}
        return self.transport('GET', '/v1/device/status', token=token)

    def ask(self, question, application_context):
        token = self.tokens.get()
        if not token:
            raise CopilotError('vps_not_paired', 'Connect and pair this device before asking the AI.')
        envelope = self.transport('POST', '/v1/ai/ask', {
            'question': question, 'application_context': application_context,
        }, token)
        if envelope.get('ok') is not True or not isinstance(envelope.get('data'), dict):
            raise CopilotError('invalid_vps_response', 'The DigiBytes VPS returned an invalid AI answer.')
        return envelope['data']

    def decide(self, decision):
        token = self.tokens.get()
        if not token:
            raise CopilotError('vps_not_paired', 'Pair this device with Telegram before approving actions.')
        envelope = self.transport('POST', '/v1/ai/decide', decision, token)
        if envelope.get('ok') is not True or not isinstance(envelope.get('data'), dict):
            raise CopilotError('invalid_vps_response', 'The DigiBytes VPS returned an invalid action result.')
        return envelope['data']

    def disconnect(self):
        token = self.tokens.get()
        if token:
            self.transport('POST', '/v1/device/revoke', {}, token)
            self.tokens.delete()
