# Memory Engine

Python 3.12 · FastAPI · PostgreSQL 16 · SQLAlchemy 2.0 · Psycopg 3 · Alembic · Pydantic · Optional Ollama (`qwen2.5:3b`)

Memory Engine is a transactional commitment memory backend built on PostgreSQL. It stores untrusted meeting notes verbatim, extracts candidate commitments with zero-based Unicode character spans, requires explicit user confirmation before creating commitments or tasks, preserves field-level provenance and revision history, and enforces consistency under retries, concurrent writes, and source revocation.

Unlike a chatbot or RAG service, Memory Engine never generates factual brief claims with an LLM. Every entry in `GET /brief` is backed by structured relational records tied to exact character spans in an owned, non-revoked source note. PostgreSQL is the single persistent store — no Redis, Kafka, Celery, vector databases, embeddings, or hosted LLM APIs.

## Key Capabilities

| Capability | Mechanism |
| --- | --- |
| Immutable source notes | Raw note text stored verbatim; `reference_date` records the creation date in `APP_TIMEZONE`. |
| Rules-first adaptive extraction | Deterministic clause rules run first with Unicode offsets; default mode is `rules`. |
| Optional local LLM fallback | Local Ollama (`qwen2.5:3b`) runs outside DB transactions with timeouts, semaphore, byte limit, and Pydantic checks. |
| Explicit confirmation | Extraction writes candidates only; confirming creates one commitment and one open task atomically. |
| Idempotent writes | User-scoped `Idempotency-Key` records replay identical retries; conflicting payloads return HTTP `409`. |
| Field-level provenance | Every field stores `source_note_id`, `span_start`, `span_end`, `change_source`, and `value_status`. |
| Optimistic locking | Integer `version` exposed in body and `ETag`; stale `If-Match` returns `412`, missing returns `428`. |
| Corrections and revocation | Corrections supersede only specified fields; revoking an origin note excludes commitments from `GET /brief`. |
| Tenant isolation | Repository `user_id` filters backed by composite `(user_id, id)` foreign keys; foreign lookups return `404`. |
| Snapshot-coherent reads | `GET /brief`, `GET /commitments/{id}`, and `GET /notes/{id}/candidates` run in `REPEATABLE READ READ ONLY`. |
| Commit-consistent change feed | Transactional outbox with per-user `user_change_cursors` locks and HMAC-bound forward cursors. |

## Quick Start

Requires Docker and Docker Compose. Default configuration (`EXTRACTION_MODE=rules`, `OLLAMA_ENABLED=false`) runs offline with no model download or API keys.

```bash
git clone <repository-url> memory-engine
cd memory-engine
cp .env.example .env
docker compose up --build
```

The API container runs `alembic upgrade head` and serves on `http://127.0.0.1:8000` (single Uvicorn worker by default).

```bash
curl -sS http://127.0.0.1:8000/health
```

- Swagger UI: `http://127.0.0.1:8000/docs`
- ReDoc: `http://127.0.0.1:8000/redoc`
- OpenAPI JSON: `http://127.0.0.1:8000/openapi.json`
- Stop safely without deleting volumes: `docker compose down`

For existing installations with custom PostgreSQL credentials or volume names, keep those variables in `.env` so existing Docker volumes remain untouched.

Native startup (without Docker API container):

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/alembic upgrade head
EXTRACTION_MODE=rules OLLAMA_ENABLED=false .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Key environment variables (see `.env.example` for defaults):

- `EXTRACTION_MODE`: `rules` (default), `adaptive`, `model`, or `model_only`.
- `OLLAMA_ENABLED`: `false` by default; `OLLAMA_MODEL` defaults to `qwen2.5:3b`.
- `APP_TIMEZONE`: `UTC` (anchors `notes.reference_date` and `GET /brief` default date).
- `INCLUDE_OVERDUE_IN_BRIEF`: `true` (overridable per request with `?include_overdue`).
- `DATABASE_POOL_SIZE` / `DATABASE_MAX_OVERFLOW`: `10` / `10` in `.env.example` (`20` / `20` in `docker-compose.yml`).

To enable optional local Ollama fallback:

```bash
ollama pull qwen2.5:3b
ollama serve
OLLAMA_ENABLED=true EXTRACTION_MODE=adaptive .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Inside Docker Compose, `OLLAMA_BASE_URL` defaults to `http://host.docker.internal:11434`. See [docs/API.md](docs/API.md) for the complete executable `curl` walkthrough.

