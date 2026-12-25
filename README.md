# Memory Engine

Reliable commitment memory engine built with Python 3.12, FastAPI, PostgreSQL, SQLAlchemy 2.0, Psycopg 3, Alembic, Pydantic, and optional local Ollama (`qwen2.5:3b`) fallback.

All persistent state lives in PostgreSQL. No Redis, Kafka, Celery, vector databases, embeddings, RAG, reranking, or external hosted LLM APIs are used.

## Architecture

- **Rules-first adaptive extraction** (`app/extraction/rules.py`, `app/extraction/router.py`): deterministic extraction using zero-based, end-exclusive Unicode character offsets, shared non-commitment clause guards (negation, uncertainty, conditional promises, reported speech, quoted instructions, prompt injections, metadata headers, correction-only updates), conservative routing, and modes `rules`, `model`, `model_only`, and `adaptive`. Default mode is `rules` for maximum precision and evidence integrity until real-model adaptive re-evaluation demonstrates net improvement.
- **Local model fallback** (`app/extraction/ollama_client.py`): optional Ollama adapter (`qwen2.5:3b`) executed outside database transactions with bounded timeouts, concurrency semaphore, response byte limit, strict Pydantic JSON validation, optional `clause_text` anchor verification, and categorized error counts.
- **Deterministic evidence validator** (`app/extraction/evidence.py`, `app/extraction/normalizer.py`): validates ownership, revocation state, clause containment, verbatim offsets, deadline cues (rejecting unrelated meeting dates), role sanity, and deterministic date normalization anchored to the note creation date (`reference_date` in `APP_TIMEZONE`).
- **Candidate reconciliation engine** (`app/extraction/reconciler.py`): deduplicates equivalent candidates, preserves distinct commitments with repeated names, protects deterministic rule evidence from weaker conflicting model output, and blocks model candidates on clauses classified as non-commitment/negated/uncertain/conditional/reported/instruction/correction-only.
- **Transactional commitment engine** (`app/services/memory_service.py`): atomic confirmation creating one commitment and one task, enforced by PostgreSQL unique constraints and user-scoped `Idempotency-Key` records.
- **Snapshot-coherent reads**: `GET /brief`, `GET /commitments/{commitment_id}`, and `GET /notes/{note_id}/candidates` execute inside PostgreSQL `REPEATABLE READ READ ONLY` transactions to avoid torn multi-query snapshots under concurrent updates and revocations.
- **Field-level revision engine & revocation**: preserves immutable raw notes, supersedes only corrected fields, excludes revoked-origin commitments even after later field corrections, and never silently restores superseded values when a correction source is revoked.
- **Commit-consistent change feed** (`app/services/cursor.py`): transactional outbox with per-user serialized `user_change_cursors` row locks held until commit and HMAC-bound opaque forward cursors.

## Required Headers & Semantics

- `X-User-ID`: simulated caller identity required on all business endpoints. **This is an assignment-level identity header, not production authentication or authorization.** Inaccessible or cross-user resources return HTTP 404.
- `Idempotency-Key`: required on `POST /candidates/{candidate_id}/confirm`. Identical retries replay the original response; reusing a key with a different canonical request fingerprint returns HTTP 409.
- `If-Match`: required on `PATCH /commitments/{commitment_id}` (and accepted on `POST /commitments/{commitment_id}/corrections` alongside body `expected_version`). Missing returns HTTP 428; stale returns HTTP 412; mismatch between header and body returns HTTP 422. Responses expose versions in body `version` and `ETag`.
- **Relative dates**: resolved from the source note's `reference_date` (note creation date in `APP_TIMEZONE`), never extraction time. Yearless month/day expressions earlier than `reference_date` roll forward to the next calendar year (e.g., `"24 December"` on `2026-12-25` resolves to `2027-12-24`). Ambiguous slash dates such as `03/04/2027` stay `ambiguous`.
- **Brief defaults**: `GET /brief` returns confirmed, supported commitments ordered by `due_date ASC NULLS LAST, id ASC`, including overdue and undated commitments by default (`include_overdue=true`).
- **Manual factual edits**: `PATCH /commitments/{commitment_id}` requires valid owned, non-revoked source evidence for factual field updates; unsupported claims cannot enter `GET /brief`.

