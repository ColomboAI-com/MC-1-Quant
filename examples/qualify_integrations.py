"""Read-only environment check. Exits nonzero if an enabled check fails."""

import json
import os
from urllib.error import URLError

from quant.client import QuantClient, QuantError


def main():
    endpoint = os.getenv("MC1_QUANT_ENDPOINT", "http://127.0.0.1:8000")
    client = QuantClient(endpoint, os.environ["MC1_QUANT_TOKEN"])
    enabled = client.request("/integrations")
    results = {}

    def check(name, active, path, summarize):
        if not active:
            results[name] = {"status": "not_configured"}
            return
        try:
            results[name] = {"status": "passed", **summarize(client.request(path))}
        except (QuantError, URLError, ValueError, TypeError, KeyError, AssertionError) as error:
            results[name] = {"status": "failed", "error": getattr(error, "status", type(error).__name__)}

    def quote(payload):
        if payload["stale"] or payload["price"] <= 0:
            raise ValueError("Missing fresh quote")
        return {"source": payload["source"], "event_time": payload["event_time"]}

    def rows(key):
        def count(payload):
            length = len(payload[key])
            if not length:
                raise ValueError("Empty data")
            return {"source": payload["source"], "count": length}

        return count

    def model(payload):
        if not payload["available"]:
            raise ValueError("Configured model is not available")
        return {"model_list": "configured model present"}

    for symbol in ("BTC-USD", "ETH-USD"):
        check(symbol + "_ticker", enabled["live_feeds_enabled"], f"/live/crypto/{symbol}/ticker", quote)
        check(
            symbol + "_candles",
            enabled["live_feeds_enabled"],
            f"/live/crypto/{symbol}/candles",
            rows("candles"),
        )
    check("FRED_DFF", enabled["live_feeds_enabled"], "/live/macro/DFF", rows("observations"))
    check("SEC_EDGAR", enabled["sec_configured"], "/live/filings/0000320193", rows("filings"))
    check(
        "Alpaca_paper_account",
        enabled["broker_paper_configured"],
        "/brokers/alpaca-paper/account",
        lambda payload: {"account_status": payload["status"]},
    )
    check("MC1_inference_models", enabled["mc1_inference_configured"], "/integrations/mc1/inference", model)
    check(
        "MC1_trust_decision",
        enabled["mc1_trust_configured"],
        "/integrations/mc1/trust",
        lambda payload: {"decision": payload["decision"]},
    )
    results["MC1_memory_write"] = {
        "status": "manual_check" if enabled["mc1_memory_configured"] else "not_configured"
    }
    print(json.dumps(results, indent=2))
    return int(any(item["status"] == "failed" for item in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
