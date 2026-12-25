# Benchmarks & Evaluation

All figures below distinguish **historical baseline measurements** (collected before the hardening changes in this repository) from **unexecuted post-change runs**. No values are fabricated.

## Historical Baselines (Pre-Hardening)

### Historical Docker HTTP Benchmarks (Note Create + Brief Only)

These historical k6 runs exercised only note creation and brief retrieval, not the full commitment lifecycle.

| Workload | Duration | Max VUs | Requests | Success Rate | HTTP Error Rate | Avg (ms) | P50 (ms) | P90 (ms) | P95 (ms) | P99 (ms) | Throughput |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Docker HTTP smoke | 15s | 1 | 3,976 | 100% | 0% | 3.60 | 2.92 | 6.39 | 7.60 | 12.52 | 264.97 req/s |
| Docker HTTP load | 75s | 25 | 29,484 | 100% | 0% | 34.98 | 33.36 | 63.67 | 71.90 | 88.18 | 393.10 req/s |

### Historical Real-Ollama Extraction Evaluation (100 Held-Out Examples, Seed 42)

Preserved verbatim in `results/extraction_real_100.json`. Note that in this historical script version, `false_positive_rate` actually computed false discovery rate (`FP / (TP + FP)`), `surviving_model_errors` was hardcoded to `0`, and `model` fell back to rules when unavailable/empty.

| Mode | Precision | Recall | F1 | Exact Field Acc | TP | FP | FN | Raw Model Errors | AI Calls Avoided | Avg Latency (ms) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `rules` | 100.00% | 89.61% | 94.52% | 91.30% | 69 | 0 | 8 | 0 | 84% | 0.0683 |
| `model` (real Ollama) | 88.89% | 83.12% | 85.91% | 68.75% | 64 | 8 | 13 | 72 | 0% | 1689.9249 |
| `adaptive` (real Ollama) | 95.83% | 89.61% | 92.62% | 91.30% | 69 | 3 | 8 | 23 | 65% | 615.7268 |

### Historical Direct Service / PostgreSQL Benchmarks (Rules Only)

Preserved verbatim in `results/benchmark_1k.json` and `results/benchmark_10k.json` (Apple M1 Pro, 8 cores, 16 GB RAM, Python 3.12.13, PostgreSQL 18.3, `pool_size=20`, `max_overflow=20`, heavy user owns ~25% of stored notes).

| Scale | Notes | Commitments | `create_note` avg | `extract_rules` avg | `confirm_candidate` avg | `get_brief` hot user avg | `get_changes` hot user avg | Brief EXPLAIN | 20-Worker Confirm Race |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1k | 1,102 | 601 | 1.658 ms | 3.178 ms | 5.231 ms | 2.653 ms | 1.373 ms | 0.064 ms (`Index Only Scan`) | 1×201, 19×409, 0 duplicates, 0 deadlocks |
| 10k | 10,102 | 5,101 | 2.198 ms | 3.730 ms | 5.948 ms | 30.464 ms | 1.866 ms | 0.452 ms (`Index Only Scan`) | 1×201, 19×409, 0 duplicates, 0 deadlocks |

Identified bottleneck: at 10,000 notes, SQL execution for `GET /brief` remained sub-millisecond (`0.452 ms`), while end-to-end latency grew to `30.464 ms` because all ~1,250 commitments (with field revisions and task rows) are hydrated and serialized without pagination.

## Historical Mock-Transport 600 Held-Out Evaluation

Preserved in `results/extraction_evaluation.json` (mock transport returning empty JSON; does not measure LLM quality).

## Post-Hardening Benchmarks — Not Executed Automatically

The following runs are prepared and must be executed manually against the updated code (no results claimed yet):

- Real Ollama extraction evaluations on `evaluation/dataset.jsonl` (30-sample smoke, 100-sample representative, 600-sample held-out) and `evaluation/independent_dataset.jsonl` (independent 300-example set).
- Updated k6 suite (`benchmarks/smoke.js`, `load.js`, `stress.js`, `spike.js`, `soak.js`, `breakpoint.js`, `mixed_workload.js`, `concurrent_confirm.js`, `concurrent_version_conflict.js`).
- `100,000`-note and `1,000,000`-note synthetic dataset benchmarks (stored note counts, not concurrent virtual users).
- Resource monitoring via `scripts/monitor_resources.py` (macOS, Docker, PostgreSQL, Ollama).
- Disposable PostgreSQL server stop/restart recovery test.

## Reproduction Commands

See [README.md](README.md) for copy-paste commands for every evaluation, k6 profile, synthetic dataset scale, resource monitor, and report summary run.

Use `scripts/summarize_benchmarks.py` to generate a unified JSON summary strictly from real result artifacts inside `results/`.

## Memory Engine submission measurements

Both 60-second k6 runs used rules extraction. These are historical HTTP results. Starting database sizes were not controlled across runs. The unpaginated brief grows with each user's supported commitments.

| Artifact | Workload | HTTP requests | Observations |
| --- | --- | ---: | --- |
| [Mixed](results/raw/mixed_100vu_60s_4workers_opt.json) | 100 independent VUs | 48,111 | 772.6 requests/s, HTTP P95 284.5 ms |
| [Hot user](results/raw/hot_user_20vu_60s.json) | 20 VUs sharing one identity | 18,121 | 37 expected conflicts, zero unexpected errors and zero detected consistency violations |

The hot-user script skips the revoked-claim check during contention. The counters cover only the assertions executed. The real Ollama smoke test checks response status. See the historical extraction table for model quality measurements.
