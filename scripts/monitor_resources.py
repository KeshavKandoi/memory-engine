import argparse
import contextlib
import json
import os
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psutil
import psycopg


def _sample_docker() -> list[dict[str, Any]] | None:
    try:
        raw = subprocess.check_output(
            ["docker", "stats", "--no-stream", "--format", "{{json .}}"],
            text=True,
            timeout=5,
        )
    except Exception:
        return None
    rows: list[dict[str, Any]] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        with contextlib.suppress(json.JSONDecodeError):
            rows.append(json.loads(line))
    return rows


def _sample_process_match(needle: str) -> dict[str, Any]:
    cpu_pct = 0.0
    rss_bytes = 0
    matched = 0
    for proc in psutil.process_iter(["name", "cmdline", "cpu_percent", "memory_info"]):
        try:
            name = (proc.info.get("name") or "").casefold()
            cmdline = " ".join(proc.info.get("cmdline") or []).casefold()
            if needle in name or needle in cmdline:
                matched += 1
                cpu_pct += float(proc.info.get("cpu_percent") or 0.0)
                mem = proc.info.get("memory_info")
                if mem is not None:
                    rss_bytes += int(mem.rss)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    if matched == 0:
        return {"status": "unavailable", "process_count": 0, "cpu_pct": None, "rss_mb": None}
    return {
        "status": "ok",
        "process_count": matched,
        "cpu_pct": round(cpu_pct, 2),
        "rss_mb": round(rss_bytes / (1024**2), 2),
    }


def _sample_postgres(database_url: str | None) -> dict[str, Any] | None:
    if not database_url:
        return None
    dsn = database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    try:
        with psycopg.connect(dsn, connect_timeout=2) as conn:
            db = conn.execute(
                "SELECT numbackends, xact_commit, xact_rollback, blks_read, blks_hit, "
                "deadlocks, pg_database_size(current_database()), pg_current_wal_lsn()::text "
                "FROM pg_stat_database WHERE datname = current_database()"
            ).fetchone()
            locks = conn.execute("SELECT COUNT(*) FROM pg_locks WHERE NOT granted").fetchone()[0]
            active_tx = conn.execute(
                "SELECT COUNT(*) FROM pg_stat_activity "
                "WHERE datname = current_database() AND state = 'active'"
            ).fetchone()[0]
            table_sizes = conn.execute(
                "SELECT relname, pg_total_relation_size(relid), pg_indexes_size(relid) "
                "FROM pg_stat_user_tables ORDER BY pg_total_relation_size(relid) DESC LIMIT 10"
            ).fetchall()
    except Exception:
        return None
    return {
        "connections": int(db[0]),
        "active_transactions": int(active_tx),
        "waiting_locks": int(locks),
        "xact_commit": int(db[1]),
        "xact_rollback": int(db[2]),
        "blks_read": int(db[3]),
        "blks_hit": int(db[4]),
        "deadlocks": int(db[5]),
        "database_size_mb": round(int(db[6]) / (1024**2), 2),
        "wal_lsn": db[7],
        "top_tables": [
            {
                "table": row[0],
                "total_mb": round(int(row[1]) / (1024**2), 3),
                "index_mb": round(int(row[2]) / (1024**2), 3),
            }
            for row in table_sizes
        ],
    }


def collect_snapshot(database_url: str | None) -> dict[str, Any]:
    disk = psutil.disk_io_counters()
    net = psutil.net_io_counters()
    return {
        "timestamp": datetime.now(UTC).isoformat(),
        "system": {
            "cpu_percent": psutil.cpu_percent(interval=None),
            "memory_used_mb": round(psutil.virtual_memory().used / (1024**2), 2),
            "memory_total_mb": round(psutil.virtual_memory().total / (1024**2), 2),
            "disk_read_bytes": int(disk.read_bytes) if disk is not None else None,
            "disk_write_bytes": int(disk.write_bytes) if disk is not None else None,
            "net_bytes_sent": int(net.bytes_sent) if net is not None else None,
            "net_bytes_recv": int(net.bytes_recv) if net is not None else None,
        },
        "processes": {
            "uvicorn_api": _sample_process_match("uvicorn"),
            "postgres": _sample_process_match("postgres"),
            "ollama": _sample_process_match("ollama"),
        },
        "docker": _sample_docker(),
        "postgres_stats": _sample_postgres(database_url),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Sample macOS, Docker, PostgreSQL, and Ollama resource usage."
    )
    parser.add_argument("--interval", type=float, default=2.0)
    parser.add_argument("--samples", type=int, default=5)
    parser.add_argument(
        "--database-url",
        default=os.environ.get("DATABASE_URL"),
    )
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()

    snapshots: list[dict[str, Any]] = []
    for idx in range(args.samples):
        snapshots.append(collect_snapshot(args.database_url))
        if idx < args.samples - 1:
            time.sleep(args.interval)

    report = {
        "scope": "host_and_optional_docker_postgres_ollama",
        "interval_seconds": args.interval,
        "sample_count": len(snapshots),
        "snapshots": snapshots,
    }
    out = args.output or Path(
        f"results/raw/resources_{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}.json"
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
