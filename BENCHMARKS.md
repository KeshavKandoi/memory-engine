# Benchmarks & Evaluation

All numbers below were measured directly in this workspace. Unexecuted benchmarks are explicitly marked.

## Environment

- Hardware: Apple M1 Pro, 8 logical cores, 16.0 GB RAM
- OS: `macOS-27.2.1-arm64-arm-64bit`
- Python: `3.12.13`
- PostgreSQL: `18.3 (Homebrew)` (local temporary instance on `127.0.0.1:55432`)
- Connection pool: `pool_size=20`, `max_overflow=20`, `pool_timeout=10s`
- Extraction mode during DB benchmarks: `rules` (`OLLAMA_ENABLED=false`)

## Extraction Quality Evaluation (600 Held-Out Examples, 1,000 Total)

Generated with `evaluation/dataset.py` (seed `42`, `dev=400`, `held_out=600`). Evaluated with `evaluation/evaluator.py`.

| Mode | Precision | Recall | F1 | Exact Field Acc | Span Acc | FPR | FNR | Rule Res Rate | AI Fallback Rate | AI Calls Avoided | Routing Errors | Avg Latency | P95 Latency | Throughput |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `rules` | 1.0000 | 0.8841 | 0.9385 | 0.9016 | 1.0000 | 0.0000 | 0.1159 | 1.0000 | 0.0000 | 468 | 132 | 0.0499 ms | 0.1160 ms | 19,007.34 notes/s |
| `model` (mock noop) | 1.0000 | 0.8841 | 0.9385 | 0.9016 | 1.0000 | 0.0000 | 0.1159 | 0.0000 | 1.0000 | 0 | 0 | 0.1481 ms | 0.2230 ms | 6,608.77 notes/s |
| `adaptive` (mock noop) | 1.0000 | 0.8841 | 0.9385 | 0.9016 | 1.0000 | 0.0000 | 0.1159 | 0.6083 | 0.3917 | 365 | 0 | 0.0903 ms | 0.1786 ms | 10,748.50 notes/s |

Notes:
- Real Ollama (`qwen2.5:3b`) was not running during evaluation; `model` and `adaptive` runs used a deterministic mock transport returning empty JSON to measure routing, fallback, and validation overhead without fabricating LLM accuracy.
- Unsupported extraction rate, duplicate candidate rate, raw model errors, and surviving model errors were all `0.0` / `0`.
- Raw output: `results/extraction_evaluation.json`.

## PostgreSQL Performance Benchmarks (`scripts/run_benchmarks.py`)

Workload: 10 warm-up brief reads, 1 cold-start note write, 100 sequential steady-state iterations across 5 operations, plus a 20-worker barrier-synchronized concurrent confirmation race with distinct `Idempotency-Key` headers. Heavy user (`user-heavy-0001`) holds ~25% of all notes (`seed=42`).

### 1,000-Note Scale (`results/benchmark_1k.json`, total 1,102 notes / 601 commitments)

- Cold-start `create_note`: `26.259 ms`
- Steady-state wall time: `1.409 s`

| Operation | Samples | Min (ms) | Avg (ms) | P50 (ms) | P90 (ms) | P95 (ms) | P99 (ms) | Max (ms) | RPS |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `create_note` | 100 | 1.528 | 1.658 | 1.603 | 1.820 | 1.930 | 2.357 | 2.904 | 70.95 |
| `extract_rules` | 100 | 2.915 | 3.178 | 3.050 | 3.408 | 3.668 | 5.473 | 7.495 | 70.95 |
| `confirm_candidate` | 100 | 4.835 | 5.231 | 5.016 | 5.584 | 5.922 | 10.569 | 10.806 | 70.95 |
| `get_brief_heavy_user` | 100 | 2.509 | 2.653 | 2.582 | 2.728 | 2.930 | 3.480 | 5.034 | 70.95 |
| `get_changes_heavy_user` | 100 | 1.288 | 1.373 | 1.322 | 1.394 | 1.496 | 2.164 | 3.925 | 70.95 |
| `concurrent_confirm_diff_keys` (20 workers) | 20 | 46.117 | 57.095 | 61.835 | 67.178 | 67.704 | 69.742 | 69.742 | 268.67 |