## API Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Application and PostgreSQL connectivity check |
| `POST` | `/notes` | Store immutable raw note text |
| `GET` | `/notes/{note_id}` | Read owned note |
| `POST` | `/notes/{note_id}/extract` | Extract candidates (`rules`, `model`, `model_only`, `adaptive`) |
| `GET` | `/notes/{note_id}/candidates` | List candidates for an owned note |
| `GET` | `/candidates/{candidate_id}` | Read candidate and field evidence |
| `POST` | `/candidates/{candidate_id}/confirm` | Atomically confirm candidate into commitment + task |
| `GET` | `/commitments/{commitment_id}` | Read commitment, ETag version, provenance, and revisions |
| `PATCH` | `/commitments/{commitment_id}` | Optimistic-concurrency status or evidence-backed edit |
| `POST` | `/commitments/{commitment_id}/corrections` | Field-level correction superseding only specified fields |
| `POST` | `/notes/{note_id}/revoke` | Revoke source note and update affected commitments |
| `GET` | `/brief` | Confirmed supported commitments with evidence spans |
| `GET` | `/changes` | Commit-consistent paginated change feed |

## Fresh Environment Setup

```bash
cp .env.example .env
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[dev]"
```

For existing local Docker setups using legacy PostgreSQL credentials or volume names, set `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_VOLUME_NAME`, and `DATABASE_URL` in `.env` so existing data volumes are reused without deletion or renaming.

## Starting PostgreSQL, Migrations, and API

```bash
docker compose up --build
```

Manual native startup without Ollama:

```bash
alembic upgrade head
EXTRACTION_MODE=rules OLLAMA_ENABLED=false uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open interactive API documentation:

- Swagger UI: `http://127.0.0.1:8000/docs`
- ReDoc: `http://127.0.0.1:8000/redoc`
- OpenAPI JSON: `http://127.0.0.1:8000/openapi.json`

## Enabling Optional Local Ollama

```bash
ollama pull qwen2.5:3b
ollama serve
OLLAMA_ENABLED=true EXTRACTION_MODE=adaptive uvicorn app.main:app --host 127.0.0.1 --port 8000
```

## Automated Tests

The fixtures truncate tables before tests. Create a fresh disposable database once and use it exclusively for testing. Adjust credentials for legacy installations.

```bash
docker compose exec postgres sh -c 'createdb -U "$POSTGRES_USER" memory_engine_test'
export TEST_DATABASE_URL=postgresql+psycopg://memory_engine:memory_engine@localhost:5432/memory_engine_test
```

```bash
.venv/bin/ruff check app migrations tests evaluation scripts
.venv/bin/ruff format --check app migrations tests evaluation scripts
.venv/bin/pytest tests/unit tests/property_based

REQUIRE_POSTGRES=1 TEST_DATABASE_URL="$TEST_DATABASE_URL" \
  .venv/bin/pytest -m "not ollama and not destructive"

TEST_DATABASE_URL="$TEST_DATABASE_URL" \
  .venv/bin/pytest tests/concurrency

.venv/bin/pytest -m ollama
```

Destructive recovery/fault-injection tests (run **only** against a disposable database or container, never against development volumes):

```bash
docker run --rm --name me-disposable-pg -e POSTGRES_USER=memory_engine -e POSTGRES_PASSWORD=memory_engine -e POSTGRES_DB=memory_engine -p 55433:5432 postgres:16-alpine
DATABASE_URL=postgresql+psycopg://memory_engine:memory_engine@127.0.0.1:55433/memory_engine .venv/bin/alembic upgrade head
TEST_DATABASE_URL=postgresql+psycopg://memory_engine:memory_engine@127.0.0.1:55433/memory_engine .venv/bin/pytest tests/recovery -m "not ollama"
docker restart me-disposable-pg
```

