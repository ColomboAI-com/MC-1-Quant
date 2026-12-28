from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi.testclient import TestClient

from quant.alpaca import DATA, PAPER, AlpacaPaper
from quant.api import create_app
from quant.colombo import ColomboServices
from quant.feeds import COINBASE, FRED_PUBLIC, SEC, LiveFeeds
from quant.market import synthetic
from quant.provider_http import ProviderError
from quant.store import Store

NOW = datetime(2026, 12, 28, 15, tzinfo=UTC)
ACCOUNT = str(UUID(int=1))
ORDER_ID = str(UUID(int=2))
OWNER = "integration-operator-test-token"
OTHER = "integration-other-tenant-token"
CREDENTIALS = {OWNER: {"tenant": "q", "role": "operator"}, OTHER: {"tenant": "other", "role": "operator"}}


class FakeProviders:
    def __init__(self):
        self.calls = []
        self.order = None
        self.timeout_on_submit = False
        self.hide_remote = False
        self.stale = False
        self.allowed = True

    def request(self, origin, path, **options):
        method = options.get("method", "GET")
        self.calls.append((origin, path, method, options))
        if origin == COINBASE and path.endswith("/ticker"):
            return {"time": NOW.isoformat(), "price": "100", "bid": "99", "ask": "101", "trade_id": 22}
        if origin == COINBASE and path.endswith("/candles"):
            start = int((NOW - timedelta(days=2)).timestamp())
            row = [start, 90, 110, 98, 104, 10.3]
            return [[int(NOW.timestamp()), 90, 110, 98, 105, 3], row, row]
        if origin == FRED_PUBLIC:
            return "observation_date,DFF\n2026-12-25,.\n2026-12-26,4.15\n"
        if origin == SEC:
            return {
                "name": "Example",
                "filings": {
                    "recent": {
                        "acceptanceDateTime": [NOW.isoformat()],
                        "accessionNumber": ["1000"],
                        "form": ["10-K"],
                        "filingDate": ["2026-12-28"],
                        "primaryDocument": ["report.htm"],
                    }
                },
            }
        if origin == DATA:
            at = NOW - timedelta(minutes=2) if self.stale else NOW
            return {"quote": {"t": at.isoformat(), "bp": 499.9, "ap": 500}}
        if origin == PAPER:
            if path == "/v2/account":
                return {
                    "id": ACCOUNT,
                    "status": "ACTIVE",
                    "trading_blocked": False,
                    "account_blocked": False,
                    "currency": "USD",
                    "equity": "100000",
                    "last_equity": "100000",
                    "cash": "100000",
                }
            if path == "/v2/clock":
                return {"is_open": True}
            if path == "/v2/positions":
                return []
            if path == "/v2/orders" and method == "GET":
                return []
            if path == "/v2/orders" and method == "POST":
                body = options["body"]
                self.order = {
                    "id": ORDER_ID,
                    "client_order_id": body["client_order_id"],
                    "status": "new",
                    "symbol": body["symbol"],
                    "side": body["side"],
                    "filled_qty": "0",
                    "filled_avg_price": None,
                }
                if self.timeout_on_submit:
                    raise ProviderError()
                return self.order
            if path == "/v2/orders:by_client_order_id":
                if self.hide_remote or not self.order:
                    raise ProviderError(404)
                return self.order
            if method == "DELETE" and path == f"/v2/orders/{ORDER_ID}":
                self.order["status"] = "canceled"
                return None
        if path == "/v1/models":
            return {"data": [{"id": "quant-test"}]}
        if path == "/v1/chat/completions":
            return {"choices": [{"message": {"content": "A synthetic close was observed."}}]}
        if path == "/v1/trust/decisions":
            body = options["body"]
            return {**body, "decision": "allow" if self.allowed else "deny"}
        if path == "/v1/memory/write":
            return {"data": {"memory_id": str(UUID(int=3)), "version": 1}, "request_id": str(UUID(int=4))}
        raise AssertionError((origin, path, method))


def setup(tmp_path, transport, *, trust=False):
    db = tmp_path / "quant.db"
    feeds = LiveFeeds(transport, sec_contact="Fixture engineering contact", clock=lambda: NOW)
    broker = AlpacaPaper(
        Store(db, synthetic()),
        "q",
        ACCOUNT,
        "fixture-key",
        "fixture-secret",
        http=transport,
        clock=lambda: NOW,
    )
    services = ColomboServices(
        "q",
        ("https://inference.example", {"Authorization": "Bearer fixture"}, "quant-test"),
        ("https://trust.example", {}, "fixture-agent") if trust else None,
        ("https://memory.example", {}, "quant-namespace"),
        transport,
    )
    return TestClient(create_app(db, CREDENTIALS, feeds=feeds, broker=broker, services=services))


