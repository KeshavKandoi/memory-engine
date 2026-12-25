# Memory Engine

![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688?logo=fastapi&logoColor=white)
![PostgreSQL 16](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)
![Ruff](https://img.shields.io/badge/lint-Ruff-D7FF64?logo=ruff&logoColor=black)

Memory Engine is a transactional commitment memory backend built on PostgreSQL. It ingests untrusted, immutable meeting notes, extracts candidate commitments with zero-based Unicode evidence spans, requires explicit user confirmation before mutating confirmed state, tracks field-level corrections and revision history, and enforces consistency under retries, concurrent writes, and source revocation.

Unlike a chatbot or document retrieval layer, Memory Engine does not answer open-ended prompts or generate factual brief entries with an LLM. Every claim exposed by `GET /brief` is backed by structured relational records pointing to exact character spans in an owned, non-revoked source note.

## Contents

- [Key Capabilities](#key-capabilities)
- [System Architecture](#system-architecture)
- [Commitment Lifecycle](#commitment-lifecycle)
- [Extraction Strategy](#extraction-strategy)
- [Data Model](#data-model)
- [Correctness Guarantees](#correctness-guarantees)
- [Quick Start](#quick-start)
- [API Reference](#api-reference)
- [End-to-End Example](#end-to-end-example)
- [Testing and Validation](#testing-and-validation)
- [Extraction Evaluation](#extraction-evaluation)
- [Performance Benchmarks](#performance-benchmarks)
- [Engineering Trade-offs](#engineering-trade-offs)
- [Project Structure](#project-structure)
- [Limitations](#limitations)

## Key Capabilities

| Capability | Summary |
| --- | --- |
| Immutable source notes | Raw note text is stored verbatim without trimming, normalization, or rewriting; `reference_date` captures the note creation date in `APP_TIMEZONE`. |
| Rules-first adaptive extraction | Deterministic regex and clause-level rules run first with zero-based, end-exclusive Unicode spans; default mode is `rules`. |
| Optional local LLM fallback | Integrates local Ollama (`qwen2.5:3b`) outside database transactions with bounded timeouts, concurrency semaphore, byte limit, and Pydantic validation. |
| Explicit candidate confirmation | Extraction only creates candidates; only `POST /candidates/{candidate_id}/confirm` creates a commitment and one follow-up task. |
| Idempotent writes | User-scoped `Idempotency-Key` records store canonical request fingerprints and replay the original response on retries; mismatched payloads return HTTP `409`. |
| Field-level source provenance | Each field (`promisor`, `recipient`, `item`, `due_date`) stores its `source_note_id`, `span_start`, `span_end`, `change_source`, and `value_status`. |
| Optimistic concurrency control | Every commitment carries an integer `version` exposed in JSON and `ETag`; stale `If-Match` headers return HTTP `412`, missing preconditions return HTTP `428`. |
| Field-level corrections | Corrections supersede only specified fields from a new owned, non-revoked note while keeping unaffected fields and their original evidence intact. |
| Source revocation | Revoking a note preserves raw text, invalidates pending/ambiguous candidates, marks affected field revisions `unsupported`, and removes unsupported commitments from `GET /brief`. |
| User-scoped isolation | Every query filters by `X-User-ID`, reinforced by composite `(user_id, id)` foreign keys; cross-user lookups return HTTP `404`. |
| Daily brief generation | Indexed relational query inside `REPEATABLE READ READ ONLY` returning confirmed, supported commitments ordered by `due_date ASC NULLS LAST, id ASC`. |
| Commit-consistent change feed | Transactional outbox using per-user `user_change_cursors` row locks held until commit and HMAC-bound opaque forward cursors. |

No Redis, Kafka, Celery, vector databases, embeddings, RAG pipelines, or external hosted LLM APIs are used. PostgreSQL is the single persistent state store.

## System Architecture

Extraction paths never hold mutation authority over confirmed commitments or tasks. Model inference executes strictly outside database transactions, and all proposed candidates pass deterministic evidence validation and reconciliation before persistence.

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

`GET /brief`, `GET /commitments/{commitment_id}`, and `GET /notes/{note_id}/candidates` execute inside `REPEATABLE READ READ ONLY` PostgreSQL transactions so multi-query responses observe a single coherent snapshot under concurrent corrections and revocations.

## Commitment Lifecycle

Candidate states, commitment states, support statuses, and task states reflect the database `CHECK` constraints in [app/models/entities.py](app/models/entities.py).

```mermaid
stateDiagram-v2
    [*] --> NoteActive: POST /notes
    NoteActive --> PendingCandidate: extract (status=pending)
    NoteActive --> AmbiguousCandidate: extract (status=ambiguous)
    NoteActive --> InvalidatedCandidate: POST /notes/{id}/revoke
    PendingCandidate --> InvalidatedCandidate: POST /notes/{id}/revoke
    AmbiguousCandidate --> InvalidatedCandidate: POST /notes/{id}/revoke
    PendingCandidate --> Confirmed: POST /candidates/{id}/confirm (+ task open)
    Confirmed --> Confirmed: POST /commitments/{id}/corrections (version + 1)
    Confirmed --> Confirmed: PATCH /commitments/{id} (evidence-backed edit)
    Confirmed --> Completed: PATCH (status=completed)
    Confirmed --> Cancelled: PATCH (status=cancelled)
    Confirmed --> Unsupported: origin or item note revoked
    Unsupported --> Confirmed: correction restores item (missing_required_evidence only)
    NoteActive --> NoteRevoked: POST /notes/{id}/revoke (raw text preserved)
```

Schema-allowed enum values:

- `candidates.status`: `pending`, `confirmed`, `ambiguous`, `rejected`, `invalidated`
- `commitments.status`: `confirmed`, `completed`, `unsupported`, `cancelled`
- `commitments.support_status`: `supported`, `revoked_origin`, `missing_required_evidence`
- `commitments.due_date_status`: `known`, `unknown`, `unsupported`
- `tasks.status`: `open`, `completed`, `cancelled`
- `commitment_fields.change_source`: `confirmation`, `correction`, `manual_edit`, `revocation`
- `commitment_fields.value_status`: `supported`, `unknown`, `unsupported`
- `change_events.event_type`: `note_created`, `note_revoked`, `commitment_confirmed`, `commitment_updated`, `commitment_corrected`, `commitment_revoked`

## Extraction Strategy

### Extraction Modes

`POST /notes/{note_id}/extract` supports four modes (configurable globally via `EXTRACTION_MODE`, defaulting to `rules`):

| Mode | Behavior |
| --- | --- |
| `rules` | Default. Deterministic clause parsing and regex extraction only; never calls Ollama. |
| `adaptive` | Runs rules first; invokes Ollama only when deterministic coverage triggers `UNCOVERED_CLAUSE`, `COMPLEX_LANGUAGE`, or `MULTI_CLAUSE_POSSIBLE_MISS`. Valid rule candidates are preserved strictly. |
| `model` | Runs Ollama and validates its output; falls back to validated rule candidates if Ollama is unavailable, fails, or returns empty/invalid output. |
| `model_only` | Evaluation mode that returns only validated model candidates without deterministic fallback. |

### Routing and Safety Guards

- **When the model is skipped**: simple, fully covered explicit commitments and already-classified non-commitment clauses skip inference in `adaptive` mode. Missing a due date alone does not trigger model fallback.
- **Shared clause-level guards** ([app/extraction/rules.py](app/extraction/rules.py), [app/extraction/evidence.py](app/extraction/evidence.py), [app/extraction/router.py](app/extraction/router.py)): negated promises, uncertainty, conditional clauses (`assuming`, `provided that`, `subject to`, `pending approval`, `in case`, `as long as`, `unless`, `contingent upon`, `depending on`, `if and only if`), reported speech, quoted instructions, prompt injections, metadata headers, and correction-only updates are rejected in both rules and model evidence validation.
- **Exact evidence spans**: every non-unknown field must reference zero-based, end-exclusive Unicode character offsets matching verbatim text within its clause. Relative dates resolve against `notes.reference_date` (note creation date in `APP_TIMEZONE`), never extraction time. Yearless dates earlier than `reference_date` roll forward to the next calendar year (for example, `24 December` on `2026-12-25` resolves to `2027-12-24`). Ambiguous slash dates such as `03/04/2027` stay `ambiguous`.
- **Reconciliation**: deduplicates equivalent candidates, preserves distinct commitments even when recipient names match, never merges people by name alone, and blocks model output from overwriting deterministic rule candidates or re-introducing commitments on guarded non-commitment clauses.
- **Model failure handling**: timeouts, unavailable Ollama endpoints, empty responses, malformed JSON, schema violations, oversized responses (`>65536` bytes by default), and invalid spans return honest `model_status` values while preserving valid rule candidates.

### Mixed-Clause Example

Input note:

```text
I promised Priya the roadmap by 24 December 2026. Maybe I can share the draft slides next week if leadership approves.
```

- Sentence 1 produces a `pending` candidate (`promisor="I"`, `recipient="Priya"`, `item="the roadmap"`, `due_date="2026-12-24"`) with exact spans pointing into sentence 1.
- Sentence 2 contains uncertainty (`Maybe`) and a conditional clause (`if leadership approves`), so it is blocked from becoming a supported commitment.

### Known Extraction Limitations

- Heuristic clause parsing misses gerund constructions such as `Action log: I committed to delivering <Name> <item>` because `_ACTION_VERB_ONLY_RE` in [app/extraction/evidence.py](app/extraction/evidence.py) rejects that pattern; this caused all 9 false negatives in the frozen conditional-audit adaptive run.
- `qwen2.5:3b` still exhibits occasional item-boundary mismatches (for example, including or dropping leading verbs/articles) that pass substring checks even after clause validation.
- Default `EXTRACTION_MODE` stays `rules` because rules-only offers sub-millisecond latency, zero external dependency, and higher precision on earlier real-model runs (see [Extraction Evaluation](#extraction-evaluation)).

## Data Model

Schema definitions live in [app/models/entities.py](app/models/entities.py) and Alembic migrations [migrations/versions/20261225_initial.py](migrations/versions/20261225_initial.py) and [migrations/versions/20261226_drop_dup_change_idx.py](migrations/versions/20261226_drop_dup_change_idx.py).

```mermaid
erDiagram
    notes ||--o{ candidates : "source_note_id"
    notes ||--o{ candidate_fields : "source_note_id"
    notes ||--o{ commitments : "origin_note_id"
    notes ||--o{ commitment_fields : "source_note_id"
    candidates ||--o{ candidate_fields : "candidate_id"
    candidates ||--o| commitments : "candidate_id (unique)"
    commitments ||--o{ commitment_fields : "commitment_id"
    commitments ||--o| tasks : "commitment_id (unique)"
    commitment_fields ||--o| commitment_fields : "superseded_by_id"

    notes {
        uuid id PK
        varchar user_id
        text content
        timestamptz created_at
        date reference_date
        timestamptz revoked_at
        varchar revocation_reason
    }
    candidates {
        uuid id PK
        varchar user_id
        uuid source_note_id FK
        varchar extraction_method
        varchar status
        jsonb routing_reasons
        jsonb conflict_details
        int span_start
        int span_end
        varchar fingerprint
    }
    candidate_fields {
        uuid id PK
        varchar user_id
        uuid candidate_id FK
        varchar field_name
        text normalized_value
        uuid source_note_id FK
        int span_start
        int span_end
        varchar value_status
    }
    commitments {
        uuid id PK
        varchar user_id
        uuid candidate_id FK
        uuid origin_note_id FK
        varchar status
        int version
        text promisor_value
        text recipient_value
        text item_value
        date due_date_value
        varchar due_date_status
        varchar support_status
    }
    commitment_fields {
        uuid id PK
        varchar user_id
        uuid commitment_id FK
        varchar field_name
        int revision_number
        text normalized_value
        uuid source_note_id FK
        int span_start
        int span_end
        varchar change_source
        varchar value_status
        bool is_current
        uuid superseded_by_id FK
    }
    tasks {
        uuid id PK
        varchar user_id
        uuid commitment_id FK
        text title
        varchar status
        date due_date
    }
    idempotency_keys {
        uuid id PK
        varchar user_id
        varchar idempotency_key
        varchar operation
        varchar request_fingerprint
        int response_status
        jsonb response_body
        uuid resource_id
    }
    user_change_cursors {
        varchar user_id PK
        bigint last_position
        timestamptz updated_at
    }
    change_events {
        uuid id PK
        varchar user_id
        bigint position
        varchar event_type
        varchar entity_type
        uuid entity_id
        int entity_version
        jsonb payload
    }
```

Key database constraints and indexes:

- **Composite tenant foreign keys**: `(user_id, id)` unique constraints on `notes`, `candidates`, `commitments`, `commitment_fields`, and `tasks` prevent cross-user references even if application filters were bypassed.
- **Exactly-once guarantees**: `uq_commitments_candidate_id`, `uq_tasks_commitment_id`, `uq_idempotency_user_key (user_id, idempotency_key)`, and `uq_candidates_user_note_fingerprint (user_id, source_note_id, fingerprint)`.
- **Revision history**: `uq_commitment_fields_revision (user_id, commitment_id, field_name, revision_number)` and partial unique index `uq_commitment_fields_current` where `is_current = TRUE`.
- **Brief and revocation lookups**: `ix_commitments_user_brief (user_id, support_status, status, due_date_value, id)`, `ix_commitments_user_origin_note`, and partial index `ix_commitment_fields_current_note`.
- **Change feed ordering**: `uq_change_events_user_position (user_id, position)` serves both uniqueness and ordered pagination (the redundant non-unique `ix_change_events_user_position` was dropped in `20261226_drop_dup_change_idx`).

## Correctness Guarantees

| Invariant | Enforcement Mechanism | Primary Automated Tests |
| --- | --- | --- |
| 1. Extraction never confirms commitments or creates tasks | `extract_note` writes only `candidates` and `candidate_fields`; no `commitments` or `tasks` imports exist in `app/extraction/`. | `test_invariant_1_extraction_never_confirms_or_creates_tasks` |
| 2. Identical confirmation retries create one commitment and task; conflicting key reuse returns `409` | Single transaction with `uq_idempotency_user_key`, `uq_commitments_candidate_id`, `uq_tasks_commitment_id`, canonical `request_fingerprint`, candidate `FOR UPDATE`, and `IntegrityError` re-read replay. | `test_invariant_2_idempotent_confirm_and_conflict`, `tests/concurrency/test_concurrency.py` |
| 3. Every brief claim has valid source evidence | `confirm_candidate`, `patch_commitment`, and `correct_commitment` validate spans against owned, non-revoked notes; `get_brief` filters to `support_status='supported'`, `status='confirmed'`, and supported `item` span inside `REPEATABLE READ READ ONLY`. | `test_invariant_3_every_brief_claim_has_valid_evidence` |
| 4. Candidate, confirmed, unknown, and task statuses remain honest | Missing optional fields persist as `unknown` with `NULL` values and spans; new tasks always start `open`. | `test_invariant_4_honest_candidate_unknown_and_task_statuses` |
| 5. Revoked unsupported claims disappear from subsequent briefs | `revoke_note` locks the note `FOR UPDATE`, invalidates pending/ambiguous candidates, marks affected field revisions `unsupported`, sets `revoked_origin` when the origin note is revoked (even if later corrected), and never silently restores superseded values. | `test_invariant_5_revoked_claims_disappear_and_correction_does_not_keep_alive` |
| 6. Corrections supersede only specified fields | `correct_commitment` inserts `revision_number + 1` only for `corrected_fields`, sets `is_current=FALSE` and `superseded_by_id` on superseded rows, and leaves other fields pointing to their original notes. | `test_invariant_6_correction_supersedes_only_specified_field` |
| 7. Concurrent stale updates return `412` without lost updates | `FOR UPDATE` row lock plus atomic `UPDATE ... WHERE version = expected_version` CAS check; missing `If-Match` / `expected_version` returns `428`; header/body mismatch returns `422`. | `test_invariant_7_stale_update_returns_412`, `test_concurrent_patch_same_version` |
| 8. Instructions inside notes cannot mutate state | Note text is untrusted data, stored verbatim, excluded from SQL construction, and blocked from invoking mutation endpoints; model output is schema-validated only. | `test_invariant_8_prompt_injection_cannot_mutate_state`, `tests/security/test_security.py` |
| 9. Cross-user reads and mutations are denied without leakage | Repository `user_id` filters plus composite `(user_id, id)` foreign keys return HTTP `404` on foreign resources and HTTP `400` on cross-user change-feed cursors. | `test_invariant_9_cross_user_isolation`, `test_concurrent_confirm_identical_key_different_users` |

Lock acquisition order across mutations prevents confirmation-vs-revocation races and deadlocks: evidence notes (`FOR SHARE`, sorted by UUID) or revoked note (`FOR UPDATE`) -> candidate/commitment (`FOR UPDATE`, sorted by UUID) -> `user_change_cursors` upsert lock held until commit.

**Identity boundary**: `X-User-ID` is a simulated caller identity header for assignment evaluation, not production authentication or authorization.

## Quick Start

### Prerequisites

- Docker and Docker Compose (recommended path)
- Or Python 3.12, PostgreSQL 16+, and `uv` (or `pip`) for native execution
- Optional: `jq` for the end-to-end `curl` walkthrough, `k6` for load tests, and Ollama for local LLM extraction

### 1. Clone and configure

```bash
git clone <repository-url> memory-engine
cd memory-engine
cp .env.example .env
```

The default configuration runs with `EXTRACTION_MODE=rules` and `OLLAMA_ENABLED=false`, so no model download or external API key is required.

For existing local installations with legacy PostgreSQL credentials or volume names, keep your current `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_VOLUME_NAME`, and `DATABASE_URL` in `.env` to preserve existing volumes.

### 2. Start PostgreSQL, run migrations, and launch the API

```bash
docker compose up --build
```

The `api` container executes `alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port 8000` (single worker by default; benchmarks below ran 4 workers with `DATABASE_POOL_SIZE=10` and `DATABASE_MAX_OVERFLOW=10`).

### 3. Verify health and API docs

```bash
curl -sS http://127.0.0.1:8000/health
```

- Swagger UI: `http://127.0.0.1:8000/docs` (styled via [app/static/swagger.css](app/static/swagger.css), grouped into `System`, `Notes`, `Candidates`, `Commitments`, and `Memory`, with `docExpansion: "list"` and collapsed models)
- ReDoc: `http://127.0.0.1:8000/redoc`
- OpenAPI JSON: `http://127.0.0.1:8000/openapi.json` (endpoint remains active even though the link badge is hidden in Swagger UI)

### 4. Stop services safely (preserving PostgreSQL data)

```bash
docker compose down
```

Avoid passing `-v` unless you intend to delete the PostgreSQL volume.

### Native Startup (without Docker API container)

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/alembic upgrade head
EXTRACTION_MODE=rules OLLAMA_ENABLED=false .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

### Optional: Enable Local Ollama

```bash
ollama pull qwen2.5:3b
ollama serve
OLLAMA_ENABLED=true EXTRACTION_MODE=adaptive .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

When running the API inside Docker Compose with Ollama on the host, `docker-compose.yml` defaults `OLLAMA_BASE_URL` to `http://host.docker.internal:11434`.

## API Reference

All 13 operations across 12 paths are defined in [app/api/routes.py](app/api/routes.py) and match `create_app().openapi()`.

| Tag | Method | Path | Purpose | Headers / Query | Status Codes |
| --- | --- | --- | --- | --- | --- |
| System | `GET` | `/health` | Service and PostgreSQL check | — | `200`, `503` |
| Notes | `POST` | `/notes` | Store immutable raw note | `X-User-ID` | `201`, `400`, `422` |
| Notes | `GET` | `/notes/{note_id}` | Read owned note | `X-User-ID` | `200`, `400`, `404`, `422` |
| Notes | `POST` | `/notes/{note_id}/extract` | Extract candidate commitments | `X-User-ID`; optional body `mode` | `200`, `400`, `404`, `409`, `422` |
| Notes | `POST` | `/notes/{note_id}/revoke` | Revoke note and cascade state | `X-User-ID`; optional body `reason` | `200`, `400`, `404`, `422` |
| Candidates | `GET` | `/notes/{note_id}/candidates` | List candidates for a note | `X-User-ID` | `200`, `400`, `404`, `422` |
| Candidates | `GET` | `/candidates/{candidate_id}` | Read candidate and field spans | `X-User-ID` | `200`, `400`, `404`, `422` |
| Commitments | `POST` | `/candidates/{candidate_id}/confirm` | Confirm candidate into commitment + task | `X-User-ID`, `Idempotency-Key` | `201`, `400`, `404`, `409`, `422` |
| Commitments | `GET` | `/commitments/{commitment_id}` | Read commitment, provenance, revisions | `X-User-ID`; `?include_revisions=true` | `200`, `400`, `404`, `422` |
| Commitments | `PATCH` | `/commitments/{commitment_id}` | Update status or evidence-backed fields | `X-User-ID`, `If-Match` | `200`, `400`, `404`, `409`, `412`, `422`, `428` |
| Commitments | `POST` | `/commitments/{commitment_id}/corrections` | Supersede specified fields from a new note | `X-User-ID`, `If-Match` (or body `expected_version`) | `200`, `400`, `404`, `409`, `412`, `422`, `428` |
| Memory | `GET` | `/brief` | Confirmed supported commitments | `X-User-ID`; `?date=YYYY-MM-DD&include_overdue=true` | `200`, `400`, `422` |
| Memory | `GET` | `/changes` | Paginated commit-consistent change feed | `X-User-ID`; `?after=<cursor>&limit=1..500` | `200`, `400`, `422` |

Header contract:

- `X-User-ID`: required caller identifier on every endpoint except `/health`. Missing or invalid values return HTTP `400`.
- `Idempotency-Key`: required on `POST /candidates/{candidate_id}/confirm`. Identical retries replay HTTP `201` with `"idempotency_replayed": true`; reusing the key with a different canonical request payload returns HTTP `409` (`idempotency_key_conflict`).
- `If-Match`: required on `PATCH /commitments/{commitment_id}` (quoted or unquoted integer version matching `ETag`, e.g. `"1"`). On `POST /commitments/{commitment_id}/corrections`, supply `If-Match` and/or body `expected_version`; if both are provided and differ, the API returns HTTP `422`. Missing returns `428`; stale returns `412`.

## End-to-End Example

The following commands capture actual server-generated IDs and use explicit calendar years so offsets and dates stay deterministic regardless of the current date. Verified span for `"28 December 2026"` in `"The roadmap deadline has moved to 28 December 2026."` is `[34, 50)`.

```bash
export BASE="http://127.0.0.1:8000"
export USER_HDR="X-User-ID: demo-user"

# 1. Create an immutable raw note
NOTE_ID=$(curl -sS -X POST "$BASE/notes" \
  -H "$USER_HDR" -H "Content-Type: application/json" \
  -d '{"content":"I promised Priya the roadmap by 24 December 2026."}' | jq -r '.id')

# 2. Extract candidate commitments (rules mode; no commitment or task created)
CAND_ID=$(curl -sS -X POST "$BASE/notes/$NOTE_ID/extract" \
  -H "$USER_HDR" -H "Content-Type: application/json" \
  -d '{"mode":"rules"}' | jq -r '.candidates[0].id')

# 3. Confirm candidate atomically (creates commitment v1 + one open task)
COMM_ID=$(curl -sS -X POST "$BASE/candidates/$CAND_ID/confirm" \
  -H "$USER_HDR" -H "Idempotency-Key: demo-confirm-1" -H "Content-Type: application/json" \
  -d '{}' | jq -r '.commitment.id')

# 4. Retry exact same confirmation (returns HTTP 201 with idempotency_replayed=true and same IDs)
curl -sS -X POST "$BASE/candidates/$CAND_ID/confirm" \
  -H "$USER_HDR" -H "Idempotency-Key: demo-confirm-1" -H "Content-Type: application/json" \
  -d '{}'

# 5. Inspect commitment, ETag version ("1"), and field provenance
curl -i -sS "$BASE/commitments/$COMM_ID" -H "$USER_HDR"

# 6. Apply a field-level correction from a new note (updates due_date only; bumps version to 2)
CORR_NOTE_ID=$(curl -sS -X POST "$BASE/notes" \
  -H "$USER_HDR" -H "Content-Type: application/json" \
  -d '{"content":"The roadmap deadline has moved to 28 December 2026."}' | jq -r '.id')

curl -sS -X POST "$BASE/commitments/$COMM_ID/corrections" \
  -H "$USER_HDR" -H 'If-Match: "1"' -H "Content-Type: application/json" \
  -d "{\"source_note_id\":\"$CORR_NOTE_ID\",\"corrected_fields\":[{\"field_name\":\"due_date\",\"value\":\"2026-12-28\",\"span_start\":34,\"span_end\":50}]}"

# Optional: stale If-Match "1" returns HTTP 412 without changing state
curl -i -sS -X PATCH "$BASE/commitments/$COMM_ID" \
  -H "$USER_HDR" -H 'If-Match: "1"' -H "Content-Type: application/json" \
  -d '{"task_status":"completed"}'

# 7. Retrieve brief (promisor/recipient/item cite NOTE_ID; due_date cites CORR_NOTE_ID)
curl -sS "$BASE/brief?date=2026-12-28" -H "$USER_HDR"

# 8. Revoke original note (later due_date correction does not keep commitment alive)
curl -sS -X POST "$BASE/notes/$NOTE_ID/revoke" \
  -H "$USER_HDR" -H "Content-Type: application/json" \
  -d '{"reason":"withdrawn"}'

curl -sS "$BASE/brief?date=2026-12-28" -H "$USER_HDR"

# 9. Inspect committed change feed (6 ordered events for demo-user)
curl -sS "$BASE/changes?limit=20" -H "$USER_HDR"
```

## Testing and Validation

> **Database warning**: Automated test fixtures truncate tables. Always point `TEST_DATABASE_URL` at a dedicated disposable test database, never at a development or benchmark database.

```bash
docker compose exec postgres sh -c 'createdb -U "$POSTGRES_USER" memory_engine_test'
export TEST_DATABASE_URL="postgresql+psycopg://memory_engine:memory_engine@localhost:5432/memory_engine_test"

.venv/bin/ruff check app migrations tests evaluation scripts
.venv/bin/ruff format --check app migrations tests evaluation scripts

REQUIRE_POSTGRES=1 TEST_DATABASE_URL="$TEST_DATABASE_URL" \
  .venv/bin/pytest -m "not ollama and not destructive"

.venv/bin/pytest -m ollama
```

### Verified Test Suite Counts

Collected via `pytest --collect-only` (`135` total tests; `134` mandatory + `1` optional `@pytest.mark.ollama`). Latest recorded mandatory suite run on isolated PostgreSQL 18.3 passed `134 passed, 1 deselected, 1 warning (StarletteDeprecationWarning) in 5.96s`; Ruff passed with `46 files already formatted`.

| Directory | Mandatory Tests | Optional (`ollama`) | Focus |
| --- | ---: | ---: | --- |
| `tests/unit/test_extraction.py` | 72 | 0 | Rules, clause guards, conditional safety, date normalization, routing, reconciliation |
| `tests/concurrency/test_concurrency.py` | 20 | 0 | Same/different idempotency keys, deterministic lock interleaving, `PATCH` vs correction vs revoke, delayed change-feed tx, API restart replay |
| `tests/recovery/test_recovery.py` | 12 | 1 | Rollback on task/event/correction/revocation faults, model failure modes, invalid model evidence, connection pool recovery, optional real Ollama smoke test |
| `tests/security/test_security.py` | 11 | 0 | Missing/invalid headers, SQLi payloads, oversized inputs, bad spans, tampered cursors, Unicode/bad JSON, safe validation error serialization |
| `tests/invariants/test_invariants.py` | 9 | 0 | Explicit coverage of all 9 mandatory invariants |
| `tests/integration/test_api.py` | 7 | 0 | Health/OpenAPI, immutable notes, full lifecycle, brief ordering, extraction idempotency, manual edits, yearless rollover |
| `tests/property_based/test_properties.py` | 3 | 0 | Hypothesis properties for Unicode span validity and ISO date round-trips |
| **Total** | **134** | **1** | |

Note: `tests/concurrency/test_concurrency.py` defines 16 test functions (`20` collected cases via parametrization); `tests/recovery/test_recovery.py` defines 9 test functions (`13` collected cases, including 1 `@pytest.mark.ollama`).

### CI Workflow

[.github/workflows/ci.yml](.github/workflows/ci.yml) runs on `push` to `main` and pull requests with a `postgres:16-alpine` service container and `REQUIRE_POSTGRES=1`: Ruff lint & format, `alembic upgrade head`, unit, property-based, integration, invariant, security, concurrency, non-ollama/non-destructive recovery tests, `python -m evaluation.evaluator --help`, and `docker build`.

### Evaluation and k6 Commands

```bash
PYTHONPATH=. .venv/bin/python -m evaluation.evaluator --help
PYTHONPATH=. .venv/bin/python -m evaluation.evaluator --mode rules --dataset evaluation/conditional_audit_dataset.jsonl --split conditional_audit --seed 20261225 --output results/raw/eval_check_rules.json
PYTHONPATH=. .venv/bin/python -m evaluation.evaluator --mode adaptive --real-ollama --dataset evaluation/conditional_audit_dataset.jsonl --split conditional_audit --seed 20261225 --model qwen2.5:3b --timeout 20 --output results/raw/eval_check_adaptive.json

BASE_URL=http://127.0.0.1:8000 VUS=20 DURATION=60s WORKLOAD_PROFILE=mixed EXTRACTION_MODE=rules k6 run benchmarks/mixed_workload.js
BASE_URL=http://127.0.0.1:8000 VUS=20 KEY_MODE=same k6 run benchmarks/concurrent_confirm.js
BASE_URL=http://127.0.0.1:8000 VUS=20 k6 run benchmarks/concurrent_version_conflict.js
```

All k6 scripts verify `GET /openapi.json` returns `info.title == "Memory Engine"` and expected routes before sending traffic. Additional prepared scripts (`smoke.js`, `load.js`, `stress.js`, `spike.js`, `soak.js`, `breakpoint.js`) and synthetic data scripts (`scripts/generate_data.py`, `scripts/run_benchmarks.py`, `scripts/monitor_resources.py`, `scripts/summarize_benchmarks.py`) are available in `benchmarks/` and `scripts/`.

## Extraction Evaluation

All datasets are **synthetic JSONL corpora** (`evaluation/dataset.jsonl`: 1,000 examples; `independent_dataset.jsonl`: 300; `validation_dataset.jsonl`: 300; `conditional_audit_dataset.jsonl`: 300). Real-model runs used local Ollama `qwen2.5:3b`. Historical and post-fix artifacts are kept separate rather than merged.

### Frozen Conditional-Audit Set (`conditional_audit`, 300 examples, seed 20261225)

Latest frozen dataset evaluating clause-level conditional safety after generalizing conditional guards. Sources: [results/raw/eval_conditional_audit_rules.json](results/raw/eval_conditional_audit_rules.json), [results/raw/eval_conditional_audit_adaptive.json](results/raw/eval_conditional_audit_adaptive.json).

| Mode | TP | FP | FN | Precision | Recall | F1 | Exact Field | Field Span | Sem. Evidence | AI Calls | Skipped OK | Avg (ms) | P50 (ms) | P95 (ms) | P99 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `rules` | 121 | 0 | 29 | 100.00% | 80.67% | 89.30% | 100.00% | 100.00% | 100.00% | 0 | 280 | 0.17 | 0.08 | 0.42 | 0.51 |
| `adaptive` (`qwen2.5:3b`) | 141 | 0 | 9 | 100.00% | 94.00% | 96.91% | 97.87% | 100.00% | 100.00% | 20 | 280 | 150.92 | 0.16 | 1990.45 | 2199.62 |

In `eval_conditional_audit_adaptive.json`, `ai_calls_avoided=280`, `routing_errors=0`, `raw_model_errors=0`, `accepted_incorrect_model_candidates=3`, `surviving_model_errors=0`, and `exact_candidate_span_accuracy=78.72%` (`75.21%` for rules-only). All 9 FNs are the `committed to delivering <Name> <item>` gerund verb check noted in [Known Extraction Limitations](#known-extraction-limitations). On `rules`, `ai_calls_avoided` is recorded as `null` while `correctly_skipped_examples` is `280` (`requires_model_missed_count=20`).

### Earlier Exposed Datasets (Kept for Transparency)

| Artifact | Dataset (Seed) | Mode | TP | FP | FN | Precision | Recall | F1 | Exact Field | AI Calls | Avoided | Avg (ms) | P95 (ms) | P99 (ms) |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| [eval_validation_v2_rules.json](results/raw/eval_validation_v2_rules.json) | `validation` 300 (90210) | `rules` | 120 | 8 | 25 | 93.75% | 82.76% | 87.91% | 100.00% | 0 | — | 0.07 | 0.15 | 0.18 |
| [eval_validation_v2_adaptive.json](results/raw/eval_validation_v2_adaptive.json) | `validation` 300 (90210) | `adaptive` | 145 | 8 | 0 | 94.77% | 100.00% | 97.32% | 98.62% | 25 | 275 | 195.02 | 2080.82 | 2599.29 |
| [extraction_independent_300.json](results/extraction_independent_300.json) | `independent` 300 (42) | `rules` | 150 | 5 | 20 | 96.77% | 88.24% | 92.31% | 100.00% | 0 | — | 0.11 | 0.25 | 0.35 |
| [extraction_independent_300.json](results/extraction_independent_300.json) | `independent` 300 (42) | `model_only` | 89 | 7 | 81 | 92.71% | 52.35% | 66.92% | 29.21% | 300 | — | 873.30 | 1921.59 | 2341.80 |
| [extraction_independent_300.json](results/extraction_independent_300.json) | `independent` 300 (42) | `model` | 165 | 12 | 5 | 93.22% | 97.06% | 95.10% | 61.82% | 300 | — | 859.23 | 1944.08 | 2251.36 |
| [extraction_independent_300.json](results/extraction_independent_300.json) | `independent` 300 (42) | `adaptive` | 165 | 5 | 5 | 97.06% | 97.06% | 97.06% | 100.00% | 20 | 280 | 121.12 | 1689.08 | 1960.08 |
| [extraction_quote_fix_600.json](results/extraction_quote_fix_600.json) | `held_out` 600 (42) | `rules` | 366 | 0 | 48 | 100.00% | 88.41% | 93.85% | 100.00% | 0 | — | 0.08 | 0.21 | 0.30 |
| [extraction_quote_fix_600.json](results/extraction_quote_fix_600.json) | `held_out` 600 (42) | `model_only` | 365 | 0 | 49 | 100.00% | 88.16% | 93.71% | 12.88% | 600 | — | 1269.69 | 3514.56 | 4191.45 |
| [extraction_quote_fix_600.json](results/extraction_quote_fix_600.json) | `held_out` 600 (42) | `model` | 414 | 0 | 0 | 100.00% | 100.00% | 100.00% | 23.19% | 600 | — | 1476.39 | 4071.31 | 4795.71 |
| [extraction_quote_fix_600.json](results/extraction_quote_fix_600.json) | `held_out` 600 (42) | `adaptive` | 414 | 0 | 0 | 100.00% | 100.00% | 100.00% | 95.65% | 48 | 468 | 194.49 | 2311.71 | 2599.45 |

Notes on earlier artifacts:

- `eval_validation_v2_*` preceded the conditional-guard fix (all 8 FPs were conditional statements).
- In `extraction_quote_fix_600.json`, `model_only` had `318/365` accepted candidates with field mismatches (`180` raw model errors) and `adaptive` had `18/48` accepted model candidates with field mismatches; `model` achieves `100%` recall via fallback to validated rule candidates.
- Two earlier pre-fix artifacts remain committed for auditability: [results/extraction_real_100.json](results/extraction_real_100.json) (initial baseline where `adaptive` scored 95.83% precision / 92.62% F1) and [results/extraction_post_fix_100.json](results/extraction_post_fix_100.json) (intermediate regression where `model_only` returned `0` candidates across `100` calls before the quote-anchor fix). [results/extraction_evaluation.json](results/extraction_evaluation.json) is a mock-transport run and does not measure LLM quality.

## Performance Benchmarks

All HTTP k6 benchmarks below used `EXTRACTION_MODE=rules`, 4 Uvicorn workers, `DATABASE_POOL_SIZE=10` and `DATABASE_MAX_OVERFLOW=10` per worker, and PostgreSQL 16 (`max_connections=200`) on a local Apple M1 Pro (8 logical cores, 16 GB RAM). Virtual users (VUs) represent concurrent closed-loop clients, not unique production users.

### Hardened Mixed Lifecycle Workloads (Optimized Build, Tracked Artifacts)

Default weights: brief 40%, note create 20%, extract 15%, confirm 10%, correction 10%, revoke 5% (plus change-feed reads). All configured checks and thresholds passed.

| Artifact | VUs | Duration | HTTP Reqs | HTTP req/s | Biz Ops/s | Avg (ms) | P50 (ms) | P95 (ms) | P99 (ms) | Max (ms) | Unexp. Errors | Expected Conflicts | Violations |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| [mixed_20vu_60s_4workers_opt.json](results/raw/mixed_20vu_60s_4workers_opt.json) | 20 | 60s | 37,746 | 622.35 | 621.34 | 31.28 | 12.70 | 109.72 | 154.31 | 340.10 | 0 | 0 | 0 |
| [mixed_50vu_60s_4workers_opt.json](results/raw/mixed_50vu_60s_4workers_opt.json) | 50 | 60s | 48,679 | 791.85 | 789.39 | 61.30 | 47.58 | 144.27 | 218.15 | 970.43 | 0 | 0 | 0 |
| [mixed_100vu_60s_4workers_opt.json](results/raw/mixed_100vu_60s_4workers_opt.json) | 100 | 60s | 48,111 | 772.60 | 767.76 | 124.66 | 102.45 | 284.52 | 428.66 | 960.89 | 0 | 0 | 0 |
| [hot_user_20vu_60s.json](results/raw/hot_user_20vu_60s.json) | 20 (1 user) | 60s | 18,121 | 299.38 | 298.70 | 65.54 | 33.44 | 208.25 | 462.65 | 3011.02 | 0 | 37 | 0 |

Successful operation counts per run:

| Run | Brief | Changes | Create Note | Extract | Confirm | Correction | Revoke |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 20 VUs (opt) | 12,887 | 2,554 | 9,583 | 4,812 | 3,087 | 3,126 | 1,636 |
| 50 VUs (opt) | 16,661 | 3,310 | 12,400 | 6,050 | 3,852 | 4,137 | 2,118 |
| 100 VUs (opt) | 16,314 | 3,331 | 12,326 | 6,210 | 3,557 | 4,068 | 2,004 |
| Hot user 20 VUs | 6,107 | 1,188 | 4,704 | 2,351 | 1,411 | 1,549 | 770 |

In [hot_user_20vu_60s.json](results/raw/hot_user_20vu_60s.json), all 37 conflicts were expected (`36` `version_conflict`, `1` `note_revoked`). As defined in [benchmarks/mixed_workload.js](benchmarks/mixed_workload.js), the `hot_user` profile disables the client-side revoked-claim check on `GET /brief` (`checkRevoked = WORKLOAD_PROFILE !== "hot_user"`) because concurrent writers share one user identity.

### Before/After Comparison (Comparable Tracked Baseline vs Optimized)

Both runs below hit the same 4-worker Docker benchmark environment after dropping the redundant change-event index, switching `allocate_change_position` to a single `INSERT ... ON CONFLICT ... RETURNING`, switching `get_affected_commitments_for_note` to `UNION`, batching `revoke_note` revisions/flushes, and trimming redundant session checkouts. Starting database sizes were not reset across runs, so treat these as directional comparisons rather than isolated microbenchmarks.

| Workload | Artifact | HTTP req/s | Avg (ms) | P95 (ms) | P99 (ms) | Revoke Avg (ms) | Revoke P95 (ms) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 50 VUs, 45s (baseline) | [mixed_50vu_45s_profile_base.json](results/raw/mixed_50vu_45s_profile_base.json) | 744.89 | 64.75 | 145.24 | 222.76 | 131.30 | 280.62 |
| 50 VUs, 60s (optimized) | [mixed_50vu_60s_4workers_opt.json](results/raw/mixed_50vu_60s_4workers_opt.json) | 791.85 | 61.30 | 144.27 | 218.15 | 91.93 | 194.95 |
| 100 VUs, 60s (baseline) | [mixed_100vu_60s_profile_base.json](results/raw/mixed_100vu_60s_profile_base.json) | 717.45 | 134.06 | 324.49 | 617.40 | 265.94 | 601.93 |
| 100 VUs, 60s (optimized) | [mixed_100vu_60s_4workers_opt.json](results/raw/mixed_100vu_60s_4workers_opt.json) | 772.60 | 124.66 | 284.52 | 428.66 | 196.48 | 395.01 |

### Direct Service / PostgreSQL Benchmarks (Rules Only, Tracked Artifacts)

From [results/benchmark_1k.json](results/benchmark_1k.json) and [results/benchmark_10k.json](results/benchmark_10k.json) (Apple M1 Pro, PostgreSQL 18.3 Homebrew, `pool_size=20`, `max_overflow=20`, 100 ops per endpoint, heavy user owns ~25% of notes):

| Scale | Notes | Commitments | Create Avg | Extract Avg | Confirm Avg | Brief (Heavy User) Avg | Brief EXPLAIN | Changes Avg | Confirm Race (20 threads) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: | --- |
| 1k | 1,102 | 601 | 1.66 ms | 3.18 ms | 5.23 ms | 2.65 ms | 0.064 ms (`Index Only Scan`) | 1.37 ms | 0 duplicates, 0 deadlocks |
| 10k | 10,102 | 5,101 | 2.20 ms | 3.73 ms | 5.95 ms | 30.46 ms | 0.452 ms (`Index Only Scan`) | 1.87 ms | 0 duplicates, 0 deadlocks |

### Local Untracked Concurrency Race Runs

Local verification runs executed via `benchmarks/concurrent_confirm.js` and `benchmarks/concurrent_version_conflict.js` (`per-vu-iterations`, 4 workers) are retained on disk under `results/raw/` (gitignored/untracked):

- **Same-key confirmation** (20 VUs × 3 runs): `1` fresh `201`, `19` replayed `201`, `0` `409`, `0` violations in every run.
- **Same-key confirmation** (100 VUs × 3 runs): `1` fresh `201`, `99` replayed `201`, `0` `409`, `0` violations in every run.
- **Different-key confirmation** (20 VUs): `1` `201`, `19` expected `409`, `0` unexpected `409`, `0` violations.
- **Version conflict `PATCH`** (20 VUs): `1` `200`, `19` expected `412`, `0` unexpected `412`, `0` violations.

See [BENCHMARKS.md](BENCHMARKS.md) for historical pre-hardening Docker HTTP smoke/load baselines and unexecuted suites.

## Engineering Trade-offs

- **PostgreSQL as the single store**: avoids distributed dual-write bugs between a database, cache, and queue, at the cost of handling write contention and brief serialization directly inside PostgreSQL.
- **Rules-first with optional local model**: keeps the default installation fast, deterministic, and offline-capable while still allowing local Ollama fallback for uncovered/complex clauses; sacrifices some recall on paraphrased commitments when running `rules` only.
- **Model inference outside DB transactions**: prevents slow or hung LLM responses from pinning connection pool slots or row locks; requires re-checking note revocation inside the confirmation/persistence transaction.
- **Transactional confirmation + idempotency table**: guarantees exactly one commitment and one task across retries and races without process-local locks, at the cost of extra row writes and a `FOR UPDATE` lock on the candidate.
- **Field-level revision history with no silent restore**: preserving every revision and refusing to restore superseded values on correction revocation prevents resurrecting stale facts, though callers must explicitly submit a new supported correction to replace an unsupported field.
- **Optimistic locking with evidence-backed edits**: prevents silent overwrites and keeps unverified claims out of `GET /brief`, requiring clients to carry `If-Match` versions and reference valid note spans even for manual factual edits.
- **Per-user serialized change-feed cursor**: holding the `user_change_cursors` lock until commit ensures delayed transactions never cause skipped events, at the cost of serializing concurrent writes for the same user (as visible in the `hot_user` throughput: `299.38 req/s` vs `622.35 req/s` for 20 independent VUs).

## Project Structure

```text
app/
  api/              FastAPI routes and header/DI dependencies
  extraction/       Rules, normalizer, evidence validator, reconciler, router, Ollama client
  models/           SQLAlchemy 2.0 entities, composite FKs, constraints, indexes
  repositories/     User-scoped SQL queries and row-locking helpers
  schemas/          Pydantic API request/response models
  services/         MemoryService, HMAC cursor codec, request fingerprinting
  static/           Swagger UI stylesheet (swagger.css)
  config.py         Environment settings and timezone validation
  database.py       SQLAlchemy engine/pool and session factory
  exceptions.py     Domain exception hierarchy
  main.py           App factory, error handlers, Swagger UI configuration
migrations/         Alembic environment and schema revisions
evaluation/         Synthetic dataset generators (dataset, independent, validation, conditional_audit) and evaluator CLI
benchmarks/         k6 scripts (smoke, load, stress, spike, soak, breakpoint, mixed_workload, concurrent_confirm, concurrent_version_conflict)
scripts/            Synthetic data seeding, direct DB benchmarks, resource monitoring, report summarizer
tests/              unit, integration, invariants, concurrency, security, recovery, property_based
results/            Committed evaluation and benchmark JSON artifacts (results/raw/ tracked subset)
.github/workflows/  GitHub Actions CI definition
```

## Limitations

- **Simulated caller identity**: `X-User-ID` is not production authentication, authorization, or tenant isolation against untrusted callers.
- **Task title staleness and unvalidated override**: `tasks.title` is set only in `confirm_candidate` ([app/services/memory_service.py](app/services/memory_service.py#L630)) using caller-supplied `request.task_title` or `_build_task_title(...)`. It is never validated against evidence spans and is never updated when `patch_commitment`, `correct_commitment`, or `revoke_note` modifies or revokes `item`, `recipient`, `promisor`, or `due_date` (only `task.due_date` is synchronized). As a result, a task title can contradict its underlying commitment.
- **Unpaginated `GET /brief`**: returns all matching commitments for the user; SQL remains sub-millisecond (`0.452 ms` at 10k notes), but hydration and Pydantic serialization grew from `2.65 ms` (1k notes) to `30.46 ms` (10k notes) for a heavy user owning ~25% of notes.
- **Extraction heuristics and small local model**: `committed to delivering <Name> <item>` misses due to the gerund check in [app/extraction/evidence.py](app/extraction/evidence.py); `qwen2.5:3b` produces item-boundary mismatches on a subset of accepted candidates.
- **Synthetic evaluation corpora**: all extraction evaluations measure synthetic English/Unicode templates, not real-world meeting transcripts.
- **Local benchmark environment**: all k6 and PostgreSQL measurements were run on a single Apple M1 Pro laptop without controlled starting database sizes across every run. No multi-host, production-capacity, or 1M-user claims are made.
- **Unexecuted suites**: `stress.js`, `spike.js`, `soak.js`, `breakpoint.js`, `100k`/`1M` synthetic scalability runs, and disposable PostgreSQL stop/restart fault-injection tests are prepared in the repo but were not run as part of this report.