## Extraction Evaluations

View CLI flags without executing an evaluation:

```bash
PYTHONPATH=. .venv/bin/python -m evaluation.evaluator --help
```

Generate datasets (leaves original `evaluation/dataset.jsonl` unchanged):

```bash
PYTHONPATH=. .venv/bin/python -m evaluation.independent_dataset
```

Evaluation commands (do not overwrite existing artifacts):

```bash
PYTHONPATH=. .venv/bin/python -m evaluation.evaluator --mode rules --dataset evaluation/dataset.jsonl --split held_out --sample-size 30 --seed 42 --output results/raw/eval_smoke_30_rules.json --progress
PYTHONPATH=. .venv/bin/python -m evaluation.evaluator --mode all --real-ollama --dataset evaluation/dataset.jsonl --split held_out --sample-size 100 --seed 42 --model qwen2.5:3b --timeout 20 --diagnostics results/raw/diagnostics_real_100.json --output results/raw/eval_real_100.json --progress
PYTHONPATH=. .venv/bin/python -m evaluation.evaluator --mode rules --dataset evaluation/dataset.jsonl --split held_out --seed 42 --output results/raw/eval_heldout_600_rules.json
PYTHONPATH=. .venv/bin/python -m evaluation.evaluator --mode adaptive --real-ollama --dataset evaluation/dataset.jsonl --split held_out --seed 42 --model qwen2.5:3b --timeout 20 --diagnostics results/raw/diagnostics_heldout_600_adaptive.json --output results/raw/eval_heldout_600_adaptive.json --progress
PYTHONPATH=. .venv/bin/python -m evaluation.evaluator --mode all --real-ollama --dataset evaluation/independent_dataset.jsonl --split independent --seed 20261225 --model qwen2.5:3b --timeout 20 --diagnostics results/raw/diagnostics_independent.json --output results/raw/eval_independent.json --progress
```

## k6 Benchmarks

Every k6 script verifies `GET /openapi.json` returns `info.title == "Memory Engine"` and all required routes before generating traffic.

```bash
BASE_URL=http://127.0.0.1:8000 VUS=1 DURATION=15s k6 run benchmarks/smoke.js
BASE_URL=http://127.0.0.1:8000 VUS=5 DURATION=60s k6 run benchmarks/smoke.js
BASE_URL=http://127.0.0.1:8000 VUS=25 DURATION=60s k6 run benchmarks/load.js
BASE_URL=http://127.0.0.1:8000 EXECUTOR=constant-arrival-rate RATE=50 VUS=50 DURATION=60s k6 run benchmarks/load.js
BASE_URL=http://127.0.0.1:8000 VUS=20 DURATION=60s WORKLOAD_PROFILE=mixed EXTRACTION_MODE=rules k6 run benchmarks/mixed_workload.js
BASE_URL=http://127.0.0.1:8000 VUS=10 DURATION=60s WORKLOAD_PROFILE=read_heavy k6 run benchmarks/mixed_workload.js
BASE_URL=http://127.0.0.1:8000 VUS=10 DURATION=60s WORKLOAD_PROFILE=write_heavy k6 run benchmarks/mixed_workload.js
BASE_URL=http://127.0.0.1:8000 VUS=10 DURATION=60s WORKLOAD_PROFILE=hot_user k6 run benchmarks/mixed_workload.js
BASE_URL=http://127.0.0.1:8000 VUS=20 KEY_MODE=same k6 run benchmarks/concurrent_confirm.js
BASE_URL=http://127.0.0.1:8000 VUS=20 KEY_MODE=different k6 run benchmarks/concurrent_confirm.js
BASE_URL=http://127.0.0.1:8000 VUS=20 k6 run benchmarks/concurrent_version_conflict.js
BASE_URL=http://127.0.0.1:8000 MAX_VUS=200 STAGE_DURATION=30s k6 run benchmarks/stress.js
BASE_URL=http://127.0.0.1:8000 BASELINE_VUS=5 SPIKE_VUS=100 SPIKE_DURATION=20s k6 run benchmarks/spike.js
BASE_URL=http://127.0.0.1:8000 VUS=10 DURATION=30m k6 run benchmarks/soak.js
BASE_URL=http://127.0.0.1:8000 START_RATE=20 MAX_RATE=400 k6 run benchmarks/breakpoint.js
```

