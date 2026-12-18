# The API image. Stateless: everything it keeps lives under /app/data, which is a
# volume, so the container itself can be replaced at any time.
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    # Fail closed: production refuses to start without a JWT secret, RBAC, etc.
    APP_ENV=production \
    TIKTOKEN_CACHE_DIR=/opt/tiktoken

# Run as an unprivileged user.
RUN useradd --create-home --uid 10001 app

WORKDIR /app

# Dependencies first, so editing application code does not reinstall them.
COPY requirements.txt .
RUN pip install -r requirements.txt \
    # Fetch the tokenizer now: tiktoken downloads its vocabulary on first use, and
    # a production container should not need outbound internet at runtime.
    && python -c "import tiktoken; tiktoken.get_encoding('cl100k_base')" \
    && chmod -R a+rX /opt/tiktoken

COPY app ./app
COPY scripts ./scripts

# The runtime user may write ONLY /app/data (the volume). The application code, the prompt templates
# in app/core/prompts.py and the scripts stay root-owned and read-only, so a compromised or
# confused process cannot rewrite them. docker-compose also mounts the root filesystem read-only.
RUN mkdir -p data && chown app:app data     && chmod -R go-w /app/app /app/scripts     && chown -R root:root /app/app /app/scripts
USER app

EXPOSE 8010

# Liveness only (never a dependency): an orchestrator must not restart a healthy
# API because the model endpoint is slow. Use /readyz for traffic routing.
HEALTHCHECK --interval=15s --timeout=5s --start-period=60s --retries=5 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8010/healthz', timeout=4).status == 200 else 1)"

# The app resolves the real client address itself (TRUSTED_PROXIES), so uvicorn's
# own forwarded-header handling is switched off rather than doubled up.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8010", "--no-proxy-headers"]
