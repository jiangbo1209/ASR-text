FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY pyproject.toml README.md ./
COPY backend ./backend
COPY sql ./sql

RUN pip install --no-cache-dir -e . \
    && useradd --create-home --uid 10001 appuser \
    && mkdir -p /data/audio \
    && chown -R appuser:appuser /app /data

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=5 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/openapi.json', timeout=2)"

CMD ["uvicorn", "backend.app.server:app", "--host", "0.0.0.0", "--port", "8000"]
