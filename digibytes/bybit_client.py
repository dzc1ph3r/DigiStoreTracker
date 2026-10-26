"""Read-only Bybit Unified and Funding wallet balance access."""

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


class BybitError(ValueError):
    pass


class BybitCredentials:
    service = 'DigiBytes.Bybit'
    account = 'unified-read-only'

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
        raise BybitError('Unlock a supported system credential store before connecting Bybit.')

    def get(self):
        credentials_dir = os.environ.get('CREDENTIALS_DIRECTORY')
        if credentials_dir:
            directory = Path(credentials_dir)
            values = []
            for name in ('bybit-api-key', 'bybit-api-secret'):
                try:
                    with (directory / name).open('r', encoding='utf-8') as stream:
                        value = stream.read(4097).strip()
                except OSError:
                    raise BybitError('Bybit systemd credentials are not configured.') from None
                if not value or len(value) > 4096:
                    raise BybitError('Bybit systemd credentials are invalid.')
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
        except BybitError:
            raise
        except Exception:
            raise BybitError('Could not read Bybit credentials from the system credential store.') from None

    def exists(self):
        return self.get() is not None

    def set(self, api_key, api_secret):
        if (not isinstance(api_key, str) or not isinstance(api_secret, str)
                or not 16 <= len(api_key) <= 256 or not 16 <= len(api_secret) <= 256
                or any(char.isspace() for char in api_key + api_secret)):
            raise BybitError('Enter the complete Bybit API key and secret.')
        try:
            self._backend().set_password(self.service, self.account,
                json.dumps({'api_key': api_key, 'api_secret': api_secret}, separators=(',', ':')))
        except BybitError:
            raise
        except Exception:
            raise BybitError('Could not save Bybit credentials to the system credential store.') from None

    def delete(self):
        try:
            self._backend().delete_password(self.service, self.account)
        except BybitError:
            raise
        except Exception:
            raise BybitError('Could not remove Bybit credentials from the system credential store.') from None