- Correctness: `1` HTTP 201, `19` expected HTTP 409, `0` unexpected errors, `0` duplicate commitments, `0` duplicate tasks, `0` deadlocks.
- PostgreSQL stats: `xact_commit_delta=895`, `xact_rollback_delta=342`, `db_size=12.46 MB`, `index_size=2.37 MB`, `wal_generated=1180.02 KB`, `buffer_cache_hit_ratio=0.997144`.
- `EXPLAIN ANALYZE`: brief query `Index Only Scan` (`0.064 ms`); change feed query `Limit` (`0.052 ms`).
- Resources: app CPU `72.81%`, RSS `80.22 MB -> 90.77 MB`, checked-out connections at end `0`.

### 10,000-Note Scale (`results/benchmark_10k.json`, total 10,102 notes / 5,101 commitments)

- Cold-start `create_note`: `25.810 ms`
- Steady-state wall time: `4.421 s`

| Operation | Samples | Min (ms) | Avg (ms) | P50 (ms) | P90 (ms) | P95 (ms) | P99 (ms) | Max (ms) | RPS |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `create_note` | 100 | 1.794 | 2.198 | 2.131 | 2.361 | 2.587 | 3.286 | 3.450 | 22.62 |
| `extract_rules` | 100 | 2.978 | 3.730 | 3.503 | 4.100 | 4.409 | 7.465 | 12.358 | 22.62 |
| `confirm_candidate` | 100 | 5.004 | 5.948 | 5.448 | 6.469 | 8.922 | 11.169 | 21.812 | 22.62 |
| `get_brief_heavy_user` | 100 | 22.498 | 30.464 | 24.859 | 43.595 | 45.069 | 49.898 | 64.368 | 22.62 |
| `get_changes_heavy_user` | 100 | 1.522 | 1.866 | 1.688 | 2.125 | 2.368 | 3.906 | 7.676 | 22.62 |
| `concurrent_confirm_diff_keys` (20 workers) | 20 | 45.493 | 47.491 | 47.728 | 48.944 | 49.422 | 49.990 | 49.990 | 363.69 |

- Correctness: `1` HTTP 201, `19` expected HTTP 409, `0` unexpected errors, `0` duplicate commitments, `0` duplicate tasks, `0` deadlocks.
- PostgreSQL stats: `xact_commit_delta=1136`, `xact_rollback_delta=435`, `db_size=35.88 MB`, `index_size=15.19 MB`, `wal_generated=1199.13 KB`, `buffer_cache_hit_ratio=0.999595`.
- `EXPLAIN ANALYZE`: brief query `Index Only Scan` (`0.452 ms`); change feed query `Limit` (`0.050 ms`).
- Resources: app CPU `85.73%`, RSS `79.22 MB -> 86.78 MB`, checked-out connections at end `0`.

## Identified Bottleneck

At 10,000 notes, SQL execution for `GET /brief` remained sub-millisecond (`0.452 ms` `Index Only Scan`), while end-to-end `get_brief_heavy_user` latency rose from `2.653 ms` (1k) to `30.464 ms` (10k) because the heavy user owns ~1,250 commitments and the endpoint loads and serializes every matching commitment, its current field revisions, and its task without pagination.

## Not Executed

- `k6` scripts in `benchmarks/*.js` (`k6` binary is not installed in this environment).
- `100,000`-note and `1,000,000`-note dataset benchmarks (omitted to avoid overloading the local machine).
- `p99.9` latency (sample count per endpoint was 100, below the 1,000-sample threshold).
- Live local Ollama (`qwen2.5:3b`) inference latency/CPU/GPU benchmarks (Ollama daemon not running).
- Live PostgreSQL server stop/restart recovery test.

## Reproduction Commands

```bash
PYTHONPATH=. .venv/bin/python -m evaluation.dataset
PYTHONPATH=. .venv/bin/python -m evaluation.evaluator
PYTHONPATH=. .venv/bin/python -m scripts.generate_data --notes 1000 --users 50 --heavy-user-ratio 0.25 --seed 42
PYTHONPATH=. .venv/bin/python -m scripts.run_benchmarks --operations 100 --concurrency 20 --output results/benchmark_1k.json
PYTHONPATH=. .venv/bin/python -m scripts.generate_data --notes 10000 --users 200 --heavy-user-ratio 0.25 --seed 42
PYTHONPATH=. .venv/bin/python -m scripts.run_benchmarks --operations 100 --concurrency 20 --output results/benchmark_10k.json
```
