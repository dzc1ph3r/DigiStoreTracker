"""Authenticated client for the DigiBytes hosted payment service."""

import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen


class PaymentServiceError(ValueError):
    pass


class PaymentServiceCredentials:
    service = 'DigiBytes.Payments'
    account = 'payment-api-token'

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
        raise PaymentServiceError('Unlock a supported system credential store before connecting payment automation.')

    def get(self):
        try:
            return self._backend().get_password(self.service, self.account)
        except PaymentServiceError:
            raise
        except Exception:
            raise PaymentServiceError('Could not read the payment API token from the system credential store.') from None

    def set(self, value):
        token = value.strip()
        if len(token) < 32 or len(token) > 4096 or any(c.isspace() for c in token):
            raise PaymentServiceError('Enter the complete payment API token.')
        try:
            self._backend().set_password(self.service, self.account, token)
        except Exception:
            raise PaymentServiceError('Could not save the payment API token to the system credential store.') from None

    def delete(self):
        if self.get() is None:
            return
        try:
            self._backend().delete_password(self.service, self.account)
        except Exception:
            raise PaymentServiceError('Could not remove the payment API token from the system credential store.') from None


class PaymentServiceClient:
    def __init__(self, base_url, credentials=None):
        parsed = urlsplit(base_url.strip())
        if (parsed.scheme != 'https' or not parsed.netloc or parsed.username or parsed.password
                or parsed.query or parsed.fragment):
            raise PaymentServiceError('Payment service URL must be an HTTPS address without credentials or query parameters.')
        self.base_url = urlunsplit(('https', parsed.netloc, parsed.path.rstrip('/'), '', ''))
        self.credentials = credentials or PaymentServiceCredentials()

    def _request(self, method, path, body=None):
        token = self.credentials.get()
        if not token:
            raise PaymentServiceError('Connect the DigiBytes payment service first.')
        raw = json.dumps(body, separators=(',', ':')).encode() if body is not None else None
        request = Request(self.base_url + path, data=raw, method=method,
                          headers={'Authorization': 'Bearer ' + token,
                                   'Content-Type': 'application/json'})
        try:
            with urlopen(request, timeout=20) as response:
                result = json.loads(response.read(1_000_001))
        except HTTPError as exc:
            try:
                result = json.loads(exc.read(16_384))
                message = result.get('detail', 'Payment service request failed.')
            except Exception:
                message = 'Payment service request failed (HTTP ' + str(exc.code) + ').'
            raise PaymentServiceError(str(message)[:500]) from None
        except (URLError, TimeoutError, ValueError):
            raise PaymentServiceError('Could not reach the DigiBytes payment service.') from None
        if not isinstance(result, dict):
            raise PaymentServiceError('Payment service returned an invalid response.')
        return result

    def create(self, *, local_order_id, supplier_order_id, product_name, quantity,
               amount_minor, cost_minor, provider='redotpay'):
        return self._request('POST', '/v1/payment-intents', dict(
            local_order_id=local_order_id, supplier_order_id=supplier_order_id,
            product_name=product_name, quantity=quantity, amount_minor=amount_minor,
            cost_minor=cost_minor, provider=provider))

    def status(self, intent_id):
        if not isinstance(intent_id, str) or len(intent_id) > 64 or not intent_id:
            raise PaymentServiceError('Invalid payment request identity.')
        return self._request('GET', '/v1/payment-intents/' + intent_id)
