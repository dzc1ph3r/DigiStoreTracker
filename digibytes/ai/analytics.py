"""Deterministic analytics: integer amounts, explicit periods and evidence."""

from datetime import date, datetime, timedelta, timezone

from ..rates import SOURCE, cached_quote
from ..store import transaction_metrics
from .schemas import CopilotError


MAX_PRICE_MINOR = 100_000_000_000


def utc_now():
    return datetime.now(timezone.utc)


def now_utc(clock):
    now = clock()
    if not isinstance(now, datetime) or now.tzinfo is None:
        raise CopilotError('invalid_clock', 'Copilot requires a timezone-aware application clock.')
    return now.astimezone(timezone.utc)


def window(arguments, now):
    start, end = arguments.get('start_date'), arguments.get('end_date')
    if (start is None) != (end is None):
        raise CopilotError('invalid_arguments', 'Provide both start_date and end_date, or omit both.')
    if start is None:
        start, end = now.date().replace(day=1), now.date() + timedelta(days=1)
    else:
        try:
            start, end = date.fromisoformat(start), date.fromisoformat(end)
        except (ValueError, TypeError):
            raise CopilotError('invalid_arguments', 'Dates must use YYYY-MM-DD.') from None
    if not 1 <= (end - start).days <= 366:
        raise CopilotError('invalid_arguments', 'Use a date window between 1 and 366 days.')
    return dict(start_date=start.isoformat(), end_date=end.isoformat(), timezone='UTC', end_exclusive=True)