def headers(token=OWNER):
    return {"Authorization": "Bearer " + token}


def order(client, key="paper-intent-first", token=OWNER, quantity=1):
    return client.post(
        "/v1/brokers/alpaca-paper/orders",
        json={"symbol": "SPY", "quantity": quantity, "limit_price": "500.00"},
        headers={**headers(token), "Idempotency-Key": key},
    )


def test_live_public_feeds_and_research(tmp_path):
    transport = FakeProviders()
    client = setup(tmp_path, transport)
    root = "/v1/live/"
    ticker = client.get(root + "crypto/BTC-USD/ticker", headers=headers()).json()
    assert ticker["source"] == "coinbase_exchange" and not ticker["stale"]
    candles = client.get(root + "crypto/BTC-USD/candles", headers=headers()).json()
    assert len(candles["candles"]) == 1
    research = client.post(root + "crypto/BTC-USD/research", headers=headers()).json()
    assert research["mode"] == "historical_market_data" and research["observations"] == 1
    assert client.get(root + "macro/DFF", headers=headers()).json()["observations"][0]["value"] == 4.15
    assert client.get(root + "filings/0000320193", headers=headers()).json()["filings"][0]["form"] == "10-K"
    assert client.get(root + "crypto/SPY/ticker", headers=headers()).status_code == 422
    assert len([call for call in transport.calls if call[1].endswith("/candles")]) == 1


def test_broker_recovery_and_tenant_binding(tmp_path):
    transport = FakeProviders()
    transport.timeout_on_submit = True
    transport.hide_remote = True
    client = setup(tmp_path, transport)
    assert order(client, token=OTHER).status_code == 404
    first = order(client).json()
    assert first["status"] == "dispatch_pending" and first["reconciliation"] == "unconfirmed"
    assert order(client).json()["client_order_id"] == first["client_order_id"]
    assert order(client, quantity=2).status_code == 409
    assert order(client, key="different-client-intent").status_code == 409
    assert len([c for c in transport.calls if c[:3] == (PAPER, "/v2/orders", "POST")]) == 1
    transport.hide_remote = False
    transport.order.update(status="partially_filled", filled_qty="0.5", filled_avg_price="499.95")
    path = "/v1/brokers/alpaca-paper/orders/" + first["client_order_id"]
    assert client.get(path, headers=headers()).json()["filled_quantity"] == "0.5"
    assert client.post(path + "/cancel", headers=headers()).json()["status"] == "canceled"
    assert client.post("/v1/brokers/alpaca-paper/halt", headers=headers()).json()["halted"]
    assert order(client, key="after-halt-idempotency").status_code == 409


def test_broker_stale_and_trust_deny(tmp_path):
    transport = FakeProviders()
    client = setup(tmp_path, transport, trust=True)
    transport.stale = True
    assert order(client).json()["reason"] == "stale_quote"
    transport.stale = False
    transport.allowed = False
    assert order(client, key="denied-by-trust-provider").json()["reason"] == "trust_denied"
    assert not any(c[:3] == (PAPER, "/v2/orders", "POST") for c in transport.calls)


def test_colombo_service_wiring_and_minimal_payload(tmp_path):
    transport = FakeProviders()
    client = setup(tmp_path, transport, trust=True)
    root = "/v1/integrations/mc1/"
    assert client.get(root + "inference", headers=headers()).json()["available"]
    assert client.get(root + "inference", headers=headers(OTHER)).status_code == 404
    result = client.post(root + "inference/summary?symbol=ATLAS", headers=headers()).json()
    assert result["mode"] == "synthetic_research"
    assert client.get(root + "trust", headers=headers()).json()["decision"] == "allow"
    assert order(client).json()["status"] == "new"
    receipt = client.get("/v1/trust/receipts", headers=headers()).json()[-1]
    path = root + "memory/receipts/" + receipt["id"]
    assert client.post(path, headers=headers()).json()["version"] == 1
    assert client.post(path, headers=headers()).json()["version"] == 1
    writes = [call for call in transport.calls if call[1] == "/v1/memory/write"]
    assert len(writes) == 1
    assert set(writes[0][3]["body"]["content"]) == {"kind", "sequence", "sha256"}
