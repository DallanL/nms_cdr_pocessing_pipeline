from __future__ import annotations

import csv
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from cdr_parser import OutputRecord, Record
from cdr_parser import process as parse_cdrs
from common import (
    DELIVERY_QUEUE,
    db_connection,
    ensure_delivery_queue,
    log,
    ping_healthcheck,
)
from psycopg import Connection
from psycopg.rows import DictRow

CSV_HEADERS: tuple[str, ...] = (
    "call_id",
    "domain",
    "src_user",
    "dst_user",
    "start_time",
    "duration",
    "source_number",
    "dialed_number",
    "remote_dnis1",
    "remote_dnis2",
    "direction",
    "disposition",
    "bill",
)


def pending_rows(connection: Connection[DictRow]) -> list[DictRow]:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT internal_id, raw_payload
            FROM raw_cdrs
            WHERE status = 'pending'
            ORDER BY internal_id
            """
        )
        return list(cursor.fetchall())


def payload_to_record(payload: object) -> Record:
    if not isinstance(payload, dict):
        raise RuntimeError("raw_payload is not a JSON object")
    return cast(Record, payload)


def write_csv(records: list[OutputRecord]) -> tuple[Path, Path] | None:
    if not records:
        return None

    ensure_delivery_queue()
    timestamp = datetime.now(tz=UTC).strftime("%Y%m%d%H%M%S%f")
    temp_path = DELIVERY_QUEUE / f"billing_temp_{timestamp}.csv"
    ready_path = DELIVERY_QUEUE / f"billing_ready_{timestamp}.csv"

    with temp_path.open("w", encoding="utf-8", newline="") as csv_file:
        writer = csv.DictWriter(
            csv_file,
            fieldnames=CSV_HEADERS,
            extrasaction="raise",
            lineterminator="\n",
            quoting=csv.QUOTE_ALL,
        )
        writer.writeheader()
        writer.writerows(records)

    return temp_path, ready_path


def mark_processed(connection: Connection[DictRow], internal_ids: list[int]) -> None:
    if not internal_ids:
        return
    with connection.cursor() as cursor:
        cursor.executemany(
            """
            UPDATE raw_cdrs
            SET status = 'processed', updated_at = NOW()
            WHERE internal_id = %s
            """,
            [(internal_id,) for internal_id in internal_ids],
        )


def mark_errors(connection: Connection[DictRow], errors: list[tuple[int, str]]) -> None:
    if not errors:
        return
    with connection.cursor() as cursor:
        cursor.executemany(
            """
            UPDATE raw_cdrs
            SET status = 'error', error_reason = %s, updated_at = NOW()
            WHERE internal_id = %s
            """,
            [(reason, internal_id) for internal_id, reason in errors],
        )


def process_pending(
    connection: Connection[DictRow],
) -> tuple[list[OutputRecord], list[int], list[tuple[int, str]]]:
    rows = pending_rows(connection)
    output_records: list[OutputRecord] = []
    success_ids: list[int] = []
    error_rows: list[tuple[int, str]] = []
    records: list[Record] = []
    valid_rows: list[tuple[int, Record]] = []

    for row in rows:
        internal_id = int(cast(int, row["internal_id"]))
        try:
            record = payload_to_record(cast(Any, row["raw_payload"]))
            records.append(record)
            valid_rows.append((internal_id, record))
            success_ids.append(internal_id)
        except Exception as exc:
            error_rows.append((internal_id, str(exc)))

    if not records:
        return output_records, success_ids, error_rows

    try:
        output_records = parse_cdrs(records)
    except Exception as exc:
        log(f"batch parse failed; falling back to per-row isolation: {exc}")
        output_records = []
        fallback_success_ids: list[int] = []
        fallback_error_rows = list(error_rows)
        for internal_id, record in valid_rows:
            try:
                output_records.extend(parse_cdrs([record]))
                fallback_success_ids.append(internal_id)
            except Exception as row_exc:
                fallback_error_rows.append((internal_id, str(row_exc)))
        success_ids = fallback_success_ids
        error_rows = fallback_error_rows

    return output_records, success_ids, error_rows


def main() -> int:
    with db_connection() as connection:
        output_records, success_ids, error_rows = process_pending(connection)
        log(
            "processed pending rows "
            f"success={len(success_ids)} errors={len(error_rows)} "
            f"output_records={len(output_records)}"
        )
        paths = write_csv(output_records)
        mark_processed(connection, success_ids)
        mark_errors(connection, error_rows)
        connection.commit()

    if paths is not None:
        temp_path, ready_path = paths
        os.replace(temp_path, ready_path)
        log(f"created ready CSV {ready_path.name}")

    ping_healthcheck("HC_PROCESS_URL")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
