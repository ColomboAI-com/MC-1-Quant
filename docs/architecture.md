# Architecture

The offline application runs as one FastAPI process with a SQLite write lock
around each state transition. A deterministic synthetic feed supplies three
daily price streams. Every replay tenant gets its own clock and positions.

Market state supplies the deterministic regime classifier, hypotheses, strategy
research and stress tests. The research runner books each market move against
the position selected at the preceding observed close. Strategy registration
records declarative parameters and a version. Research never activates orders.

Paper orders run through role authorization and independent numeric risk checks.
Submission, idempotency, fills, cash, position and audit state commit together.
An open or partially filled order is rechecked on each replay tick. The operator
kill switch durably halts the tenant and cancels open orders in the transaction.
A reconciler rebuilds cash and inventory from fills.

Market data use event time and knowledge time. The standalone CSV reader
normalizes these timestamps and the research functions select observations
as of a known time. Audit receipts use wall-clock creation time and link to the
replay observation used for the decision. Receipt blocks are canonical JSON
and their integrity is checked with SHA-256 and sequence validation.

## Deployment boundary

The local service has static role credentials, process-local request limits, a
single-writer database, and on-demand WebSocket snapshots. The independent
receipt verifier accepts an expected head from a separate system. Integration
with the public MC-1 Trust SDK requires a separately configured and qualified
trust service. Quant's local receipt schema is distinct from AATS records.

## Preview gaps

The HTTP replay feed ships with synthetic data. [Opt-in integrations](integrations.md)
add Coinbase Exchange snapshots, FRED data, SEC EDGAR metadata, and adapters
for Alpaca paper and selected ColomboAI services. CSV research is supported
through the Python market module. Parquet, live execution, signing, federated
identity, distributed deployment, and independent institutional qualification
remain pending.
The regime engine is a deterministic heuristic using realized volatility,
trend and a cumulative deviation score. Its confidence score is uncalibrated.

Simulation supplies bootstrap, crash and volatility-shock scenarios. It is not
a market microstructure simulator. Research exposes a small built-in strategy
library, walk-forward evaluation and simple critic checks. Statistical arbitrage,
purged validation, multiple-testing adjustment and optimizer-based allocation
are outside this release. Equal-weight research allocations are illustrative
and do not drive paper execution. Simulation VaR and expected shortfall describe
the modeled instrument scenario distribution and depend on the supplied sample.
