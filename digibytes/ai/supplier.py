"""Bounded read-only QuickDigi tools and immutable, session-owned purchase previews."""

from dataclasses import dataclass, asdict
from datetime import datetime, timedelta
import uuid
from urllib.parse import quote

from .analytics import now_utc, utc_now
from .schemas import CopilotError, canonical
from ..quickdigi import SupplierError
from ..supplier_trading import product, cents, purchase_body, recommended_margin_minor, MIN_MARGIN_MINOR


@dataclass(frozen=True)
class SupplierPreview:
    proposal_id: str
    supplier_product_id: str
    name: str
    quantity: int
    unit_cost_minor: int
    total_cost_minor: int
    retail_price_minor: int
    margin_per_unit_minor: int
    expected_margin_minor: int
    price_fingerprint: str
    created_at: str
    expires_at: str

    def to_dict(self):
        return dict(proposal_type='supplier_purchase', **asdict(self), supplier_currency='USDT',
                    retail_currency='USD', usd_tracking_proxy=True, executable=False,
                    notes=['Expected margin is before fees and is not received profit. USDT uses a 1:1 USD tracking estimate.'])


@dataclass(frozen=True)
class SupplierMarginProposal:
    proposal_id: str
    supplier_product_id: str
    name: str
    current_margin_minor: int
    current_margin_saved: bool
    proposed_margin_minor: int
    created_at: str
    expires_at: str

    def to_dict(self):
        return dict(proposal_type='supplier_margin_change', executable=False, **asdict(self),
                    currency='USD', notes=['Applies to the saved resale margin for future supplier orders; does not change existing orders or recorded profit.'])


