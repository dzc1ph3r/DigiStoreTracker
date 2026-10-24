"""Immutable JSON contracts. No executable objects cross the tool boundary."""

from dataclasses import dataclass
import json
import re


class CopilotError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def json_object(text):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError()
            result[key] = value
        return result
    def invalid(_):
        raise ValueError()
    try:
        if not isinstance(text, str) or len(text) > 8192:
            raise ValueError()
        result = json.loads(text, object_pairs_hook=pairs, parse_constant=invalid, parse_float=invalid)
        if not isinstance(result, dict):
            raise ValueError()
        return result
    except (ValueError, TypeError, RecursionError):
        raise CopilotError('invalid_arguments', 'Use a JSON object with unique keys and integer monetary amounts.') from None


def canonical(value, max_bytes=8192):
    def validate(item, depth=0):
        if depth > 8:
            raise ValueError()
        if item is None or type(item) in (bool, int):
            if type(item) is int and abs(item) > 10**18:
                raise ValueError()
        elif isinstance(item, str):
            if len(item) > 2048:
                raise ValueError()
        elif isinstance(item, (tuple, list)):
            if len(item) > 256:
                raise ValueError()
            for child in item:
                validate(child, depth + 1)
        elif isinstance(item, dict):
            if len(item) > 128:
                raise ValueError()
            for key, child in item.items():
                if not isinstance(key, str) or not re.fullmatch(r'[a-z_][a-z0-9_]{0,63}', key):
                    raise ValueError()
                validate(child, depth + 1)
        else:
            raise ValueError()
    try:
        validate(value)
        text = json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'))
        if len(text.encode('utf-8')) > max_bytes:
            raise ValueError()
        return text
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise CopilotError('invalid_payload', 'The tool payload is invalid or exceeds its size limit.') from None


@dataclass(frozen=True, init=False)
class ToolCall:
    id: str
    name: str
    arguments_json: str

    def __init__(self, id, name, arguments):
        if (not isinstance(id, str) or not re.fullmatch(r'[a-zA-Z0-9_.:-]{1,80}', id)
                or not isinstance(name, str) or not re.fullmatch(r'[a-z_]{1,64}', name)
                or not isinstance(arguments, dict)):
            raise CopilotError('invalid_call', 'Invalid tool call identifier, name, or arguments.')
        object.__setattr__(self, 'id', id)
        object.__setattr__(self, 'name', name)
        object.__setattr__(self, 'arguments_json', canonical(arguments))

    @property
    def arguments(self):
        return json.loads(self.arguments_json)


@dataclass(frozen=True)
class ToolResult:
    call_id: str
    name: str
    as_of: str
    data_json: str

    @property
    def data(self):
        return json.loads(self.data_json)

    def to_dict(self):
        return dict(call_id=self.call_id, tool=self.name, as_of=self.as_of, data=self.data)


@dataclass(frozen=True)
class AuditEvent:
    time: str
    tool: str
    outcome: str
    code: str


@dataclass(frozen=True)
class PriceChangeProposal:
    proposal_id: str
    product_id: int
    currency: str
    current_price_minor: int
    current_cost_minor: int
    proposed_price_minor: int
    state_fingerprint: str
    operation_fingerprint: str
    created_at: str
    expires_at: str
    status: str = 'pending_review'

    def to_dict(self):
        from dataclasses import asdict
        return dict(proposal_type='product_price_change', executable=False, **asdict(self))


@dataclass(frozen=True)
class SaleProposal:
    proposal_id: str
    product_id: int
    product_name: str
    account_id: int
    currency: str
    quantity: int
    stock_at_preview: int
    unit_price_minor: int
    fee_minor: int
    total_minor: int
    cogs_minor: int
    recorded_margin_minor: int
    account_balance_minor: int
    projected_account_balance_minor: int
    note: str
    state_fingerprint: str
    operation_fingerprint: str
    created_at: str
    expires_at: str
    status: str = 'pending_review'

    def to_dict(self):
        from dataclasses import asdict
        return dict(proposal_type='record_sale', executable=False, **asdict(self))


@dataclass(frozen=True)
class ExpenseProposal:
    proposal_id: str
    account_id: int
    currency: str
    amount_minor: int
    account_balance_minor: int
    projected_account_balance_minor: int
    description: str
    state_fingerprint: str
    operation_fingerprint: str
    created_at: str
    expires_at: str
    status: str = 'pending_review'

    def to_dict(self):
        from dataclasses import asdict
        return dict(proposal_type='record_expense', executable=False, **asdict(self))


@dataclass(frozen=True)
class ProductProposal:
    proposal_id: str
    action: str
    product_id: int | None
    name: str
    category: str
    currency: str
    price_minor: int
    cost_minor: int
    stock: int
    information: str
    purchase_instructions: str
    state_fingerprint: str
    operation_fingerprint: str
    created_at: str
    expires_at: str
    status: str = 'pending_review'

    def to_dict(self):
        from dataclasses import asdict
        return dict(proposal_type='inventory_product_' + self.action, executable=False, **asdict(self))