## System Architecture

Model inference runs outside database transactions, and extraction paths have no authority to confirm commitments or create tasks.

```mermaid
flowchart LR
    Client["HTTP Client"]
    API["FastAPI Routes (app/api/routes.py)"]
    Service["MemoryService (app/services/memory_service.py)"]
    Router["AdaptiveExtractionRouter"]
    Rules["Rule Extractor (app/extraction/rules.py)"]
    Ollama["Ollama Client (qwen2.5:3b, optional)"]
    Validate["Evidence Validator and Reconciler"]
    Repo["Repository Layer (app/repositories/memory.py)"]
    DB[("PostgreSQL 16 (9 tables)")]

    Client -->|"X-User-ID / Idempotency-Key / If-Match"| API
    API --> Service
    Service -->|"POST /notes/{id}/extract (outside DB tx)"| Router
    Router --> Rules
    Router -.->|"adaptive/model/model_only"| Ollama
    Rules --> Validate
    Ollama --> Validate
    Validate -->|"candidates only (no commit/task writes)"| Service
    Service -->|"transactions and row locks"| Repo
    Repo --> DB
```

Full ER diagram, extraction routing rules, database constraints, and lock ordering live in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Commitment Lifecycle

1. **Create note**: `POST /notes` stores verbatim text (`notes.revoked_at` is `NULL`).
2. **Extract candidates**: `POST /notes/{note_id}/extract` creates `pending` or `ambiguous` candidates with field spans; no commitment or task is created.
3. **Confirm**: `POST /candidates/{candidate_id}/confirm` atomically creates a `confirmed` commitment (`support_status="supported"`, `version=1`) and one `open` follow-up task.
4. **Update or correct**: `PATCH /commitments/{commitment_id}` transitions status (`completed`, `cancelled`) or applies evidence-backed edits; `POST /commitments/{commitment_id}/corrections` supersedes only specified fields while incrementing `version`.
5. **Revoke**: `POST /notes/{note_id}/revoke` preserves raw text, sets pending/ambiguous candidates to `invalidated`, marks affected field revisions `unsupported`, and transitions commitments to `unsupported` (`revoked_origin` or `missing_required_evidence`) without silently restoring superseded values.

## Correctness Guarantees

| Guarantee | Enforcement Mechanism | Primary Tests |
| --- | --- | --- |
| 1. Extraction never confirms or creates tasks | `extract_note` writes only `candidates` and `candidate_fields`; no commitment/task imports in `app/extraction/`. | `test_invariant_1_extraction_never_confirms_or_creates_tasks` |
| 2. Idempotent confirmation; conflicting key returns `409` | Single tx with `uq_idempotency_user_key`, `uq_commitments_candidate_id`, `uq_tasks_commitment_id`, canonical fingerprint, candidate `FOR UPDATE`, and `IntegrityError` replay. | `test_invariant_2_idempotent_confirm_and_conflict`, `tests/concurrency/test_concurrency.py` |
| 3. Every brief claim has valid evidence | Writes validate spans against owned non-revoked notes; `get_brief` filters to `supported`, `confirmed`, and supported `item` span in `REPEATABLE READ READ ONLY`. | `test_invariant_3_every_brief_claim_has_valid_evidence` |
| 4. Honest candidate, unknown, and task statuses | Missing optional fields stay `unknown` with `NULL` values/spans; new tasks always start `open`. | `test_invariant_4_honest_candidate_unknown_and_task_statuses` |
| 5. Revoked unsupported claims vanish from brief | `revoke_note` locks note `FOR UPDATE`, marks origin-revoked commitments `revoked_origin` even after later corrections, and bumps `version`. | `test_invariant_5_revoked_claims_disappear_and_correction_does_not_keep_alive` |
| 6. Corrections supersede only specified fields | Inserts `revision_number + 1` only for `corrected_fields`; sets `superseded_by_id` on prior rows; preserves unaffected field provenance. | `test_invariant_6_correction_supersedes_only_specified_field` |
| 7. Stale updates return `412` without lost updates | `FOR UPDATE` plus atomic `UPDATE ... WHERE version = expected_version`; missing precondition returns `428`; header/body mismatch returns `422`. | `test_invariant_7_stale_update_returns_412`, `test_concurrent_patch_same_version` |
| 8. Note text cannot execute instructions | Raw text is untrusted data excluded from SQL and mutation paths; model output is schema- and clause-validated only. | `test_invariant_8_prompt_injection_cannot_mutate_state`, `tests/security/test_security.py` |
| 9. Cross-user access denied without leakage | Repository `user_id` filters plus composite `(user_id, id)` FKs return `404` for foreign objects and `400` for foreign cursors. | `test_invariant_9_cross_user_isolation`, `test_concurrent_confirm_identical_key_different_users` |
| Optional: commit-consistent change feed | Transactional outbox holding `user_change_cursors` upsert lock until commit; HMAC-bound opaque forward cursors. | `test_delayed_transaction_never_causes_skipped_change_feed_event` |

