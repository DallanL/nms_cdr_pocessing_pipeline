# NMS CDR ETL

NMS CDR ETL is a small, single-node ETL pipeline for collecting PBX call detail records, normalizing them into billing-ready CSV files, and delivering those files to a billing system over SFTP.

The project is designed for practical operations: durable raw data, explicit state tracking, idempotent fetches, retryable delivery, simple Docker deployment, and straightforward command-line debugging.

## What It Does

The pipeline runs four scheduled workers:

1. `fetch.py` pulls CDRs from the PBX API and stores raw JSON in PostgreSQL.
2. `process.py` transforms pending raw CDRs into normalized billing CSV rows.
3. `deliver.py` uploads ready CSVs to SFTP using atomic remote rename.
4. `report.py` sends an operational digest and removes old processed raw rows.

PostgreSQL keeps sync state and raw records. The worker container writes outgoing CSVs to a Docker volume at `/data/delivery_queue`.

## Design Philosophy

- Preserve raw data first. Raw PBX payloads are stored before transformation so parsing can be retried or improved later.
- Prefer idempotence. PBX CDR IDs are unique in the database, so refetching a time range should not duplicate rows.
- Keep delivery retryable. CSVs are deleted locally only after successful SFTP upload and remote rename.
- Avoid partial files. Local output uses `billing_temp_*.csv`, then renames to `billing_ready_*.csv`; remote upload uses `.tmp`, then renames into place.
- Keep operations boring. Docker Compose, Supercronic, PostgreSQL, plain Python scripts, and explicit runbook commands are used instead of a larger orchestration stack.
- Delay CDR reads. The PBX fetch window defaults to ending 8 hours behind current time so long-running calls are more likely to be complete before ingestion.

## Architecture

Docker Compose starts two main services:

- `db`: PostgreSQL 16 for sync state and raw CDR persistence.
- `worker`: Python 3.12 container running Supercronic.

Data flow:

```text
PBX API -> raw_cdrs -> process.py -> /data/delivery_queue -> SFTP billing drop
```

Important files:

- `docker-compose.yml`: service definitions and volumes.
- `Dockerfile`: worker image with Supercronic and Python dependencies.
- `init.sql`: PostgreSQL schema.
- `crontab`: worker schedule.
- `app/common.py`: shared configuration, DB, logging, and healthcheck helpers.
- `app/fetch.py`: PBX API extraction.
- `app/cdr_parser.py`: CDR normalization rules.
- `app/process.py`: CSV generation and raw row status updates.
- `app/deliver.py`: SFTP upload.
- `app/report.py`: daily digest and cleanup.
- `env-example`: safe example configuration.

## Configuration

Copy `env-example` to `.env` and replace placeholder values:

```bash
cp env-example .env
```

Required variables:

```env
DB_HOST=db
DB_USER=cdr_user
DB_PASSWORD=change-me
DB_NAME=cdr

PBX_API_URL=https://pbx.example.com
PBX_API_KEY=change-me
PBX_API_OFFSET_HOURS=8
PBX_INITIAL_LOOKBACK_DAYS=1

SFTP_HOST=sftp.example.com
SFTP_PORT=22
SFTP_USER=billing
SFTP_REMOTE_DIR=/incoming/cdr
SFTP_KEY_PATH=./ssh_keys/id_ed25519

POSTMARK_SERVER_TOKEN=change-me
ADMIN_EMAIL=admin@example.com
FROM_EMAIL=cdr-etl@example.com

HC_FETCH_URL=https://hc-ping.com/fetch-placeholder
HC_PROCESS_URL=https://hc-ping.com/process-placeholder
HC_DELIVER_URL=https://hc-ping.com/deliver-placeholder
HC_REPORT_URL=https://hc-ping.com/report-placeholder
```

`PBX_API_OFFSET_HOURS` controls how far behind current time the fetch window ends. The default is `8`, which is intended to avoid ingesting calls before the PBX has finalized long-duration calls.

`PBX_INITIAL_LOOKBACK_DAYS` controls the first fetch window when `sync_state` is empty. It is measured back from the offset-adjusted fetch end time.

`SFTP_KEY_PATH` must point to a private key on the Docker host. The corresponding public key must be authorized for `SFTP_USER` on the remote SFTP server. Compose mounts this key read-only at `/root/.ssh/id_ed25519` in the worker container.


## Deploy

Build and start:

```bash
docker compose up --build -d
```

Check service status:

```bash
docker compose ps
```

Follow worker logs:

```bash
docker compose logs -f worker
```

Stop services:

```bash
docker compose down
```

Stop services and remove persistent volumes:

```bash
docker compose down -v
```

Use `down -v` carefully. It removes PostgreSQL data and queued delivery files stored in Docker volumes.

## Schedule

Supercronic runs:

