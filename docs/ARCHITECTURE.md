# Architecture and Internals

This document details the database schema, extraction pipeline, locking discipline, and concurrency mechanisms behind Memory Engine.

## Layered Flow

- **API layer** (`app/api/routes.py`, `app/api/dependencies.py`, `app/main.py`): parses `X-User-ID`, `Idempotency-Key`, and `If-Match`, sanitizes `RequestValidationError` payloads to avoid leaking non-serializable exception objects or raw inputs, and delegates to `MemoryService`.
- **Service layer** (`app/services/memory_service.py`): owns transaction boundaries, evidence checks, idempotency replay, optimistic compare-and-swap updates, field-level revisions, revocation cascades, snapshot-coherent reads, and change-feed pagination.
- **Extraction layer** (`app/extraction/`): stateless logic with zero database or task-mutation imports. Model inference executes strictly outside database transactions.
- **Repository layer** (`app/repositories/memory.py`): user-scoped SQLAlchemy 2.0 queries and explicit row-locking helpers.

## Commitment Lifecycle State Machine

States match the PostgreSQL `CHECK` constraints in [app/models/entities.py](../app/models/entities.py).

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

Allowed enum values enforced by `CHECK` constraints:

- `candidates.status`: `pending`, `confirmed`, `ambiguous`, `rejected`, `invalidated`
- `commitments.status`: `confirmed`, `completed`, `unsupported`, `cancelled`
- `commitments.support_status`: `supported`, `revoked_origin`, `missing_required_evidence`
- `commitments.due_date_status`: `known`, `unknown`, `unsupported`
- `tasks.status`: `open`, `completed`, `cancelled`
- `commitment_fields.change_source`: `confirmation`, `correction`, `manual_edit`, `revocation`
- `commitment_fields.value_status`: `supported`, `unknown`, `unsupported`
- `change_events.event_type`: `note_created`, `note_revoked`, `commitment_confirmed`, `commitment_updated`, `commitment_corrected`, `commitment_revoked`

## Database Design and ER Diagram

Schema definitions live in [app/models/entities.py](../app/models/entities.py), initialized by [migrations/versions/20261225_initial.py](../migrations/versions/20261225_initial.py), refined by [migrations/versions/20261226_drop_dup_change_idx.py](../migrations/versions/20261226_drop_dup_change_idx.py), and extended with `tasks.title_source` by [migrations/versions/20261226_task_title_source.py](../migrations/versions/20261226_task_title_source.py). [Legacy label recovery](../migrations/versions/20261226_restore_task_labels.py) checks original confirmation fingerprints to recover caller labels on upgrade. A restored commitment resynchronizes the task deadline with its supported due date.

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
        varchar title_source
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

### Key Constraints and Indexes

- **Composite tenant foreign keys**: `(user_id, id)` unique constraints on `notes`, `candidates`, `commitments`, `commitment_fields`, and `tasks` back composite FKs so cross-user references fail inside PostgreSQL even if application filters were bypassed.
- **Exactly-once guarantees**: `uq_commitments_candidate_id`, `uq_tasks_commitment_id`, `uq_idempotency_user_key (user_id, idempotency_key)`, and `uq_candidates_user_note_fingerprint (user_id, source_note_id, fingerprint)`.
- **Field revision integrity**: `uq_commitment_fields_revision (user_id, commitment_id, field_name, revision_number)` and partial unique index `uq_commitment_fields_current` (`WHERE is_current = TRUE`).
- **Brief and revocation indexes**: `ix_commitments_user_brief (user_id, support_status, status, due_date_value, id)`, `ix_commitments_user_origin_note`, and partial index `ix_commitment_fields_current_note` (`WHERE is_current = TRUE AND source_note_id IS NOT NULL`).
- **Change feed index**: `uq_change_events_user_position (user_id, position)` provides both uniqueness and ordered pagination; duplicate `ix_change_events_user_position` was dropped in migration `20261226_drop_dup_change_idx`.
- **Null/span integrity**: `CHECK` constraints enforce `span_start >= 0 AND span_end > span_start`, positive `version` and `revision_number`, non-empty `notes.content`, and consistent `revoked_at` / `revocation_reason`.

