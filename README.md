# nile-memory-engine

Reliable commitment memory engine built with Python 3.12, FastAPI, PostgreSQL, SQLAlchemy 2.0, Psycopg 3, Alembic, Pydantic, and optional local Ollama (`qwen2.5:3b`) fallback.

All persistent state lives in PostgreSQL. No Redis, Kafka, Celery, vector databases, embeddings, RAG, or external hosted LLM APIs are used.

## Architecture

- **Adaptive extraction engine** (`app/extraction/rules.py`, `app/extraction/router.py`): deterministic rules-first extraction with conservative clause coverage checks and structured routing reason codes.
- **Local model fallback** (`app/extraction/ollama_client.py`): optional Ollama adapter (`qwen2.5:3b`) called outside database transactions with bounded timeouts, concurrency limits, response byte limits, and strict Pydantic schema validation.
- **Deterministic evidence validator** (`app/extraction/evidence.py`, `app/extraction/normalizer.py`): validates ownership, revocation state, zero-based end-exclusive Unicode character offsets, and deterministic date normalization anchored to the note's creation date (`reference_date` in `APP_TIMEZONE`).
- **Candidate reconciliation engine** (`app/extraction/reconciler.py`): deduplicates equivalent candidates, preserves distinct commitments with repeated names, drops unsupported values, and flags conflicting interpretations as `ambiguous`.
- **Transactional commitment engine** (`app/services/memory_service.py`): atomic confirmation creating one commitment and one task, enforced by PostgreSQL unique constraints and user-scoped `Idempotency-Key` records.
- **Field-level revision engine**: tracks provenance and revision history per field (`promisor`, `recipient`, `item`, `due_date`) without mutating raw notes.
- **Evidence revocation engine**: revokes notes without rewriting text; revoked origin commitments disappear from `GET /brief` even after later field corrections; revoked correction notes do not silently restore superseded values.
- **Daily brief engine**: indexed relational query ordered deterministically by `due_date ASC NULLS LAST, id ASC`. Overdue confirmed commitments (`due_date <= brief_date` or unknown `due_date`) are included by default (`include_overdue=true`).
- **Commit-consistent change feed**: transactional outbox with per-user serialized cursor allocation (`user_change_cursors` row lock held until commit) and HMAC-bound opaque cursors.

## Required Headers & Semantics

- `X-User-ID`: simulated caller identity required on all business endpoints (not production authentication). Inaccessible or cross-user resources return HTTP 404.
- `Idempotency-Key`: required on `POST /candidates/{id}/confirm`. Identical retries replay the original response; reusing a key with a different canonical request fingerprint returns HTTP 409.
- `If-Match`: required on `PATCH /commitments/{id}` (and accepted on `POST /commitments/{id}/corrections` alongside body `expected_version`). Missing returns HTTP 428; stale returns HTTP 412. Responses expose versions via body `version` and `ETag` header.
- **Evidence spans**: zero-based, end-exclusive Unicode character offsets into the immutable `notes.content` string.
- **Relative dates**: resolved against the source note's `reference_date` (note creation date in `APP_TIMEZONE`), never extraction time. Numeric slash dates like `03/04/2027` are marked `ambiguous` instead of guessing.
- **Candidate statuses**: `pending`, `confirmed`, `ambiguous`, `rejected`, `invalidated`.
- **Manual factual edits**: `PATCH /commitments/{id}` requires valid owned, non-revoked source evidence for any factual field update; unsupported claims cannot enter `GET /brief`.

## API Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Application and PostgreSQL connectivity check |
| `POST` | `/notes` | Store immutable raw note text |
| `GET` | `/notes/{note_id}` | Read owned note |
| `POST` | `/notes/{note_id}/extract` | Extract candidates (`rules`, `model`, `adaptive`) |
| `GET` | `/notes/{note_id}/candidates` | List candidates for an owned note |
| `GET` | `/candidates/{candidate_id}` | Read candidate and field evidence |
| `POST` | `/candidates/{candidate_id}/confirm` | Atomically confirm candidate into commitment + task |
| `GET` | `/commitments/{commitment_id}` | Read commitment, ETag version, provenance, and revisions |
| `PATCH` | `/commitments/{commitment_id}` | Optimistic-concurrency status or evidence-backed edit |
| `POST` | `/commitments/{commitment_id}/corrections` | Field-level correction superseding only specified fields |
| `POST` | `/notes/{note_id}/revoke` | Revoke source note and update affected commitments |
| `GET` | `/brief` | Confirmed supported commitments with evidence spans |
| `GET` | `/changes` | Commit-consistent paginated change feed |

