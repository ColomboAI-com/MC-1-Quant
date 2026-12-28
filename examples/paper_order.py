"""Submit a one-unit order to the local simulator."""
import os

from quant.client import QuantClient

client = QuantClient("http://127.0.0.1:8000", os.environ["MC1_QUANT_TOKEN"])
order = client.paper_order(symbol="ATLAS", side="buy", quantity=1, idempotency_key="example-buy-atlas-001")
print(order)
