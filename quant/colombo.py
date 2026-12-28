"""Explicit tenant-bound MC-1 service integrations."""

import os
from uuid import UUID

from .provider_http import ProviderError, ProviderHTTP, https_origin


class ColomboServices:
    def __init__(self, tenant, inference, trust, memory, http=None):
        self.tenant = tenant
        self.inference = inference
        self.trust = trust
        self.memory = memory
        self.http = http or ProviderHTTP()

    @classmethod
    def from_environment(cls):
        tenant = os.getenv("MC1_QUANT_SERVICE_TENANT")

        def config(prefix, extra):
            origin, token, value = [os.getenv(prefix + suffix) for suffix in ("_ORIGIN", "_TOKEN", extra)]
            if not any((origin, token, value)):
                return None
            if not all((tenant, origin, token, value)):
                raise ValueError(f"Incomplete {prefix} configuration")
            return https_origin(origin), {"Authorization": "Bearer " + token}, value

        return cls(
            tenant,
            config("MC1_QUANT_INFERENCE", "_MODEL"),
            config("MC1_QUANT_TRUST", "_AGENT_ID"),
            config("MC1_QUANT_MEMORY", "_NAMESPACE"),
        )

    def models(self):
        origin, headers, model = self.inference
        result = self.http.request(origin, "/v1/models", headers=headers)
        return {"model": model, "available": any(row["id"] == model for row in result["data"])}

    def summarize(self, context):
        origin, headers, model = self.inference
        reply = self.http.request(
            origin,
            "/v1/chat/completions",
            method="POST",
            headers=headers,
            body={
                "model": model,
                "max_tokens": 180,
                "stream": False,
                "messages": [
                    {
                        "role": "system",
                        "content": "Summarize this synthetic replay observation in two sentences. "
                        "Explain limitations and do not recommend trades or call tools.",
                    },
                    {"role": "user", "content": context},
                ],
            },
        )
        text = reply["choices"][0]["message"]["content"]
        if not isinstance(text, str) or not text or len(text) > 8000:
            raise ProviderError()
        return {"summary": text, "model": model, "mode": "synthetic_research", "source": "mc1_inference"}

    def decision(self):
        origin, headers, agent = self.trust
        action = "quant.paper.submit"
        result = self.http.request(
            origin,
            "/v1/trust/decisions",
            method="POST",
            headers=headers,
            body={"agent_id": agent, "action": action},
        )
        if (
            result["agent_id"] != agent
            or result["action"] != action
            or result["decision"] not in {"allow", "deny"}
        ):
            raise ProviderError()
        return {"decision": result["decision"], "action": action}

    def archive_receipt_head(self, receipt):
        origin, headers, namespace = self.memory
        key = "quant-receipt-" + receipt["hash"]
        result = self.http.request(
            origin,
            "/v1/memory/write",
            method="POST",
            headers={**headers, "Idempotency-Key": key},
            body={
                "namespace": namespace,
                "memory_type": "episodic",
                "content": {
                    "kind": "receipt_head",
                    "sequence": receipt["sequence"],
                    "sha256": receipt["hash"],
                },
                "source_reference": {"system": "mc1-quant", "receipt_id": receipt["id"]},
            },
        )
        written = result["data"]
        version = written["version"]
        if type(version) is not int or version < 1:
            raise ProviderError()
        return {"memory_id": str(UUID(written["memory_id"])), "version": version}