## Extraction Internals

### Modes

| Mode | Behavior |
| --- | --- |
| `rules` | Default (`EXTRACTION_MODE=rules`). Deterministic clause rules only; never invokes Ollama. |
| `adaptive` | Runs rules first; invokes Ollama only when routing emits `UNCOVERED_CLAUSE`, `COMPLEX_LANGUAGE`, or `MULTI_CLAUSE_POSSIBLE_MISS`. Preserves valid rule candidates strictly. |
| `model` | Calls Ollama and validates output; falls back to validated rule candidates if unavailable, failed, empty, or invalid. |
| `model_only` | Evaluation mode returning only validated model candidates without deterministic fallback. |

Missing a due date alone does not trigger model fallback in `adaptive` mode.

### Shared Clause-Level Guards

Both rule extraction ([app/extraction/rules.py](../app/extraction/rules.py)) and model evidence validation ([app/extraction/evidence.py](../app/extraction/evidence.py), [app/extraction/router.py](../app/extraction/router.py)) apply the same non-commitment classifier to candidate spans and enclosing clauses:

- Negated or rejected promises (`did not`, `won't`, `declined`, `rejected`).
- Uncertainty and hypotheticals (`maybe`, `might`, `could`, questions).
- Context-aware conditional clauses (`assuming`, `provided that`, `subject to`, `pending approval`, `in case`, `as long as`, `unless`, `contingent upon`, `depending on`, `if and only if`), evaluated per clause so unconditional promises in the same note survive.
- Reported speech, quoted text/commands, prompt injections, metadata headers, and deadline-only correction updates (`moved to`, `pushed back`).

### Mixed-Clause Example

```text
I promised Priya the roadmap by 24 December 2026. Maybe I can share the draft slides next week if leadership approves.
```

- Clause 1 extracts as `pending` (`promisor="I"`, `recipient="Priya"`, `item="the roadmap"`, `due_date="2026-12-24"`) with exact Unicode offsets.
- Clause 2 contains uncertainty (`Maybe`) and a conditional (`if leadership approves`), so both rules and model validation reject it.

### Local Ollama Adapter and Bounds

[app/extraction/ollama_client.py](../app/extraction/ollama_client.py) enforces:

- Prompt framing treating `<note>` content as untrusted data with JSON schema output (`_OLLAMA_RESPONSE_JSON_SCHEMA`).
- Bounded timeout (`OLLAMA_TIMEOUT_SECONDS=15.0`), concurrency semaphore (`OLLAMA_MAX_CONCURRENCY=2`), response byte cap (`OLLAMA_MAX_RESPONSE_BYTES=65536`), and `OLLAMA_NUM_PREDICT=512` (code default).
- Verbatim `clause_text` anchor verification against `content[span_start:span_end]` before accepting model candidates.
- Categorized error tracking (`raw_errors_by_reason`) and honest `model_status` reporting when Ollama times out, is unavailable, returns empty/oversized/malformed JSON, or violates spans.

### Reconciliation

[app/extraction/reconciler.py](../app/extraction/reconciler.py) deduplicates equivalent candidates by spans and normalized values, preserves distinct commitments even when recipient names match, never merges people solely by name, and protects deterministic rule candidates from being overwritten by weaker conflicting model output (`preserve_rules_strictly=True` in `adaptive`).

## Concurrency and Consistency Mechanisms

### Lock Acquisition Order

Every mutating path acquires locks in a fixed order to eliminate deadlocks and confirmation-vs-revocation races:

1. **Source notes**: `FOR SHARE` (sorted by UUID) during confirmation, `PATCH` evidence edits, and corrections; `FOR UPDATE` on the target note during `revoke_note`.
2. **Candidate / commitment rows**: `FOR UPDATE` (sorted by UUID; `get_affected_commitments_for_note` uses a `UNION` query for origin and current-field matches).
3. **Change-feed cursor**: `allocate_change_position` executes a single atomic `INSERT ... ON CONFLICT (user_id) DO UPDATE SET last_position = last_position + 1 RETURNING last_position` on `user_change_cursors`, holding the row lock until transaction commit.

