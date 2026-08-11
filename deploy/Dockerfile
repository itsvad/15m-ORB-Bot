FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends tzdata && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY src/ src/
COPY config/ config/
COPY data_samples/ data_samples/

ENV PYTHONPATH=/app/src \
    PYTHONUNBUFFERED=1

VOLUME ["/app/data", "/app/config"]

EXPOSE 8000

CMD ["python", "-m", "orb_bot.main"]
