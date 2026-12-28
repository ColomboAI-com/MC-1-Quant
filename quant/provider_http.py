"""Bounded HTTPS transport for provider calls."""

import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

MAX_RESPONSE = 8 * 1024 * 1024


class ProviderError(Exception):
    def __init__(self, status=None):
        self.status = status
        super().__init__(f"Provider request failed ({status or 'unavailable'})")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def https_origin(value):
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path not in {"", "/"}
        or parsed.port not in {None, 443}
    ):
        raise ValueError("Provider origin must be a bare HTTPS origin")
    return value.rstrip("/")


class ProviderHTTP:
    def __init__(self, user_agent="ColomboAI MC-1 Quant", timeout=8):
        self.opener = build_opener(NoRedirect())
        self.user_agent = user_agent
        self.timeout = timeout

    def request(self, origin, path, *, method="GET", params=None, headers=None, body=None, output="json"):
        url = origin + path
        if params:
            url += "?" + urlencode(params)
        data = json.dumps(body, allow_nan=False).encode() if body is not None else None
        request = Request(
            url,
            data=data,
            method=method,
            headers={
                "Accept": "application/json" if output == "json" else "*/*",
                "User-Agent": self.user_agent,
                **({"Content-Type": "application/json"} if data is not None else {}),
                **(headers or {}),
            },
        )
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                raw = response.read(MAX_RESPONSE + 1)
            if len(raw) > MAX_RESPONSE:
                raise ProviderError()
            if output == "json":
                return json.loads(raw) if raw else None
            return raw.decode("utf-8-sig")
        except HTTPError as error:
            error.close()
            raise ProviderError(error.code) from None
        except (URLError, OSError, ValueError):
            raise ProviderError() from None