### Idempotent Confirmation

`POST /candidates/{candidate_id}/confirm` checks `idempotency_keys` under `(user_id, idempotency_key)`, acquires `FOR UPDATE` on the candidate, validates non-revoked source evidence, inserts the commitment, field revisions, open task, candidate update, change event, and idempotency response snapshot in a single PostgreSQL transaction. On `IntegrityError`, a fresh session re-reads `idempotency_keys`: matching `request_fingerprint` replays the stored HTTP `201` with `idempotency_replayed=True`; mismatched payload raises `409 idempotency_key_conflict`; already-confirmed candidate with another key raises `409 candidate_already_confirmed`. Failed transactions roll back completely, leaving no partial commitment, task, or unusable idempotency reservation.

### Optimistic Concurrency Control

`PATCH /commitments/{commitment_id}` and `POST /commitments/{commitment_id}/corrections` require an expected version (`If-Match` and/or `expected_version`), verify it after acquiring `FOR UPDATE`, and execute an atomic `UPDATE commitments ... WHERE user_id = :u AND id = :id AND version = :expected` setting `version = expected + 1`. Missing versions return `428`; stale versions return `412`; mismatched header/body versions return `422`.

### Snapshot-Coherent Reads

`GET /brief`, `GET /commitments/{commitment_id}`, and `GET /notes/{note_id}/candidates` execute inside `SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY` so multi-query hydration (commitments + current fields + tasks + revisions) never sees a torn view under concurrent corrections or revocations.

### Revocation Semantics

- Raw note text is never modified or deleted.
- Pending/ambiguous candidates pointing to the revoked note become `invalidated`.
- Current `commitment_fields` rows citing the revoked note are superseded by a new revision with `change_source='revocation'`, `value_status='unsupported'`, and `NULL` value/span. Superseded values are **never** silently restored.
- Revoking a commitment's `origin_note_id` sets `support_status='revoked_origin'` and `status='unsupported'` even if fields were later corrected from another note.
- Revoking a correction note that supplied the `item` field sets `support_status='missing_required_evidence'` and `status='unsupported'`; revoking only a corrected `due_date` sets `due_date_status='unsupported'` and clears `task.due_date` while keeping the commitment confirmed and supported.

### Change-Feed Cursor

[app/services/cursor.py](../app/services/cursor.py) encodes `(user_id, position)` into an HMAC-authenticated opaque token signed with `CURSOR_SECRET`. Tampered cursors or cursors belonging to another `X-User-ID` return HTTP `400`. Holding the `user_change_cursors` row lock until commit prevents a fast concurrent transaction from committing a higher position before a slower transaction commits a lower one, avoiding permanently skipped events.

## Task Titles and Remaining Limitations

- **Task titles (`tasks.title_source`)**: generated titles (`title_source="generated"`) are recalculated whenever `promisor`, `recipient`, or `item` changes and replaced with `"Follow up on unsupported commitment"` when `support_status != "supported"`. Caller-supplied `task_title` values (`title_source="user_label"`) are customizable labels, never source-evidenced claims, and are never returned by `GET /brief`. Revocation always clears `task.due_date` when a commitment becomes `unsupported`.
- **Unpaginated `GET /brief`**: returns all matching commitments for the user in one response to preserve daily-brief completeness semantics.
- **Model boundaries**: `qwen2.5:3b` still makes occasional item-boundary mismatches (3/20 accepted candidates on `conditional_audit`).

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
evaluation/         Synthetic dataset generators and evaluator CLI
benchmarks/         k6 load, mixed, race, stress, spike, soak, and breakpoint scripts
scripts/            Synthetic seeding, DB benchmarks, resource monitor, report summarizer
tests/              unit, integration, invariants, concurrency, security, recovery, property_based
results/            Committed evaluation and benchmark JSON artifacts
docs/               ARCHITECTURE.md, API.md, BENCHMARKS.md, TESTING.md
.github/workflows/  GitHub Actions CI definition
```
