from __future__ import annotations

from typing import cast

import requests
from common import (
    DELIVERY_QUEUE,
    REQUEST_TIMEOUT_SECONDS,
    db_connection,
    ensure_delivery_queue,
    log,
    ping_healthcheck,
    require_env,
)
from psycopg import Connection
from psycopg.rows import DictRow

POSTMARK_URL = "https://api.postmarkapp.com/email"


def scalar_count(connection: Connection[DictRow], sql: str) -> int:
    with connection.cursor() as cursor:
        cursor.execute(sql)
        row = cursor.fetchone()
    if row is None:
        raise RuntimeError("count query returned no row")
    return int(cast(int, row["count"]))


def delivery_queue_csv_count() -> int:
    ensure_delivery_queue()
    return sum(1 for path in DELIVERY_QUEUE.iterdir() if path.suffix == ".csv")


def send_report(
    processed_today: int,
    error_count: int,
    pending_count: int,
    queued_files: int,
) -> None:
    action_required = error_count > 0 or pending_count > 0 or queued_files > 1
    subject_prefix = "[ACTION REQUIRED] " if action_required else ""
    subject = f"{subject_prefix}CDR ETL Daily Digest"
    body = "\n".join(
        (
            "CDR ETL Daily Digest",
            "",
            f"Processed today: {processed_today}",
            f"Errors: {error_count}",
            f"Pending: {pending_count}",
            f"Queued CSV files: {queued_files}",
        )
    )

    response = requests.post(
        POSTMARK_URL,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "X-Postmark-Server-Token": require_env("POSTMARK_SERVER_TOKEN"),
        },
        json={
            "From": require_env("FROM_EMAIL"),
            "To": require_env("ADMIN_EMAIL"),
            "Subject": subject,
            "TextBody": body,
            "MessageStream": "outbound",
        },
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    log("sent Postmark daily digest")


def delete_old_processed(connection: Connection[DictRow]) -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            DELETE FROM raw_cdrs
            WHERE status = 'processed'
              AND created_at < NOW() - INTERVAL '30 days'
            """
        )


def main() -> int:
    with db_connection() as connection:
        processed_today = scalar_count(
            connection,
            """
            SELECT COUNT(*) AS count
            FROM raw_cdrs
            WHERE status = 'processed'
              AND updated_at >= CURRENT_DATE
            """,
        )
        error_count = scalar_count(
            connection,
            "SELECT COUNT(*) AS count FROM raw_cdrs WHERE status = 'error'",
        )
        pending_count = scalar_count(
            connection,
            "SELECT COUNT(*) AS count FROM raw_cdrs WHERE status = 'pending'",
        )
        queued_files = delivery_queue_csv_count()
        log(
            "daily metrics "
            f"processed_today={processed_today} errors={error_count} "
            f"pending={pending_count} queued_files={queued_files}"
        )
        send_report(processed_today, error_count, pending_count, queued_files)
        delete_old_processed(connection)
        connection.commit()

    ping_healthcheck("HC_REPORT_URL")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
