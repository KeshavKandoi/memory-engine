# Benchmarks and Extraction Evaluation

This document consolidates every verified extraction evaluation, k6 workload, before/after optimization run, direct PostgreSQL benchmark, and historical pre-hardening baseline (consolidated from the removed root `BENCHMARKS.md`, preserved in Git commit `bb0d17c`).

## Extraction Evaluation

All datasets are **synthetic JSONL corpora**: `evaluation/dataset.jsonl` (`1,000` examples), `evaluation/independent_dataset.jsonl` (`300`), `evaluation/validation_dataset.jsonl` (`300`), and `evaluation/conditional_audit_dataset.jsonl` (`300`). Real-model evaluations used local Ollama `qwen2.5:3b`. Exposed and historical artifacts are kept separate rather than merged.

### Frozen Conditional-Audit Set (`300` examples, seed `20261225`)

Before-and-after comparison on the unchanged frozen dataset following the gerund validator, double-verb suffix, and quoted-promise sentence-splitting fixes. Sources: [eval_conditional_audit_rules.json](../results/raw/eval_conditional_audit_rules.json), [eval_conditional_audit_adaptive.json](../results/raw/eval_conditional_audit_adaptive.json), [eval_conditional_audit_rules_post_audit.json](../results/raw/eval_conditional_audit_rules_post_audit.json), [eval_conditional_audit_adaptive_post_audit.json](../results/raw/eval_conditional_audit_adaptive_post_audit.json).

| Run | Mode | TP | FP | FN | Precision | Recall | F1 | Exact Field | Field Span | Cand. Span | Sem. Evidence | AI Calls | Skipped OK | Avg (ms) | P50 (ms) | P95 (ms) | P99 (ms) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Pre-audit | `rules` | 121 | 0 | 29 | 100.00% | 80.67% | 89.30% | 100.00% | 100.00% | 75.21% | 100.00% | 0 | 280 | 0.17 | 0.08 | 0.42 | 0.51 |
| Post-audit | `rules` | 130 | 0 | 20 | 100.00% | 86.67% | 92.86% | 100.00% | 100.00% | 70.00% | 100.00% | 0 | 280 | 0.17 | 0.08 | 0.38 | 0.49 |
| Pre-audit | `adaptive` (`qwen2.5:3b`) | 141 | 0 | 9 | 100.00% | 94.00% | 96.91% | 97.87% | 100.00% | 78.72% | 100.00% | 20 | 280 | 150.92 | 0.16 | 1990.45 | 2199.62 |
| Post-audit | `adaptive` (`qwen2.5:3b`) | 150 | 0 | 0 | 100.00% | 100.00% | 100.00% | 98.00% | 100.00% | 74.00% | 100.00% | 20 | 280 | 138.02 | 0.23 | 2011.46 | 2126.18 |

- Post-audit `adaptive`: `ai_calls_avoided=280`, `routing_errors=0`, `raw_model_errors=0`, `accepted_incorrect_model_candidates=3`, `surviving_model_errors=0`.
- Post-audit `rules` across all four unchanged frozen datasets (1,500 examples, 675 negatives) achieved `0` false positives (`100.00%` precision): `conditional_audit` `130/0/20` (`92.86%` F1), `validation` `120/0/25` (`90.57%` F1), `independent` `150/0/20` (`93.75%` F1), and `held_out` 600 `366/0/48` (`93.85%` F1).
- `exact_candidate_span_accuracy` reflects the `Action log:` clause-prefix convention on the 9 recovered gerund examples; `field_span_accuracy` and `semantic_evidence_accuracy` remained `100.00%`.

### Earlier Exposed Datasets

