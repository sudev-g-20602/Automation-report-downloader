FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && \
    apt-get install -y --no-install-recommends libgl1 libglib2.0-0 curl && \
    rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt gunicorn

COPY . .

RUN mkdir -p data reports

ENV PORT=8000

EXPOSE ${PORT}

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD curl -f http://localhost:${PORT}/health || exit 1

CMD gunicorn app:app \
    -k uvicorn.workers.UvicornWorker \
    --bind "0.0.0.0:${X_ZOHO_CATALYST_LISTEN_PORT:-${PORT}}" \
    --workers 1 \
    --timeout 300 \
    --graceful-timeout 30 \
    --access-logfile -
