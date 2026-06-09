FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SUPERCRONIC_VERSION=v0.2.29

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        gcc \
        libpq-dev \
        openssh-client \
        util-linux \
        wget \
    && wget -q "https://github.com/aptible/supercronic/releases/download/${SUPERCRONIC_VERSION}/supercronic-linux-amd64" -O /usr/local/bin/supercronic \
    && chmod +x /usr/local/bin/supercronic \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ /app/
COPY crontab /app/crontab

RUN mkdir -p /data/delivery_queue /root/.ssh \
    && chmod 700 /root/.ssh

CMD ["supercronic", "/app/crontab"]
