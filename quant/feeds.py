"""External market snapshots kept outside the deterministic replay account."""

import csv
import math
import os
from datetime import UTC, date, datetime, timedelta
from threading import Lock
from time import monotonic

from .market import Bar
from .provider_http import ProviderError, ProviderHTTP

COINBASE = "https://api.exchange.coinbase.com"
FRED_API = "https://api.stlouisfed.org"
FRED_PUBLIC = "https://fred.stlouisfed.org"
SEC = "https://data.sec.gov"
COINBASE_PRODUCTS = ("BTC-USD", "ETH-USD")
FRED_SERIES = ("DFF", "DGS10", "CPIAUCSL", "UNRATE")
SEC_CIKS = ("0000320193", "0000789019", "0001652044")


def timestamp(value):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("Timestamp requires a timezone")
    return parsed.astimezone(UTC)


def number(value, *, positive=False):
    value = float(value)
    if not math.isfinite(value) or (positive and value <= 0):
        raise ValueError("Invalid provider value")
    return value


class LiveFeeds:
    def __init__(self, http=None, *, fred_key=None, sec_contact=None, clock=None):
        self.http = http or ProviderHTTP()
        self.fred_key = fred_key
        self.sec_contact = sec_contact
        self.clock = clock or (lambda: datetime.now(UTC))
        self.lock = Lock()
        self.cache = {}

    @classmethod
    def from_environment(cls):
        return cls(fred_key=os.getenv("FRED_API_KEY"), sec_contact=os.getenv("MC1_QUANT_SEC_USER_AGENT"))

    def cached(self, key, ttl, load):
        with self.lock:
            cached = self.cache.get(key)
            if cached and cached[0] > monotonic():
                return cached[1]
            try:
                result = load()
            except (KeyError, IndexError, TypeError, ValueError, OverflowError):
                raise ProviderError() from None
            self.cache[key] = monotonic() + ttl, result
            return result

    def ticker(self, product):
        if product not in COINBASE_PRODUCTS:
            raise ValueError("Unsupported product")

        def load():
            payload = self.http.request(COINBASE, f"/products/{product}/ticker")
            known = self.clock()
            event = timestamp(payload["time"])
            if event > known + timedelta(seconds=5):
                raise ValueError("Market clock ahead of ingest clock")
            return {
                "symbol": product,
                "mode": "live_market_data",
                "source": "coinbase_exchange",
                "event_time": event.isoformat(),
                "ingested_at": known.isoformat(),
                "price": number(payload["price"], positive=True),
                "bid": number(payload["bid"], positive=True),
                "ask": number(payload["ask"], positive=True),
                "trade_id": int(payload["trade_id"]),
                "schema_version": 1,
            }

        snapshot = self.cached(("ticker", product), 3, load)
        age = (self.clock() - timestamp(snapshot["event_time"])).total_seconds()
        return {**snapshot, "stale": age > 60}

    def candles(self, product):
        if product not in COINBASE_PRODUCTS:
            raise ValueError("Unsupported product")

        def load():
            rows = self.http.request(COINBASE, f"/products/{product}/candles", params={"granularity": 86400})
            now = self.clock()
            candles = {}
            for start, low, high, opened, closed, volume in rows:
                end = datetime.fromtimestamp(int(start), UTC) + timedelta(days=1)
                if end > now:
                    continue
                low, high, opened, closed = [
                    number(value, positive=True) for value in (low, high, opened, closed)
                ]
                volume = number(volume)
                if not (low <= min(opened, closed) <= max(opened, closed) <= high and volume >= 0):
                    raise ValueError("Invalid candle bounds")
                time = end.isoformat()
                candle = {
                    "event_time": time,
                    "open": opened,
                    "high": high,
                    "low": low,
                    "close": closed,
                    "volume": volume,
                }
                if time in candles and candles[time] != candle:
                    raise ValueError("Conflicting candle duplicate")
                candles[time] = candle
            if not candles:
                raise ValueError("Empty candle history")
            return {
                "symbol": product,
                "source": "coinbase_exchange",
                "schema_version": 1,
                "mode": "historical_market_data",
                "ingested_at": now.isoformat(),
                "candles": [candles[key] for key in sorted(candles)],
            }

        return self.cached(("candles", product), 300, load)

    def research_bars(self, product):
        window = self.candles(product)
        return [
            Bar(
                product,
                row["event_time"],
                row["event_time"],
                row["close"],
                int(row["volume"]),
                window["source"],
            )
            for row in window["candles"]
        ]

    def macro(self, series):
        if series not in FRED_SERIES:
            raise ValueError("Unsupported series")

        def load():
            if self.fred_key:
                rows = self.http.request(
                    FRED_API,
                    "/fred/series/observations",
                    params={
                        "series_id": series,
                        "api_key": self.fred_key,
                        "file_type": "json",
                        "sort_order": "desc",
                        "limit": 100,
                    },
                )["observations"]
                points = [(row["date"], row["value"]) for row in rows]
            else:
                raw = self.http.request(
                    FRED_PUBLIC,
                    "/graph/fredgraph.csv",
                    params={"id": series},
                    output="csv",
                    headers={"User-Agent": "ColomboAI MC-1 Quant qualification (https://colomboai.com)"},
                )
                points = [(row["observation_date"], row[series]) for row in csv.DictReader(raw.splitlines())]
            observations = [
                {"observation_date": date.fromisoformat(day).isoformat(), "value": number(value)}
                for day, value in points
                if value not in {".", ""}
            ]
            if not observations:
                raise ValueError("Empty macro history")
            return {
                "series": series,
                "source": "fred",
                "schema_version": 1,
                "ingested_at": self.clock().isoformat(),
                "revision_mode": "latest_snapshot",
                "observations": sorted(observations, key=lambda row: row["observation_date"])[-100:],
            }

        return self.cached(("fred", series), 1800, load)

    def filings(self, cik):
        if cik not in SEC_CIKS:
            raise ValueError("Unsupported CIK")
        if not self.sec_contact:
            raise ProviderError()

        def load():
            payload = self.http.request(
                SEC, f"/submissions/CIK{cik}.json", headers={"User-Agent": self.sec_contact}
            )
            recent = payload["filings"]["recent"]
            rows = []
            now = self.clock()
            for index, accepted in enumerate(recent["acceptanceDateTime"][:30]):
                if not accepted:
                    continue
                event = timestamp(accepted)
                if event > now:
                    continue
                rows.append(
                    {
                        "accession": recent["accessionNumber"][index],
                        "form": recent["form"][index],
                        "filing_date": recent["filingDate"][index],
                        "event_time": event.isoformat(),
                        "primary_document": recent["primaryDocument"][index],
                    }
                )
            return {
                "cik": cik,
                "issuer": payload["name"],
                "source": "sec_edgar",
                "schema_version": 1,
                "ingested_at": now.isoformat(),
                "filings": rows,
            }

        return self.cached(("sec", cik), 300, load)
