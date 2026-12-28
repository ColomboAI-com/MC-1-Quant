"""Authenticated local research and paper execution API."""

import json
import os
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from .integration_api import install
from .market import STRATEGIES, SYMBOLS, backtest, bar_records, regime, stress, synthetic, walk_forward
from .risk import POLICY, check, decimal
from .store import Store, digest, verify

Symbol = Literal["ATLAS", "MERIDIAN", "NOVA"]
Strategy = Literal["cash", "momentum", "mean_reversion", "volatility_target", "regime_adaptive"]
ROLES = {"reader": 0, "trader": 1, "operator": 2}
bearer = HTTPBearer(auto_error=False)


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Order(Request):
    symbol: Symbol
    side: Literal["buy", "sell"]
    quantity: int = Field(gt=0, le=100000, strict=True)
    limit: float | None = Field(default=None, gt=0, le=1000000)


class Research(Request):
    symbol: Symbol = "ATLAS"
    strategy: Strategy = "momentum"
    window: int = Field(default=20, ge=2, le=120)
    cost_bps: int = Field(default=12, ge=0, le=500)


class Simulation(Request):
    symbol: Symbol = "ATLAS"
    scenario: Literal["crash", "volatility", "bootstrap"] = "crash"
    seed: int = Field(default=42, ge=0, le=2**32 - 1)
    trials: int = Field(default=500, ge=20, le=5000)


class Replay(Request):
    steps: int = Field(default=1, ge=1, le=30)


class StrategyRegistration(Research):
    name: str = Field(min_length=1, max_length=80)


class Belief(Request):
    symbol: Symbol
    claim: str = Field(min_length=1, max_length=500)
    confidence: float = Field(ge=0, le=1)
    supersedes: str | None = Field(default=None, max_length=80)