## API Reference

All endpoints except `/health` require `X-User-ID`.

| Tag | Method | Path | Purpose | Key Headers / Query | Status Codes |
| --- | --- | --- | --- | --- | --- |
| System | `GET` | `/health` | Service and PostgreSQL check | — | `200`, `503` |
| Notes | `POST` | `/notes` | Store immutable raw note | `X-User-ID` | `201`, `400`, `422` |
| Notes | `GET` | `/notes/{note_id}` | Read owned note | `X-User-ID` | `200`, `400`, `404`, `422` |
| Notes | `POST` | `/notes/{note_id}/extract` | Extract candidates (`rules`/`adaptive`/`model`/`model_only`) | `X-User-ID` | `200`, `400`, `404`, `409`, `422` |
| Notes | `POST` | `/notes/{note_id}/revoke` | Revoke note and cascade state | `X-User-ID` | `200`, `400`, `404`, `422` |
| Candidates | `GET` | `/notes/{note_id}/candidates` | List candidates for a note | `X-User-ID` | `200`, `400`, `404`, `422` |
| Candidates | `GET` | `/candidates/{candidate_id}` | Read candidate and spans | `X-User-ID` | `200`, `400`, `404`, `422` |
| Commitments | `POST` | `/candidates/{candidate_id}/confirm` | Confirm into commitment + task | `X-User-ID`, `Idempotency-Key` | `201`, `400`, `404`, `409`, `422` |
| Commitments | `GET` | `/commitments/{commitment_id}` | Read commitment and revisions | `X-User-ID`, `?include_revisions` | `200`, `400`, `404`, `422` |
| Commitments | `PATCH` | `/commitments/{commitment_id}` | Update status or evidence-backed fields | `X-User-ID`, `If-Match` | `200`, `400`, `404`, `409`, `412`, `422`, `428` |
| Commitments | `POST` | `/commitments/{commitment_id}/corrections` | Supersede fields from a new note | `X-User-ID`, `If-Match` / `expected_version` | `200`, `400`, `404`, `409`, `412`, `422`, `428` |
| Memory | `GET` | `/brief` | Confirmed supported commitments | `X-User-ID`, `?date`, `?include_overdue` | `200`, `400`, `422` |
| Memory | `GET` | `/changes` | Paginated commit-consistent feed | `X-User-ID`, `?after`, `?limit` | `200`, `400`, `422` |

`POST /notes/{note_id}/extract` supports `rules` (default), `adaptive`, `model`, and `model_only`.

Header semantics:

- `X-User-ID`: simulated caller identity header for evaluation, not production authentication or authorization.
- `Idempotency-Key`: replays identical `confirm` retries (`201`, `"idempotency_replayed": true`); mismatched payload returns `409`.
- `If-Match`: quoted or unquoted integer version matching `ETag`; missing returns `428`, stale returns `412`, header/body mismatch returns `422`.

Request/response payloads and a step-by-step `curl` walkthrough are in [docs/API.md](docs/API.md).

## Extraction Results

Frozen synthetic conditional-audit dataset ([evaluation/conditional_audit_dataset.jsonl](evaluation/conditional_audit_dataset.jsonl), `300` examples, seed `20261225`). Real-model evaluation used local Ollama `qwen2.5:3b`.

| Mode | TP | FP | FN | Precision | Recall | F1 | Exact Field | Sem. Evidence | AI Calls | Skipped OK | Avg (ms) | P95 (ms) | P99 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `rules` | 121 | 0 | 29 | 100.00% | 80.67% | 89.30% | 100.00% | 100.00% | 0 | 280 | 0.17 | 0.42 | 0.51 |
| `adaptive` (`qwen2.5:3b`) | 141 | 0 | 9 | 100.00% | 94.00% | 96.91% | 97.87% | 100.00% | 20 | 280 | 150.92 | 1990.45 | 2199.62 |

