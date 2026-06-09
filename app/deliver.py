from __future__ import annotations

import os
from pathlib import Path

import paramiko
from common import (
    DELIVERY_QUEUE,
    ensure_delivery_queue,
    log,
    ping_healthcheck,
    require_env,
)


def remote_path(remote_dir: str, filename: str) -> str:
    return f"{remote_dir.rstrip('/')}/{filename}"


def ready_files() -> list[Path]:
    ensure_delivery_queue()
    return sorted(DELIVERY_QUEUE.glob("billing_ready_*.csv"))


def upload_file(sftp: paramiko.SFTPClient, local_path: Path, remote_dir: str) -> None:
    final_remote = remote_path(remote_dir, local_path.name)
    temp_remote = f"{final_remote}.tmp"
    log(f"uploading {local_path.name} to SFTP")
    sftp.put(str(local_path), temp_remote)
    sftp.rename(temp_remote, final_remote)
    os.remove(local_path)
    log(f"delivered {local_path.name}")


def main() -> int:
    files = ready_files()
    if not files:
        log("no ready CSV files found; skipping SFTP delivery")
        ping_healthcheck("HC_DELIVER_URL")
        return 0

    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())

    try:
        host = require_env("SFTP_HOST")
        port = int(require_env("SFTP_PORT"))
        log(f"connecting to SFTP host {host}:{port}")
        ssh.connect(
            hostname=host,
            port=port,
            username=require_env("SFTP_USER"),
            key_filename="/root/.ssh/id_ed25519",
            timeout=30,
        )
        with ssh.open_sftp() as sftp:
            remote_dir = require_env("SFTP_REMOTE_DIR")
            for local_path in files:
                upload_file(sftp, local_path, remote_dir)
    except Exception as exc:
        log(f"SFTP delivery failed; leaving files queued for retry: {exc}")
        return 1
    finally:
        ssh.close()

    ping_healthcheck("HC_DELIVER_URL")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