| Artifact | Dataset (Seed) | Mode | TP | FP | FN | Precision | Recall | F1 | Exact Field | AI Calls | Avoided | Avg (ms) | P95 (ms) | P99 (ms) |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| [eval_validation_v2_rules.json](../results/raw/eval_validation_v2_rules.json) | `validation` 300 (90210) | `rules` | 120 | 8 | 25 | 93.75% | 82.76% | 87.91% | 100.00% | 0 | — | 0.07 | 0.15 | 0.18 |
| [eval_validation_v2_adaptive.json](../results/raw/eval_validation_v2_adaptive.json) | `validation` 300 (90210) | `adaptive` | 145 | 8 | 0 | 94.77% | 100.00% | 97.32% | 98.62% | 25 | 275 | 195.02 | 2080.82 | 2599.29 |
| [extraction_independent_300.json](../results/extraction_independent_300.json) | `independent` 300 (42) | `rules` | 150 | 5 | 20 | 96.77% | 88.24% | 92.31% | 100.00% | 0 | — | 0.11 | 0.25 | 0.35 |
| [extraction_independent_300.json](../results/extraction_independent_300.json) | `independent` 300 (42) | `model_only` | 89 | 7 | 81 | 92.71% | 52.35% | 66.92% | 29.21% | 300 | — | 873.30 | 1921.59 | 2341.80 |
| [extraction_independent_300.json](../results/extraction_independent_300.json) | `independent` 300 (42) | `model` | 165 | 12 | 5 | 93.22% | 97.06% | 95.10% | 61.82% | 300 | — | 859.23 | 1944.08 | 2251.36 |
| [extraction_independent_300.json](../results/extraction_independent_300.json) | `independent` 300 (42) | `adaptive` | 165 | 5 | 5 | 97.06% | 97.06% | 97.06% | 100.00% | 20 | 280 | 121.12 | 1689.08 | 1960.08 |
| [extraction_quote_fix_600.json](../results/extraction_quote_fix_600.json) | `held_out` 600 (42) | `rules` | 366 | 0 | 48 | 100.00% | 88.41% | 93.85% | 100.00% | 0 | — | 0.08 | 0.21 | 0.30 |
| [extraction_quote_fix_600.json](../results/extraction_quote_fix_600.json) | `held_out` 600 (42) | `model_only` | 365 | 0 | 49 | 100.00% | 88.16% | 93.71% | 12.88% | 600 | — | 1269.69 | 3514.56 | 4191.45 |
| [extraction_quote_fix_600.json](../results/extraction_quote_fix_600.json) | `held_out` 600 (42) | `model` | 414 | 0 | 0 | 100.00% | 100.00% | 100.00% | 23.19% | 600 | — | 1476.39 | 4071.31 | 4795.71 |
| [extraction_quote_fix_600.json](../results/extraction_quote_fix_600.json) | `held_out` 600 (42) | `adaptive` | 414 | 0 | 0 | 100.00% | 100.00% | 100.00% | 95.65% | 48 | 468 | 194.49 | 2311.71 | 2599.45 |
| [extraction_quote_fix_100.json](../results/extraction_quote_fix_100.json) | `held_out` 100 (42) | `adaptive` | 77 | 0 | 0 | 100.00% | 100.00% | 100.00% | 97.40% | 8 | 84 | 147.30 | 1802.49 | 1896.08 |

Notes:

- `eval_validation_v2_*` preceded the conditional-guard fix (all 8 FPs were conditional clauses).
- In `extraction_quote_fix_600.json`, `model_only` had `318/365` accepted candidates with field mismatches (`180` raw model errors) and `adaptive` had `18/48` accepted model candidates with field mismatches; `model` achieves `100%` recall via fallback to validated rule candidates.
- Historical pre-fix/regression artifacts retained for auditability: [extraction_real_100.json](../results/extraction_real_100.json) (initial baseline where `adaptive` scored `95.83%` P / `92.62%` F1, `615.73 ms` avg; in that older script version, `false_positive_rate` computed false discovery rate `FP / (TP + FP)`, `surviving_model_errors` was hardcoded to `0`, and `model` fell back to rules when unavailable/empty) and [extraction_post_fix_100.json](../results/extraction_post_fix_100.json) (intermediate regression where `model_only` returned `0` candidates across `100` calls before the quote-anchor fix).
- Removed after archiving outside the repository (still available at Git commit `bb0d17c`): mock-transport `results/extraction_evaluation.json` (600 held-out examples returning empty JSON; `rules` TP `366`, FP `0`, FN `48`, P `100.00%`, R `88.41%`, F1 `93.85%`, exact field `90.16%`, avg `0.0675 ms`; does not measure LLM quality) and intermediate diagnostic dumps `extraction_post_fix_diagnostics.json`, `extraction_quote_fix_diagnostics_100.json`, `extraction_quote_fix_diagnostics_600.json`, and `extraction_independent_diagnostics.json`.

