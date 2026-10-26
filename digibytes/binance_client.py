"""Read-only Binance Spot balance access with OS credential storage."""

import hashlib
import hmac
import json
import os
import re
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


class BinanceError(ValueError):
    pass


class BinanceCredentials:
    service = 'DigiBytes.Binance'
    account = 'spot-read-only'

    def _backend(self):
        try:
            import keyring
            backend = keyring.get_keyring()
            for candidate in getattr(backend, 'backends', (backend,)):
                if type(candidate).__module__ in ('keyring.backends.Windows', 'keyring.backends.SecretService',
                                                   'keyring.backends.kwallet', 'keyring.backends.macOS'):
                    return candidate
        except Exception:
            pass
        raise BinanceError('Unlock a supported system credential store before connecting Binance.')

    def get(self):
        credentials_dir = os.environ.get('CREDENTIALS_DIRECTORY')
        if credentials_dir:
            directory = Path(credentials_dir)
            values = []
            for name in ('binance-api-key', 'binance-api-secret'):
                try:
                    with (directory / name).open('r', encoding='utf-8') as stream:
                        value = stream.read(4097).strip()
                except OSError:
                    raise BinanceError('Binance systemd credentials are not configured.') from None
                if not value or len(value) > 4096:
                    raise BinanceError('Binance systemd credentials are invalid.')
                values.append(value)
            return tuple(values)
        try:
            value = self._backend().get_password(self.service, self.account)
            if value is None:
                return None
            pair = json.loads(value)
            key, secret = pair.get('api_key'), pair.get('api_secret')
            if not isinstance(key, str) or not isinstance(secret, str):
                raise ValueError()
            return key, secret
        except BinanceError:
            raise
        except Exception:
            raise BinanceError('Could not read Binance credentials from the system credential store.') from None

    def exists(self):
        return self.get() is not None

    def set(self, api_key, api_secret):
        if (not isinstance(api_key, str) or not isinstance(api_secret, str)
                or not 16 <= len(api_key) <= 256 or not 16 <= len(api_secret) <= 256
                or any(char.isspace() for char in api_key + api_secret)):
            raise BinanceError('Enter the complete Binance API key and secret.')
        try:
            self._backend().set_password(self.service, self.account,
                json.dumps({'api_key': api_key, 'api_secret': api_secret}, separators=(',', ':')))
        except BinanceError:
            raise
        except Exception:
            raise BinanceError('Could not save Binance credentials to the system credential store.') from None

    def delete(self):
        try:
            self._backend().delete_password(self.service, self.account)
        except BinanceError:
            raise
        except Exception:
            raise BinanceError('Could not remove Binance credentials from the system credential store.') from None


class BinanceClient:
    """Read Spot wallet balances. This client has no trade or withdrawal methods."""

    endpoint = 'https://api.binance.com/api/v3/account'

    def __init__(self, credentials=None):
        self.credentials = credentials or BinanceCredentials()

    def spot_balances(self, api_key=None, api_secret=None):
        if api_key is None or api_secret is None:
            saved = self.credentials.get()
            if saved is None:
                raise BinanceError('Connect a read-only Binance API key first.')
            api_key, api_secret = saved
        if not isinstance(api_key, str) or not isinstance(api_secret, str):
            raise BinanceError('Invalid Binance credentials.')

        parameters = urlencode((('omitZeroBalances', 'true'), ('recvWindow', '5000'),
                                ('timestamp', str(time.time_ns() // 1_000_000))))
        signature = hmac.new(api_secret.encode(), parameters.encode(), hashlib.sha256).hexdigest()
        request = Request(self.endpoint + '?' + parameters + '&signature=' + signature,
                          headers={'X-MBX-APIKEY': api_key, 'Accept': 'application/json'})
        try:
            with urlopen(request, timeout=12) as response:
                payload = json.loads(response.read(2_000_001))
        except HTTPError as exc:
            try:
                error = json.loads(exc.read(16_384))
                code = error.get('code')
            except Exception:
                code = None
            exc.close()
            if code == -1021:
                message = 'Binance rejected the request timestamp. Check the device clock and retry.'
            elif code in (-2014, -2015) or exc.code in (401, 403):
                message = 'Binance rejected the API key. Check read permission, key type, and IP allowlist.'
            elif exc.code == 429:
                message = 'Binance rate limit reached. Wait briefly before refreshing.'
            else:
                message = 'Binance balance request failed (HTTP ' + str(exc.code) + ').'
            raise BinanceError(message) from None
        except (URLError, TimeoutError, OSError):
            raise BinanceError('Could not reach Binance. Check the network and try again.') from None
        except (ValueError, UnicodeError):
            raise BinanceError('Binance returned an invalid balance response.') from None

        if not isinstance(payload, dict) or not isinstance(payload.get('balances'), list):
            raise BinanceError('Binance returned an unsupported account response.')
        balances = []
        for row in payload['balances']:
            if not isinstance(row, dict):
                raise BinanceError('Binance returned an invalid asset balance.')
            asset = row.get('asset')
            if not isinstance(asset, str) or not re.fullmatch(r'[A-Z0-9]{1,20}', asset):
                raise BinanceError('Binance returned an invalid asset name.')
            try:
                free = Decimal(row['free'])
                locked = Decimal(row['locked'])
                if not free.is_finite() or not locked.is_finite() or free < 0 or locked < 0:
                    raise InvalidOperation()
            except (KeyError, TypeError, InvalidOperation, ValueError):
                raise BinanceError('Binance returned an invalid asset amount.') from None
            total = free + locked
            if total:
                balances.append({'asset': asset, 'free': format(free, 'f'),
                                 'locked': format(locked, 'f'), 'total': format(total, 'f')})
        return {'balances': sorted(balances, key=lambda row: row['asset']),
                'fetched_at': datetime.now(timezone.utc).isoformat()}
