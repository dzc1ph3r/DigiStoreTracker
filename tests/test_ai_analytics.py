"""Financial grounding, separate currencies, bounded demand and cached rates."""

from datetime import timedelta
import json

from ai_support import LedgerFixture
from digibytes.ai import CopilotError
from digibytes.rates import Quote


class AnalyticsTests(LedgerFixture):
    def test_summary_matches_shared_store_rules_without_cash_balance(self):
        data = self.call('get_business_summary', {'currency': 'USD'})
        expected = self.store.summary('USD')
        for key in ('revenue', 'expenses', 'fees', 'profit', 'spent', 'cogs'):
            self.assertEqual(data['metrics'][key + '_minor'], expected[key])
        self.assertEqual(data['metrics']['profit_minor'], 950)
        self.assertEqual(data['metrics']['fees_minor'], 150)
        self.assertEqual(data['metrics']['spent_minor'], 1650)
        self.assertNotIn('balance_minor', data['metrics'])
        self.assertEqual(data['evidence']['matched_transactions'], 6)

    def test_currency_totals_are_separate(self):
        data = self.call('get_business_summary', {'currency': 'DZD'})
        self.assertEqual(data['metrics']['revenue_minor'], 0)
        self.assertEqual(data['metrics']['profit_minor'], 0)

    def test_period_is_utc_and_end_exclusive(self):
        data = self.call('get_business_summary', {'currency': 'USD', 'start_date': '2026-10-01', 'end_date': '2026-10-10'})
        self.assertEqual(data['metrics']['revenue_minor'], 0)
        self.assertTrue(data['period']['end_exclusive'])
        self.assertEqual(data['period']['timezone'], 'UTC')

    def test_imported_timezone_offsets_are_compared_as_instants(self):
        with self.store.db:
            self.store.db.execute("UPDATE transactions SET created='2026-10-10T00:30:00+02:00' WHERE kind='Sale'")
        data = self.call('get_business_summary', {'currency': 'USD', 'start_date': '2026-10-09', 'end_date': '2026-10-10'})
        self.assertEqual(data['metrics']['revenue_minor'], 2400)

    def test_partial_or_excessive_date_windows_are_rejected(self):
        for args in ({'start_date': '2026-10-01'},
                     {'start_date': '2026-10-10', 'end_date': '2026-10-10'},
                     {'start_date': '2024-01-01', 'end_date': '2026-01-01'}):
            with self.assertRaises(CopilotError):
                self.call('get_business_summary', dict(currency='USD', **args))

    def test_invalid_ledger_dates_do_not_silently_disappear(self):
        with self.store.db:
            self.store.db.execute("UPDATE transactions SET created='invalid' WHERE kind='Sale'")
        with self.assertRaises(CopilotError) as caught:
            self.call('get_business_summary', {'currency': 'USD'})
        self.assertEqual(caught.exception.code, 'invalid_ledger_data')

    def test_per_product_contribution_uses_historical_cost_and_sale_fees(self):
        item = self.call('get_product_performance', {'currency': 'USD'})['products'][0]
        self.assertEqual(item['historical_cost_minor'], 1000)
        self.assertEqual(item['sale_fees_minor'], 50)
        self.assertEqual(item['contribution_after_sale_fees_minor'], 1350)
        self.assertNotEqual(item['contribution_after_sale_fees_minor'], self.store.summary()['profit'])

    def test_inventory_reorder_uses_observed_sales_and_rounds_up(self):
        with self.store.db:
            self.store.db.execute('UPDATE products SET stock=0 WHERE id=?', (self.product_id,))
        data = self.call('get_inventory_status', {'currency': 'USD', 'lookback_days': 30, 'coverage_days': 7})
        item = data['products'][0]
        self.assertEqual(item['sold_units'], 2)
        self.assertEqual(item['suggested_reorder_units'], 1)
        self.assertTrue(item['low_stock'])
        self.assertEqual(data['period']['end_date'], '2026-10-23')

    def test_no_sales_does_not_invent_restock_demand(self):
        data = self.call('get_inventory_status', {'currency': 'DZD'})
        self.assertEqual(data['products'][0]['sold_units'], 0)
        self.assertEqual(data['products'][0]['suggested_reorder_units'], 0)
        self.assertTrue(data['products'][0]['no_recorded_sales'])

    def test_inventory_filter_and_truncation_are_explicit(self):
        self.store.save_product('Second USD product', '', '1', '1', '0')
        data = self.call('get_inventory_status', {'currency': 'USD', 'limit': 1})
        self.assertTrue(data['truncated'])
        self.assertEqual(data['summary']['total_products'], 2)
        self.assertTrue(data['products'][0]['weak_margin'])
        filtered = self.call('get_inventory_status', {'currency': 'USD', 'low_stock_only': True})
        self.assertEqual(len(filtered['products']), 1)

    def test_zero_sale_price_does_not_divide_by_zero(self):
        with self.store.db:
            self.store.db.execute('UPDATE products SET price=0 WHERE id=?', (self.product_id,))
        item = self.call('get_inventory_status', {'currency': 'USD'})['products'][0]
        self.assertIsNone(item['gross_margin_bps'])
        self.assertTrue(item['weak_margin'])

    def test_cached_reference_reports_missing_stale_and_future_values(self):
        self.assertFalse(self.call('get_exchange_rate')['available'])
        from decimal import Decimal
        for delta, stale in ((timedelta(minutes=-1), False), (timedelta(hours=-2), True), (timedelta(hours=1), True)):
            quote = Quote(Decimal('250.50'), self.now + delta, self.now)
            self.store.set_setting('parallel_rate', quote.to_json())
            data = self.call('get_exchange_rate')
            self.assertEqual(data['stale'], stale)
            self.assertEqual(data['rate'], '250.50')
            self.assertTrue(data['usd_tracking_proxy'])

    def test_account_permission_exposes_minor_units_without_account_names(self):
        with self.assertRaises(CopilotError):
            self.call('get_account_balances', {'currency': 'USD'})
        data = self.call('get_account_balances', {'currency': 'USD'}, agent=self.make_agent(allow_balances=True))
        self.assertEqual(data['total_balance_minor'], self.store.summary()['balance'])
        self.assertIn('balance_minor', data['accounts'][0])
        self.assertNotIn('name', data['accounts'][0])
