"""Minimized model context. Ledger notes and private files have no route here."""

from dataclasses import dataclass
import re

from .permissions import Policy
from .provider import Locality
from .schemas import CopilotError, ToolResult, canonical


@dataclass(frozen=True)
class CloudConsent:
    conversation: bool = False
    balances: bool = False
    drafts: bool = False
    supplier: bool = False
    labels: bool = False

    def __post_init__(self):
        if any(type(value) is not bool for value in (
                self.conversation, self.balances, self.drafts, self.supplier, self.labels)):
            raise CopilotError('invalid_policy', 'Cloud permissions must be explicit boolean values.')


SECRET_PATTERNS = (
    r'qd_rk_[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+',
    r'\bsk-[A-Za-z0-9_-]{8,}', r'GOCSPX-[A-Za-z0-9_-]+',
    r'\bgh[pousr]_[A-Za-z0-9_]+', r'\bgithub_pat_[A-Za-z0-9_]+',
    r'(?i)\bBearer\s+[^\s,;}]+',
    r'(?i)\b(?:password|api[_ -]?key|access[_ -]?token|refresh[_ -]?token|secret|SAPISID|SID|HSID|APISID|__Secure-[\w-]+)\s*[:=]\s*(?:["\'][^"\']+["\']|[^\s,;}]+)',
    r'[A-Za-z0-9_.+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}',
    r'0x[0-9a-fA-F]{40}\b',
    r'\d+-[a-z0-9]+\.apps\.googleusercontent\.com',
)


def redact_text(text, secrets=()):
    for secret in secrets:
        if secret:
            text = text.replace(secret, '[REDACTED]')
    for pattern in SECRET_PATTERNS:
        text = re.sub(pattern, '[REDACTED]', text)
    return text


def redact_value(value, secrets=()):
    if isinstance(value, str):
        return redact_text(value, secrets)
    if isinstance(value, dict):
        return {key: redact_value(child, secrets) for key, child in value.items()}
    if isinstance(value, (tuple, list)):
        return [redact_value(child, secrets) for child in value]
    return value


AGGREGATE_TOOLS = frozenset(('get_business_summary', 'get_inventory_status', 'get_product_performance', 'get_exchange_rate'))


def permitted_tools(policy, locality, consent):
    names = set(AGGREGATE_TOOLS)
    if policy.allow_balances and (locality == Locality.LOCAL or consent.balances):
        names.add('get_account_balances')
    if policy.allow_drafts and (locality == Locality.LOCAL or consent.drafts):
        names.update(('prepare_price_change', 'prepare_sale', 'prepare_expense', 'prepare_product_create',
                      'prepare_product_update', 'prepare_product_delete'))
    if policy.allow_supplier and (locality == Locality.LOCAL or consent.supplier):
        names.update(('search_supplier_catalog', 'prepare_supplier_purchase', 'prepare_supplier_margin_change',
                      'search_customer_prospects'))
    return frozenset(names)


def _pick(data, fields):
    return {key: data[key] for key in fields if key in data}


