FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY omni_radar ./omni_radar
COPY scrapy_adapter ./scrapy_adapter
COPY evals ./evals
COPY config.example.json ./config.example.json

RUN mkdir -p /app/data /app/site /app/wiki

CMD ["python", "-m", "omni_radar.cli", "run"]
