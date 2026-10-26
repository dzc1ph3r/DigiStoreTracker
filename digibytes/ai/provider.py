"""Provider-neutral conversation contracts and explicit privacy-aware routing."""

from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from .permissions import Policy, ProviderMode
from .schemas import CopilotError, ToolCall


class Locality(str, Enum):
    LOCAL = 'local'
    CLOUD = 'cloud'


@dataclass(frozen=True)
class ProviderSpec:
    id: str
    locality: Locality
    tool_calling_verified: bool = False

    def __post_init__(self):
        if (not isinstance(self.id, str) or not self.id or len(self.id) > 80
                or not isinstance(self.locality, Locality) or type(self.tool_calling_verified) is not bool):
            raise CopilotError('invalid_provider', 'Invalid provider configuration.')


@dataclass(frozen=True)
class Message:
    role: str
    content: str
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str = ''
    tool_name: str = ''

    def __post_init__(self):
        if self.role not in ('system', 'user', 'assistant', 'tool') or not isinstance(self.content, str) or len(self.content) > 16_000:
            raise CopilotError('invalid_message', 'Invalid role or oversized conversation message.')
        if (not isinstance(self.tool_calls, (tuple, list)) or len(self.tool_calls) > 8
                or any(not isinstance(call, ToolCall) for call in self.tool_calls)
                or (self.tool_calls and self.role != 'assistant')):
            raise CopilotError('invalid_message', 'Invalid assistant tool-call envelope.')
        if self.role == 'tool':
            ToolCall(self.tool_call_id, self.tool_name, {})
        elif self.tool_call_id or self.tool_name:
            raise CopilotError('invalid_message', 'Only tool results can carry tool-call references.')
        object.__setattr__(self, 'tool_calls', tuple(self.tool_calls))


@dataclass(frozen=True)
class ModelResponse:
    text: str = ''
    tool_calls: tuple[ToolCall, ...] = ()

    def __post_init__(self):
        if (not isinstance(self.text, str) or len(self.text) > 16_000
                or not isinstance(self.tool_calls, (tuple, list)) or len(self.tool_calls) > 8
                or any(not isinstance(call, ToolCall) for call in self.tool_calls)):
            raise CopilotError('invalid_response', 'The provider response exceeds the supported contract.')
        object.__setattr__(self, 'tool_calls', tuple(self.tool_calls))


class ModelProvider(Protocol):
    spec: ProviderSpec

    async def verify(self) -> ProviderSpec:
        """Run a non-business-data protocol probe before advertising capability."""
        ...

    async def generate(self, messages: tuple[Message, ...], tool_schemas: tuple[str, ...]) -> ModelResponse:
        """Adapters accept minimized context and normalized tool schemas."""
        ...


def select_provider(available: tuple[ProviderSpec, ...], policy: Policy, *, conversation_cloud_consent=False):
    """Only select an already configured provider. Never probe endpoints here.

    This is a routing contract for phase 2, not an assertion of model capability.
    Hosts must verify tool calling before setting tool_calling_verified.
    """
    if type(conversation_cloud_consent) is not bool:
        raise CopilotError('invalid_policy', 'Conversation cloud consent must be an explicit boolean.')
    local = [p for p in available if p.locality == Locality.LOCAL and p.tool_calling_verified]
    cloud = [p for p in available if p.locality == Locality.CLOUD and p.tool_calling_verified]
    if policy.mode != ProviderMode.CLOUD_ONLY and local:
        return local[0]
    if policy.mode == ProviderMode.LOCAL_ONLY:
        raise CopilotError('provider_unavailable', 'No verified local provider is available. Cloud fallback is disabled.')
    if not policy.cloud_sharing_enabled or not conversation_cloud_consent:
        raise CopilotError('cloud_consent_required', 'Cloud routing requires enabled sharing and consent for this conversation.')
    if cloud:
        return cloud[0]
    raise CopilotError('provider_unavailable', 'No verified provider is available for the selected mode.')