Sources: [eval_conditional_audit_rules.json](results/raw/eval_conditional_audit_rules.json), [eval_conditional_audit_adaptive.json](results/raw/eval_conditional_audit_adaptive.json).

- `adaptive` achieved `ai_calls_avoided=280`, `routing_errors=0`, `raw_model_errors=0`, `accepted_incorrect_model_candidates=3`, and `surviving_model_errors=0`.
- All 9 adaptive false negatives stem from the gerund verb guard in [app/extraction/evidence.py](app/extraction/evidence.py) rejecting `committed to delivering <Name> <item>`.
- On `rules`, `ai_calls_avoided` is `null` while `correctly_skipped_examples=280` (`requires_model_missed_count=20`).

Earlier exposed and pre-fix datasets (`validation`, `independent`, `held_out` 600, and historical baselines) are reported in [docs/BENCHMARKS.md](docs/BENCHMARKS.md).

## Performance Results

Hardened mixed lifecycle k6 workloads (`EXTRACTION_MODE=rules`, 4 Uvicorn workers, `pool_size=10`, `max_overflow=10` per worker, PostgreSQL 16 `max_connections=200`, Apple M1 Pro 8 cores / 16 GB RAM). Weights: brief 40%, note create 20%, extract 15%, confirm 10%, correction 10%, revoke 5% (plus change feed).

| VUs | Duration | HTTP Reqs | HTTP req/s | Biz Ops/s | Avg (ms) | P50 (ms) | P95 (ms) | P99 (ms) | Max (ms) | Unexp. Errors | Violations | Artifact |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 20 | 60s | 37,746 | 622.35 | 621.34 | 31.28 | 12.70 | 109.72 | 154.31 | 340.10 | 0 | 0 | [20vu](results/raw/mixed_20vu_60s_4workers_opt.json) |
| 50 | 60s | 48,679 | 791.85 | 789.39 | 61.30 | 47.58 | 144.27 | 218.15 | 970.43 | 0 | 0 | [50vu](results/raw/mixed_50vu_60s_4workers_opt.json) |
| 100 | 60s | 48,111 | 772.60 | 767.76 | 124.66 | 102.45 | 284.52 | 428.66 | 960.89 | 0 | 0 | [100vu](results/raw/mixed_100vu_60s_4workers_opt.json) |

All configured checks and thresholds passed. At 100 VUs, the run completed `16,314` briefs, `12,326` notes, `6,210` extracts, `3,557` confirms, `4,068` corrections, `2,004` revokes, and `3,331` change-feed reads (up from `717.45 req/s` and `617.40 ms` P99 in the comparable baseline run).

Virtual users are concurrent closed-loop clients, not unique production users. Hot-user contention (`299.38 req/s`, `37` expected conflicts, `0` violations), before/after optimization tables, direct PostgreSQL `1k`/`10k` results, and local untracked race runs are in [docs/BENCHMARKS.md](docs/BENCHMARKS.md).

## Testing

> **Database warning**: Test fixtures truncate tables. Always point `TEST_DATABASE_URL` at a dedicated disposable test database.

```bash
docker compose exec postgres sh -c 'createdb -U "$POSTGRES_USER" memory_engine_test'
export TEST_DATABASE_URL="postgresql+psycopg://memory_engine:memory_engine@localhost:5432/memory_engine_test"

.venv/bin/ruff check app migrations tests evaluation scripts
.venv/bin/ruff format --check app migrations tests evaluation scripts
REQUIRE_POSTGRES=1 TEST_DATABASE_URL="$TEST_DATABASE_URL" .venv/bin/pytest -m "not ollama and not destructive"
.venv/bin/pytest -m ollama
```

Verified collection via `pytest --collect-only`: **135 tests** (`134` mandatory + `1` optional `@pytest.mark.ollama`). Latest recorded mandatory run on isolated PostgreSQL 18.3: `134 passed, 1 deselected, 1 warning (StarletteDeprecationWarning) in 5.96s`; Ruff `46 files already formatted`.