class Analytics:
    def __init__(self, reader, policy, clock=utc_now):
        self.reader, self.policy, self.clock = reader, policy, clock

    def business_summary(self, args):
        period = window(args, now_utc(self.clock))
        with self.reader.snapshot() as db:
            tx = db.transactions(args['currency'], period['start_date'], period['end_date'])
        metrics = transaction_metrics(tx)
        return dict(currency=args['currency'], period=period,
            metrics={k + ('_minor' if k != 'units' else ''): v for k, v in metrics.items()},
            evidence=dict(tables=['transactions', 'accounts'], matched_transactions=len(tx)),
            calculations=dict(profit='revenue - historical sold inventory cost - expenses - all recorded fees',
                spent='expenses + stock purchases + all recorded fees'),
            notes=['Transfer principal and balance adjustments are excluded from revenue and profit.',
                   'Supplier expected margin and current account balances are not recorded profit.'])

    def inventory_status(self, args):
        now = now_utc(self.clock)
        days, coverage = args['lookback_days'], args['coverage_days']
        end = now.date()
        start = end - timedelta(days=days)
        with self.reader.snapshot() as db:
            products = db.products(args['currency'])
            tx = db.transactions(args['currency'], start.isoformat(), end.isoformat())
        sold = {}
        for row in tx:
            if row['kind'] == 'Sale':
                sold[row['product_id']] = sold.get(row['product_id'], 0) + row['quantity']
        items = []
        for item in products:
            units = sold.get(item['id'], 0)
            target = (units * coverage + days - 1) // days
            reorder = max(0, target - item['stock'])
            margin = item['price'] - item['cost']
            margin_bps = margin * 10_000 // item['price'] if item['price'] else None
            record = dict(product_id=item['id'], stock=item['stock'], low_stock_threshold=item['low_stock'],
                low_stock=item['stock'] <= item['low_stock'], unit_price_minor=item['price'], unit_cost_minor=item['cost'],
                expected_unit_margin_minor=margin, gross_margin_bps=margin_bps,
                weak_margin=margin_bps is None or margin_bps < args['weak_margin_bps'],
                sold_units=units, no_recorded_sales=units == 0,
                suggested_reorder_units=min(1_000_000, reorder), reorder_capped=reorder > 1_000_000)
            if self.policy.allow_labels:
                record.update(name=item['name'], category=item['category'])
            items.append(record)
        selected = [item for item in items if not args['low_stock_only'] or item['low_stock']]
        selected.sort(key=lambda p: (not p['low_stock'], -p['suggested_reorder_units'], p['product_id']))
        return dict(currency=args['currency'], period=dict(start_date=start.isoformat(), end_date=end.isoformat(),
            timezone='UTC', end_exclusive=True), lookback_days=days, coverage_days=coverage,
            summary=dict(total_products=len(items), low_stock_products=sum(p['low_stock'] for p in items),
                         products_without_sales=sum(p['no_recorded_sales'] for p in items)),
            products=selected[:args['limit']], truncated=len(selected) > args['limit'],
            evidence=dict(tables=['products', 'transactions', 'accounts']),
            calculations=dict(reorder='max(0, ceil(sold_units * coverage_days / lookback_days) - stock), capped at 1000000',
                              gross_margin_bps='floor((price - cost) * 10000 / price); undefined at zero price'),
            notes=['Forecast uses recorded sales only; missing demand, stockouts, lead time and seasonality are unknown.',
                   'Demand estimates use completed UTC days; the current partial day is excluded.',
                   'No recorded sales is not proof that a product cannot sell.',
                   'This is a stock suggestion, not a purchase or supplier availability check.'])

    def product_performance(self, args):
        period = window(args, now_utc(self.clock))
        with self.reader.snapshot() as db:
            products = {p['id']: p for p in db.products(args['currency'])}
            if args.get('product_id') is not None and args['product_id'] not in products:
                raise CopilotError('product_not_found', 'The product does not exist in the requested currency.')
            tx = db.transactions(args['currency'], period['start_date'], period['end_date'])
        grouped = {}
        for row in tx:
            if row['kind'] == 'Sale' and (args.get('product_id') is None or row['product_id'] == args['product_id']):
                if row['product_id'] not in products:
                    raise CopilotError('invalid_ledger_data', 'A sale references missing inventory. Review the ledger.')
                grouped.setdefault(row['product_id'], []).append(row)
        items = []
        for product_id, sales in grouped.items():
            metrics = transaction_metrics(sales)
            item = dict(product_id=product_id, sold_units=metrics['units'], revenue_minor=metrics['revenue'],
                historical_cost_minor=metrics['cogs'], sale_fees_minor=metrics['fees'],
                contribution_after_sale_fees_minor=metrics['profit'], matched_sales=len(sales))
            if self.policy.allow_labels:
                item['name'] = products[product_id]['name']
            items.append(item)
        items.sort(key=lambda p: (-p['revenue_minor'], p['product_id']))
        return dict(currency=args['currency'], period=period, products=items[:args['limit']],
            truncated=len(items) > args['limit'], evidence=dict(tables=['transactions', 'accounts', 'products']),
            calculations=dict(contribution='sale revenue - historical sold inventory cost - sale fees'),
            notes=['Product contributions exclude unallocated expenses and transfer fees; they are not business net profit.'])

    def account_balances(self, args):
        if not self.policy.allow_balances:
            raise CopilotError('permission_denied', 'Account balances require separate application permission.')
        with self.reader.snapshot() as db:
            rows = db.accounts(args['currency'])
        accounts = [dict(account_id=row['id'], name=row['name'], currency=row['currency'], balance_minor=row['balance']) for row in rows]
        return dict(currency=args['currency'], accounts=accounts, total_balance_minor=sum(row['balance'] for row in rows),
            evidence=dict(tables=['accounts'], active_only=True),
            notes=['These are manually tracked balances, not live bank, exchange, or supplier wallet balances.'])

    def exchange_rate(self, args):
        now = now_utc(self.clock)
        with self.reader.snapshot() as db:
            cached = db.rate()
        quote = cached_quote(cached)
        if quote is None:
            return dict(available=False, stale=True, evidence=dict(tables=['settings'], setting='parallel_rate'))
        return dict(available=True, reference_pair='USDT/DZD', usd_tracking_proxy=True, rate=str(quote.rate),
            updated_at=quote.updated_at.isoformat(), fetched_at=quote.fetched_at.isoformat(),
            stale=quote.stale(now) or quote.updated_at > now or quote.fetched_at > now, source=SOURCE,
            evidence=dict(tables=['settings'], setting='parallel_rate'),
            notes=['Cached reference only; this tool makes no network request and executes no exchange.'])
