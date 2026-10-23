from datetime import datetime, timedelta, timezone
from decimal import Decimal
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import URLError

from digibytes.rates import RATE_URL, cached_quote, fetch_rate, parse_response
from digibytes.store import Store


NOW = datetime(2026, 10, 22, 12, tzinfo=timezone.utc)


def payload(rate='245.50', updated=NOW):
    return {'updatedAt': updated.isoformat(), 'currencies': [
        {'code': 'USD', 'buy': 130, 'sell': 140},
        {'code': 'USDT', 'buy': rate, 'sell': '250.00'}]}


class RateTests(unittest.TestCase):
    def test_uses_usdt_buyback_not_bank_usd_or_sell_quote(self):
        quote = parse_response(payload(), NOW)
        self.assertEqual(quote.rate, Decimal('245.50'))
        self.assertEqual(quote.convert(1234), 302947)

    def test_rounds_to_centimes_with_decimal_half_up(self):
        quote = parse_response(payload('245.505'), NOW)
        self.assertEqual(quote.convert(100), 24551)
        self.assertEqual(quote.convert(0), 0)

    def test_freshness_uses_source_time_not_fetch_time(self):
        quote = parse_response(payload(updated=NOW - timedelta(hours=2)), NOW)
        self.assertTrue(quote.stale(NOW))
        self.assertEqual(quote.fetched_at, NOW)
        self.assertFalse(parse_response(payload(), NOW).stale(NOW + timedelta(minutes=29)))

    def test_invalid_and_missing_quotes_are_rejected(self):
        for rate in ('NaN', 'Infinity', '0', '-1', 'abc', '1000001', None):
            with self.subTest(rate=rate), self.assertRaises(ValueError):
                parse_response(payload(rate), NOW)
        for response in ([], {}, {'updatedAt': NOW.isoformat(), 'currencies': [{'code': 'USD', 'buy': 130}]}):
            with self.subTest(response=response), self.assertRaises(ValueError):
                parse_response(response, NOW)

    def test_naive_and_future_timestamps_are_rejected(self):
        for date in ('2026-10-22T12:00:00', 'invalid', (NOW + timedelta(hours=1)).isoformat()):
            response = payload()
            response['updatedAt'] = date
            with self.subTest(date=date), self.assertRaises(ValueError):
                parse_response(response, NOW)

    def test_cache_round_trip_and_corrupt_cache(self):
        quote = parse_response(payload(), NOW)
        self.assertEqual(cached_quote(quote.to_json()), quote)
        for value in ('', 'garbage', '[]', '{}', '{"rate":"NaN"}'):
            self.assertIsNone(cached_quote(value))

    @patch('digibytes.rates.urlopen')
    def test_fetch_uses_documented_online_endpoint(self, open_url):
        response = payload(updated=datetime.now(timezone.utc))
        open_url.return_value = io.BytesIO(json.dumps(response).encode())
        quote = fetch_rate()
        self.assertEqual(quote.rate, Decimal('245.50'))
        request = open_url.call_args.args[0]
        self.assertEqual(request.full_url, RATE_URL)
        self.assertEqual(open_url.call_args.kwargs['timeout'], 15)

    @patch('digibytes.rates.urlopen', side_effect=URLError('offline'))
    def test_network_failure_is_actionable(self, _):
        with self.assertRaisesRegex(ValueError, 'Cached estimates'):
            fetch_rate()


class ValuationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'store.sqlite3'
        self.store = Store(self.path)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_ccp_is_dzd_only_and_preserves_existing_account_ids(self):
        accounts = self.store.accounts()
        self.assertEqual(accounts[0]['name'], 'Binance')
        self.assertEqual(accounts[3]['name'], 'RedotPay')
        self.assertEqual(accounts[4]['name'], 'CCP')
        self.assertEqual(accounts[4]['currency'], 'DZD')
        self.assertEqual(len(accounts), 5)
        self.assertTrue(all(a['currency'] == 'USD' for a in accounts if a['name'] != 'CCP'))
        self.assertEqual(len([a for a in accounts if a['name'] == 'CCP']), 1)
        reopened = Store(self.path)
        try:
            self.assertEqual(reopened.accounts(), accounts)
        finally:
            reopened.close()

    def test_ccp_accepts_sales_expenses_and_currency_transfers(self):
        ccp = next(a['id'] for a in self.store.accounts() if a['name'] == 'CCP')
        self.store.adjust_balance(ccp, '1000', 'Opening')
        self.store.save_product('اشتراك', 'Digital', '500', '100', '1', currency='DZD')
        product = self.store.products()[0]['id']
        self.store.sale(product, '1', '500', ccp)
        self.store.expense(ccp, '100', 'Advertising')
        self.store.adjust_balance(1, '100', 'Opening USD')
        self.store.transfer(1, ccp, '10', received='2400')
        self.assertEqual(self.store.summary('DZD')['balance'], 380000)

    def test_valuation_includes_requested_usd_and_all_dzd_once(self):
        for account in self.store.accounts():
            self.store.adjust_balance(account['id'], '10', 'Opening')
        before = self.store.accounts()
        transactions = self.store.transactions()
        self.store.set_setting('parallel_rate', parse_response(payload('250'), NOW).to_json())
        # Four USD balances of $10 at 250 DZD, plus CCP's native 10 DZD.
        self.assertEqual(self.store.estimated_dzd_total(), 1001000)
        self.assertEqual(self.store.accounts(), before)
        self.assertEqual(self.store.transactions(), transactions)

    def test_missing_rate_has_no_estimate(self):
        self.assertIsNone(self.store.estimated_dzd_total())

    def test_google_and_csv_account_report_contains_rate_metadata(self):
        self.store.adjust_balance(1, '10', 'Opening')
        self.store.set_setting('parallel_rate', parse_response(payload('250'), NOW).to_json())
        report = self.store.report()['Accounts']
        usd = next(row for row in report[1:] if row[:2] == ['Binance', 'USD'])
        self.assertEqual(usd[2], 10)
        self.assertEqual(usd[3], 2500)
        self.assertEqual(usd[4], '250')
        self.assertEqual(usd[report[0].index('Rate URL')], RATE_URL)
        ccp = next(row for row in report[1:] if row[0] == 'CCP')
        self.assertEqual(ccp[1], 'DZD')
        self.assertEqual(ccp[4], '')

    def test_existing_dzd_balances_are_archived_with_history_preserved(self):
        with self.store.db:
            cursor = self.store.db.execute("INSERT INTO accounts(name,currency) VALUES ('Binance','DZD')")
        legacy_id = cursor.lastrowid
        self.store.adjust_balance(legacy_id, '100', 'Legacy opening')
        self.store.expense(legacy_id, '10', 'Legacy expense')
        history = self.store.transactions()
        self.store.close()
        self.store = Store(self.path)
        self.assertEqual(self.store.transactions(), history)
        archived = self.store.archived_accounts()
        self.assertEqual(len(archived), 1)
        self.assertEqual(archived[0]['balance'], 9000)
        self.assertEqual(archived[0]['id'], legacy_id)
        self.assertEqual(self.store.summary('DZD')['balance'], 0)
        with self.assertRaisesRegex(ValueError, 'archived'):
            self.store.expense(legacy_id, '1', 'New expense')
        self.assertEqual(self.store.transactions(), history)
        report = self.store.report()['Accounts']
        row = next(row for row in report[1:] if row[:2] == ['Binance', 'DZD'])
        self.assertEqual(row[2], 90)
        self.assertEqual(row[-1], 'Archived')


if __name__ == '__main__':
    unittest.main()
