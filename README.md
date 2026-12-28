# ColomboAI MC-1 Quant

MC-1 Quant is an open-source preview for adaptive market research and governed
paper execution. Run a synthetic market replay, compare strategies after
transaction costs, evaluate stress scenarios and trace every order to an
independent risk decision. No paid data feed, model key or broker account is
required.

## Start locally

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and Python
3.11 or newer. Run these commands from the repository root.

PowerShell

```powershell
uv sync --locked
$env:MC1_QUANT_TOKEN = uv run --locked mc1-quant token
$env:MC1_QUANT_CREDENTIALS = ConvertTo-Json -Compress -InputObject @{
  ($env:MC1_QUANT_TOKEN) = @{ tenant = "demo"; role = "operator" }
}
uv run --locked mc1-quant serve
```

Bash

```bash
uv sync --locked
export MC1_QUANT_TOKEN="$(uv run --locked mc1-quant token)"
export MC1_QUANT_CREDENTIALS="{\"$MC1_QUANT_TOKEN\":{\"tenant\":\"demo\",\"role\":\"operator\"}}"
uv run --locked mc1-quant serve
```

Open <http://127.0.0.1:8000> and use the token generated in the same shell.
The API explorer is at <http://127.0.0.1:8000/docs>. To run the server in Docker
with the credentials configured as above, start it with `docker compose up --build`.

## Reproduce the workflow

1. Connect the dashboard, inspect the regime and advance the replay past tick 180.
2. Run a momentum backtest in Strategy Laboratory. Examine its walk-forward
   folds, net return, drawdown, and critic warnings.
3. Run a crash in Simulation Studio and compare the modeled tail estimates.
4. Submit a small order in Paper Execution. Confirm the ledger and risk checks
   in Portfolio & Risk.
5. Verify the receipt chain in Trust Center and export it for independent checking.

```console
uv run --locked mc1-quant verify mc1-quant-receipts.json
uv run --locked mc1-quant benchmark
uv run --locked pytest
```

Independent verification can check the chain against an externally retained head
via `--expected-head HASH`. It verifies record integrity. Synthetic returns
carry no claim about realized performance.

## Developer and institutional access

See the [product page](https://colomboai-com.github.io/MC-1-Quant/) and the
[live feed and integration guide](docs/integrations.md) for Coinbase, FRED,
SEC EDGAR, Alpaca paper, and the credential-gated ColomboAI adapters.
The Python client ships in `quant.client`. The TypeScript client is in
[`sdk/client.ts`](sdk/client.ts). See the [API guide](docs/api.md), the
[architecture and limits](docs/architecture.md), and the
[benchmark output](docs/benchmark.json).

For institutional evaluations, open a GitHub discussion if available or use
[ColomboAI’s website](https://colomboai.com/) to identify a contact channel.
Avoid posting portfolio records, credentials or proprietary datasets in public.

Licensed under the [Apache License 2.0](LICENSE). See [Security](SECURITY.md)
for deployment and disclosure guidance.
