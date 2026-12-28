"""Run against a configured local server using an existing trader or operator token."""
import json
import os

from quant.client import QuantClient

client = QuantClient("http://127.0.0.1:8000", os.environ["MC1_QUANT_TOKEN"])
market = client.market("ATLAS")
hypothesis = client.hypothesis(symbol="ATLAS", strategy="momentum")
result = client.backtest(symbol="ATLAS", strategy="momentum")
simulation = client.simulation(symbol="ATLAS", scenario="crash")
check = client.risk(symbol="ATLAS", side="buy", quantity=1)
print(json.dumps({"regime": market["regime"], "hypothesis": hypothesis["claim"],
                  "synthetic_return": result["return"], "crash_simulation": simulation,
                  "risk": check}, indent=2))
