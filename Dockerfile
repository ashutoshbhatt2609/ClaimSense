# ClaimSense API + web portals.
#   docker build -t claimsense .                       # small image: hashing embedder, lexical reranker
#   docker build --build-arg FULL=1 -t claimsense .    # adds bge-small + cross-encoder (PyTorch, ~2 GB)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

ARG FULL=0
COPY requirements.txt requirements-full.txt ./
RUN pip install -r requirements.txt && \
    if [ "$FULL" = "1" ]; then pip install -r requirements-full.txt; fi

COPY claimsense ./claimsense
COPY web ./web
COPY policies ./policies
COPY eval ./eval

# Run as an unprivileged user. With Postgres (DATABASE_URL) the container keeps no state; only the SQLite
# fallback writes to /app/data (mount a volume there if you use it).
RUN useradd --create-home --uid 10001 claimsense && mkdir -p /app/data && chown -R claimsense:claimsense /app/data
USER claimsense

ENV APP_ENV=production DATA_DIR=/app/data WEB_CONCURRENCY=2 PORT=8000
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:%s/ready' % __import__('os').environ.get('PORT', '8000'), timeout=4).status == 200 else 1)"

# `init` creates tables, the first admin and the sample policies once, before the workers start.
# Proxy headers are trusted only from FORWARDED_ALLOW_IPS (uvicorn reads it; default 127.0.0.1).
CMD ["sh", "-c", "python -m claimsense init && exec uvicorn claimsense.main:app --host 0.0.0.0 --port ${PORT} --workers ${WEB_CONCURRENCY} --proxy-headers --no-server-header"]
