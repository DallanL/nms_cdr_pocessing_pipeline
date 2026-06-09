from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, cast
from urllib.parse import urljoin

import requests
from common import (
    DEFAULT_PAGE_LIMIT,
    PBX_ENDPOINT_KEY,
    REQUEST_TIMEOUT_SECONDS,
    db_connection,
    env_int,
    log,
    ping_healthcheck,
    require_env,
)
from psycopg import Connection
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb

Record = dict[str, Any]


def pbx_cdr_url() -> str:
    configured = require_env("PBX_API_URL").rstrip("/")
    if configured.endswith("/ns-api/v2/cdrs"):
        return configured
    return urljoin(f"{configured}/", "ns-api/v2/cdrs")


def parse_records(payload: Any) -> list[Record]:
    if isinstance(payload, list):
        return [cast(Record, item) for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        for key in ("cdrs", "data", "records", "items"):
            value = payload.get(key)
            if isinstance(value, list):
                return [cast(Record, item) for item in value if isinstance(item, dict)]
    raise RuntimeError("PBX API response did not contain a list of CDR objects")


def record_id(record: Record) -> str:
    raw_id = record.get("id") or record.get("cdr_id") or record.get("call-id")
    if raw_id is None or raw_id == "":
        raise RuntimeError("PBX CDR object is missing an id")
    return str(raw_id)


def timestamp_value(record: Record) -> datetime | None:
    raw_timestamp = (
        record.get("call-batch-start-datetime")
        or record.get("call-start-datetime")
        or record.get("datetime")
    )
    if raw_timestamp is None or raw_timestamp == "":
        return None
    text = str(raw_timestamp).split("[", 1)[0].replace("Z", "+00:00")
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def api_end_timestamp() -> datetime:
    offset_hours = env_int("PBX_API_OFFSET_HOURS", 8)
    if offset_hours < 0:
        raise RuntimeError("PBX_API_OFFSET_HOURS must be greater than or equal to 0")
    return datetime.now(tz=UTC) - timedelta(hours=offset_hours)


def first_run_timestamp(end_timestamp: datetime) -> datetime:
    lookback_days = env_int("PBX_INITIAL_LOOKBACK_DAYS", 1)
    if lookback_days < 0:
        raise RuntimeError(
            "PBX_INITIAL_LOOKBACK_DAYS must be greater than or equal to 0"
        )
    return end_timestamp - timedelta(days=lookback_days)


def get_sync_state(
    connection: Connection[DictRow], end_timestamp: datetime
) -> datetime:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT last_fetched_timestamp
            FROM sync_state
            WHERE pbx_endpoint = %s
            """,
            (PBX_ENDPOINT_KEY,),
        )
        row = cursor.fetchone()
        if row is not None:
            return cast(datetime, row["last_fetched_timestamp"])

        initial_timestamp = first_run_timestamp(end_timestamp)
        cursor.execute(
            """
            INSERT INTO sync_state (pbx_endpoint, last_fetched_timestamp)
            VALUES (%s, %s)
            """,
            (PBX_ENDPOINT_KEY, initial_timestamp),
        )
        log(
            "created sync_state row "
            f"with initial timestamp {initial_timestamp.isoformat()}"
        )
        return initial_timestamp


def fetch_page(
    session: requests.Session,
    url: str,
    start_timestamp: datetime,
    end_timestamp: datetime,
    start_object: int,
) -> list[Record]:
    params: dict[str, str | int] = {
        "datetime-start": start_timestamp.isoformat(),
        "datetime-end": end_timestamp.isoformat(),
        "start": start_object,
        "limit": DEFAULT_PAGE_LIMIT,
    }
    response = session.get(
        url,
        params=params,
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    return parse_records(response.json())


def insert_records(connection: Connection[DictRow], records: list[Record]) -> None:
    with connection.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO raw_cdrs (pbx_cdr_id, raw_payload)
            VALUES (%s, %s)
            ON CONFLICT (pbx_cdr_id) DO NOTHING
            """,
            [(record_id(record), Jsonb(record)) for record in records],
        )


def update_sync_state(
    connection: Connection[DictRow], highest_timestamp: datetime | None
) -> None:
    if highest_timestamp is None:
        return
    with connection.cursor() as cursor:
        cursor.execute(
            """
            UPDATE sync_state
            SET last_fetched_timestamp = %s
            WHERE pbx_endpoint = %s
            """,
            (highest_timestamp, PBX_ENDPOINT_KEY),
        )


def main() -> int:
    url = pbx_cdr_url()
    end_timestamp = api_end_timestamp()
    session = requests.Session()
    api_key = require_env("PBX_API_KEY")
    session.headers.update(
        {
            "accept": "application/json",
            "Authorization": f"Bearer {api_key}",
            "X-API-Key": api_key,
        }
    )

    with db_connection() as connection:
        start_timestamp = get_sync_state(connection, end_timestamp)
        connection.commit()

    if start_timestamp >= end_timestamp:
        log(
            "sync_state is already at or beyond the offset fetch window; "
            f"start={start_timestamp.isoformat()} end={end_timestamp.isoformat()}"
        )
        ping_healthcheck("HC_FETCH_URL")
        return 0

    log(
        "starting PBX fetch "
        f"from {start_timestamp.isoformat()} to {end_timestamp.isoformat()}"
    )
    highest_timestamp: datetime | None = None
    start_object = 0

    while True:
        records = fetch_page(session, url, start_timestamp, end_timestamp, start_object)
        log(f"fetched page start={start_object} count={len(records)}")
        if records:
            with db_connection() as connection:
                insert_records(connection, records)
                connection.commit()
            for record in records:
                record_timestamp = timestamp_value(record)
                if record_timestamp is not None and (
                    highest_timestamp is None or record_timestamp > highest_timestamp
                ):
                    highest_timestamp = record_timestamp

        if len(records) < DEFAULT_PAGE_LIMIT:
            break
        start_object += DEFAULT_PAGE_LIMIT

    with db_connection() as connection:
        update_sync_state(connection, highest_timestamp)
        connection.commit()
    if highest_timestamp is not None:
        log(f"updated sync_state to {highest_timestamp.isoformat()}")
    else:
        log("no records fetched; sync_state unchanged")

    ping_healthcheck("HC_FETCH_URL")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