| Suite | Mandatory | Optional | Focus |
| --- | ---: | ---: | --- |
| `tests/unit/test_extraction.py` | 72 | 0 | Rules, clause guards, normalization, routing, reconciliation |
| `tests/concurrency/test_concurrency.py` | 20 | 0 | Idempotency races, lock interleaving, CAS conflicts, delayed feed tx |
| `tests/recovery/test_recovery.py` | 12 | 1 | Rollbacks, model failure modes, pool recovery, Ollama smoke test |
| `tests/security/test_security.py` | 11 | 0 | Auth headers, SQLi, bad spans, tampered cursors, validation handler |
| `tests/invariants/test_invariants.py` | 9 | 0 | Explicit checks for all 9 mandatory invariants |
| `tests/integration/test_api.py` | 7 | 0 | Health/OpenAPI, immutable notes, lifecycle, ordering, rollover |
| `tests/property_based/test_properties.py` | 3 | 0 | Hypothesis Unicode span and ISO date round-trip checks |

CI ([.github/workflows/ci.yml](.github/workflows/ci.yml)) runs lint, format, migrations, mandatory suites, evaluator CLI check, and Docker build against `postgres:16-alpine`.

Quick evaluation and concurrency benchmark commands:

```bash
PYTHONPATH=. .venv/bin/python -m evaluation.evaluator --help
BASE_URL=http://127.0.0.1:8000 VUS=20 KEY_MODE=same k6 run benchmarks/concurrent_confirm.js
BASE_URL=http://127.0.0.1:8000 VUS=20 DURATION=60s WORKLOAD_PROFILE=mixed EXTRACTION_MODE=rules k6 run benchmarks/mixed_workload.js
```

See [docs/TESTING.md](docs/TESTING.md) for full details and destructive container tests.

## Engineering Trade-offs and Limitations

### Trade-offs

- **PostgreSQL single store**: eliminates dual-write inconsistency across caches or brokers; trades off per-user write serialization on `user_change_cursors` (`299.38 req/s` hot-user vs `622.35 req/s` independent 20 VUs).
- **Rules-first default (`EXTRACTION_MODE=rules`)**: keeps the service offline, deterministic, and sub-millisecond with 100% precision on the frozen audit set, at the cost of lower recall on paraphrased commitments.
- **Model inference outside DB transactions**: prevents slow or hung local LLM calls from holding database locks or pool connections; requires re-checking revocation during confirmation.
- **No silent restore on revocation**: revoking a correction note leaves affected fields `unsupported` rather than resurrecting superseded values.

### Limitations

- **Simulated identity**: `X-User-ID` is not production authentication or authorization.
- **Task title staleness (known issue)**: `tasks.title` is set only at confirmation ([app/services/memory_service.py](app/services/memory_service.py#L630-L643)), accepts unvalidated caller text, and is never updated on `PATCH`, correction, or revocation (only `task.due_date` syncs), so a task title can contradict its commitment.
- **Unpaginated `GET /brief`**: SQL stayed `0.45 ms` at 10k notes, while heavy-user hydration/serialization grew from `2.65 ms` (1k) to `30.46 ms` (10k).
- **Extraction and model limits**: the gerund guard in [app/extraction/evidence.py](app/extraction/evidence.py) rejects `committed to delivering <Name> <item>`, and `qwen2.5:3b` still makes occasional item-boundary mismatches.
- **Evaluation and benchmark scope**: all evaluation corpora are synthetic, k6 runs used a single Apple M1 Pro without controlled starting DB sizes, and `stress.js`, `spike.js`, `soak.js`, `breakpoint.js`, `100k`/`1M` seeding, and disposable PostgreSQL restart tests remain unexecuted.

## Detailed Documentation

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — ER diagram, commitment state machine, extraction internals, database constraints, locking, and concurrency design.
- [docs/API.md](docs/API.md) — header semantics, relative-date policy, Swagger UI notes, payload schemas, and executable `curl` walkthrough.
- [docs/BENCHMARKS.md](docs/BENCHMARKS.md) — all evaluation datasets, historical and post-fix results, k6 mixed/hot-user/optimization runs, direct DB benchmarks, and reproduction commands.
- [docs/TESTING.md](docs/TESTING.md) — full test inventory, concurrency/security/recovery coverage, CI workflow, and fault-injection instructions.
- [NOTES.md](NOTES.md) — concise design reflections, caveats, and unexecuted work.
- [BENCHMARKS.md](BENCHMARKS.md) — historical pre-hardening baseline record preserved verbatim.
