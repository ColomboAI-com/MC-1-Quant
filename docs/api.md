# API quickstart

All routes except health, static files and OpenAPI require a bearer token.
A credential maps to exactly one tenant and one role. A reader can inspect
markets, portfolios and receipts. A trader can also run research, advance
replay and submit or cancel simulated orders. An operator can also halt a tenant.
The operator halt survives restarts and this preview exposes no reset route.

The OpenAPI schema is available at `/openapi.json`. For a small example, run
`uv run --locked python examples/research.py` in a shell with
`MC1_QUANT_TOKEN` set to a trader or operator token. Run
`uv run --locked python examples/paper_order.py` to submit a one-unit
simulated order. Reuse the same Idempotency-Key when retrying the same intent.
An HTTP 201 response includes the resulting order state, which can be rejected.

The TypeScript client uses native Fetch. Compile it using
`tsc --strict --target es2022 --module es2022 sdk/client.ts`.
See its `request` method for access to additional OpenAPI operations.

For WebSocket snapshots connect to `/v1/events?symbol=ATLAS`, send the bearer
token as the first text frame within five seconds, then send `snapshot`.
The server replies with a market_snapshot event. Requests share the daily replay
cursor for the authenticated tenant. Idle WebSockets close after 30 seconds.

## Bring a local CSV into a research script

The CSV parser accepts symbol, time, known, close, volume. The two timestamps
must contain offsets. Use one symbol per call to the backtest.

```python
from quant.market import backtest, load_csv

bars = [bar for bar in load_csv("private.csv") if bar.symbol == "ATLAS"]
print(backtest(bars, "momentum", window=20, cost_bps=12))
```
