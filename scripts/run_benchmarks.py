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
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psutil
import psycopg
from fastapi.testclient import TestClient

from app.config import Settings
from app.database import get_engine, reset_engine
from app.exceptions import ConflictError
from app.main import create_app
from app.schemas.api import ConfirmCandidateRequest, CreateCorrectionRequest, PatchCommitmentRequest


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


def _git_commit() -> str:
    with contextlib.suppress(Exception):
        return subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], text=True).strip()
    return "unavailable"


def _ollama_version() -> str:
    with contextlib.suppress(Exception):
        return subprocess.check_output(["ollama", "--version"], text=True).strip()
    return "unavailable"


def _collect_pg_stats(dsn: str, hot_user: str) -> dict[str, Any]:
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
            "WHERE user_id = %s AND support_status = 'supported' "
            "AND status = 'confirmed' "
            "AND (due_date_value <= CURRENT_DATE OR due_date_value IS NULL) "
            "ORDER BY due_date_value ASC NULLS LAST, id ASC",
            (hot_user,),
        ).fetchone()[0]
        explain_changes = conn.execute(
            "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) "
            "SELECT id, position FROM change_events "
            "WHERE user_id = %s AND position > 0 "
            "ORDER BY position ASC LIMIT 100",
            (hot_user,),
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


def run_benchmark(
    database_url: str,
    operations: int,
    concurrency: int,
    hot_user: str = "user-hot-0001",
    extraction_mode: str = "rules",
) -> dict[str, Any]:
    dsn = database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    cfg = Settings(
        database_url=database_url,
        database_pool_size=20,
        database_max_overflow=20,
        database_pool_timeout=10,
        extraction_mode=extraction_mode,
        ollama_enabled=False,
    )
    reset_engine(cfg)
    app = create_app(settings=cfg)
    service = app.state.memory_service

    pg_before = _collect_pg_stats(dsn, hot_user)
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
        for _ in range(10):
            client.get("/brief", headers={"X-User-ID": hot_user})

    lats: dict[str, list[float]] = {
        name: []
        for name in (
            "create_note",
            "get_note",
            "extract",
            "list_candidates",
            "confirm_candidate",
            "idempotent_replay",
            "get_commitment",
            "patch_commitment",
            "correct_commitment",
            "revoke_note",
            "get_brief_hot_user",
            "get_changes_hot_user",
        )
    }
    unexpected_errors = 0

    wall_start = time.perf_counter()
    for i in range(operations):
        uid = f"bench-user-{i % 10}"
        t0 = time.perf_counter()
        note = service.create_note(user_id=uid, content="I promised Priya the roadmap by today.")
        lats["create_note"].append((time.perf_counter() - t0) * 1000)

        t0 = time.perf_counter()
        service.get_note(user_id=uid, note_id=note.id)
        lats["get_note"].append((time.perf_counter() - t0) * 1000)

        t0 = time.perf_counter()
        ext = service.extract_note(user_id=uid, note_id=note.id, mode=extraction_mode)
        lats["extract"].append((time.perf_counter() - t0) * 1000)

        t0 = time.perf_counter()
        service.list_note_candidates(user_id=uid, note_id=note.id)
        lats["list_candidates"].append((time.perf_counter() - t0) * 1000)

        t0 = time.perf_counter()
        _, conf = service.confirm_candidate(
            user_id=uid,
            candidate_id=ext.candidates[0].id,
            idempotency_key=f"bench-k-{i}",
            request=ConfirmCandidateRequest(),
        )
        lats["confirm_candidate"].append((time.perf_counter() - t0) * 1000)

        t0 = time.perf_counter()
        service.confirm_candidate(
            user_id=uid,
            candidate_id=ext.candidates[0].id,
            idempotency_key=f"bench-k-{i}",
            request=ConfirmCandidateRequest(),
        )
        lats["idempotent_replay"].append((time.perf_counter() - t0) * 1000)

        comm_id = conf.commitment.id
        t0 = time.perf_counter()
        service.get_commitment(user_id=uid, commitment_id=comm_id)
        lats["get_commitment"].append((time.perf_counter() - t0) * 1000)

        t0 = time.perf_counter()
        patched = service.patch_commitment(
            user_id=uid,
            commitment_id=comm_id,
            expected_version=1,
            request=PatchCommitmentRequest(task_status="completed"),
        )
        lats["patch_commitment"].append((time.perf_counter() - t0) * 1000)

        corr_text = "Moved to 28 December."
        corr_note = service.create_note(user_id=uid, content=corr_text)
        t0 = time.perf_counter()
        service.correct_commitment(
            user_id=uid,
            commitment_id=comm_id,
            header_version=patched.version,
            request=CreateCorrectionRequest(
                source_note_id=corr_note.id,
                corrected_fields=[
                    {
                        "field_name": "due_date",
                        "value": "2026-12-28",
                        "span_start": corr_text.index("28 December"),
                        "span_end": corr_text.index("28 December") + len("28 December"),
                    }
                ],
            ),
        )
        lats["correct_commitment"].append((time.perf_counter() - t0) * 1000)

        t0 = time.perf_counter()
        service.revoke_note(user_id=uid, note_id=note.id, reason="bench_cleanup")
        lats["revoke_note"].append((time.perf_counter() - t0) * 1000)

        t0 = time.perf_counter()
        service.get_brief(user_id=hot_user)
        lats["get_brief_hot_user"].append((time.perf_counter() - t0) * 1000)

        t0 = time.perf_counter()
        service.get_changes(user_id=hot_user, limit=100)
        lats["get_changes_hot_user"].append((time.perf_counter() - t0) * 1000)
    wall_elapsed = time.perf_counter() - wall_start

    race_note = service.create_note(
        user_id="bench-race",
        content="I promised Priya the roadmap by today.",
    )
    race_cand = (
        service.extract_note(user_id="bench-race", note_id=race_note.id, mode="rules")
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
    pg_after = _collect_pg_stats(dsn, hot_user)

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
        user_total = conn.execute("SELECT COUNT(DISTINCT user_id) FROM notes").fetchone()[0]

    total_time = max(wall_elapsed + race_elapsed, 0.001)
    cpu_sec = (cpu_after.user - cpu_before.user) + (cpu_after.system - cpu_before.system)

    return {
        "benchmark_name": "direct_service_database_benchmark",
        "timestamp": datetime.now(UTC).isoformat(),
        "git_commit": _git_commit(),
        "hardware": _collect_hardware(),
        "ollama_version": _ollama_version(),
        "model_name": cfg.ollama_model if cfg.ollama_enabled else None,
        "extraction_mode": extraction_mode,
        "pool_config": {
            "pool_size": cfg.database_pool_size,
            "max_overflow": cfg.database_max_overflow,
            "pool_timeout_s": cfg.database_pool_timeout,
        },
        "dataset_totals": {
            "notes": int(note_total),
            "commitments": int(comm_total),
            "distinct_stored_users": int(user_total),
        },
        "operations_per_endpoint": operations,
        "cold_start_note_ms": round(cold_latencies[0], 3),
        "steady_state_wall_s": round(wall_elapsed, 3),
        "endpoints": {
            **{k: _summarize_latencies(v, wall_elapsed) for k, v in lats.items()},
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
            "scope": "benchmark_python_process_only",
            "app_cpu_pct": round((cpu_sec / total_time) * 100, 2),
            "app_rss_start_mb": round(rss_before / (1024**2), 2),
            "app_rss_end_mb": round(rss_after / (1024**2), 2),
            "pool_checked_out_end": get_engine().pool.checkedout(),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run direct Memory Engine database benchmarks")
    parser.add_argument(
        "--database-url",
        default=os.environ.get(
            "DATABASE_URL",
            "postgresql+psycopg://memory_engine:memory_engine@127.0.0.1:5432/memory_engine",
        ),
    )
    parser.add_argument("--operations", type=int, default=100)
    parser.add_argument("--concurrency", type=int, default=20)
    parser.add_argument("--hot-user", default="user-hot-0001")
    parser.add_argument("--extraction-mode", choices=("rules", "adaptive"), default="rules")
    parser.add_argument("--output", default=None)
    args = parser.parse_args()
    report = run_benchmark(
        args.database_url,
        args.operations,
        args.concurrency,
        hot_user=args.hot_user,
        extraction_mode=args.extraction_mode,
    )
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out = Path(args.output or f"results/raw/benchmark_{stamp}.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
