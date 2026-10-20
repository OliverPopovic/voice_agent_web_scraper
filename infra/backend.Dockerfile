# syntax=docker/dockerfile:1.7
# One backend image for api, worker, migrate and tests (single lockfile, single build path).
# Chromium for Crawl4AI is installed at /opt/ms-playwright; the API process never launches it.

FROM python:3.12.15-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH=/opt/venv/bin:$PATH \
    PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright \
    TIKTOKEN_CACHE_DIR=/opt/tiktoken \
    CRAWL4AI_NO_CLOUD_NOTICE=1 \
    LITELLM_LOCAL_MODEL_COST_MAP=True \
    HOME=/home/app

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv==0.11.17 \
    && useradd --create-home --home-dir /home/app --uid 10001 app

WORKDIR /app

# Dependencies first for layer caching.
COPY services/backend/pyproject.toml services/backend/uv.lock services/backend/.python-version ./
RUN uv sync --frozen --no-dev --no-install-project --python /usr/local/bin/python3.12

# Chromium + its OS libraries (installs into PLAYWRIGHT_BROWSERS_PATH). Not crawl4ai-setup,
# which would also download a second (patchright) browser.
RUN python -m playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/* \
    && chmod -R a+rX /opt/ms-playwright

# Pre-cache the tokenizer so containers never download it at runtime.
RUN mkdir -p /opt/tiktoken \
    && python -c "import tiktoken; tiktoken.get_encoding('cl100k_base')" \
    && chmod -R a+rX /opt/tiktoken

COPY services/backend/ /app/
COPY fixtures/evals/ /fixtures/evals/
# /fixture-state is only mounted in the demo/test overlay; it must be writable for whichever
# container initialises the shared volume first.
RUN find /app -name '*.sh' -exec sed -i 's/\r$//' {} + \
    && chown -R app:app /app \
    && mkdir -p /fixture-state && chmod 0777 /fixture-state

USER app
# Initialise Crawl4AI's home directory as the runtime user (no network access needed).
RUN python -c "import crawl4ai" >/dev/null 2>&1 || true

EXPOSE 8000
CMD ["uvicorn", "app.api.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]


FROM runtime AS test
USER root
RUN uv sync --frozen --no-install-project --python /usr/local/bin/python3.12
USER app
CMD ["pytest", "-q"]
