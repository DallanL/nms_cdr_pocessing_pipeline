from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import requests
from psycopg import Connection
from psycopg.rows import DictRow, dict_row

DELIVERY_QUEUE = Path("/data/delivery_queue")
DEFAULT_PAGE_LIMIT = 100
PBX_ENDPOINT_KEY = "cdrs"
REQUEST_TIMEOUT_SECONDS = 60


def require_env(name: str) -> str:
    value = os.environ.get(name)
    if value is None or value == "":
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def optional_env(name: str) -> str | None:
    value = os.environ.get(name)
    return value if value else None


def env_int(name: str, default: int) -> int:
    raw_value = optional_env(name)
    if raw_value is None:
        return default
    try:
        return int(raw_value)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer") from exc


def log(message: str) -> None:
    timestamp = datetime.now(tz=UTC).isoformat()
    print(f"{timestamp} {message}", flush=True)


@contextmanager
def db_connection() -> Iterator[Connection[DictRow]]:
    connection = psycopg.connect(
        host=require_env("DB_HOST"),
        dbname=require_env("DB_NAME"),
        user=require_env("DB_USER"),
        password=require_env("DB_PASSWORD"),
        row_factory=dict_row,
    )
    try:
        yield connection
    finally:
        connection.close()


def ping_healthcheck(env_name: str) -> None:
    url = require_env(env_name)
    log(f"pinging healthcheck {env_name}")
    response = requests.get(url, timeout=REQUEST_TIMEOUT_SECONDS)
    response.raise_for_status()


def ensure_delivery_queue() -> None:
    DELIVERY_QUEUE.mkdir(parents=True, exist_ok=True)
