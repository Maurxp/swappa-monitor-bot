FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    DATA_DIR=/app/data

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt \
 && playwright install --with-deps chromium \
 && rm -rf /var/lib/apt/lists/*

COPY swappa_monitor ./swappa_monitor
RUN useradd -m bot && mkdir -p /app/data && chown -R bot /app /ms-playwright
USER bot
VOLUME ["/app/data"]

CMD ["python", "-m", "swappa_monitor", "bot"]
