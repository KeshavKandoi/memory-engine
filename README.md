# Memory Engine

Python 3.12 · FastAPI · PostgreSQL 16 · SQLAlchemy 2.0 · Psycopg 3 · Alembic · Pydantic · Optional Ollama (`qwen2.5:3b`)

Memory Engine stores untrusted meeting notes verbatim, extracts candidate commitments with zero-based Unicode character spans, requires explicit user confirmation before creating commitments or tasks, tracks field-level provenance and revisions, and enforces consistency under retries, concurrent writes, and source revocation. PostgreSQL is the sole persistent store — no Redis, Kafka, Celery, embeddings, vector databases, or hosted LLM APIs.

## Key Capabilities

- **Immutable notes & provenance**: raw text stored unchanged; every field tracks `source_note_id`, `[span_start, span_end)`, `change_source`, and `value_status`.
- **Rules-first extraction**: deterministic clause rules run first (`EXTRACTION_MODE=rules` default); optional local `qwen2.5:3b` fallback runs outside DB transactions.
- **Transactional confirmation**: creates one commitment and one open task atomically with user-scoped `Idempotency-Key` replay (`409` on payload conflict).
- **Optimistic locking & revisions**: integer `version` / `ETag` with `If-Match` CAS (`412` stale, `428` missing); corrections supersede only specified fields.
- **Revocation & isolation**: revoking a source excludes unsupported claims from `GET /brief` without rewriting notes; `user_id` filters + composite `(user_id, id)` FKs return `404` across users.
- **Snapshot reads & change feed**: `REPEATABLE READ READ ONLY` on brief/commitment/candidate reads; transactional outbox with per-user serialized `user_change_cursors`.

## Quick Start

Default mode (`EXTRACTION_MODE=rules`, `OLLAMA_ENABLED=false`) runs offline with no model download or API keys.

```bash
cp .env.example .env
docker compose up --build -d --wait
curl -sS http://127.0.0.1:8000/health
```

- Swagger UI: `http://127.0.0.1:8000/docs` · ReDoc: `/redoc` · OpenAPI: `/openapi.json`
- Stop without deleting volumes: `docker compose down`
- Optional local Ollama & native run instructions: [docs/API.md](docs/API.md) and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Architecture

Extraction paths have no authority to confirm commitments or create tasks; model inference executes strictly outside DB transactions.

```mermaid
flowchart LR
    Client["HTTP Client"] --> API["FastAPI"]
    API --> Svc["MemoryService"]
    Svc -->|"extract (outside tx)"| Router["Extraction Router"]
    Router --> Rules["Rule Extractor"]
    Router -.->|"optional"| Ollama["Ollama qwen2.5:3b"]
    Rules --> Val["Validator & Reconciler"]
    Ollama --> Val
    Val -->|"candidates only"| Svc
    Svc -->|"locks & tx"| DB[("PostgreSQL 16")]
```

## Correctness Invariants

