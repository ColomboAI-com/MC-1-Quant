# Quant Genesis benchmark

Run `uv run --locked mc1-quant benchmark` to reproduce the seeded benchmark.
The archived [JSON results](benchmark.json) contain the data digest,
configuration, walk-forward folds and bootstrap stress estimates.

| Measure | Synthetic result |
|---|---:|
| ATLAS momentum observations | 360 |
| Transaction cost assumption | 12 bps |
| Net return | -3.11% |
| Maximum drawdown | 23.19% |
| Sharpe ratio, zero risk-free rate | -0.123 |
| Walk-forward folds above cash | 0 of 4 |
| Crash simulation trials | 1,000 |
| Crash scenario modeled 95% expected shortfall | 28.40% |

The benchmark uses a seeded synthetic instrument and is intended to check
reproducibility and expose losses. It provides no evidence of investment
performance. Scenario losses depend on the selected 30-step bootstrap model
and its imposed 20% shock.
