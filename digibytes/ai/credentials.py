"""Desktop cloud BYOK storage, isolated from supplier and OAuth credentials."""

import hashlib

from .providers.chat import valid_key
from .providers.transport import endpoint_url
from .schemas import CopilotError


class CloudKeyStore:
    service = 'DigiBytes.AI'

    def __init__(self, endpoint):
        normalized = endpoint_url(endpoint, local=False)
        self.account = 'cloud-' + hashlib.sha256(normalized.encode('utf-8')).hexdigest()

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
        raise CopilotError('credential_store_unavailable', 'Unlock a supported system credential store. Plaintext key storage is disabled.')

    def _call(self, name, *args):
        try:
            return getattr(self._backend(), name)(self.service, self.account, *args)
        except CopilotError:
            raise
        except Exception:
            raise CopilotError('credential_store_unavailable', 'Could not access the cloud key in the system credential store.') from None

    def get(self):
        return self._call('get_password')

    def set(self, value):
        self._call('set_password', valid_key(value))

    def delete(self):
        if self.get() is not None:
            self._call('delete_password')