## Synthetic Scalability Datasets, Monitoring & Reporting

```bash
PYTHONPATH=. .venv/bin/python -m scripts.generate_data --notes 1000 --users 50 --hot-user-ratio 0.25 --seed 42
PYTHONPATH=. .venv/bin/python -m scripts.generate_data --notes 10000 --users 200 --hot-user-ratio 0.25 --seed 42
PYTHONPATH=. .venv/bin/python -m scripts.generate_data --notes 100000 --users 1000 --hot-user-ratio 0.20 --batch-size 2000 --seed 42
PYTHONPATH=. .venv/bin/python -m scripts.generate_data --notes 1000000 --users 10000 --hot-user-ratio 0.10 --batch-size 5000 --seed 42

PYTHONPATH=. .venv/bin/python -m scripts.run_benchmarks --operations 100 --concurrency 20 --hot-user user-hot-0001 --output results/raw/db_bench_10k.json
PYTHONPATH=. .venv/bin/python -m scripts.monitor_resources --interval 2 --samples 15 --database-url postgresql+psycopg://memory_engine:memory_engine@127.0.0.1:5432/memory_engine --output results/raw/resources.json
PYTHONPATH=. .venv/bin/python -m scripts.summarize_benchmarks --results-dir results --output results/summary_report.json
```

## End-to-End API Example

```bash
export USER_HDR="X-User-ID: demo-user"
export BASE="http://127.0.0.1:8000"

NOTE_ID=$(curl -sS -X POST "$BASE/notes" -H "$USER_HDR" -H "Content-Type: application/json" \
  -d '{"content":"I promised Priya the roadmap by 24 December."}' | jq -r '.id')

CAND_ID=$(curl -sS -X POST "$BASE/notes/$NOTE_ID/extract" -H "$USER_HDR" -H "Content-Type: application/json" \
  -d '{"mode":"rules"}' | jq -r '.candidates[0].id')

COMM_ID=$(curl -sS -X POST "$BASE/candidates/$CAND_ID/confirm" -H "$USER_HDR" \
  -H "Idempotency-Key: demo-confirm-1" -H "Content-Type: application/json" \
  -d '{}' | jq -r '.commitment.id')

curl -sS -X POST "$BASE/candidates/$CAND_ID/confirm" -H "$USER_HDR" \
  -H "Idempotency-Key: demo-confirm-1" -H "Content-Type: application/json" -d '{}'

curl -sS "$BASE/brief?date=2026-12-29" -H "$USER_HDR"

CORR_NOTE_ID=$(curl -sS -X POST "$BASE/notes" -H "$USER_HDR" -H "Content-Type: application/json" \
  -d '{"content":"The roadmap deadline has moved to 28 December."}' | jq -r '.id')

curl -sS -X POST "$BASE/commitments/$COMM_ID/corrections" -H "$USER_HDR" \
  -H "If-Match: \"1\"" -H "Content-Type: application/json" \
  -d "{\"source_note_id\":\"$CORR_NOTE_ID\",\"corrected_fields\":[{\"field_name\":\"due_date\",\"value\":\"2026-12-28\",\"span_start\":34,\"span_end\":45}]}"

curl -i -sS -X PATCH "$BASE/commitments/$COMM_ID" -H "$USER_HDR" \
  -H "If-Match: \"1\"" -H "Content-Type: application/json" \
  -d '{"task_status":"completed"}'

curl -sS -X POST "$BASE/notes/$NOTE_ID/revoke" -H "$USER_HDR" -H "Content-Type: application/json" \
  -d '{"reason":"withdrawn"}'

curl -sS "$BASE/brief?date=2026-12-29" -H "$USER_HDR"
curl -sS "$BASE/changes?limit=20" -H "$USER_HDR"
```