```cron
*/5 * * * * flock -n /tmp/fetch.lock python3 /app/fetch.py
*/15 * * * * flock -n /tmp/process.lock python3 /app/process.py
5,20,35,50 * * * * flock -n /tmp/deliver.lock python3 /app/deliver.py
55 23 * * * flock -n /tmp/report.lock python3 /app/report.py
```

Each job uses `flock` so a slow run does not overlap with the next scheduled run of the same worker.

## CSV Format

CSV files are UTF-8, comma-delimited, LF-terminated, and strictly quoted.

Headers:

```text
call_id,domain,src_user,dst_user,start_time,duration,source_number,dialed_number,remote_dnis1,remote_dnis2,direction,disposition,bill
```

Local files are written as `billing_temp_<timestamp>.csv`, then atomically renamed to `billing_ready_<timestamp>.csv` after the database transaction commits.

Remote files are uploaded as `<filename>.tmp`, then renamed to the final filename after upload completes.

## Manage

View queued CSVs:

```bash
docker compose exec worker bash -c 'ls -lh /data/delivery_queue/billing_ready_*.csv 2>/dev/null || echo "No queued CSV files"'
```

Preview queued CSVs:

```bash
docker compose exec worker bash -c 'for f in /data/delivery_queue/billing_ready_*.csv; do [ -e "$f" ] || continue; echo "== $f =="; sed -n "1,5p" "$f"; done'
```

Force delivery:

```bash
docker compose exec worker python3 /app/deliver.py
```

Force a full cycle:

```bash
docker compose exec worker python3 /app/fetch.py
docker compose exec worker python3 /app/process.py
docker compose exec worker python3 /app/deliver.py
```

Force the daily report:

```bash
docker compose exec worker python3 /app/report.py
```

View status counts:

```bash
docker compose exec db bash -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT status, COUNT(*) FROM raw_cdrs GROUP BY status ORDER BY status;"'
```

View sync state:

```bash
docker compose exec db bash -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT * FROM sync_state;"'
```

View newest raw rows:

```bash
docker compose exec db bash -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT internal_id, pbx_cdr_id, status, created_at, updated_at FROM raw_cdrs ORDER BY internal_id DESC LIMIT 25;"'
```

## Debug

View recent worker logs:

```bash
docker compose logs --tail=200 worker
```

Check active worker processes:

```bash
docker compose exec worker bash -c 'for p in /proc/[0-9]*; do printf "%s " "${p##*/}"; tr "\0" " " < "$p/cmdline"; printf "\n"; done'
```

View pending records:

```bash
docker compose exec db bash -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT internal_id, pbx_cdr_id, created_at, updated_at FROM raw_cdrs WHERE status = '\''pending'\'' ORDER BY internal_id LIMIT 50;"'
```

View processing errors:

```bash
docker compose exec db bash -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT internal_id, pbx_cdr_id, error_reason, updated_at FROM raw_cdrs WHERE status = '\''error'\'' ORDER BY updated_at DESC LIMIT 50;"'
```

Reset failed records and retry processing:

```bash
docker compose exec db bash -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "UPDATE raw_cdrs SET status = '\''pending'\'', error_reason = NULL, updated_at = NOW() WHERE status = '\''error'\'';"'
docker compose exec worker python3 /app/process.py
```

Check SFTP DNS from the worker:

```bash
docker compose exec worker bash -c 'getent hosts "$SFTP_HOST" || echo "SFTP host does not resolve: $SFTP_HOST"'
```

Check the mounted SFTP key:

```bash
docker compose exec worker bash -c 'ls -l /root/.ssh/id_ed25519 && ssh-keygen -y -f /root/.ssh/id_ed25519 >/dev/null && echo "SFTP key is readable"'
```

Test SSH authentication from the worker:

```bash
docker compose exec worker bash -c 'ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o IdentitiesOnly=yes -i /root/.ssh/id_ed25519 -p "$SFTP_PORT" "$SFTP_USER@$SFTP_HOST" true'
```

Inspect delivery queue disk usage:

```bash
docker compose exec worker du -sh /data/delivery_queue
```

Remove stale temporary local CSV files:

```bash
docker compose exec worker find /data/delivery_queue -name 'billing_temp_*.csv' -type f -mtime +1 -print -delete
```

Reset sync state to refetch from a specific timestamp:

```bash
docker compose exec db bash -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "UPDATE sync_state SET last_fetched_timestamp = TIMESTAMPTZ '\''2026-06-01 00:00:00+00'\'' WHERE pbx_endpoint = '\''cdrs'\'';"'
```

Use sync resets carefully. Existing CDRs are protected by the unique `pbx_cdr_id` constraint, but a large refetch can still take time and create API load.

After enabling or increasing `PBX_API_OFFSET_HOURS` on an existing deployment, `sync_state.last_fetched_timestamp` may temporarily be ahead of the offset-adjusted fetch window. In that case, fetch exits successfully until the offset window catches up. Reset `sync_state` only if you need to resume immediately from a specific lagged timestamp.
