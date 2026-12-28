import csv
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from quant.api import create_app
from quant.market import START, Bar, backtest, load_csv, regime, stress, synthetic, visible, walk_forward
from quant.risk import check, decimal
from quant.store import Store, digest, verify

TOKENS = {
    "test-a-operator-" * 3: {"tenant": "a", "role": "operator"},
    "test-a-reader-" * 3: {"tenant": "a", "role": "reader"},
    "test-b-trader-" * 3: {"tenant": "b", "role": "trader"},
}
OPERATOR, READER, TRADER = TOKENS


def auth(token=OPERATOR):
    return {"Authorization": f"Bearer {token}"}


def submit(client, key=None, token=OPERATOR, **changes):
    order = {"symbol": "ATLAS", "side": "buy", "quantity": 5, **changes}
    return client.post(
        "/v1/orders/paper", headers={**auth(token), "Idempotency-Key": key or str(uuid4())}, json=order
    )


@pytest.fixture
def client(tmp_path):
    return TestClient(create_app(tmp_path / "test.db", TOKENS))


def test_market_replay_and_research(client):
    first = client.get("/v1/markets/ATLAS/state", headers=auth()).json()
    assert len(first["bars"]) == 151
    assert client.post("/v1/replay", headers=auth(), json={"steps": 30}).json()["tick"] == 180
    assert client.get("/v1/regimes/history", headers=auth()).json()[-1]["time"] > first["bars"][-1]["time"]
    path = "/v1/backtests"
    one, two = [client.post(path, headers=auth(), json={}).json() for _ in range(2)]
    assert one["equity"] == two["equity"]
    assert one["data_hash"] == two["data_hash"]
    assert len(one["walk_forward"]) == 1
    assert client.get(path + "/" + one["id"], headers=auth(TRADER)).status_code == 404
    stress_result = client.post("/v1/simulations", headers=auth(), json={"trials": 20}).json()
    assert stress_result["expected_shortfall95"] >= stress_result["var95"]
    hypothesis = client.post("/v1/research/hypotheses", headers=auth(), json={}).json()
    assert hypothesis["model"] == "deterministic-v1"
    strategy = client.post("/v1/strategies", headers=auth(), json={"name": "Trend"}).json()
    assert strategy["stage"] == "research"


def test_belief_revisions(client):
    data = {"symbol": "ATLAS", "claim": "Initial", "confidence": 0.2}
    first = client.post("/v1/world/beliefs", headers=auth(), json=data).json()
    client.post("/v1/replay", headers=auth(), json={"steps": 1})
    revised = client.post(
        "/v1/world/beliefs", headers=auth(), json={**data, "claim": "Revised", "supersedes": first["id"]}
    ).json()
    assert revised["knowledge_time"] > first["knowledge_time"]
    assert client.get("/v1/world/beliefs", headers=auth()).json() == [first, revised]
    assert client.get("/v1/world/beliefs", headers=auth(TRADER)).json() == []


def test_execution_and_independent_receipts(client):
    response = submit(client, "test-key-000")
    assert response.status_code == 201
    order = response.json()
    assert order["status"] == "filled"
    assert submit(client, "test-key-000").json() == order
    assert submit(client, "test-key-000", quantity=6).status_code == 409
    blocked = submit(client, quantity=10000).json()
    assert blocked["status"] == "rejected" and "order_size" in blocked["reasons"]
    pending = submit(
        client, limit=order["fills"][0]["price"] and float(order["fills"][0]["price"]) * 0.965
    ).json()
    assert pending["status"] == "open"
    assert (
        client.post("/v1/orders/" + pending["id"] + "/cancel", headers=auth()).json()["status"] == "cancelled"
    )
    assert client.get("/v1/orders/" + order["id"], headers=auth(TRADER)).status_code == 404
    assert client.get("/v1/portfolios/paper/risk", headers=auth()).json()["reconciliation"]["verified"]
    receipts = client.get("/v1/trust/receipts", headers=auth()).json()
    head = receipts[-1]["hash"]
    assert verify(receipts, head)
    assert not verify(receipts[:-1], head)
    assert client.get("/v1/trust/verify/" + receipts[0]["id"], headers=auth()).json()["valid"]
    receipts[0]["payload"]["order"]["quantity"] += 1
    assert not verify(receipts)