## k6 Mixed and Hot-User Benchmarks

Environment: local Apple M1 Pro (8 logical cores, 16 GB RAM), `EXTRACTION_MODE=rules`, 4 Uvicorn workers, `DATABASE_POOL_SIZE=10`, `DATABASE_MAX_OVERFLOW=10` per worker, PostgreSQL 16 (`max_connections=200`). Virtual users (VUs) are closed-loop concurrent clients, not unique production users.

Weights: brief `40%`, note create `20%`, extract `15%`, confirm `10%`, correction `10%`, revoke `5%` (plus change-feed reads). The historical runs below passed their thresholds. A submission rerun with four workers and concurrent background monitoring missed two 100-VU thresholds (P95 create 321.57 ms and confirm 617.40 ms). All 58,575 checks passed. Starting database sizes varied.

| Artifact | VUs | Duration | HTTP Reqs | HTTP req/s | Biz Ops/s | Avg (ms) | P50 (ms) | P95 (ms) | P99 (ms) | Max (ms) | Unexp. Errors | Expected Conflicts | Violations |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| [mixed_20vu_60s_4workers_opt.json](../results/raw/mixed_20vu_60s_4workers_opt.json) | 20 | 60s | 37,746 | 622.35 | 621.34 | 31.28 | 12.70 | 109.72 | 154.31 | 340.10 | 0 | 0 | 0 |
| [mixed_50vu_60s_4workers_opt.json](../results/raw/mixed_50vu_60s_4workers_opt.json) | 50 | 60s | 48,679 | 791.85 | 789.39 | 61.30 | 47.58 | 144.27 | 218.15 | 970.43 | 0 | 0 | 0 |
| [mixed_100vu_60s_4workers_opt.json](../results/raw/mixed_100vu_60s_4workers_opt.json) | 100 | 60s | 48,111 | 772.60 | 767.76 | 124.66 | 102.45 | 284.52 | 428.66 | 960.89 | 0 | 0 | 0 |
| [hot_user_20vu_60s.json](../results/raw/hot_user_20vu_60s.json) | 20 (1 user) | 60s | 18,121 | 299.38 | 298.70 | 65.54 | 33.44 | 208.25 | 462.65 | 3011.02 | 0 | 37 | 0 |

### Successful Operation Breakdown

| Run | Brief | Changes | Create Note | Extract | Confirm | Correction | Revoke |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 20 VUs (opt) | 12,887 | 2,554 | 9,583 | 4,812 | 3,087 | 3,126 | 1,636 |
| 50 VUs (opt) | 16,661 | 3,310 | 12,400 | 6,050 | 3,852 | 4,137 | 2,118 |
| 100 VUs (opt) | 16,314 | 3,331 | 12,326 | 6,210 | 3,557 | 4,068 | 2,004 |
| Hot user 20 VUs | 6,107 | 1,188 | 4,704 | 2,351 | 1,411 | 1,549 | 770 |

In the historical `hot_user_20vu_60s.json` artifact, all 37 conflicts were expected (`36` `version_conflict`, `1` `note_revoked`); that pre-audit script version disabled `checkRevoked` under `hot_user`. [benchmarks/mixed_workload.js](../benchmarks/mixed_workload.js) now enables `checkRevoked = true` unconditionally and tracks `revokedCommitmentIds` strictly for origin-revoked commitments. In a post-audit 30s single-worker verification run on the fresh-clone Docker stack, `hot_user` passed `9,789/9,789` checks (`5,844` reqs, `193.84 req/s`, `38` expected conflicts, `0` unexpected errors, `0` violations; single-worker `create_note` P95 crossed `300 ms`), and `mixed` (`20` VUs, 30s) passed all `11,491` checks and thresholds (`6,953` reqs, `227.35 req/s`, `0` errors, `0` violations).

## Optimization Before/After Comparison

