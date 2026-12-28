# Runtime dependency review

The lock file pins Python runtime and development dependencies. The public
runtime uses the following licenses as declared by the installed package
metadata. Development tools and the container base image carry separate terms.
No JavaScript package is required to run the dashboard.

| License | Runtime packages |
|---|---|
| Apache-2.0 | opentelemetry-api |
| BSD-3-Clause | click, idna, starlette, uvicorn, websockets |
| MIT | annotated-doc, annotated-types, anyio, fastapi, h11, pydantic, pydantic-core, typing-inspection |
| PSF-2.0 | typing-extensions |

The release distributes source under Apache-2.0. The Python lock file installs
the runtime dependencies separately. The container recipe fetches the CPython
and uv base images separately and retains package metadata.

Audit the exact locked runtime set with the following commands.

```console
uv export --locked --no-dev --no-emit-project --no-hashes --output-file runtime-requirements.txt
uv run --locked pip-audit -r runtime-requirements.txt
```