def test_permissions_and_kill_switch(client):
    assert client.get("/v1/markets").status_code == 401
    assert submit(client, token=READER).status_code == 403
    assert submit(client, quantity=5.0).status_code == 422
    assert client.post("/v1/emergency/kill-switch", headers=auth(TRADER)).status_code == 403
    order = submit(client, quantity=28).json()
    assert order["status"] == "partial"
    assert client.post("/v1/emergency/kill-switch", headers=auth()).json() == {"halted": True}
    cancelled = client.get("/v1/orders/" + order["id"], headers=auth()).json()
    assert cancelled["status"] == "cancelled"
    assert submit(client).json()["reasons"] == ["kill_switch"]
    assert submit(client, token=TRADER).json()["status"] == "filled"


def test_partial_fill_persistence(tmp_path):
    database = tmp_path / "persist.db"
    with TestClient(create_app(database, TOKENS)) as first:
        order = submit(first, quantity=28).json()
        assert order["status"] == "partial"
    with TestClient(create_app(database, TOKENS)) as second:
        second.post("/v1/replay", headers=auth(), json={"steps": 6})
        result = second.get("/v1/orders/" + order["id"], headers=auth()).json()
        assert result["status"] == "filled"
        assert sum(fill["quantity"] for fill in result["fills"]) == 28
        assert second.get("/v1/portfolios/paper/risk", headers=auth()).json()["reconciliation"]["verified"]


def test_concurrent_retry(client):
    with ThreadPoolExecutor(max_workers=5) as pool:
        records = list(pool.map(lambda _: submit(client, "same-logical-order").json(), range(10)))
    assert len({record["id"] for record in records}) == 1
    assert len(client.get("/v1/trust/receipts", headers=auth()).json()) == 1


def test_websocket_and_dashboard(client):
    with client.websocket_connect("/v1/events?symbol=NOVA") as socket:
        socket.send_text(OPERATOR)
        socket.send_text("snapshot")
        assert socket.receive_json()["data"]["symbol"] == "NOVA"
    assert "Intelligence overview" in client.get("/").text
    assert client.get("/app.js").status_code == 200


def test_unconfigured_server_fails_closed(tmp_path):
    client = TestClient(create_app(tmp_path / "empty.db", {}))
    assert client.get("/v1/health").status_code == 200
    assert submit(client).status_code == 401
    with pytest.raises(ValueError):
        create_app(tmp_path / "bad.db", {"short": {"tenant": "a", "role": "operator"}})


def test_stale_feed_rejects_orders(tmp_path):
    streams = synthetic()
    streams["NOVA"].pop(150)
    store = Store(tmp_path / "stale.db", streams)
    with store.transaction() as db:
        snapshot = store.snapshot(db, "a", store.state(db, "a"))
    assert check({"symbol": "ATLAS", "quantity": 1, "side": "buy", "limit": None}, snapshot) == [
        "missing_or_stale_market_data"
    ]
    assert decimal("0.1") + decimal("0.2") == decimal("0.3")


def test_point_in_time_and_csv(tmp_path):
    first = START.isoformat()
    later = (START + timedelta(days=1)).isoformat()
    original = Bar("ATLAS", first, first, 100, 1000, "csv")
    revision = Bar("ATLAS", first, later, 110, 1000, "csv")
    assert visible([revision, original], first) == [original]
    assert visible([revision, original], later) == [revision]
    path = tmp_path / "bars.csv"
    with path.open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["symbol", "time", "known", "close", "volume"])
        writer.writerows([["ATLAS", first, later, 110, 1000]] * 2)
    assert load_csv(path) == [revision]


def test_quantitative_reproducibility():
    bars = synthetic()["ATLAS"]
    assert digest(synthetic()["ATLAS"][-1].close) == digest(bars[-1].close)
    assert regime(bars[:100])["label"] != regime(bars[:175])["label"]
    assert backtest(bars, "cash")["return"] == 0
    assert backtest(bars, "momentum", cost_bps=20)["cost"] > 0
    assert len(walk_forward(bars, "momentum", 12)) == 4
    assert stress(bars, "crash", 42, 100) == stress(bars, "crash", 42, 100)
