FROM ghcr.io/astral-sh/uv:0.13.5 AS uv
FROM python:3.12-slim
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY quant ./quant
RUN uv sync --frozen --no-dev --no-editable \
    && groupadd --system quant && useradd --system -g quant quant \
    && mkdir /data && chown quant:quant /data
ENV MC1_QUANT_DB=/data/quant.db
USER quant
EXPOSE 8000
CMD ["/app/.venv/bin/mc1-quant", "serve", "--host", "0.0.0.0"]
