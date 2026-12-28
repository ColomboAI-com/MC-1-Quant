# Execution integration

The preview uses a local deterministic fill engine to keep offline installation
small and allow an SQLite transaction to cover risk, cash, positions, fills and
receipts.

| Candidate | License | Evaluation |
|---|---|---|
| [NautilusTrader](https://github.com/nautechsystems/nautilus_trader) | LGPL-3.0 | Event-driven, Rust-native trading engine. Candidate behind an execution boundary after license and lifecycle review. |
| [QuantConnect LEAN](https://github.com/QuantConnect/Lean) | Apache-2.0 | Python and C# strategy engine. Candidate for research or execution interoperability after runtime and adapter contract qualification. |

Neither engine is bundled or qualified. A future adapter acceptance run must
reconcile broker order identifiers, partial fills, cancellations, outages,
restarts and unknown outcomes. It must enforce the same independent policy
before submission and prevent external broker execution from preceding the
local authorization decision.

The [MC-1 Trust SDK](https://github.com/ColomboAI-com/mc1-trust-sdk) is publicly
available under Apache-2.0. This preview does not make calls to that service.
MC-1 Memory Fabric, model orchestration, Inference, Execution Cloud, Agent Guard
and other ColomboAI services were left outside the public release pending
validated service interfaces, credentials and publishing clearance.
