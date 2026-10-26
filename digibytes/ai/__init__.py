"""Optional, offline Copilot foundation. Importing it starts no services."""

from .agent import Copilot
from .permissions import Policy, ProviderMode
from .schemas import CopilotError, ToolCall

__all__ = ['Copilot', 'CopilotError', 'Policy', 'ProviderMode', 'ToolCall']
