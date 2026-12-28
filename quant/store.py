"""SQLite transactions isolate tenants and serialize checks with mutations."""

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import uuid4

from .market import bar_records, regime
from .risk import POLICY, STARTING_CASH, check, decimal, fill_price

GENESIS = "0" * 64


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False, ensure_ascii=True)


def digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def verify(receipts, expected_head=None):
    previous = GENESIS
    for sequence, receipt in enumerate(receipts, 1):
        record = {key: value for key, value in receipt.items() if key != "hash"}
        if record.get("sequence") != sequence or record.get("previous") != previous:
            return False
        if receipt.get("hash") != digest(record):
            return False
        previous = receipt["hash"]
    return expected_head is None or previous == expected_head


class Store:
    def __init__(self, path, streams):
        self.path = path
        self.streams = streams
        self.last_tick = min(map(len, streams.values())) - 1
        with self.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS tenant (id TEXT PRIMARY KEY, state TEXT NOT NULL)")
            db.execute("""CREATE TABLE IF NOT EXISTS records (
                       tenant TEXT NOT NULL, kind TEXT NOT NULL, id TEXT NOT NULL, value TEXT NOT NULL,
                       PRIMARY KEY (tenant, kind, id))""")

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def state(self, db, tenant):
        row = db.execute("SELECT state FROM tenant WHERE id = ?", (tenant,)).fetchone()
        return (
            json.loads(row[0])
            if row
            else {
                "tick": min(150, self.last_tick),
                "cash": str(STARTING_CASH),
                "positions": {},
                "halted": False,
                "peak": str(STARTING_CASH),
            }
        )

    def save(self, db, tenant, state):
        db.execute("INSERT OR REPLACE INTO tenant VALUES (?, ?)", (tenant, canonical(state)))

    def list(self, db, tenant, kind):
        rows = db.execute(
            "SELECT value FROM records WHERE tenant = ? AND kind = ? ORDER BY rowid", (tenant, kind)
        )
        return [json.loads(row[0]) for row in rows]

    def get(self, db, tenant, kind, identifier):
        row = db.execute(
            "SELECT value FROM records WHERE tenant = ? AND kind = ? AND id = ?", (tenant, kind, identifier)
        ).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, db, tenant, kind, identifier, value):
        db.execute(
            """INSERT INTO records VALUES (?, ?, ?, ?)
                   ON CONFLICT(tenant, kind, id) DO UPDATE SET value = excluded.value""",
            (tenant, kind, identifier, canonical(value)),
        )

    def market(self, state, symbol):
        return self.streams[symbol][: state["tick"] + 1]

    def snapshot(self, db, tenant, state):
        bars = {symbol: self.market(state, symbol)[-1] for symbol in self.streams}
        clock = max(bar.known for bar in bars.values())
        stale = any(bar.time != clock for bar in bars.values())
        return {
            "marks": {s: decimal(bar.close) for s, bar in bars.items()},
            "volume": {s: bar.volume for s, bar in bars.items()},
            "clock": clock,
            "cash": decimal(state["cash"]),
            "positions": state["positions"],
            "halted": state["halted"],
            "stale": stale,
            "peak": decimal(state["peak"]),
            "orders_at_tick": sum(
                order["submitted_tick"] == state["tick"] for order in self.list(db, tenant, "order")
            ),
        }

    def receipt(self, db, tenant, action, payload):
        last = db.execute(
            "SELECT value FROM records WHERE tenant = ? AND kind = 'receipt' ORDER BY rowid DESC LIMIT 1",
            (tenant,),
        ).fetchone()
        parent = json.loads(last[0]) if last else {"hash": GENESIS, "sequence": 0}
        receipt = {
            "id": str(uuid4()),
            "sequence": parent["sequence"] + 1,
            "tenant": tenant,
            "mode": "paper",
            "action": action,
            "previous": parent["hash"],
            "at": datetime.now(UTC).isoformat(),
            "policy_hash": digest(POLICY),
            "payload": payload,
        }
        receipt["hash"] = digest(receipt)
        self.put(db, tenant, "receipt", receipt["id"], receipt)
        return receipt

    def submit(self, db, tenant, order, key):
        cached = self.get(db, tenant, "idempotency", key)
        if cached:
            if cached["request"] != digest(order):
                raise ValueError("Idempotency key already used with different request")
            return self.get(db, tenant, "order", cached["order_id"])
        state = self.state(db, tenant)
        snapshot = self.snapshot(db, tenant, state)
        order = {
            **order,
            "id": str(uuid4()),
            "submitted_tick": state["tick"],
            "fills": [],
            "remaining": order["quantity"],
            "mode": "paper",
            "status": "open",
        }
        order["reasons"] = check(order, snapshot)
        if order["reasons"]:
            order["status"] = "rejected"
        else:
            self.match(order, state, snapshot)
        self.put(db, tenant, "order", order["id"], order)
        self.put(
            db,
            tenant,
            "idempotency",
            key,
            {
                "request": digest({k: order[k] for k in ("symbol", "side", "quantity", "limit")}),
                "order_id": order["id"],
            },
        )
        self.save(db, tenant, state)
        self.order_receipt(db, tenant, "submit_order", order, state)
        return order

    def order_receipt(self, db, tenant, action, order, state):
        bars = self.market(state, order["symbol"])
        self.receipt(
            db,
            tenant,
            action,
            {
                "order": order,
                "risk": order["reasons"],
                "market": bar_records(bars[-1:])[0],
                "regime": regime(bars),
                "authorization": "tenant_api_role",
            },
        )

    @staticmethod
    def match(order, state, snapshot):
        symbol = order["symbol"]
        side = order["side"]
        price = fill_price(snapshot["marks"][symbol], side)
        limit = decimal(order["limit"]) if order["limit"] is not None else None
        if limit is not None and (price > limit if side == "buy" else price < limit):
            return
        # Each attempt has a deterministic per-order fill budget.
        quantity = min(order["remaining"], max(1, snapshot["volume"][symbol] // 1000))
        amount = quantity * price
        fee = amount * decimal(POLICY["fee_bps"]) / 10000
        direction = 1 if side == "buy" else -1
        state["cash"] = str(decimal(state["cash"]) - direction * amount - fee)
        state["positions"][symbol] = state["positions"].get(symbol, 0) + direction * quantity
        order["remaining"] -= quantity
        order["fills"].append(
            {"quantity": quantity, "price": str(price), "fee": str(fee), "time": snapshot["clock"]}
        )
        order["status"] = "partial" if order["remaining"] else "filled"

    def advance(self, db, tenant, steps):
        state = self.state(db, tenant)
        for tick in range(state["tick"] + 1, min(state["tick"] + steps, self.last_tick) + 1):
            state["tick"] = tick
            snapshot = self.snapshot(db, tenant, state)
            equity = snapshot["cash"] + sum(snapshot["marks"][s] * q for s, q in state["positions"].items())
            state["peak"] = str(max(snapshot["peak"], equity))
            for order in self.list(db, tenant, "order"):
                if order["status"] not in {"open", "partial"}:
                    continue
                snapshot = self.snapshot(db, tenant, state)
                snapshot["orders_at_tick"] = 0
                order["reasons"] = check({**order, "quantity": order["remaining"]}, snapshot)
                prior = canonical(order)
                if order["reasons"]:
                    order["status"] = "cancelled"
                else:
                    self.match(order, state, snapshot)
                if canonical(order) != prior:
                    self.put(db, tenant, "order", order["id"], order)
                    self.order_receipt(db, tenant, "reconcile_order", order, state)
        self.save(db, tenant, state)
        return state

    def reconcile(self, db, tenant):
        state = self.state(db, tenant)
        holdings = {}
        cash = STARTING_CASH
        for order in self.list(db, tenant, "order"):
            direction = 1 if order["side"] == "buy" else -1
            for fill in order["fills"]:
                symbol = order["symbol"]
                quantity = fill["quantity"]
                holdings[symbol] = holdings.get(symbol, 0) + quantity * direction
                cash -= decimal(fill["price"]) * quantity * direction + decimal(fill["fee"])
        return {
            "verified": holdings == state["positions"] and cash == decimal(state["cash"]),
            "cash": str(cash),
            "positions": holdings,
        }