class SupplierTools:
    def __init__(self, client, credentials, *, journal=None, clock=utc_now):
        self._client, self._credentials, self.clock = client, credentials, clock
        self._journal = journal
        self._previews = {}
        self._margin_proposals = {}
        self._reads = 0

    def _get(self, path):
        if self._reads >= 12:
            raise CopilotError('supplier_limit', 'Supplier read limit reached. Start a new conversation.')
        self._reads += 1
        try:
            key = self._credentials.get()
            if not key:
                raise SupplierError('No saved key.')
            # Only fixed GET routes. This class exposes no purchase/deposit method.
            value = self._client.request(key, 'GET', path)
            from .context import redact_value
            return redact_value(value, (key,))
        except SupplierError:
            raise CopilotError('supplier_read_failed', 'Supplier lookup failed. Check the saved QuickDigi connection from Inventory.') from None

    @staticmethod
    def _product(value):
        try:
            return product(value)
        except SupplierError:
            raise CopilotError('supplier_response_invalid', 'The supplier returned an unsupported product.') from None

    def search_supplier_catalog(self, args):
        data = self._get(f"/products?limit=20&after={args['after']}")
        items, cursor = data.get('items'), data.get('next_after')
        if (not isinstance(items, list) or len(items) > 20
                or (cursor is not None and (type(cursor) is not int or cursor <= args['after']))):
            raise CopilotError('supplier_response_invalid', 'The supplier returned invalid catalogue pagination.')
        selected = []
        for value in items:
            item = self._product(value)
            if args['query'].casefold() in item['name'].casefold():
                cost = cents(item['unit_price_usdt'])
                saved = self._journal.saved_margin(item['id']) if self._journal is not None else None
                margin = saved if saved is not None else recommended_margin_minor(cost)
                selected.append(dict(supplier_product_id=item['id'], name=item['name'][:160],
                    unit_cost_minor=cost, suggested_margin_minor=margin,
                    suggested_retail_price_minor=cost + margin,
                    markup_bps=((margin * 10_000 + cost // 2) // cost) if cost else None,
                    available=item['available'],
                    stock=item.get('stock'), minimum_quantity=item['quantity_limits']['minimum'],
                    maximum_quantity=item['quantity_limits']['maximum']))
        return dict(supplier_currency='USDT', products=selected, next_after=cursor,
                    page_only=True, truncated=cursor is not None,
                    evidence=dict(source='QuickDigi GET /products'),
                    notes=['Search filters only this catalogue page by name. Follow next_after for further pages; no match on one page is not proof of absence.'])

    def prepare_supplier_purchase(self, args):
        if len(self._previews) >= 50:
            raise CopilotError('supplier_limit', 'Supplier preview limit reached. Start a new conversation.')
        item = self._product(self._get('/products/' + quote(args['supplier_product_id'], safe='')))
        if item['id'] != args['supplier_product_id']:
            raise CopilotError('supplier_response_invalid', 'Supplier product identity mismatch.')
        try:
            purchase_body(item, args['quantity'])
        except SupplierError:
            raise CopilotError('supplier_purchase_limits', 'The quantity, availability, or total is outside the existing supplier workflow limits (total must be below 15 USDT).') from None
        cost, count = cents(item['unit_price_usdt']), args['quantity']
        margin = args.get('margin_per_unit_minor')
        if margin is None:
            saved = self._journal.saved_margin(item['id']) if self._journal is not None else None
            margin = saved if saved is not None else recommended_margin_minor(cost)
        if type(margin) is not int or margin < MIN_MARGIN_MINOR:
            raise CopilotError('invalid_margin', 'Supplier resale margin must be at least $4 per unit.')
        now = now_utc(self.clock)
        preview = SupplierPreview(str(uuid.uuid4()), item['id'], item['name'][:160], count, cost, cost * count,
            cost + margin, margin, margin * count, item['price_fingerprint'], now.isoformat(),
            (now + timedelta(minutes=10)).isoformat())
        self._previews[preview.proposal_id] = preview
        return preview.to_dict()

    def prepare_supplier_margin_change(self, args):
        if self._journal is None:
            raise CopilotError('supplier_unavailable', 'Supplier margin proposals are not configured in this session.')
        if len(self._margin_proposals) >= 50:
            raise CopilotError('supplier_limit', 'Supplier margin proposal limit reached. Start a new conversation.')
        item = self._product(self._get('/products/' + quote(args['supplier_product_id'], safe='')))
        if item['id'] != args['supplier_product_id']:
            raise CopilotError('supplier_response_invalid', 'Supplier product identity mismatch.')
        saved = self._journal.saved_margin(item['id'])
        current = saved if saved is not None else recommended_margin_minor(cents(item['unit_price_usdt']))
        proposed = args['proposed_margin_minor']
        if current == proposed:
            raise CopilotError('no_change', 'The proposed supplier margin is already saved.')
        created = now_utc(self.clock)
        proposal = SupplierMarginProposal(str(uuid.uuid4()), item['id'], item['name'][:160], current, saved is not None, proposed,
            created.isoformat(), (created + timedelta(minutes=10)).isoformat())
        self._margin_proposals[proposal.proposal_id] = proposal
        return proposal.to_dict()

    def get_margin_proposal(self, identity):
        proposal = self._margin_proposals.get(identity)
        if proposal is None:
            raise CopilotError('proposal_not_found', 'This conversation does not own the supplier margin proposal.')
        if now_utc(self.clock) >= datetime.fromisoformat(proposal.expires_at):
            raise CopilotError('proposal_expired', 'Supplier margin proposal expired. Request a fresh one.')
        saved = self._journal.saved_margin(proposal.supplier_product_id)
        if (saved is not None) != proposal.current_margin_saved or (
                saved is not None and saved != proposal.current_margin_minor):
            raise CopilotError('proposal_stale', 'Supplier margin changed since this proposal. Request a fresh one.')
        return proposal

    def decide_margin_proposal(self, identity, *, approve):
        proposal = self.get_margin_proposal(identity)
        try:
            outcome = self._journal.decide_margin(identity, proposal.supplier_product_id,
                proposal.current_margin_minor, proposal.proposed_margin_minor, approve=approve,
                created=proposal.created_at, expected_saved=proposal.current_margin_saved)
        except SupplierError as exc:
            raise CopilotError('proposal_stale', str(exc)) from None
        self._margin_proposals.pop(identity, None)
        return outcome

    def get(self, identity):
        if identity not in self._previews:
            raise CopilotError('supplier_preview_not_found', 'This conversation does not own the supplier preview.')
        return self._previews[identity]

    def validate_fresh(self, identity, item):
        preview = self.get(identity)
        if now_utc(self.clock) >= datetime.fromisoformat(preview.expires_at):
            raise CopilotError('supplier_preview_expired', 'Supplier preview expired. Request a new preview.')
        self._product(item)
        if (item['id'] != preview.supplier_product_id or cents(item['unit_price_usdt']) != preview.unit_cost_minor
                or item['price_fingerprint'] != preview.price_fingerprint):
            raise CopilotError('supplier_preview_stale', 'The supplier quote changed. Request a new preview before buying.')
        try:
            purchase_body(item, preview.quantity)
        except SupplierError:
            raise CopilotError('supplier_preview_stale', 'Supplier availability or limits changed. Request a new preview.') from None
        return preview
