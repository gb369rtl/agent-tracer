# syntax=docker/dockerfile:1
# The viewer (agent-tracer ui) over a runs folder mounted at /data/runs, listening on 8040.
# `docker compose up --build` also fills that folder with the demo's runs (stand-in model, no key).
FROM python:3.15-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1 \
    PATH=/app/.venv/bin:$PATH \
    AGENT_TRACER_RUNS=/data/runs

WORKDIR /app

# dependencies first, so a change to the source does not reinstall them
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --extra ui --extra providers --no-install-project

COPY README.md ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --extra ui --extra providers

RUN useradd --create-home --uid 10001 tracer \
    && mkdir -p /data/runs \
    && chown tracer:tracer /data/runs
USER tracer
VOLUME ["/data/runs"]

EXPOSE 8040
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8040/healthz', timeout=2)"]

CMD ["agent-tracer", "ui", "--runs", "/data/runs", "--host", "0.0.0.0", "--port", "8040"]