Optimizations applied between baseline and optimized runs: dropped redundant `ix_change_events_user_position`, switched `allocate_change_position` to one `INSERT ... ON CONFLICT ... RETURNING`, switched `get_affected_commitments_for_note` to `UNION`, batched `revoke_note` revisions/flushes, and removed redundant session checkouts. Starting DB sizes were not reset across runs, so treat deltas as directional comparisons.

| Workload | Artifact | HTTP req/s | Avg (ms) | P95 (ms) | P99 (ms) | Revoke Avg (ms) | Revoke P95 (ms) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 50 VUs, 45s (baseline) | [mixed_50vu_45s_profile_base.json](../results/raw/mixed_50vu_45s_profile_base.json) | 744.89 | 64.75 | 145.24 | 222.76 | 131.30 | 280.62 |
| 50 VUs, 60s (optimized) | [mixed_50vu_60s_4workers_opt.json](../results/raw/mixed_50vu_60s_4workers_opt.json) | 791.85 | 61.30 | 144.27 | 218.15 | 91.93 | 194.95 |
| 100 VUs, 60s (baseline) | [mixed_100vu_60s_profile_base.json](../results/raw/mixed_100vu_60s_profile_base.json) | 717.45 | 134.06 | 324.49 | 617.40 | 265.94 | 601.93 |
| 100 VUs, 60s (optimized) | [mixed_100vu_60s_4workers_opt.json](../results/raw/mixed_100vu_60s_4workers_opt.json) | 772.60 | 124.66 | 284.52 | 428.66 | 196.48 | 395.01 |

## Direct Service / PostgreSQL Benchmarks

Sources: [benchmark_1k.json](../results/benchmark_1k.json), [benchmark_10k.json](../results/benchmark_10k.json) (Apple M1 Pro, PostgreSQL 18.3 Homebrew, `pool_size=20`, `max_overflow=20`, 100 ops per endpoint, heavy user owns ~25% of notes, rules mode).

| Scale | Notes | Commitments | Create Avg | Extract Avg | Confirm Avg | Brief (Heavy User) Avg | Brief EXPLAIN | Changes Avg | Confirm Race (20 threads) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: | --- |
| 1k | 1,102 | 601 | 1.66 ms | 3.18 ms | 5.23 ms | 2.65 ms | 0.064 ms (`Index Only Scan`) | 1.37 ms | 0 duplicates, 0 deadlocks |
| 10k | 10,102 | 5,101 | 2.20 ms | 3.73 ms | 5.95 ms | 30.46 ms | 0.452 ms (`Index Only Scan`) | 1.87 ms | 0 duplicates, 0 deadlocks |

## Local Untracked Concurrency Race Checks

Retained on disk under `results/raw/` (gitignored/untracked), executed with `per-vu-iterations` against the 4-worker API:

- Same-key confirm (20 VUs × 3 runs): `1` fresh `201`, `19` replayed `201`, `0` `409`, `0` violations.
- Same-key confirm (100 VUs × 3 runs): `1` fresh `201`, `99` replayed `201`, `0` `409`, `0` violations.
- Different-key confirm (20 VUs): `1` `201`, `19` expected `409`, `0` unexpected `409`, `0` violations.
- Version conflict `PATCH` (20 VUs): `1` `200`, `19` expected `412`, `0` unexpected `412`, `0` violations.

## Reproduction Commands

### Extraction Evaluations

```bash
PYTHONPATH=. .venv/bin/python -m evaluation.evaluator --help
PYTHONPATH=. .venv/bin/python -m evaluation.evaluator --mode rules --dataset evaluation/conditional_audit_dataset.jsonl --split conditional_audit --seed 20261225 --output results/raw/eval_check_rules.json
PYTHONPATH=. .venv/bin/python -m evaluation.evaluator --mode adaptive --real-ollama --dataset evaluation/conditional_audit_dataset.jsonl --split conditional_audit --seed 20261225 --model qwen2.5:3b --timeout 20 --output results/raw/eval_check_adaptive.json
```

### k6 Scripts

Every script verifies `GET /openapi.json` returns `info.title == "Memory Engine"` and expected routes before generating traffic.