def model_tool_result(result: ToolResult, policy: Policy, locality: Locality, consent: CloudConsent):
    """Explicit projections keep future additions to ledger output private by default."""
    if locality == Locality.CLOUD and (not policy.cloud_sharing_enabled or not consent.conversation):
        raise CopilotError('sharing_denied', 'Cloud context requires enabled sharing and conversation consent.')
    if result.name not in permitted_tools(policy, locality, consent):
        raise CopilotError('sharing_denied', 'Sharing this category of business data is not permitted.')
    data = result.data
    if result.name == 'search_customer_prospects':
        projected = dict(query=data.get('query', ''), source=data.get('source', ''),
            notes=data.get('notes', []), result_count=data.get('result_count', 0),
            results=[_pick(row, ('title', 'url', 'summary')) for row in data.get('results', [])[:10]])
        return canonical(redact_value(dict(ok=True, source_tool=result.name, as_of=result.as_of,
            data=projected)), max_bytes=12_000)
    if result.name in ('search_supplier_catalog', 'prepare_supplier_purchase', 'prepare_supplier_margin_change'):
        fields = ('supplier_currency', 'retail_currency', 'usd_tracking_proxy', 'quantity',
                  'supplier_product_id', 'name', 'unit_cost_minor', 'total_cost_minor', 'retail_price_minor',
                  'margin_per_unit_minor', 'expected_margin_minor', 'created_at', 'expires_at',
                  'next_after', 'page_only', 'truncated', 'executable', 'current_margin_minor',
                  'current_margin_saved', 'proposed_margin_minor', 'suggested_margin_minor',
                  'suggested_retail_price_minor', 'proposal_type')
        projected = _pick(data, fields)
        if 'products' in data:
            projected['products'] = [_pick(item, ('supplier_product_id', 'name', 'unit_cost_minor',
                'suggested_margin_minor', 'suggested_retail_price_minor', 'markup_bps',
                'available', 'stock', 'minimum_quantity', 'maximum_quantity')) for item in data['products'][:5]]
            projected['model_context_truncated'] = len(data['products']) > 5
        return canonical(redact_value(dict(ok=True, source_tool=result.name, as_of=result.as_of, data=projected)), max_bytes=12_000)
    projected = _pick(data, ('currency', 'coverage_days', 'lookback_days', 'available', 'stale', 'reference_pair',
        'usd_tracking_proxy', 'rate', 'updated_at', 'fetched_at', 'source', 'truncated', 'total_balance_minor'))
    if 'period' in data:
        projected['period'] = _pick(data['period'], ('start_date', 'end_date', 'timezone', 'end_exclusive'))
    if 'metrics' in data:
        projected['metrics'] = _pick(data['metrics'], ('revenue_minor', 'expenses_minor', 'fees_minor', 'profit_minor', 'spent_minor', 'cogs_minor', 'units'))
    if 'summary' in data:
        projected['summary'] = _pick(data['summary'], ('total_products', 'low_stock_products', 'products_without_sales'))
    if 'products' in data:
        fields = ('product_id', 'stock', 'low_stock_threshold', 'low_stock', 'unit_price_minor', 'unit_cost_minor',
            'expected_unit_margin_minor', 'gross_margin_bps', 'weak_margin', 'sold_units', 'no_recorded_sales',
            'suggested_reorder_units', 'reorder_capped', 'revenue_minor', 'historical_cost_minor', 'sale_fees_minor',
            'contribution_after_sale_fees_minor', 'matched_sales')
        if policy.allow_labels and (locality == Locality.LOCAL or consent.labels):
            fields += ('name', 'category')
        projected['products'] = [_pick(row, fields) for row in data['products'][:10]]
        projected['model_context_truncated'] = len(data['products']) > 10 or bool(data.get('truncated'))
    if result.name == 'get_account_balances':
        fields = ('account_id', 'currency', 'balance_minor') + (('name',) if policy.allow_labels and (locality == Locality.LOCAL or consent.labels) else ())
        projected['accounts'] = [_pick(row, fields) for row in data['accounts'][:20]]
        projected['model_context_truncated'] = len(data['accounts']) > 20
    if result.name == 'prepare_price_change':
        projected.update(_pick(data, ('proposal_type', 'product_id', 'currency', 'current_price_minor', 'current_cost_minor', 'proposed_price_minor', 'status', 'executable')))
    if result.name == 'prepare_sale':
        projected.update(_pick(data, ('proposal_type', 'proposal_id', 'product_id', 'product_name', 'account_id', 'currency',
            'quantity', 'stock_at_preview', 'unit_price_minor', 'fee_minor', 'total_minor', 'cogs_minor',
            'recorded_margin_minor', 'account_balance_minor', 'projected_account_balance_minor', 'expires_at', 'status', 'executable')))
    if result.name == 'prepare_expense':
        projected.update(_pick(data, ('proposal_type', 'proposal_id', 'account_id', 'currency', 'amount_minor',
            'account_balance_minor', 'projected_account_balance_minor', 'description', 'expires_at', 'status', 'executable')))
    if result.name in ('prepare_product_create', 'prepare_product_update', 'prepare_product_delete'):
        projected.update(_pick(data, ('proposal_type', 'proposal_id', 'action', 'product_id', 'name', 'category',
            'currency', 'price_minor', 'cost_minor', 'stock', 'information', 'purchase_instructions',
            'expires_at', 'status', 'executable')))
    if 'evidence' in data:
        projected['evidence'] = _pick(data['evidence'], ('matched_transactions', 'active_only', 'setting'))
        projected['evidence']['tables'] = [name for name in data['evidence'].get('tables', [])
                                          if name in ('products', 'transactions', 'accounts', 'settings')]
    # Explanations are application-owned constants, never product descriptions.
    if 'calculations' in data:
        projected['calculations'] = _pick(data['calculations'], ('profit', 'spent', 'reorder', 'gross_margin_bps', 'contribution'))
    payload = dict(ok=True, source_tool=result.name, as_of=result.as_of, data=projected)
    return canonical(redact_value(payload), max_bytes=12_000)
