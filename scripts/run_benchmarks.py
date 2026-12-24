import argparse
import contextlib
import json
import os
import platform
import statistics
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import psutil
import psycopg
from fastapi.testclient import TestClient

from app.config import Settings
from app.database import get_engine, reset_engine
from app.main import create_app


def _percentile(sorted_vals: list[float], pct: float) -> float | None:
    if not sorted_vals:
        return None
    if len(sorted_vals) < 1000 and pct >= 99.9:
        return None
    idx = min(len(sorted_vals) - 1, int(round((pct / 100.0) * (len(sorted_vals) - 1))))
    return round(sorted_vals[idx], 3)


def _summarize_latencies(latencies_ms: list[float], elapsed_s: float) -> dict[str, Any]:
    s = sorted(latencies_ms)
    return {
        "samples": len(s),
        "min_ms": round(s[0], 3) if s else 0.0,
        "avg_ms": round(statistics.fmean(s), 3) if s else 0.0,
        "max_ms": round(s[-1], 3) if s else 0.0,
        "p50_ms": _percentile(s, 50),
        "p90_ms": _percentile(s, 90),
        "p95_ms": _percentile(s, 95),
        "p99_ms": _percentile(s, 99),
        "p99_9_ms": _percentile(s, 99.9),
        "rps": round(len(s) / elapsed_s, 2) if elapsed_s > 0 else 0.0,
    }


def _collect_pg_stats(dsn: str) -> dict[str, Any]:
    with psycopg.connect(dsn) as conn:
        db_row = conn.execute(
            "SELECT xact_commit, xact_rollback, blks_read, blks_hit, deadlocks, "
            "pg_database_size(current_database()), pg_current_wal_lsn()::text "
            "FROM pg_stat_database WHERE datname = current_database()"
        ).fetchone()
        idx_size = conn.execute(
            "SELECT COALESCE(SUM(pg_indexes_size(relid)), 0) FROM pg_stat_user_tables"
        ).fetchone()[0]
        version = conn.execute("SHOW server_version").fetchone()[0]
        explain_brief = conn.execute(
            "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) "
            "SELECT id, due_date_value FROM commitments "
            "WHERE user_id = 'user-heavy-0001' AND support_status = 'supported' "
            "AND status = 'confirmed' "
            "AND (due_date_value <= CURRENT_DATE OR due_date_value IS NULL) "
            "ORDER BY due_date_value ASC NULLS LAST, id ASC"
        ).fetchone()[0]
        explain_changes = conn.execute(
            "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) "
            "SELECT id, position FROM change_events "
            "WHERE user_id = 'user-heavy-0001' AND position > 0 "
            "ORDER BY position ASC LIMIT 100"
        ).fetchone()[0]
    blks_read = int(db_row[2] or 0)
    blks_hit = int(db_row[3] or 0)
    hit_ratio = (blks_hit / (blks_hit + blks_read)) if (blks_hit + blks_read) > 0 else 1.0
    return {
        "server_version": version,
        "xact_commit": int(db_row[0]),
        "xact_rollback": int(db_row[1]),
        "deadlocks": int(db_row[4]),
        "database_size_bytes": int(db_row[5]),
        "index_size_bytes": int(idx_size),
        "wal_lsn": db_row[6],
        "buffer_cache_hit_ratio": round(hit_ratio, 6),
        "explain_brief_execution_ms": explain_brief[0]["Execution Time"],
        "explain_brief_node_type": explain_brief[0]["Plan"]["Node Type"],
        "explain_changes_execution_ms": explain_changes[0]["Execution Time"],
        "explain_changes_node_type": explain_changes[0]["Plan"]["Node Type"],
    }


def _collect_hardware() -> dict[str, Any]:
    cpu_brand = platform.processor()
    with contextlib.suppress(Exception):
        cpu_brand = subprocess.check_output(
            ["sysctl", "-n", "machdep.cpu.brand_string"],
            text=True,
        ).strip()
    return {
        "os": platform.platform(),
        "python": platform.python_version(),
        "cpu": cpu_brand,
        "logical_cores": os.cpu_count(),
        "memory_total_gb": round(psutil.virtual_memory().total / (1024**3), 2),
    }


