"""Public provider and credential-gated integration routes."""

import json
import os
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .alpaca import AlpacaPaper, PaperConflict, PaperUnavailable
from .colombo import ColomboServices
from .feeds import LiveFeeds
from .market import backtest, bar_records
from .provider_http import ProviderError
from .store import digest

CoinbaseProduct = Literal["BTC-USD", "ETH-USD"]
FredSeries = Literal["DFF", "DGS10", "CPIAUCSL", "UNRATE"]
Cik = Literal["0000320193", "0000789019", "0001652044"]
PaperId = Annotated[str, Field(pattern=r"^mc1q-[a-f0-9]{40}$")]


class PaperOrder(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: Literal["SPY", "QQQ", "IWM"]
    quantity: int = Field(strict=True, ge=1, le=5)
    limit_price: Decimal = Field(gt=0, le=1500, max_digits=6, decimal_places=2)


def external(operation, *args):
    try:
        return operation(*args)
    except (ProviderError, KeyError, IndexError, TypeError, ValueError):
        raise HTTPException(502, "Upstream provider unavailable or returned invalid data") from None


def require(service, configured_tenant, tenant):
    if not service:
        raise HTTPException(503, "Integration is not configured")
    if tenant != configured_tenant:
        raise HTTPException(404, "Integration not found")


def install(app, store, reader, trader, operator, *, feeds=None, broker=None, services=None):
    if feeds is None and os.getenv("MC1_QUANT_LIVE_FEEDS") == "true":
        feeds = LiveFeeds.from_environment()
    broker = broker if broker is not None else AlpacaPaper.from_environment(store)
    services = services if services is not None else ColomboServices.from_environment()
    if broker and services.trust:
        if broker.tenant != services.tenant:
            raise ValueError("Trust-enforced paper trading requires matching tenant bindings")
        broker.authorize = services.decision
    app.state.alpaca_paper = broker

    def public_feeds():
        if feeds is None:
            raise HTTPException(503, "Live data feeds are disabled")
        return feeds

    @app.get("/v1/integrations")
    def integrations(tenant: str = reader):
        return {
            "live_feeds_enabled": feeds is not None,
            "sec_configured": bool(feeds and feeds.sec_contact),
            "broker_paper_configured": bool(broker and broker.tenant == tenant),
            "mc1_inference_configured": bool(services.inference and services.tenant == tenant),
            "mc1_trust_configured": bool(services.trust and services.tenant == tenant),
            "mc1_memory_configured": bool(services.memory and services.tenant == tenant),
        }

    @app.get("/v1/live/crypto/{product}/ticker")
    def ticker(product: CoinbaseProduct, tenant: str = reader):
        return external(public_feeds().ticker, product)

    @app.get("/v1/live/crypto/{product}/candles")
    def candles(product: CoinbaseProduct, tenant: str = reader):
        return external(public_feeds().candles, product)

    @app.get("/v1/live/macro/{series}")
    def macro(series: FredSeries, tenant: str = reader):
        return external(public_feeds().macro, series)

    @app.get("/v1/live/filings/{cik}")
    def filings(cik: Cik, tenant: str = reader):
        live = public_feeds()
        if not live.sec_contact:
            raise HTTPException(503, "SEC program contact is not configured")
        return external(live.filings, cik)

    @app.post("/v1/live/crypto/{product}/research")
    def crypto_research(product: CoinbaseProduct, tenant: str = trader):
        bars = external(public_feeds().research_bars, product)
        return {
            "mode": "historical_market_data",
            "symbol": product,
            "data_hash": digest(bar_records(bars)),
            "knowledge_time_assumption": "closed candle availability at interval end",
            **backtest(bars, "momentum", window=20, cost_bps=12),
        }

    def paper(tenant, action, *args):
        require(broker, broker.tenant if broker else None, tenant)
        try:
            return action(*args)
        except PaperConflict as error:
            raise HTTPException(409, str(error)) from None

    @app.get("/v1/brokers/alpaca-paper/account")
    def account(tenant: str = operator):
        require(broker, broker.tenant if broker else None, tenant)
        try:
            result = broker.account()
        except (ProviderError, PaperUnavailable, KeyError, TypeError, ValueError):
            raise HTTPException(502, "Alpaca paper account is unavailable") from None
        return {"mode": "broker_paper", "status": result["status"], "currency": result["currency"]}

    @app.post("/v1/brokers/alpaca-paper/orders", status_code=201)
    def submit(
        order: PaperOrder,
        key: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=128)],
        tenant: str = trader,
    ):
        require(broker, broker.tenant if broker else None, tenant)
        payload = {
            "symbol": order.symbol,
            "quantity": order.quantity,
            "limit_price": format(order.limit_price, ".2f"),
        }
        return paper(tenant, broker.submit, payload, key)

    @app.get("/v1/brokers/alpaca-paper/orders/{identifier}")
    def reconcile(identifier: PaperId, tenant: str = reader):
        require(broker, broker.tenant if broker else None, tenant)
        result = paper(tenant, broker.reconcile, identifier)
        if result is None:
            raise HTTPException(404, "Paper order not found")
        return result

    @app.post("/v1/brokers/alpaca-paper/orders/{identifier}/cancel")
    def cancel(identifier: PaperId, tenant: str = trader):
        require(broker, broker.tenant if broker else None, tenant)
        result = paper(tenant, broker.cancel, identifier)
        if result is None:
            raise HTTPException(404, "Paper order not found")
        return result

    @app.post("/v1/brokers/alpaca-paper/halt")
    def halt(tenant: str = operator):
        require(broker, broker.tenant if broker else None, tenant)
        return paper(tenant, broker.halt)

    @app.get("/v1/integrations/mc1/inference")
    def model_status(tenant: str = operator):
        require(services.inference, services.tenant, tenant)
        return external(services.models)

    @app.post("/v1/integrations/mc1/inference/summary")
    def summarize(symbol: Literal["ATLAS", "MERIDIAN", "NOVA"], tenant: str = operator):
        require(services.inference, services.tenant, tenant)
        with store.transaction() as db:
            bar = store.market(store.state(db, tenant), symbol)[-1]
        context = json.dumps({"source": "synthetic", "symbol": symbol, "close": bar.close, "time": bar.time})
        return external(services.summarize, context)

    @app.get("/v1/integrations/mc1/trust")
    def trust(tenant: str = operator):
        require(services.trust, services.tenant, tenant)
        return external(services.decision)

    @app.post("/v1/integrations/mc1/memory/receipts/{identifier}")
    def archive(identifier: str, tenant: str = operator):
        require(services.memory, services.tenant, tenant)
        with store.transaction() as db:
            receipt = store.get(db, tenant, "receipt", identifier)
            if receipt is None:
                raise HTTPException(404, "Receipt not found")
            archived = store.get(db, tenant, "memory_receipt", identifier)
            if archived is not None:
                return archived
        archived = external(services.archive_receipt_head, receipt)
        with store.transaction() as db:
            store.put(db, tenant, "memory_receipt", identifier, archived)
        return archived