| Guarantee | Mechanism | Primary Tests |
| --- | --- | --- |
| 1. Extraction never confirms or creates tasks | Writes `candidates`/`candidate_fields` only; no commitment/task imports in `app/extraction/`. | `test_invariant_1_extraction_never_confirms_or_creates_tasks` |
| 2. Idempotent confirm; conflict returns `409` | Single tx with unique constraints, canonical fingerprint, candidate `FOR UPDATE`, `IntegrityError` replay. | `test_invariant_2_idempotent_confirm_and_conflict` |
| 3. Every brief claim has valid evidence | Writes validate owned non-revoked spans; `GET /brief` filters to supported `confirmed` rows in `REPEATABLE READ`. | `test_invariant_3_every_brief_claim_has_valid_evidence` |
| 4. Honest unknown and task statuses | Missing fields persist as `unknown` (`NULL` spans); new tasks start `open`. | `test_invariant_4_honest_candidate_unknown_and_task_statuses` |
| 5. Revoked claims vanish from brief | Origin revocation sets `revoked_origin` even after later field corrections; bumps `version`. | `test_invariant_5_revoked_claims_disappear_and_correction_does_not_keep_alive` |
| 6. Corrections supersede only target fields | Appends `revision_number + 1` only for `corrected_fields`; preserves other field sources. | `test_invariant_6_correction_supersedes_only_specified_field` |
| 7. Stale updates return `412` | `FOR UPDATE` + atomic `UPDATE ... WHERE version = expected`; missing returns `428`. | `test_invariant_7_stale_update_returns_412` |
| 8. Note text cannot execute instructions | Stored as untrusted data; excluded from SQL and mutation paths; model output validated. | `test_invariant_8_prompt_injection_cannot_mutate_state` |
| 9. Cross-user access denied silently | `user_id` filters + composite `(user_id, id)` FKs return `404` (`400` for foreign cursors). | `test_invariant_9_cross_user_isolation` |
| Optional: commit-consistent change feed | `user_change_cursors` upsert lock held until commit; HMAC-bound opaque cursors. | `test_delayed_transaction_never_causes_skipped_change_feed_event` |

## API Overview

All endpoints except `/health` require `X-User-ID` (simulated caller identity, not production auth).

| Method | Path | Purpose | Key Headers / Status |
| --- | --- | --- | --- |
| `GET` | `/health` | App & DB check | `200`, `503` |
| `POST` | `/notes` | Store verbatim note | `201`, `400`, `422` |
| `GET` | `/notes/{note_id}` | Read owned note | `200`, `404` |
| `POST` | `/notes/{note_id}/extract` | Extract candidates (`rules`/`adaptive`/`model`/`model_only`) | `200`, `404`, `409` |
| `POST` | `/notes/{note_id}/revoke` | Revoke note & cascade state | `200`, `404` |
| `GET` | `/notes/{note_id}/candidates` | List note candidates | `200`, `404` |
| `GET` | `/candidates/{candidate_id}` | Read candidate & spans | `200`, `404` |
| `POST` | `/candidates/{candidate_id}/confirm` | Confirm into commitment + task | `Idempotency-Key` · `201`, `404`, `409` |
| `GET` | `/commitments/{commitment_id}` | Read commitment & revisions | `200`, `404` |
| `PATCH` | `/commitments/{commitment_id}` | Status or evidence-backed edit | `If-Match` · `200`, `404`, `409`, `412`, `428` |
| `POST` | `/commitments/{commitment_id}/corrections` | Field-level correction | `If-Match` / `expected_version` · `200`, `409`, `412`, `428` |
| `GET` | `/brief` | Confirmed supported commitments | `?date`, `?include_overdue` · `200` |
| `GET` | `/changes` | Commit-consistent feed | `?after`, `?limit` · `200`, `400` |

## Extraction Results

Frozen synthetic conditional-audit set ([300 examples, seed 20261225](evaluation/conditional_audit_dataset.jsonl)); real Ollama `qwen2.5:3b`.

| Mode | TP | FP | FN | Precision | Recall | F1 | Exact Field | AI Calls | Skipped OK | Avg (ms) | P95 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `rules` | 130 | 0 | 20 | 100.00% | 86.67% | 92.86% | 100.00% | 0 | 280 | 0.17 | 0.38 |
| `adaptive` | 150 | 0 | 0 | 100.00% | 100.00% | 100.00% | 98.00% | 20 | 280 | 138.02 | 2011.46 |

Artifacts: [eval_conditional_audit_rules_post_audit.json](results/raw/eval_conditional_audit_rules_post_audit.json), [eval_conditional_audit_adaptive_post_audit.json](results/raw/eval_conditional_audit_adaptive_post_audit.json). Earlier pre-audit/exposed runs are in [docs/BENCHMARKS.md](docs/BENCHMARKS.md).

## Performance Results

