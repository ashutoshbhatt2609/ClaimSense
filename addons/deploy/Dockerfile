# ClaimSense with the add-ons (pilot page, SIE search) for Render's free plan.
# The core Dockerfile at the project root is unchanged; point Render at this one instead:
#   Render → web service → Settings → Dockerfile Path: ./addons/deploy/Dockerfile   (Docker Build Context: .)
#   docker build -f addons/deploy/Dockerfile -t claimsense-addons .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

COPY requirements.txt ./
RUN pip install -r requirements.txt

COPY claimsense ./claimsense
COPY web ./web
COPY policies ./policies
COPY eval ./eval
COPY addons ./addons

RUN useradd --create-home --uid 10001 claimsense && mkdir -p /app/data && chown -R claimsense:claimsense /app/data
USER claimsense

# One process fits the free plan's 512 MB; the built-in hashing embedder needs no model download.
ENV APP_ENV=production DATA_DIR=/app/data WEB_CONCURRENCY=1 PORT=8000 EMBEDDER=hash RERANKER=lexical
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=120s --retries=3 \
  CMD python -c "import urllib.request,sys,os; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:%s/ready' % os.environ.get('PORT', '8000'), timeout=4).status == 200 else 1)"

CMD ["sh", "-c", "python -m claimsense init && exec uvicorn addons.app:app --host 0.0.0.0 --port ${PORT} --workers ${WEB_CONCURRENCY} --proxy-headers --no-server-header"]
