"""Fixed tool catalogue and strict argument validation; no dynamic registration."""

from dataclasses import dataclass
from datetime import date
import json
import re

from .analytics import MAX_PRICE_MINOR
from .permissions import Permission
from .schemas import CopilotError


@dataclass(frozen=True)
class Field:
    kind: str
    required: bool = False
    default: object = None
    minimum: int = 0
    maximum: int = 1_000_000


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    permission: Permission
    fields: tuple[tuple[str, Field], ...]
    handler: str

    def validate(self, arguments):
        fields = dict(self.fields)
        if not isinstance(arguments, dict) or arguments.keys() - fields.keys():
            raise CopilotError('invalid_arguments', 'Unknown arguments are not accepted by this tool.')
        result = {}
        for name, field in self.fields:
            if name not in arguments:
                if field.required:
                    raise CopilotError('invalid_arguments', 'A required tool argument is missing.')
                if field.default is not None:
                    result[name] = field.default
                continue
            value = arguments[name]
            valid = False
            if field.kind == 'integer':
                valid = type(value) is int and field.minimum <= value <= field.maximum
            elif field.kind == 'boolean':
                valid = type(value) is bool
            elif field.kind == 'currency':
                valid = isinstance(value, str) and value in ('USD', 'DZD')
            elif field.kind == 'date':
                if isinstance(value, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
                    try:
                        date.fromisoformat(value)
                        valid = True
                    except ValueError:
                        pass
            elif field.kind == 'text':
                valid = isinstance(value, str) and field.minimum <= len(value) <= field.maximum and all(c.isprintable() for c in value)
            if not valid:
                raise CopilotError('invalid_arguments', 'A tool argument has an unsupported type or value.')
            result[name] = value
        return result

    def json_schema(self):
        properties = {}
        for name, field in self.fields:
            item = {'type': 'string' if field.kind in ('currency', 'date', 'text') else field.kind}
            if field.kind == 'text':
                item.update(minLength=field.minimum, maxLength=field.maximum)
            if field.kind == 'currency':
                item['enum'] = ['USD', 'DZD']
            elif field.kind == 'date':
                item.update(format='date', pattern=r'^\d{4}-\d{2}-\d{2}$')
            elif field.kind == 'integer':
                item.update(minimum=field.minimum, maximum=field.maximum)
            if field.default is not None:
                item['default'] = field.default
            properties[name] = item
        return json.dumps(dict(name=self.name, description=self.description,
            permission=self.permission.value, input_schema=dict(type='object', additionalProperties=False,
                properties=properties, required=[name for name, field in self.fields if field.required])), sort_keys=True)


CURRENCY = ('currency', Field('currency', required=True))
PERIOD = (('start_date', Field('date')), ('end_date', Field('date')))
TOOLS = (
    ToolDefinition('search_supplier_catalog', 'Read one QuickDigi catalogue page (20 offers). Query filters this page only; follow next_after for more. No purchase.',
        Permission.READ_NETWORK, (('query', Field('text', default='', maximum=120)),
            ('after', Field('integer', default=0, maximum=2_147_483_647))), 'search_supplier_catalog'),
    ToolDefinition('prepare_supplier_purchase', 'Read a fresh QuickDigi quote and prepare a non-executable purchase preview. Margin must be at least $4 per unit. When omitted, use the product-specific saved margin or the greater of $4 and the price-tiered markup: 40% below $5, 30% from $5 to under $20, 25% from $20 to under $50, 20% from $50 to under $100, 15% at $100 or more. Never places an order.',
        Permission.READ_NETWORK, (('supplier_product_id', Field('text', required=True, minimum=1, maximum=200)),
            ('quantity', Field('integer', required=True, minimum=1, maximum=100)),
            ('margin_per_unit_minor', Field('integer', minimum=400, maximum=100_000_000))), 'prepare_supplier_purchase'),
    ToolDefinition('prepare_supplier_margin_change', 'Read the supplier product and prepare a product-specific USD margin draft. The draft cannot save until the user confirms it in DigiBytes.',
        Permission.READ_NETWORK, (('supplier_product_id', Field('text', required=True, minimum=1, maximum=200)),
            ('proposed_margin_minor', Field('integer', required=True, minimum=400, maximum=100_000_000_000))), 'prepare_supplier_margin_change'),
    ToolDefinition('get_business_summary', 'Deterministic recorded revenue, costs, fees, expenses, profit and spending for one currency and UTC period.',
        Permission.READ_LOCAL, (CURRENCY, *PERIOD), 'business_summary'),
    ToolDefinition('get_inventory_status', 'Stock, recorded demand, weak margins and conservative reorder suggestions. No supplier lookup.',
        Permission.READ_LOCAL, (CURRENCY, ('lookback_days', Field('integer', default=30, minimum=1, maximum=365)),
            ('coverage_days', Field('integer', default=7, minimum=1, maximum=90)),
            ('weak_margin_bps', Field('integer', default=1500, maximum=10_000)),
            ('low_stock_only', Field('boolean', default=False)),
            ('limit', Field('integer', default=50, minimum=1, maximum=200))), 'inventory_status'),
    ToolDefinition('get_product_performance', 'Sales contributions using historical costs and sale fees, excluding unallocated expenses.',
        Permission.READ_LOCAL, (CURRENCY, *PERIOD, ('product_id', Field('integer', minimum=1)),
            ('limit', Field('integer', default=50, minimum=1, maximum=100))), 'product_performance'),
    ToolDefinition('get_account_balances', 'Manually tracked active balances, requiring separate application permission.',
        Permission.READ_LOCAL, (CURRENCY,), 'account_balances'),
    ToolDefinition('get_exchange_rate', 'Cached USDT/DZD reference and freshness; no network request or currency conversion.',
        Permission.READ_LOCAL, (), 'exchange_rate'),
    ToolDefinition('prepare_price_change', 'Create an expiring price-change preview. The model cannot approve or apply it.',
        Permission.PREPARE_ACTION, (CURRENCY, ('product_id', Field('integer', required=True, minimum=1)),
            ('proposed_price_minor', Field('integer', required=True, maximum=MAX_PRICE_MINOR))), 'prepare_price_change'),
    ToolDefinition('prepare_sale', 'Prepare an exact inventory sale for approval. Requires product, active same-currency account, quantity, unit price in minor units, and optional fee/note. Never records the sale before user approval.',
        Permission.PREPARE_ACTION, (('product_id', Field('integer', required=True, minimum=1)),
            ('account_id', Field('integer', required=True, minimum=1)),
            ('quantity', Field('integer', required=True, minimum=1, maximum=1000000)),
            ('unit_price_minor', Field('integer', required=True, maximum=MAX_PRICE_MINOR)),
            ('fee_minor', Field('integer', default=0, maximum=MAX_PRICE_MINOR)),
            ('note', Field('text', default='', maximum=240))), 'prepare_sale'),
    ToolDefinition('prepare_expense', 'Prepare a draft to record an already incurred expense. Requires an active account, positive amount in minor units, and description. It only changes DigiBytes ledger/balance after explicit user approval; it does not send money.',
        Permission.PREPARE_ACTION, (('account_id', Field('integer', required=True, minimum=1)),
            ('amount_minor', Field('integer', required=True, minimum=1, maximum=MAX_PRICE_MINOR)),
            ('description', Field('text', required=True, minimum=1, maximum=240))), 'prepare_expense'),
    ToolDefinition('prepare_product_create', 'Prepare a new inventory product for exact user approval. Money values are integer minor units. The user must provide name, category, currency, unit price, and unit cost; opening stock defaults to zero. No record is added until approval.',
        Permission.PREPARE_ACTION, (('name', Field('text', required=True, minimum=1, maximum=200)),
            ('category', Field('text', required=True, minimum=1, maximum=120)), CURRENCY,
            ('price_minor', Field('integer', required=True, maximum=MAX_PRICE_MINOR)),
            ('cost_minor', Field('integer', required=True, maximum=MAX_PRICE_MINOR)),
            ('stock', Field('integer', default=0, maximum=1_000_000)),
            ('information', Field('text', default='', maximum=1800)),
            ('purchase_instructions', Field('text', default='', maximum=1800))), 'prepare_product_create'),
    ToolDefinition('prepare_product_update', 'Prepare changes to an existing product name, category, price, cost, description, and purchase instructions. Omitted fields stay unchanged. Currency and stock are not editable through this action. No record changes until approval.',
        Permission.PREPARE_ACTION, (('product_id', Field('integer', required=True, minimum=1)),
            ('name', Field('text', maximum=200)), ('category', Field('text', maximum=120)),
            ('proposed_price_minor', Field('integer', maximum=MAX_PRICE_MINOR)),
            ('proposed_cost_minor', Field('integer', maximum=MAX_PRICE_MINOR)),
            ('information', Field('text', maximum=1800)),
            ('purchase_instructions', Field('text', maximum=1800))), 'prepare_product_update'),
    ToolDefinition('prepare_product_delete', 'Prepare permanent removal of a product for exact user approval. Products with any transaction history cannot be deleted to preserve accounting records. No deletion occurs until approval.',
        Permission.PREPARE_ACTION, (('product_id', Field('integer', required=True, minimum=1)),), 'prepare_product_delete'),
    ToolDefinition('search_customer_prospects', 'Search public web results for potential business or organization customers. Ask for the product/service and target market when unclear. Return a few cited organization-level leads only; do not scrape personal contact information or contact anyone.',
        Permission.READ_NETWORK, (('query', Field('text', required=True, minimum=3, maximum=240)),
            ('limit', Field('integer', default=5, minimum=1, maximum=10))), 'search_customer_prospects'),
)


def lookup(name):
    definition = next((tool for tool in TOOLS if tool.name == name), None)
    if definition is None:
        raise CopilotError('unknown_tool', 'This tool is not available to the Copilot.')
    return definition
