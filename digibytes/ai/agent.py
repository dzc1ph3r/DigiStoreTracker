"""Allowlisted analytical/draft tools with optional injected read-only supplier access."""

from collections import deque
import threading

from .analytics import Analytics, now_utc, utc_now
from .permissions import Permission, Policy
from .proposals import ProposalBook
from .reader import LedgerReader
from .registry import TOOLS, lookup
from .schemas import AuditEvent, CopilotError, ToolCall, ToolResult, canonical


class Copilot:
    def __init__(self, database, *, policy=None, clock=utc_now, supplier=None, prospect_search=None):
        if policy is not None and not isinstance(policy, Policy):
            raise CopilotError('invalid_policy', 'Use an application-owned Policy object.')
        if not callable(clock):
            raise CopilotError('invalid_clock', 'Copilot requires an application clock.')
        self.policy = policy or Policy()
        self.clock = clock
        self.supplier = supplier
        self.prospect_search = prospect_search
        self.reader = LedgerReader(database)
        self.analytics = Analytics(self.reader, self.policy, clock)
        self.proposals = ProposalBook(self.reader, self.policy, clock)
        self._audit = deque(maxlen=200)
        self._lock = threading.Lock()

    @property
    def audit(self):
        return tuple(self._audit)

    def tool_schemas(self):
        return tuple(tool.json_schema() for tool in TOOLS
                     if (tool.permission == Permission.READ_LOCAL
                         or (tool.permission == Permission.PREPARE_ACTION and self.policy.allow_drafts)
                         or (tool.permission == Permission.READ_NETWORK and self.policy.allow_supplier
                             and ((tool.handler == 'search_customer_prospects' and self.prospect_search is not None)
                                  or (tool.handler != 'search_customer_prospects' and self.supplier is not None))))
                     and (tool.name != 'get_account_balances' or self.policy.allow_balances))

    def call(self, request):
        if not isinstance(request, ToolCall):
            raise CopilotError('invalid_call', 'Use a typed ToolCall for Copilot requests.')
        # One operation at a time; each request remains schema-validated and bounded.
        if not self._lock.acquire(blocking=False):
            raise CopilotError('busy', 'A Copilot analysis is already running.')
        try:
            now = now_utc(self.clock).isoformat()
            try:
                definition = lookup(request.name)
                self.policy.require(definition.permission)
                args = definition.validate(request.arguments)
                target = ((self.prospect_search if definition.handler == 'search_customer_prospects' else self.supplier)
                          if definition.permission == Permission.READ_NETWORK else
                          self.proposals if definition.permission == Permission.PREPARE_ACTION else self.analytics)
                if target is None:
                    raise CopilotError('supplier_unavailable', 'Supplier tools are not configured for this session.')
                payload = getattr(target, definition.handler)(args)
                result = ToolResult(request.id, request.name, now, canonical(payload, max_bytes=65_536))
            except CopilotError as exc:
                name = 'unknown_tool' if exc.code == 'unknown_tool' else request.name
                self._audit.append(AuditEvent(now, name, 'denied_or_failed', exc.code))
                raise
            except Exception:
                self._audit.append(AuditEvent(now, request.name, 'failed', 'internal_error'))
                raise CopilotError('internal_error', 'Copilot could not complete the analysis. No business changes were executed.') from None
            self._audit.append(AuditEvent(now, request.name, 'completed', 'ok'))
            return result
        finally:
            self._lock.release()
