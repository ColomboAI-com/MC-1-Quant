"""Alpaca paper-only transport and conservative limit-order gateway."""

import os
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from uuid import UUID

from .feeds import timestamp
from .provider_http import ProviderError, ProviderHTTP
from .store import digest

PAPER = "https://paper-api.alpaca.markets"
DATA = "https://data.alpaca.markets"
ACTIVE = {
    "accepted",
    "pending_new",
    "new",
    "partially_filled",
    "pending_cancel",
    "pending_replace",
    "accepted_for_bidding",
    "held",
    "stopped",
    "suspended",
    "done_for_day",
    "calculated",
    "replaced",
}
FINAL = {"filled", "canceled", "expired", "rejected"}
TERMINAL = FINAL | {"risk_rejected"}
SYMBOLS = {"SPY", "QQQ", "IWM"}


def amount(value):
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError("Non-finite amount")
    return result


class PaperUnavailable(Exception):
    pass


class PaperConflict(Exception):
    pass


class AlpacaPaper:
    def __init__(self, store, tenant, account_id, key, secret, *, http=None, clock=None):
        self.store = store
        self.tenant = tenant
        self.account_id = str(UUID(account_id))
        self.headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
        self.http = http or ProviderHTTP()
        self.clock = clock or (lambda: datetime.now(UTC))
        self.authorize = None

    @classmethod
    def from_environment(cls, store):
        names = (
            "MC1_QUANT_ALPACA_TENANT",
            "MC1_QUANT_ALPACA_ACCOUNT_ID",
            "APCA_API_KEY_ID",
            "APCA_API_SECRET_KEY",
        )
        values = [os.getenv(name) for name in names]
        if not any(values):
            return None
        if not all(values) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", values[0]):
            raise ValueError("All Alpaca paper environment settings are required")
        return cls(store, *values)

    def request(self, path, **options):
        return self.http.request(PAPER, path, headers=self.headers, **options)

    def account(self):
        account = self.request("/v2/account")
        if account["id"] != self.account_id or account["status"] != "ACTIVE":
            raise PaperUnavailable("Configured paper account is unavailable")
        return account

    def available_cash(self, order):
        account = self.account()
        clock = self.request("/v2/clock")
        if (
            account.get("trading_blocked") is not False
            or account.get("account_blocked") is not False
            or account.get("currency") != "USD"
            or clock.get("is_open") is not True
        ):
            return "account_or_session_blocked"
        equity, previous, cash = [amount(account[k]) for k in ("equity", "last_equity", "cash")]
        if equity <= 0 or previous <= 0 or equity <= previous * Decimal("0.98"):
            return "daily_loss_limit"
        positions = self.request("/v2/positions")
        open_orders = self.request("/v2/orders", params={"status": "open", "limit": 1})
        if open_orders:
            return "outstanding_broker_order"
        gross = sum(abs(amount(position["market_value"])) for position in positions)
        held = sum(
            abs(amount(position["market_value"]))
            for position in positions
            if position["symbol"] == order["symbol"]
        )
        if any(position.get("side") != "long" for position in positions) or gross >= equity:
            return "leveraged_or_short_account"
        payload = self.http.request(
            DATA, f"/v2/stocks/{order['symbol']}/quotes/latest", headers=self.headers, params={"feed": "iex"}
        )
        quote = payload["quote"]
        age = self.clock() - timestamp(quote["t"])
        if age < -timedelta(seconds=5) or age > timedelta(seconds=30):
            return "stale_quote"
        bid, ask = amount(quote["bp"]), amount(quote["ap"])
        limit = amount(order["limit_price"])
        notional = limit * order["quantity"]
        if not (0 < bid <= ask) or (ask - bid) / ask > Decimal("0.02"):
            return "invalid_or_wide_quote"
        if abs(limit / ask - 1) > Decimal("0.02"):
            return "price_deviation"
        if notional > min(Decimal(1500), cash, equity * Decimal("0.02")):
            return "order_size_or_cash"
        if held + notional > equity * Decimal("0.10") or gross + notional > equity * Decimal("0.35"):
            return "exposure_limit"
        return None

    def local(self, db, identifier):
        return self.store.get(db, self.tenant, "alpaca_order", identifier)

    def save(self, db, record, action):
        self.store.put(db, self.tenant, "alpaca_order", record["client_order_id"], record)
        self.store.receipt(db, self.tenant, action, record)

    def validate_account_binding(self, db):
        binding = self.store.get(db, self.tenant, "alpaca_config", "account")
        if binding is None:
            self.store.put(db, self.tenant, "alpaca_config", "account", {"id": self.account_id})
        elif binding["id"] != self.account_id:
            raise PaperConflict("Existing workspace is bound to a different paper account")

    def submit(self, order, key):
        identifier = "mc1q-" + digest([self.account_id, self.tenant, key])[:40]
        with self.store.transaction() as db:
            self.validate_account_binding(db)
            prior = self.local(db, identifier)
            if prior:
                if prior["order"] != order:
                    raise PaperConflict("Idempotency key is already bound to a different intent")
                return prior
            state = self.store.state(db, self.tenant)
            if state["halted"] or state.get("alpaca_halted"):
                raise PaperConflict("Paper trading is halted")
            if any(row["status"] not in TERMINAL for row in self.store.list(db, self.tenant, "alpaca_order")):
                raise PaperConflict("Reconcile the outstanding paper order before submitting another")
            record = {
                "client_order_id": identifier,
                "order": order,
                "venue": "alpaca_paper",
                "status": "checking_risk",
            }
            self.save(db, record, "alpaca_intent")
        try:
            if self.authorize and self.authorize()["decision"] != "allow":
                reason = "trust_denied"
            else:
                reason = self.available_cash(order)
        except (ProviderError, PaperUnavailable, KeyError, TypeError, ValueError, InvalidOperation):
            reason = "broker_or_market_data_unavailable"
        with self.store.transaction() as db:
            record = self.local(db, identifier)
            state = self.store.state(db, self.tenant)
            if record["status"] != "checking_risk":
                return record
            if reason or state["halted"] or state.get("alpaca_halted"):
                record.update(status="risk_rejected", reason=reason or "kill_switch")
                self.save(db, record, "alpaca_risk_rejected")
                return record
            record["status"] = "dispatch_pending"
            self.save(db, record, "alpaca_authorized")
        payload = {
            "symbol": order["symbol"],
            "qty": str(order["quantity"]),
            "side": "buy",
            "type": "limit",
            "limit_price": order["limit_price"],
            "time_in_force": "day",
            "client_order_id": identifier,
        }
        try:
            # Keep the local halt check and dispatch serialized across server processes.
            with self.store.transaction() as db:
                state = self.store.state(db, self.tenant)
                if state["halted"] or state.get("alpaca_halted"):
                    record.update(status="risk_rejected", reason="kill_switch")
                    self.save(db, record, "alpaca_risk_rejected")
                    return record
                remote = self.request("/v2/orders", method="POST", body=payload)
            record = self.apply_remote(identifier, remote)
        except (ProviderError, KeyError, TypeError, ValueError, InvalidOperation):
            # No automatic POST retry. The same deterministic reference is used for reconciliation.
            return self.reconcile(identifier)
        return record

    def apply_remote(self, identifier, remote):
        if remote["client_order_id"] != identifier or remote["status"] not in ACTIVE | FINAL:
            raise ValueError("Unexpected paper order response")
        broker_id = str(UUID(remote["id"]))
        with self.store.transaction() as db:
            record = self.local(db, identifier)
            if record["status"] in TERMINAL:
                return record
            order = record["order"]
            size = amount(remote["filled_qty"])
            if (
                remote["symbol"] != order["symbol"]
                or remote["side"] != "buy"
                or not 0 <= size <= order["quantity"]
            ):
                raise ValueError("Broker order mismatches intent")
            previous_size = amount(record.get("filled_quantity", "0"))
            if size < previous_size or (record.get("broker_id") and record["broker_id"] != broker_id):
                raise ValueError("Stale or inconsistent broker order snapshot")
            average = str(amount(remote["filled_avg_price"])) if remote["filled_avg_price"] else None
            updated = {
                **record,
                "broker_id": broker_id,
                "status": remote["status"],
                "filled_quantity": str(size),
                "filled_average_price": average,
            }
            if updated != record:
                self.save(db, updated, "alpaca_reconciled")
            return updated

    def reconcile(self, identifier):
        with self.store.transaction() as db:
            self.validate_account_binding(db)
            record = self.local(db, identifier)
        if not record or record["status"] in TERMINAL:
            return record
        try:
            self.account()
            remote = self.request("/v2/orders:by_client_order_id", params={"client_order_id": identifier})
            return self.apply_remote(identifier, remote)
        except (ProviderError, PaperUnavailable, KeyError, TypeError, ValueError, InvalidOperation):
            return {**record, "reconciliation": "unconfirmed"}

    def cancel(self, identifier):
        with self.store.transaction() as db:
            self.validate_account_binding(db)
            record = self.local(db, identifier)
            if record and record["status"] == "checking_risk":
                record.update(status="risk_rejected", reason="intent_cancelled")
                self.save(db, record, "alpaca_risk_rejected")
                return record
        record = self.reconcile(identifier)
        if not record or record["status"] in TERMINAL:
            return record
        if "broker_id" not in record or record.get("reconciliation") == "unconfirmed":
            return record
        try:
            self.request(f"/v2/orders/{record['broker_id']}", method="DELETE")
        except ProviderError:
            pass
        return self.reconcile(identifier)

    def halt(self):
        with self.store.transaction() as db:
            state = self.store.state(db, self.tenant)
            state["alpaca_halted"] = True
            self.store.save(db, self.tenant, state)
            pending = []
            for record in self.store.list(db, self.tenant, "alpaca_order"):
                if record["status"] == "checking_risk":
                    record.update(status="risk_rejected", reason="kill_switch")
                    self.save(db, record, "alpaca_risk_rejected")
                elif record["status"] not in TERMINAL:
                    pending.append(record["client_order_id"])
            self.store.receipt(db, self.tenant, "alpaca_kill_switch", {"venue": "alpaca_paper"})
        return {"halted": True, "orders": [self.cancel(identifier) for identifier in pending]}
