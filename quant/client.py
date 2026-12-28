"""Small Python SDK that uses the standard library."""
import json
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4


class QuantError(Exception):
    def __init__(self, status, details):
        self.status = status
        self.details = details
        super().__init__(f"MC-1 Quant HTTP {status}: {details}")


class QuantClient:
    def __init__(self, endpoint, token, timeout=30):
        parsed = urlsplit(endpoint)
        if parsed.scheme != "https" and not (
            parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        ):
            raise ValueError("Use HTTPS or a loopback endpoint")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("Invalid endpoint")
        self.endpoint = endpoint.rstrip("/")
        self.token = token
        self.timeout = timeout

    def request(self, path, payload=None, headers=None):
        if not path.startswith("/") or path.startswith("//"):
            raise ValueError("Use a relative API path beginning with /")
        request = Request(
            self.endpoint + "/v1" + path,
            data=None if payload is None else json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", **(headers or {})},
        )
        request.add_unredirected_header("Authorization", f"Bearer {self.token}")
        try:
            with urlopen(request, timeout=self.timeout) as response:
                return json.load(response)
        except HTTPError as error:
            try:
                details = json.load(error)
            except ValueError:
                details = error.reason
            raise QuantError(error.code, details) from error

    def market(self, symbol):
        return self.request(f"/markets/{quote(symbol, safe='')}/state")

    def backtest(self, **config):
        return self.request("/backtests", config)

    def hypothesis(self, **config):
        return self.request("/research/hypotheses", config)

    def simulation(self, **config):
        return self.request("/simulations", config)

    def risk(self, **order):
        return self.request("/risk/evaluate", order)

    def paper_order(self, *, idempotency_key=None, **order):
        return self.request("/orders/paper", order, {"Idempotency-Key": idempotency_key or str(uuid4())})
