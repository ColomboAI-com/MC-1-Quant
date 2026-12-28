# Live feeds and broker paper trading

Offline replay remains the default. Set `MC1_QUANT_LIVE_FEEDS=true` on a private
Quant deployment to enable outbound read requests. An authorized reader can then use:

- `GET /v1/live/crypto/{product}/ticker` and `/candles` for BTC-USD and ETH-USD.
  The ticker carries provider event time and observed ingest time. A quote older
  than 60 seconds is marked stale. Daily candle history drops in-progress bars.
  `POST /v1/live/crypto/{product}/research` runs an isolated historical replay
  with a closed-bar availability assumption. It never uses the paper inventory.
- `GET /v1/live/macro/{series}` for DFF, DGS10, CPIAUCSL and UNRATE. A registered
  `FRED_API_KEY` enables the FRED API. Without it the adapter reads the public
  graph CSV. Macro data are latest snapshots and are excluded from point-in-time
  backtests because values can be revised.
- `GET /v1/live/filings/{cik}` for Apple, Microsoft and Alphabet. Set
  `MC1_QUANT_SEC_USER_AGENT` to the application name and designated operator
  contact as required by SEC fair access. This adapter returns filing metadata,
  including acceptance timestamps. It does not scrape document contents.

Enable feeds only where your data entitlements permit the intended use.
The public product site has no provider data API or provider credentials.

## Alpaca

Set `MC1_QUANT_ALPACA_TENANT`, `MC1_QUANT_ALPACA_ACCOUNT_ID`, `APCA_API_KEY_ID`
and `APCA_API_SECRET_KEY` for a dedicated Alpaca paper account. Mount
the values from your deployment secret manager. The order origin is fixed to
`https://paper-api.alpaca.markets`. The account UUID and tenant must match.
Keep independent trading clients out of this paper account.

The preview admits US market-hours, whole-share day limit buys for SPY, QQQ
and IWM only. It checks cash, marked exposure, daily loss, unresolved orders,
and freshness and spread of the Alpaca IEX quote. This initial adapter caps
each intent at five shares and $1,500. It uses buy-only admission and does
not provide automatic exits or a live venue. Cash and positions in the local
replay account remain separate from broker state.

The broker routes are `/v1/brokers/alpaca-paper/account`,
`/orders`, `/orders/{client_order_id}`, `/orders/{client_order_id}/cancel`
and `/halt` under that prefix. Submit with an Idempotency-Key header.
The durable intent is saved before broker dispatch. After an ambiguous submit
result the server reconciles by the same client order ID and never automatically
sends another POST. Keep the workspace blocked on an unconfirmed dispatch until
the broker state is established. Operators can halt admissions and request
cancellations. An unresolved cancellation is reported as unconfirmed and has
to be checked with the broker. The global emergency halt also halts the bound
broker tenant and requests cancellation of its tracked open orders.

## ColomboAI

All adapters bind to `MC1_QUANT_SERVICE_TENANT`. Provision narrowly scoped
credentials through the deployment secret manager. Origins are bare HTTPS
origins. Each service requires its own complete set of configuration values.

| Service | Environment variables | Integration behavior |
|---|---|---|
| MC-1 Control Plane / Inference | `MC1_QUANT_INFERENCE_ORIGIN`, `MC1_QUANT_INFERENCE_TOKEN`, `MC1_QUANT_INFERENCE_MODEL` | List the configured model and generate an operator-requested, read-only summary from a synthetic observation. The response cannot invoke trading tools. |
| MC-1 Trust | `MC1_QUANT_TRUST_ORIGIN`, `MC1_QUANT_TRUST_TOKEN`, `MC1_QUANT_TRUST_AGENT_ID` | Request `quant.paper.submit` on behalf of the configured agent. When enabled for broker paper, a deny, outage or malformed result blocks submission. |
| MC-1 Memory Fabric | `MC1_QUANT_MEMORY_ORIGIN`, `MC1_QUANT_MEMORY_TOKEN`, `MC1_QUANT_MEMORY_NAMESPACE` | Export an operator-selected receipt head to the provisioned namespace. The export contains the receipt identifier, sequence and hash. It omits the underlying order and market payload. |

## Qualification

Set `MC1_QUANT_TOKEN` to an operator token for the bound workspace and run
`uv run --locked python examples/qualify_integrations.py`. The script exercises
live providers and the read-only account and service checks available to the
environment. Unconfigured adapters are reported separately.

To qualify a dedicated broker sandbox, compare the account UUID, then use an
operator-approved one-share intent during a supported trading session. Check
the client order ID at the broker, reconcile and cancel if it is still open,
then verify the resulting receipts and test the paper kill switch. Review any
positions left in the paper account through the broker console.

For MC-1 services, use a staging project to validate an inference summary,
positive and negative Trust decisions, and a receipt-head write. Inspect the
Memory Fabric record in the approved namespace. Confirm the broker rejects
submission whenever configured Trust denies or is unreachable. Fixture tests
and provider availability alone do not confer market, security, or live-trading
qualification.

Provider references:
[Coinbase Exchange REST](https://docs.cdp.coinbase.com/api-reference/exchange-api/rest-api/products/get-product-ticker),
[FRED](https://fred.stlouisfed.org/docs/api/fred/series_observations.html),
[SEC EDGAR](https://www.sec.gov/search-filings/edgar-application-programming-interfaces),
[Alpaca paper trading](https://docs.alpaca.markets/us/docs/paper-trading).
