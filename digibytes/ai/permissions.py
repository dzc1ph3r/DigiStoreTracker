"""Application-owned policy. Models cannot change it through tool arguments."""

from dataclasses import dataclass
from enum import Enum

from .schemas import CopilotError


class Permission(str, Enum):
    READ_LOCAL = 'read_local'
    READ_NETWORK = 'read_network'
    PREPARE_ACTION = 'prepare_action'
    EXECUTE_APPROVED = 'execute_approved'


class ProviderMode(str, Enum):
    LOCAL_ONLY = 'local_only'
    CLOUD_ONLY = 'cloud_only'
    AUTOMATIC = 'automatic'


@dataclass(frozen=True)
class Policy:
    mode: ProviderMode = ProviderMode.LOCAL_ONLY
    cloud_sharing_enabled: bool = False
    allow_balances: bool = False
    allow_labels: bool = False
    allow_drafts: bool = False
    allow_supplier: bool = False

    def __post_init__(self):
        if not isinstance(self.mode, ProviderMode) or any(type(value) is not bool for value in (
                self.cloud_sharing_enabled, self.allow_balances, self.allow_labels, self.allow_drafts, self.allow_supplier)):
            raise CopilotError('invalid_policy', 'Policy must be configured by the application using typed values.')

    def require(self, permission):
        if permission == Permission.READ_LOCAL:
            return
        if permission == Permission.PREPARE_ACTION and self.allow_drafts:
            return
        if permission == Permission.READ_NETWORK and self.allow_supplier:
            return
        raise CopilotError('permission_denied', 'This operation is not permitted by the Copilot policy.')