class BybitClient:
    """Reads Unified and Funding balances; it exposes no trading or transfer methods."""

    endpoint = 'https://api.bybit.com/v5/account/wallet-balance'
    funding_endpoint = 'https://api.bybit.com/v5/asset/transfer/query-account-coins-balance'

    def __init__(self, credentials=None):
        self.credentials = credentials or BybitCredentials()

    def unified_balance(self, api_key=None, api_secret=None):
        return self._request_balance(self.endpoint, 'accountType=UNIFIED', api_key, api_secret, 'unified')

    def funding_balance(self, api_key=None, api_secret=None):
        return self._request_balance(self.funding_endpoint, 'accountType=FUND', api_key, api_secret, 'funding')

    def combined_balance(self, api_key=None, api_secret=None):
        unified = self.unified_balance(api_key, api_secret)
        try:
            funding = self.funding_balance(api_key, api_secret)
            unified['funding_balances'] = funding['balances']
            unified['funding_error'] = ''
        except BybitError as exc:
            # Funding is a separate endpoint and must not hide valid Unified data.
            unified['funding_balances'] = []
            unified['funding_error'] = str(exc)
        unified['fetched_at'] = datetime.now(timezone.utc).isoformat()
        return unified

    def _request_balance(self, endpoint, query, api_key, api_secret, kind):
        if api_key is None or api_secret is None:
            saved = self.credentials.get()
            if saved is None:
                raise BybitError('Connect a read-only Bybit API key first.')
            api_key, api_secret = saved
        if not isinstance(api_key, str) or not isinstance(api_secret, str):
            raise BybitError('Invalid Bybit credentials.')

        timestamp = str(time.time_ns() // 1_000_000)
        recv_window = '5000'
        sign_payload = timestamp + api_key + recv_window + query
        signature = hmac.new(api_secret.encode(), sign_payload.encode(), hashlib.sha256).hexdigest()
        request = Request(endpoint + '?' + query, headers={
            'X-BAPI-API-KEY': api_key,
            'X-BAPI-TIMESTAMP': timestamp,
            'X-BAPI-RECV-WINDOW': recv_window,
            'X-BAPI-SIGN': signature,
            'Accept': 'application/json',
        })
        try:
            with urlopen(request, timeout=12) as response:
                payload = json.loads(response.read(2_000_001))
        except HTTPError as exc:
            try:
                error = json.loads(exc.read(16_384))
                code = error.get('retCode')
            except Exception:
                code = None
            exc.close()
            messages = {
                10002: 'Bybit rejected the request timestamp. Check the device clock and retry.',
                10003: 'Bybit rejected the API key. Check the key type, region, and allowlist.',
                10004: 'Bybit rejected the request signature. Confirm this is a system-generated HMAC key.',
                10005: 'Bybit denied this balance request (10005). Enable Read-Only access for Unified Trading and Assets in the API key permissions.',
                10006: 'Bybit rate limit reached. Wait briefly before refreshing.',
                10010: 'Bybit rejected this server IP. Check the API key IP allowlist.',
            }
            message = messages.get(code)
            if message is None and exc.code == 403:
                message = 'Bybit returned HTTP 403. Check the API key IP allowlist and whether this network is restricted.'
            if message is None:
                message = 'Bybit balance request failed (HTTP ' + str(exc.code) + ').'
            raise BybitError(message) from None
        except (URLError, TimeoutError, OSError):
            raise BybitError('Could not reach Bybit. Check the network and try again.') from None
        except (ValueError, UnicodeError):
            raise BybitError('Bybit returned an invalid balance response.') from None

        if not isinstance(payload, dict):
            raise BybitError('Bybit returned an invalid balance response.')
        if payload.get('retCode') != 0:
            code = payload.get('retCode')
            messages = {
                10002: 'Bybit rejected the request timestamp. Check the device clock and retry.',
                10003: 'Bybit rejected the API key. Check the key type, region, and allowlist.',
                10004: 'Bybit rejected the request signature. Confirm this is a system-generated HMAC key.',
                10005: 'Bybit denied this balance request (10005). Enable Read-Only access for Unified Trading and Assets in the API key permissions.',
                10006: 'Bybit rate limit reached. Wait briefly before refreshing.',
                10010: 'Bybit rejected this server IP. Check the API key IP allowlist.',
            }
            raise BybitError(messages.get(code, 'Bybit balance request was rejected (code ' + str(code) + ').'))
        try:
            if kind == 'unified':
                account = payload['result']['list'][0]
                total_equity = Decimal(account['totalEquity'])
                wallet_balance = Decimal(account['totalWalletBalance'])
                coins = account['coin']
            else:
                account = payload['result']
                total_equity = wallet_balance = Decimal(0)
                coins = account['balance']
            if not total_equity.is_finite() or not wallet_balance.is_finite() or not isinstance(coins, list):
                raise InvalidOperation()
        except (KeyError, IndexError, TypeError, InvalidOperation, ValueError):
            raise BybitError('Bybit returned an unsupported account response.') from None

        balances = []
        for item in coins:
            if not isinstance(item, dict):
                raise BybitError('Bybit returned an invalid asset balance.')
            coin = item.get('coin')
            if not isinstance(coin, str) or not re.fullmatch(r'[A-Z0-9]{1,20}', coin):
                raise BybitError('Bybit returned an invalid asset name.')
            try:
                if kind == 'unified':
                    equity = Decimal(item['equity'])
                    value_usd = Decimal(item['usdValue'])
                    wallet = Decimal(item['walletBalance'])
                    locked = Decimal(item['locked'])
                else:
                    wallet = Decimal(item['walletBalance'])
                    equity = wallet
                    value_usd = Decimal(0)
                    locked = Decimal(0)
                if any(not value.is_finite() for value in (equity, value_usd, wallet, locked)):
                    raise InvalidOperation()
            except (KeyError, TypeError, InvalidOperation, ValueError):
                raise BybitError('Bybit returned an invalid asset amount.') from None
            if equity or wallet or locked:
                balances.append({'asset': coin, 'equity': format(equity, 'f'),
                                 'usd_value': format(value_usd, 'f'),
                                 'wallet_balance': format(wallet, 'f'),
                                 'locked': format(locked, 'f')})
        return {'account_type': account.get('accountType', 'FUND' if kind == 'funding' else 'UNIFIED'),
                'total_equity_usd': format(total_equity, 'f'),
                'total_wallet_balance_usd': format(wallet_balance, 'f'),
                'balances': sorted(balances, key=lambda row: row['asset']),
                'fetched_at': datetime.now(timezone.utc).isoformat()}
