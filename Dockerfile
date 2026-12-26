FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

ARG INSTALL_ASR=0
ARG ASR_BACKEND=mock

COPY pyproject.toml README.md ./
COPY backend ./backend
COPY sql ./sql

RUN if [ "$ASR_BACKEND" = "bailian_realtime" ] || [ "$ASR_BACKEND" = "bailian-realtime" ]; then \
      pip install --timeout 120 --no-cache-dir -e '.[bailian]'; \
    elif [ "$INSTALL_ASR" = "1" ]; then \
      pip install --timeout 120 --no-cache-dir -e '.[asr]'; \
    else \
      pip install --timeout 120 --no-cache-dir -e .; \
    fi \
    && useradd --create-home --uid 10001 appuser \
    && mkdir -p /data/audio /models \
    && chown -R appuser:appuser /app /data /models

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=5 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/openapi.json', timeout=2)"

CMD ["uvicorn", "backend.app.server:app", "--host", "0.0.0.0", "--port", "8000"]
