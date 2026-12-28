"""Deterministic admission policy for the local paper account."""

from decimal import Decimal

STARTING_CASH = Decimal(100000)
POLICY = {
    "version": 1,
    "max_position": "0.10",
    "max_gross": "0.35",
    "max_order": "5000",
    "max_drawdown": "0.05",
    "max_orders_per_tick": 10,
    "max_participation": "0.02",
    "max_price_deviation": "0.10",
    "fee_bps": 2,
    "slippage_bps": 5,
}


def decimal(value):
    return Decimal(str(value))


def fill_price(mark, side):
    impact = decimal(POLICY["slippage_bps"]) / 10000
    return mark * (1 + impact if side == "buy" else 1 - impact)


def check(order, snapshot):
    mark = snapshot["marks"].get(order["symbol"])
    if snapshot["halted"]:
        return ["kill_switch"]
    if mark is None or snapshot["stale"]:
        return ["missing_or_stale_market_data"]
    qty = order["quantity"]
    held = snapshot["positions"].get(order["symbol"], 0)
    direction = 1 if order["side"] == "buy" else -1
    price = fill_price(mark, order["side"])
    limit = decimal(order["limit"]) if order["limit"] is not None else None
    projected = held + direction * qty
    gross = sum(snapshot["marks"][s] * q for s, q in snapshot["positions"].items())
    equity = snapshot["cash"] + gross
    cost = price * qty * (1 + decimal(POLICY["fee_bps"]) / 10000)
    reasons = []
    if limit is not None and abs(limit / mark - 1) > decimal(POLICY["max_price_deviation"]):
        reasons.append("price_deviation")
    if snapshot["orders_at_tick"] >= POLICY["max_orders_per_tick"]:
        reasons.append("order_rate")
    if qty > snapshot["volume"][order["symbol"]] * decimal(POLICY["max_participation"]):
        reasons.append("liquidity")
    if projected < 0:
        reasons.append("short_position")
    if mark * qty > decimal(POLICY["max_order"]):
        reasons.append("order_size")
    if direction > 0:
        if equity <= snapshot["peak"] * (1 - decimal(POLICY["max_drawdown"])):
            reasons.append("drawdown")
        if cost > snapshot["cash"]:
            reasons.append("cash")
        if projected * mark > equity * decimal(POLICY["max_position"]):
            reasons.append("position_limit")
        if gross + qty * mark > equity * decimal(POLICY["max_gross"]):
            reasons.append("gross_limit")
    return reasons