```bash
BASE_URL=http://127.0.0.1:8000 VUS=1 DURATION=15s k6 run benchmarks/smoke.js
BASE_URL=http://127.0.0.1:8000 VUS=25 DURATION=60s k6 run benchmarks/load.js
BASE_URL=http://127.0.0.1:8000 VUS=20 DURATION=60s WORKLOAD_PROFILE=mixed EXTRACTION_MODE=rules k6 run benchmarks/mixed_workload.js
BASE_URL=http://127.0.0.1:8000 VUS=20 DURATION=60s WORKLOAD_PROFILE=hot_user EXTRACTION_MODE=rules k6 run benchmarks/mixed_workload.js
BASE_URL=http://127.0.0.1:8000 VUS=20 KEY_MODE=same k6 run benchmarks/concurrent_confirm.js
BASE_URL=http://127.0.0.1:8000 VUS=20 KEY_MODE=different k6 run benchmarks/concurrent_confirm.js
BASE_URL=http://127.0.0.1:8000 VUS=20 k6 run benchmarks/concurrent_version_conflict.js
BASE_URL=http://127.0.0.1:8000 MAX_VUS=200 STAGE_DURATION=30s k6 run benchmarks/stress.js
BASE_URL=http://127.0.0.1:8000 BASELINE_VUS=5 SPIKE_VUS=100 SPIKE_DURATION=20s k6 run benchmarks/spike.js
BASE_URL=http://127.0.0.1:8000 VUS=10 DURATION=30m k6 run benchmarks/soak.js
BASE_URL=http://127.0.0.1:8000 START_RATE=20 MAX_RATE=400 k6 run benchmarks/breakpoint.js
```

### Synthetic Scaling and Monitoring

```bash
PYTHONPATH=. .venv/bin/python -m scripts.generate_data --notes 1000 --users 50 --hot-user-ratio 0.25 --seed 42
PYTHONPATH=. .venv/bin/python -m scripts.generate_data --notes 10000 --users 200 --hot-user-ratio 0.25 --seed 42
PYTHONPATH=. .venv/bin/python -m scripts.generate_data --notes 100000 --users 1000 --hot-user-ratio 0.20 --batch-size 2000 --seed 42
PYTHONPATH=. .venv/bin/python -m scripts.generate_data --notes 1000000 --users 10000 --hot-user-ratio 0.10 --batch-size 5000 --seed 42
PYTHONPATH=. .venv/bin/python -m scripts.run_benchmarks --operations 100 --concurrency 20 --hot-user user-hot-0001 --output results/raw/db_bench_10k.json
PYTHONPATH=. .venv/bin/python -m scripts.monitor_resources --interval 2 --samples 15 --database-url postgresql+psycopg://memory_engine:memory_engine@127.0.0.1:5432/memory_engine --output results/raw/resources.json
PYTHONPATH=. .venv/bin/python -m scripts.summarize_benchmarks --results-dir results --output results/summary_report.json
```

## Historical Pre-Hardening Docker HTTP Baselines

Consolidated from root `BENCHMARKS.md` (Git commit `bb0d17c`). These earlier k6 runs exercised **only note creation and brief retrieval**, not the full commitment lifecycle.

| Workload | Duration | Max VUs | Requests | Success Rate | HTTP Error Rate | Avg (ms) | P50 (ms) | P90 (ms) | P95 (ms) | P99 (ms) | Throughput |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Docker HTTP smoke | 15s | 1 | 3,976 | 100% | 0% | 3.60 | 2.92 | 6.39 | 7.60 | 12.52 | 264.97 req/s |
| Docker HTTP load | 75s | 25 | 29,484 | 100% | 0% | 34.98 | 33.36 | 63.67 | 71.90 | 88.18 | 393.10 req/s |

## Limitations and Unexecuted Work

- All extraction corpora are synthetic templates rather than real meeting transcripts.
- All k6 and PostgreSQL runs occurred on one local Apple M1 Pro laptop; starting database sizes were not reset across runs. No multi-host or 1M-user capacity claims are made.
- The submission audit exercised a disposable database restart and a 15-minute, 10-VU soak (note creation and brief reads). Stress, spike, breakpoint and 100k/1M seeding remain unexecuted.