def create_app(database=None, credentials=None, *, feeds=None, broker=None, services=None):
    credentials = (
        credentials if credentials is not None else json.loads(os.getenv("MC1_QUANT_CREDENTIALS", "{}"))
    )
    if not isinstance(credentials, dict):
        raise TypeError("MC1_QUANT_CREDENTIALS must be a JSON object")
    for token, identity in credentials.items():
        if (
            not isinstance(token, str)
            or len(token) < 24
            or not token.isascii()
            or not isinstance(identity, dict)
            or identity.get("role") not in ROLES
            or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", str(identity.get("tenant", "")))
        ):
            raise ValueError("Invalid MC1_QUANT_CREDENTIALS entry")

    app = FastAPI(
        title="ColomboAI MC-1 Quant",
        version="0.2.0",
        description="Synthetic market replay, reproducible research and local paper execution.",
    )
    store = Store(database or os.getenv("MC1_QUANT_DB", "mc1-quant.db"), synthetic())
    rate = defaultdict(deque)
    rate_lock = threading.Lock()

    def authenticate(token):
        if not token or not token.isascii() or len(token) > 1024:
            raise HTTPException(401, "Bearer token required", headers={"WWW-Authenticate": "Bearer"})
        matched = None
        for configured in credentials:
            if secrets.compare_digest(configured, token):
                matched = configured
        if matched is None:
            raise HTTPException(401, "Invalid bearer token", headers={"WWW-Authenticate": "Bearer"})
        with rate_lock:
            now = time.monotonic()
            entries = rate[matched]
            while entries and entries[0] <= now - 60:
                entries.popleft()
            if len(entries) >= 180:
                raise HTTPException(429, "Request rate exceeded")
            entries.append(now)
        return credentials[matched]

    def tenant_for(role):
        def authorize(auth: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]):
            identity = authenticate(auth.credentials if auth else "")
            if ROLES[identity["role"]] < ROLES[role]:
                raise HTTPException(403, "Insufficient permissions")
            return identity["tenant"]

        return Depends(authorize)

    reader, trader, operator = [tenant_for(role) for role in ROLES]

    def existing(db, tenant, kind, identifier):
        item = store.get(db, tenant, kind, identifier)
        if item is None:
            raise HTTPException(404, f"{kind.capitalize()} not found")
        return item

    def save_record(db, tenant, kind, result):
        identifier = str(uuid4())
        record = {"id": identifier, **result}
        store.put(db, tenant, kind, identifier, record)
        return record

    @app.get("/v1/health")
    def health():
        return {"status": "ok", "mode": "local_paper", "version": app.version}

    @app.get("/v1/system/status")
    def system(tenant: str = reader):
        with store.transaction() as db:
            state = store.state(db, tenant)
            return {
                **health(),
                "tick": state["tick"],
                "last_tick": store.last_tick,
                "halted": state["halted"],
                "clock": store.snapshot(db, tenant, state)["clock"],
                "cost_metrics": None,
                "providers": ["synthetic", "local_paper"],
            }

    @app.get("/v1/markets")
    def markets(tenant: str = reader):
        with store.transaction() as db:
            state = store.state(db, tenant)
            return [bar_records(store.market(state, symbol)[-1:])[0] for symbol in SYMBOLS]

    @app.get("/v1/markets/{symbol}/state")
    def market(symbol: Symbol, tenant: str = reader):
        with store.transaction() as db:
            bars = store.market(store.state(db, tenant), symbol)
            return {"symbol": symbol, "bars": bar_records(bars), "regime": regime(bars)}

    @app.get("/v1/regimes")
    def regimes(tenant: str = reader):
        with store.transaction() as db:
            state = store.state(db, tenant)
            return {symbol: regime(store.market(state, symbol)) for symbol in SYMBOLS}

    @app.get("/v1/regimes/history")
    def history(symbol: Symbol = "ATLAS", tenant: str = reader):
        with store.transaction() as db:
            bars = store.market(store.state(db, tenant), symbol)
            return [{"time": bar.time, **regime(bars[: index + 1])} for index, bar in enumerate(bars)]

    @app.post("/v1/replay", status_code=200)
    def replay(request: Replay, tenant: str = trader):
        with store.transaction() as db:
            state = store.advance(db, tenant, request.steps)
            return {"tick": state["tick"], "last_tick": store.last_tick}

    @app.get("/v1/world/beliefs")
    def beliefs(tenant: str = reader):
        with store.transaction() as db:
            return store.list(db, tenant, "belief")

    @app.post("/v1/world/beliefs", status_code=201)
    def revise(request: Belief, tenant: str = trader):
        with store.transaction() as db:
            if request.supersedes:
                parent = existing(db, tenant, "belief", request.supersedes)
                if parent["symbol"] != request.symbol:
                    raise HTTPException(409, "Belief revisions must preserve the instrument")
            bar = store.market(store.state(db, tenant), request.symbol)[-1]
            return save_record(
                db,
                tenant,
                "belief",
                {
                    **request.model_dump(),
                    "event_time": bar.time,
                    "knowledge_time": bar.known,
                    "evidence": bar_records([bar]),
                },
            )

    @app.post("/v1/research/hypotheses", status_code=201)
    def hypothesis(request: Research, tenant: str = trader):
        with store.transaction() as db:
            bars = store.market(store.state(db, tenant), request.symbol)
            state = regime(bars)
            direction = "abstain" if state["label"] in {"uncertain", "high_volatility"} else "evaluate"
            return save_record(
                db,
                tenant,
                "hypothesis",
                {
                    "model": "deterministic-v1",
                    "market_regime": state["label"],
                    "claim": f"{request.strategy} for {request.symbol} will outperform cash net of costs in forward replay",
                    "supporting_evidence": bar_records(bars[-1:]),
                    "contradicting_evidence": [
                        {
                            "annualized_volatility": state["volatility"],
                            "structural_break_score": state["break_score"],
                        }
                    ],
                    "assumptions": ["Synthetic closing prices", "Research only"],
                    "confidence": state["confidence"],
                    "expected_horizon": "60 observed bars",
                    "proposed_strategy": request.model_dump(),
                    "recommendation": direction,
                    "invalidation_conditions": ["Nonpositive out-of-sample return"],
                    "risk_constraints": POLICY,
                    "evaluation_plan": {"method": "walk_forward", "baseline": "cash"},
                },
            )

    @app.get("/v1/research/hypotheses/{identifier}")
    def get_hypothesis(identifier: str, tenant: str = reader):
        with store.transaction() as db:
            return existing(db, tenant, "hypothesis", identifier)

    @app.get("/v1/strategies")
    def strategies(tenant: str = reader):
        with store.transaction() as db:
            return {"builtins": STRATEGIES, "registered": store.list(db, tenant, "strategy")}

    @app.post("/v1/strategies", status_code=201)
    def register(request: StrategyRegistration, tenant: str = trader):
        with store.transaction() as db:
            recipe = request.model_dump()
            return save_record(
                db, tenant, "strategy", {**recipe, "version": digest(recipe), "stage": "research"}
            )

    @app.post("/v1/backtests", status_code=201)
    def run_backtest(request: Research, tenant: str = trader):
        with store.transaction() as db:
            bars = store.market(store.state(db, tenant), request.symbol)
        result = backtest(bars, request.strategy, request.window, request.cost_bps)
        folds = walk_forward(bars, request.strategy, request.cost_bps)
        warnings = []
        if not folds:
            warnings.append("Insufficient history for an out-of-sample fold")
        if any(fold["return"] <= 0 for fold in folds):
            warnings.append("At least one out-of-sample fold failed to outperform cash")
        if request.cost_bps == 0:
            warnings.append("Zero transaction costs")
        with store.transaction() as db:
            return save_record(
                db,
                tenant,
                "backtest",
                {
                    **result,
                    "mode": "synthetic",
                    "data_hash": digest(bar_records(bars)),
                    "walk_forward": folds,
                    "critic": warnings,
                },
            )

    @app.get("/v1/backtests/{identifier}")
    def get_backtest(identifier: str, tenant: str = reader):
        with store.transaction() as db:
            return existing(db, tenant, "backtest", identifier)

    @app.post("/v1/simulations", status_code=201)
    def run_simulation(request: Simulation, tenant: str = trader):
        with store.transaction() as db:
            bars = store.market(store.state(db, tenant), request.symbol)
        result = stress(bars, request.scenario, request.seed, request.trials)
        with store.transaction() as db:
            return save_record(
                db,
                tenant,
                "simulation",
                {**result, "mode": "synthetic", "data_hash": digest(bar_records(bars))},
            )

    @app.get("/v1/simulations/{identifier}")
    def get_simulation(identifier: str, tenant: str = reader):
        with store.transaction() as db:
            return existing(db, tenant, "simulation", identifier)

    @app.get("/v1/portfolios")
    def portfolios(tenant: str = reader):
        with store.transaction() as db:
            state = store.state(db, tenant)
            snapshot = store.snapshot(db, tenant, state)
            exposure = sum(snapshot["marks"][s] * q for s, q in state["positions"].items())
            return [
                {
                    "id": "paper",
                    "mode": "paper",
                    "cash": state["cash"],
                    "positions": state["positions"],
                    "gross_exposure": str(exposure),
                    "equity": str(decimal(state["cash"]) + exposure),
                    "equal_weight_research": {symbol: 0.1 for symbol in SYMBOLS},
                    "research_cash_weight": 0.7,
                }
            ]

    @app.get("/v1/portfolios/{identifier}/risk")
    def portfolio_risk(identifier: str, tenant: str = reader):
        if identifier != "paper":
            raise HTTPException(404, "Portfolio not found")
        with store.transaction() as db:
            state = store.state(db, tenant)
            return {
                "policy": POLICY,
                "halted": state["halted"],
                "reconciliation": store.reconcile(db, tenant),
            }

    @app.post("/v1/risk/evaluate")
    def evaluate(order: Order, tenant: str = reader):
        with store.transaction() as db:
            reasons = check(order.model_dump(), store.snapshot(db, tenant, store.state(db, tenant)))
            return {"allowed": not reasons, "reasons": reasons, "policy": POLICY["version"]}

    @app.post("/v1/orders/paper", status_code=201)
    def submit(
        order: Order,
        key: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=128)],
        tenant: str = trader,
    ):
        try:
            with store.transaction() as db:
                return store.submit(db, tenant, order.model_dump(), key)
        except ValueError as error:
            raise HTTPException(409, str(error)) from error

    @app.get("/v1/orders")
    def orders(tenant: str = reader):
        with store.transaction() as db:
            return store.list(db, tenant, "order")

    @app.get("/v1/orders/{identifier}")
    def get_order(identifier: str, tenant: str = reader):
        with store.transaction() as db:
            return existing(db, tenant, "order", identifier)

    @app.post("/v1/orders/{identifier}/cancel")
    def cancel(identifier: str, tenant: str = trader):
        with store.transaction() as db:
            order = existing(db, tenant, "order", identifier)
            if order["status"] == "cancelled":
                return order
            if order["status"] not in {"open", "partial"}:
                raise HTTPException(409, "Order cannot be cancelled in its current state")
            order["status"] = "cancelled"
            store.put(db, tenant, "order", identifier, order)
            store.order_receipt(db, tenant, "cancel_order", order, store.state(db, tenant))
            return order

    @app.post("/v1/emergency/kill-switch")
    def halt(tenant: str = operator):
        with store.transaction() as db:
            state = store.state(db, tenant)
            if not state["halted"]:
                state["halted"] = True
                store.save(db, tenant, state)
                for order in store.list(db, tenant, "order"):
                    if order["status"] in {"open", "partial"}:
                        order["status"] = "cancelled"
                        order["reasons"] = ["kill_switch"]
                        store.put(db, tenant, "order", order["id"], order)
                        store.order_receipt(db, tenant, "kill_cancel", order, state)
                store.receipt(db, tenant, "kill_switch", {"halted": True, "authorization": "operator"})
        broker = app.state.alpaca_paper
        if broker and broker.tenant == tenant:
            return {"halted": True, "broker_paper": broker.halt()}
        return {"halted": True}

    @app.get("/v1/trust/receipts")
    def receipts(tenant: str = reader):
        with store.transaction() as db:
            return store.list(db, tenant, "receipt")

    @app.get("/v1/trust/verify/{identifier}")
    def verify_receipt(identifier: str, tenant: str = reader):
        with store.transaction() as db:
            record = existing(db, tenant, "receipt", identifier)
            return {
                "id": identifier,
                "valid": verify(store.list(db, tenant, "receipt")),
                "hash": record["hash"],
            }

    @app.websocket("/v1/events")
    async def events(socket: WebSocket, symbol: Annotated[Symbol, Query()] = "ATLAS"):
        import asyncio

        await socket.accept()
        try:
            token = await asyncio.wait_for(socket.receive_text(), timeout=5)
            tenant = authenticate(token)["tenant"]
            while True:
                request = await asyncio.wait_for(socket.receive_text(), timeout=30)
                if request != "snapshot":
                    await socket.close(1008)
                    return
                authenticate(token)
                # Offload SQLite access while servicing other websocket connections.
                payload = await asyncio.to_thread(market, symbol, tenant)
                await socket.send_json({"type": "market_snapshot", "data": payload})
        except (HTTPException, TimeoutError):
            await socket.close(1008)
        except WebSocketDisconnect:
            return

    install(app, store, reader, trader, operator, feeds=feeds, broker=broker, services=services)
    app.mount("/", StaticFiles(directory=Path(__file__).with_name("static"), html=True), name="dashboard")
    return app