## Quickstart Commands

Start PostgreSQL and the API with Docker Compose:

```bash
cp .env.example .env
docker compose up --build
```

Run migrations manually:

```bash
alembic upgrade head
```

Open interactive API documentation:

- Swagger UI: `http://127.0.0.1:8000/docs`
- ReDoc: `http://127.0.0.1:8000/redoc`
- OpenAPI JSON: `http://127.0.0.1:8000/openapi.json`

Run linting and the mandatory test suite against PostgreSQL:

```bash
.venv/bin/ruff check app migrations tests evaluation scripts
TEST_DATABASE_URL=postgresql+psycopg://nile:nile@localhost:5432/nile_memory .venv/bin/pytest -m "not ollama"
```

Run concurrency tests only:

```bash
TEST_DATABASE_URL=postgresql+psycopg://nile:nile@localhost:5432/nile_memory .venv/bin/pytest tests/concurrency
```

Run extraction quality evaluation:

```bash
PYTHONPATH=. .venv/bin/python -m evaluation.dataset
PYTHONPATH=. .venv/bin/python -m evaluation.evaluator
```

Enable optional local Ollama (`qwen2.5:3b`):

```bash
ollama pull qwen2.5:3b
ollama serve
OLLAMA_ENABLED=true EXTRACTION_MODE=adaptive uvicorn app.main:app --host 0.0.0.0 --port 8000
pytest -m ollama
```

Generate synthetic datasets and run Python benchmarks:

```bash
PYTHONPATH=. .venv/bin/python -m scripts.generate_data --notes 10000 --users 200 --heavy-user-ratio 0.25 --seed 42
PYTHONPATH=. .venv/bin/python -m scripts.run_benchmarks --operations 100 --concurrency 20 --output results/benchmark_10k.json
```

Run k6 scripts (requires `k6` installed):

```bash
k6 run benchmarks/smoke.js
k6 run benchmarks/mixed_workload.js
k6 run -e KEY_MODE=different benchmarks/concurrent_confirm.js
k6 run benchmarks/concurrent_version_conflict.js
```

## End-to-End Example

```bash
export USER_HDR="X-User-ID: demo-user"
export BASE="http://127.0.0.1:8000"

NOTE_ID=$(curl -sS -X POST "$BASE/notes" -H "$USER_HDR" -H "Content-Type: application/json" \
  -d '{"content":"I promised Priya the roadmap by 24 December."}' | jq -r '.id')

CAND_ID=$(curl -sS -X POST "$BASE/notes/$NOTE_ID/extract" -H "$USER_HDR" -H "Content-Type: application/json" \
  -d '{"mode":"adaptive"}' | jq -r '.candidates[0].id')

COMM_ID=$(curl -sS -X POST "$BASE/candidates/$CAND_ID/confirm" -H "$USER_HDR" \
  -H "Idempotency-Key: demo-confirm-1" -H "Content-Type: application/json" \
  -d '{}' | jq -r '.commitment.id')

curl -sS -X POST "$BASE/candidates/$CAND_ID/confirm" -H "$USER_HDR" \
  -H "Idempotency-Key: demo-confirm-1" -H "Content-Type: application/json" -d '{}'

CORR_NOTE_ID=$(curl -sS -X POST "$BASE/notes" -H "$USER_HDR" -H "Content-Type: application/json" \
  -d '{"content":"The roadmap deadline has moved to 28 December."}' | jq -r '.id')

curl -sS -X POST "$BASE/commitments/$COMM_ID/corrections" -H "$USER_HDR" \
  -H "If-Match: \"1\"" -H "Content-Type: application/json" \
  -d "{\"source_note_id\":\"$CORR_NOTE_ID\",\"corrected_fields\":[{\"field_name\":\"due_date\",\"value\":\"2026-12-28\",\"span_start\":34,\"span_end\":45}]}"

curl -i -sS -X PATCH "$BASE/commitments/$COMM_ID" -H "$USER_HDR" \
  -H "If-Match: \"1\"" -H "Content-Type: application/json" \
  -d '{"task_status":"completed"}'

curl -sS "$BASE/brief?date=2026-12-29" -H "$USER_HDR"

curl -sS -X POST "$BASE/notes/$NOTE_ID/revoke" -H "$USER_HDR" -H "Content-Type: application/json" \
  -d '{"reason":"withdrawn"}'

curl -sS "$BASE/brief?date=2026-12-29" -H "$USER_HDR"
curl -sS "$BASE/changes?limit=20" -H "$USER_HDR"
```