Historical hardened 60s mixed lifecycle k6 runs (`rules`, 4 Uvicorn workers, `pool_size=10`, `max_overflow=10`/worker, PostgreSQL 16 `max_connections=200`, Apple M1 Pro). These archived runs passed all thresholds; VUs are closed-loop concurrent clients, not unique users.

| VUs | HTTP Reqs | HTTP req/s | Biz Ops/s | Avg (ms) | P95 (ms) | P99 (ms) | Unexp. Errors | Violations | Artifact |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 20 | 37,746 | 622.35 | 621.34 | 31.28 | 109.72 | 154.31 | 0 | 0 | [20vu](results/raw/mixed_20vu_60s_4workers_opt.json) |
| 50 | 48,679 | 791.85 | 789.39 | 61.30 | 144.27 | 218.15 | 0 | 0 | [50vu](results/raw/mixed_50vu_60s_4workers_opt.json) |
| 100 | 48,111 | 772.60 | 767.76 | 124.66 | 284.52 | 428.66 | 0 | 0 | [100vu](results/raw/mixed_100vu_60s_4workers_opt.json) |

## Testing

Fixtures truncate tables — always use a dedicated disposable `TEST_DATABASE_URL`.

```bash
python3 -m venv .venv  # Python 3.12+
.venv/bin/python -m pip install -e '.[dev]'
docker compose exec postgres sh -c 'createdb -U "$POSTGRES_USER" memory_engine_test'
export TEST_DATABASE_URL="postgresql+psycopg://memory_engine:memory_engine@localhost:5432/memory_engine_test"
.venv/bin/ruff check app migrations tests evaluation scripts
.venv/bin/ruff format --check app migrations tests evaluation scripts
REQUIRE_POSTGRES=1 TEST_DATABASE_URL="$TEST_DATABASE_URL" .venv/bin/pytest -m "not ollama and not destructive"
.venv/bin/pytest -m ollama
```

Verified against PostgreSQL 16 with Python 3.15: **141 tests** across 94 functions. The mandatory suite passed 140 cases (73 unit, 20 concurrency, 13 recovery, 11 security, 9 invariants, 11 integration, 3 property-based). The optional live Ollama test passed separately. Ruff checked 48 files.

## Limitations

- **Simulated identity**: `X-User-ID` is not production authentication or authorization.
- **User-supplied task labels**: `tasks.title_source="generated"` titles stay synced on edits, corrections, and revocations (`"Follow up on unsupported commitment"` when unsupported). Caller-supplied `task_title` values (`title_source="user_label"`) are customizable labels, not source-evidenced claims, and are never returned by `GET /brief`.
- **Unpaginated brief**: heavy-user `GET /brief` serialization grew from `2.65 ms` (1k notes) to `30.46 ms` (10k) despite `0.45 ms` SQL.
- **Model boundaries & warning**: `qwen2.5:3b` still produces occasional item-boundary mismatches (`98.00%` exact field on `conditional_audit`); `starlette 1.11.2` emits `StarletteDeprecationWarning` when using `httpx` instead of `httpx2` with `TestClient`.
- **Run scope**: synthetic data, variable starting DB sizes. A later four-worker audit missed the 100-VU note creation and confirmation P95 limits. Disposable PG restart and a 15-minute soak were exercised. Stress, spike, breakpoint and 100k/1M seeding remain unexecuted.

## Documentation

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — ER diagram, state machine, extraction internals, locking, concurrency, revocation, and project layout.
- [docs/API.md](docs/API.md) — header/span/date rules, executable `curl` walkthrough, and JSON payloads.
- [docs/BENCHMARKS.md](docs/BENCHMARKS.md) — all evaluation datasets, hot-user & before/after k6 tables, `1k`/`10k` DB runs, race checks, and commands.
- [docs/TESTING.md](docs/TESTING.md) — suite inventory, concurrency/security/recovery details, CI workflow, and destructive restart steps.
- [NOTES.md](NOTES.md) — design reflections, caveats, and skipped work.