def run_benchmark(database_url: str, operations: int, concurrency: int) -> dict[str, Any]:
    dsn = database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    cfg = Settings(
        database_url=database_url,
        database_pool_size=20,
        database_max_overflow=20,
        ollama_enabled=False,
    )
    reset_engine(cfg)
    app = create_app(settings=cfg)
    service = app.state.memory_service

    pg_before = _collect_pg_stats(dsn)
    proc = psutil.Process(os.getpid())
    cpu_before = proc.cpu_times()
    rss_before = proc.memory_info().rss

    cold_latencies: list[float] = []
    with TestClient(app) as client:
        t0 = time.perf_counter()
        r = client.post(
            "/notes",
            json={"content": "I promised Priya the roadmap by today."},
            headers={"X-User-ID": "bench-cold"},
        )
        cold_latencies.append((time.perf_counter() - t0) * 1000)
        assert r.status_code == 201

        for i in range(10):
            client.get("/brief", headers={"X-User-ID": "user-heavy-0001"})
            if i == 0:
                pass

    note_lats: list[float] = []
    extract_lats: list[float] = []
    confirm_lats: list[float] = []
    brief_lats: list[float] = []
    changes_lats: list[float] = []
    unexpected_errors = 0

    wall_start = time.perf_counter()
    for i in range(operations):
        uid = f"bench-user-{i % 10}"
        t0 = time.perf_counter()
        note = service.create_note(user_id=uid, content="I promised Priya the roadmap by today.")
        note_lats.append((time.perf_counter() - t0) * 1000)

        t0 = time.perf_counter()
        ext = service.extract_note(user_id=uid, note_id=note.id, mode="rules")
        extract_lats.append((time.perf_counter() - t0) * 1000)

        t0 = time.perf_counter()
        from app.schemas.api import ConfirmCandidateRequest

        service.confirm_candidate(
            user_id=uid,
            candidate_id=ext.candidates[0].id,
            idempotency_key=f"bench-k-{i}",
            request=ConfirmCandidateRequest(),
        )
        confirm_lats.append((time.perf_counter() - t0) * 1000)

        t0 = time.perf_counter()
        service.get_brief(user_id="user-heavy-0001")
        brief_lats.append((time.perf_counter() - t0) * 1000)

        t0 = time.perf_counter()
        service.get_changes(user_id="user-heavy-0001", limit=100)
        changes_lats.append((time.perf_counter() - t0) * 1000)
    wall_elapsed = time.perf_counter() - wall_start

    race_note = service.create_note(
        user_id="bench-race",
        content="I promised Priya the roadmap by today.",
    )
    race_cand = (
        service.extract_note(
            user_id="bench-race",
            note_id=race_note.id,
            mode="rules",
        )
        .candidates[0]
        .id
    )
    barrier = threading.Barrier(concurrency)
    confirm_409 = 0
    confirm_201 = 0
    confirm_lats_race: list[float] = []
    lock = threading.Lock()

    def race_confirm(idx: int) -> None:
        nonlocal confirm_409, confirm_201, unexpected_errors
        from app.exceptions import ConflictError
        from app.schemas.api import ConfirmCandidateRequest

        barrier.wait(timeout=15)
        t0 = time.perf_counter()
        try:
            service.confirm_candidate(
                user_id="bench-race",
                candidate_id=race_cand,
                idempotency_key=f"bench-race-{idx}",
                request=ConfirmCandidateRequest(),
            )
            dt = (time.perf_counter() - t0) * 1000
            with lock:
                confirm_201 += 1
                confirm_lats_race.append(dt)
        except ConflictError:
            dt = (time.perf_counter() - t0) * 1000
            with lock:
                confirm_409 += 1
                confirm_lats_race.append(dt)
        except Exception:
            with lock:
                unexpected_errors += 1

    race_start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        list(pool.map(race_confirm, range(concurrency)))
    race_elapsed = time.perf_counter() - race_start

    cpu_after = proc.cpu_times()
    rss_after = proc.memory_info().rss
    pg_after = _collect_pg_stats(dsn)

    with psycopg.connect(dsn) as conn:
        wal_diff = conn.execute(
            "SELECT pg_wal_lsn_diff(%s::pg_lsn, %s::pg_lsn)",
            (pg_after["wal_lsn"], pg_before["wal_lsn"]),
        ).fetchone()[0]
        dup_commitments = conn.execute(
            "SELECT COUNT(*) FROM (SELECT candidate_id FROM commitments "
            "GROUP BY candidate_id HAVING COUNT(*) > 1) s"
        ).fetchone()[0]
        dup_tasks = conn.execute(
            "SELECT COUNT(*) FROM (SELECT commitment_id FROM tasks "
            "GROUP BY commitment_id HAVING COUNT(*) > 1) s"
        ).fetchone()[0]
        note_total = conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
        comm_total = conn.execute("SELECT COUNT(*) FROM commitments").fetchone()[0]

    total_time = max(wall_elapsed + race_elapsed, 0.001)
    cpu_sec = (cpu_after.user - cpu_before.user) + (cpu_after.system - cpu_before.system)
    pool_obj = get_engine().pool

    return {
        "hardware": _collect_hardware(),
        "pool_config": {
            "pool_size": cfg.database_pool_size,
            "max_overflow": cfg.database_max_overflow,
            "pool_timeout_s": cfg.database_pool_timeout,
        },
        "dataset_totals": {
            "notes": int(note_total),
            "commitments": int(comm_total),
        },
        "operations_per_endpoint": operations,
        "cold_start_note_ms": round(cold_latencies[0], 3),
        "steady_state_wall_s": round(wall_elapsed, 3),
        "endpoints": {
            "create_note": _summarize_latencies(note_lats, wall_elapsed),
            "extract_rules": _summarize_latencies(extract_lats, wall_elapsed),
            "confirm_candidate": _summarize_latencies(confirm_lats, wall_elapsed),
            "get_brief_heavy_user": _summarize_latencies(brief_lats, wall_elapsed),
            "get_changes_heavy_user": _summarize_latencies(changes_lats, wall_elapsed),
            "concurrent_confirm_diff_keys": {
                **_summarize_latencies(confirm_lats_race, race_elapsed),
                "concurrency": concurrency,
                "created_201": confirm_201,
                "expected_conflict_409": confirm_409,
            },
        },
        "correctness": {
            "unexpected_errors": unexpected_errors,
            "duplicate_commitments": int(dup_commitments),
            "duplicate_tasks": int(dup_tasks),
        },
        "postgres": {
            "server_version": pg_after["server_version"],
            "xact_commit_delta": pg_after["xact_commit"] - pg_before["xact_commit"],
            "xact_rollback_delta": pg_after["xact_rollback"] - pg_before["xact_rollback"],
            "deadlocks_delta": pg_after["deadlocks"] - pg_before["deadlocks"],
            "database_size_mb": round(pg_after["database_size_bytes"] / (1024**2), 2),
            "index_size_mb": round(pg_after["index_size_bytes"] / (1024**2), 2),
            "wal_generated_kb": round(float(wal_diff) / 1024.0, 2),
            "buffer_cache_hit_ratio": pg_after["buffer_cache_hit_ratio"],
            "explain_brief_execution_ms": pg_after["explain_brief_execution_ms"],
            "explain_brief_node_type": pg_after["explain_brief_node_type"],
            "explain_changes_execution_ms": pg_after["explain_changes_execution_ms"],
            "explain_changes_node_type": pg_after["explain_changes_node_type"],
        },
        "resources": {
            "app_cpu_pct": round((cpu_sec / total_time) * 100, 2),
            "app_rss_start_mb": round(rss_before / (1024**2), 2),
            "app_rss_end_mb": round(rss_after / (1024**2), 2),
            "pool_checked_out_end": pool_obj.checkedout(),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--database-url",
        default=os.environ.get(
            "DATABASE_URL",
            "postgresql+psycopg://nile:nile@127.0.0.1:55432/nile_memory",
        ),
    )
    parser.add_argument("--operations", type=int, default=100)
    parser.add_argument("--concurrency", type=int, default=20)
    parser.add_argument("--output", default="results/benchmark_summary.json")
    args = parser.parse_args()
    report = run_benchmark(args.database_url, args.operations, args.concurrency)
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
