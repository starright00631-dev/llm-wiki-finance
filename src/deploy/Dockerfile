# Dockerfile — FinWiki pipeline (Build 5 deployment)
#
# Proposal §build-b5: Docker + intranet deployment. All data storage and LLM
# inference (via Ollama) within the financial-institution intranet.
#
# This image contains ONLY the Python pipeline (Build 1) + wiki tooling. The
# Ollama LLM server runs as a sibling container (see docker-compose.yml) so the
# model weights and inference stay inside the intranet.
#
# Base image: python:3.11-slim (matches APScheduler's 3.10+ requirement and
# yfinance's pandas/numpy needs without a full Debian image).

FROM python:3.11-slim AS base

# ── System deps for yfinance's curl_cffi native build ─────────────────────
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential \
        curl \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# ── Install Python deps from the vendored deps/ folders ──────────────────────
# We install from the local deps/ directories (no pip install from PyPI) per
# the "DO NOT fetch anything from the web" constraint. The deps are already
# present in the build context.
COPY deps/apscheduler /app/deps/apscheduler
COPY deps/watchdog /app/deps/watchdog
COPY deps/yfinance /app/deps/yfinance
COPY deps/exa-py /app/deps/exa-py
COPY deps/groq-python /app/deps/groq-python

# Install the pipeline deps. APScheduler + watchdog are lightweight; yfinance
# and exa-py pull heavier chains (pandas, numpy, httpx, openai) but are
# required for hard numbers and transcripts respectively.
RUN pip install --no-cache-dir \
        /app/deps/apscheduler \
        /app/deps/watchdog \
        /app/deps/yfinance \
        /app/deps/exa-py \
        /app/deps/groq-python

# ── Application code ─────────────────────────────────────────────────────────
COPY src/ /app/src/

# Wiki data lives in a volume so it persists across container restarts.
VOLUME ["/app/wiki", "/app/raw", "/app/cache", "/app/logs", "/app/inbox"]

ENV FINWIKI_ROOT=/app \
    PYTHONPATH=/app/src \
    PYTHONUNBUFFERED=1

# Healthcheck: pure-stdlib SLO probe (Ollama reachability, raw/ writable,
# dedup cache, zero-leakage audit, ingest latency < 5min).
HEALTHCHECK --interval=60s --timeout=15s --start-period=30s --retries=3 \
    CMD python /app/src/deploy/healthcheck.py || exit 1

# Entrypoint: start the pipeline scheduler (APScheduler + watchdog observer).
# The scheduler runs in-process and keeps the container alive.
CMD ["python", "-c", "from pipeline.scheduler import build_default_scheduler; s = build_default_scheduler(wiki_root='/app'); s.start(); import time; [time.sleep(3600)]"]
