"""Timestamped USDT parallel-market reference quotes, never bank FX rates."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


RATE_URL = 'https://squarealgerie.com/api/rates'
SOURCE = 'Square Live DZ · USDT buyback'
CONVERTED_PLATFORMS = ('Binance', 'Bybit', 'PayPal', 'RedotPay')
MAX_AGE = timedelta(minutes=30)


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            raise ValueError()
        return parsed.astimezone(timezone.utc)
    except (AttributeError, TypeError, ValueError):
        raise ValueError('The rate source returned an invalid timestamp.') from None


@dataclass(frozen=True)
class Quote:
    rate: Decimal
    updated_at: datetime
    fetched_at: datetime

    def stale(self, now=None):
        return (now or datetime.now(timezone.utc)) - self.updated_at > MAX_AGE

    def convert(self, usd_minor_units):
        return int((Decimal(usd_minor_units) * self.rate).quantize(Decimal('1'), rounding=ROUND_HALF_UP))

    def to_json(self):
        return json.dumps({'rate': str(self.rate), 'updated_at': self.updated_at.isoformat(),
                           'fetched_at': self.fetched_at.isoformat()})


def valid_rate(value):
    try:
        rate = Decimal(str(value))
        if not rate.is_finite() or rate <= 0 or rate > 1_000_000:
            raise ValueError()
        return rate
    except (InvalidOperation, ValueError):
        raise ValueError('The rate source returned an invalid USDT/DZD quote.') from None


def cached_quote(value):
    if not value:
        return None
    try:
        data = json.loads(value)
        return Quote(valid_rate(data['rate']), timestamp(data['updated_at']), timestamp(data['fetched_at']))
    except (KeyError, TypeError, ValueError):
        return None


def parse_response(data, now=None):
    now = now or datetime.now(timezone.utc)
    if not isinstance(data, dict) or not isinstance(data.get('currencies'), list):
        raise ValueError('The rate source returned an invalid response.')
    usdt = next((item for item in data['currencies'] if isinstance(item, dict) and item.get('code') == 'USDT'), None)
    if usdt is None or 'buy' not in usdt:
        raise ValueError('The rate source did not provide a USDT buyback quote.')
    updated_at = timestamp(data.get('updatedAt'))
    if updated_at > now + timedelta(minutes=5):
        raise ValueError('The rate source returned a future timestamp.')
    return Quote(valid_rate(usdt['buy']), updated_at, now)


def fetch_rate():
    request = Request(RATE_URL, headers={'Accept': 'application/json', 'User-Agent': 'DigiBytes/0.2'})
    try:
        with urlopen(request, timeout=15) as response:
            body = response.read(1_000_001)
            if len(body) > 1_000_000:
                raise ValueError('The rate source returned an invalid response.')
            data = json.loads(body)
        return parse_response(data)
    except (HTTPError, URLError, TimeoutError, OSError):
        raise ValueError('Cannot refresh the parallel rate. Cached estimates remain available.') from None
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ValueError('The rate source returned an invalid response.') from None
