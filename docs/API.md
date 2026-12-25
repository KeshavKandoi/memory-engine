# API Reference and Walkthrough

Interactive documentation is served directly by FastAPI with no separate frontend:

- Swagger UI: `http://127.0.0.1:8000/docs` (styled via [app/static/swagger.css](../app/static/swagger.css), grouped into `System`, `Notes`, `Candidates`, `Commitments`, and `Memory`, with `docExpansion: "list"` and collapsed models)
- ReDoc: `http://127.0.0.1:8000/redoc`
- OpenAPI JSON: `http://127.0.0.1:8000/openapi.json` (endpoint remains active even though the link badge is hidden in Swagger UI)

## Header Semantics

- **`X-User-ID`** (required on every endpoint except `GET /health`): identifies the caller and scopes every note, candidate, commitment, task, idempotency record, and change-feed cursor. Missing or invalid values return HTTP `400`. **This is a simulated assignment-level caller header, not production authentication or authorization.**
- **`Idempotency-Key`** (required on `POST /candidates/{candidate_id}/confirm`): identical retries return HTTP `201` with `"idempotency_replayed": true` and the original commitment/task IDs. Reusing the same key with a different canonical request payload returns HTTP `409` (`idempotency_key_conflict`).
- **`If-Match`** (required on `PATCH /commitments/{commitment_id}`; accepted alongside body `expected_version` on `POST /commitments/{commitment_id}/corrections`): quoted or unquoted integer version matching the response `ETag` (e.g., `"1"`). Missing returns HTTP `428`; stale returns HTTP `412`; mismatched header and body returns HTTP `422`.

## Evidence Span and Date Policies

- **Character offsets**: zero-based, end-exclusive Unicode character offsets into the verbatim `notes.content` string (`span_start >= 0`, `span_end > span_start`).
- **Relative dates**: resolved from the source note's `reference_date` (note creation date in `APP_TIMEZONE`), never extraction time. Yearless month/day expressions earlier than `reference_date` roll forward to the next calendar year (e.g., `"24 December"` on `2026-12-25` resolves to `2027-12-24`). Ambiguous slash dates such as `03/04/2027` stay `ambiguous`.
- **Manual factual edits**: `PATCH /commitments/{commitment_id}` accepts `field_updates` only when backed by valid owned, non-revoked source spans; unsupported factual claims cannot enter `GET /brief`.
- **Brief defaults**: `GET /brief` returns confirmed, supported commitments ordered by `due_date ASC NULLS LAST, id ASC`, including overdue and undated commitments by default (`include_overdue=true`).
- **Error envelope**: domain and validation errors return `{"code": "...", "message": "...", "details": {...}}`. Non-serializable Python exceptions inside Pydantic validation errors are stripped before serialization.

## Executable End-to-End Walkthrough

Requires a running API at `http://127.0.0.1:8000` and `jq`. Explicit years keep dates and offsets deterministic regardless of today's date (`"The roadmap deadline has moved to 28 December 2026."[34:50] == "28 December 2026"`).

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

# 4. Retry exact same confirmation (HTTP 201, idempotency_replayed=true, identical IDs)
curl -sS -X POST "$BASE/candidates/$CAND_ID/confirm" \
  -H "$USER_HDR" -H "Idempotency-Key: demo-confirm-1" -H "Content-Type: application/json" \
  -d '{}'

# 5. Inspect commitment, ETag ("1"), and field provenance
curl -i -sS "$BASE/commitments/$COMM_ID" -H "$USER_HDR"

# 6. Apply a field-level correction from a new note (updates due_date only; version -> 2)
CORR_NOTE_ID=$(curl -sS -X POST "$BASE/notes" \
  -H "$USER_HDR" -H "Content-Type: application/json" \
  -d '{"content":"The roadmap deadline has moved to 28 December 2026."}' | jq -r '.id')

curl -sS -X POST "$BASE/commitments/$COMM_ID/corrections" \
  -H "$USER_HDR" -H 'If-Match: "1"' -H "Content-Type: application/json" \
  -d "{\"source_note_id\":\"$CORR_NOTE_ID\",\"corrected_fields\":[{\"field_name\":\"due_date\",\"value\":\"2026-12-28\",\"span_start\":34,\"span_end\":50}]}"

# Optional: stale If-Match "1" returns HTTP 412 without modifying state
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

## Example Request and Response Payloads

Shapes match [app/schemas/api.py](../app/schemas/api.py).

### `POST /notes` (`201`)

Request:

```json
{"content": "I promised Priya the roadmap by 24 December 2026."}
```

Response:

```json
{
  "id": "8f1c9a2e-4d5b-4e6f-9a1b-2c3d4e5f6a70",
  "content": "I promised Priya the roadmap by 24 December 2026.",
  "created_at": "2026-12-20T09:15:00Z",
  "reference_date": "2026-12-20",
  "revoked_at": null,
  "revocation_reason": null
}
```

### `POST /notes/{note_id}/extract` (`200`)

Request (optional; omit or pass `mode`):

```json
{"mode": "rules"}
```

Response includes extraction diagnostics (`model_status`, `fallback_triggered`, `routing_reasons`, `raw_model_error_count`, `surviving_error_count`, `unsupported_fields_dropped`, `rule_latency_ms`, `model_latency_ms`, `model_invoked`, `rejected_model_candidates`, `accepted_model_candidates`, `raw_errors_by_reason`) and `candidates[]`, each with `id`, `status`, `extraction_method`, `span_start`, `span_end`, and per-field entries under `fields`.

### `POST /candidates/{candidate_id}/confirm` (`201`)

Request (optional `task_title` — customizable label tagged `title_source: "user_label"`, blank values rejected with `422`):

```json
{"task_title": "Send roadmap to Priya"}
```

Response returns `commitment` (with `version: 1`, `status: "confirmed"`, `support_status: "supported"`, `current_fields`), `task` (`status: "open"`), and `idempotency_replayed` (`false` on first commit, `true` on replay). Sets `ETag: "1"`.

### `PATCH /commitments/{commitment_id}` (`200`)

Request (requires `If-Match`; supply at least one of `status`, `task_status`, or `field_updates`):

```json
{
  "task_status": "completed",
  "status": "completed"
}
```

Each item in optional `field_updates` requires `field_name`, `value`, `source_note_id`, `span_start`, and `span_end`.

### `POST /commitments/{commitment_id}/corrections` (`200`)

Request (`If-Match` and/or `expected_version`):

```json
{
  "source_note_id": "9b4e2f10-3c5d-4a7b-8e9f-0a1b2c3d4e5f",
  "expected_version": 1,
  "corrected_fields": [
    {
      "field_name": "due_date",
      "value": "2026-12-28",
      "span_start": 34,
      "span_end": 50
    }
  ]
}
```

### `POST /notes/{note_id}/revoke` (`200`)

Request:

```json
{"reason": "Source meeting note retracted"}
```

Response returns `note_id`, `revoked_at`, `revocation_reason`, `affected_commitment_ids`, and `invalidated_candidate_ids`.

### `GET /brief` (`200`)

Response:

```json
{
  "brief_date": "2026-12-24",
  "timezone": "UTC",
  "include_overdue": true,
  "items": [
    {
      "commitment_id": "3a7e1b40-92c1-4f88-8b2d-5e6f7a8b9c01",
      "version": 1,
      "status": "confirmed",
      "origin_note_id": "8f1c9a2e-4d5b-4e6f-9a1b-2c3d4e5f6a70",
      "origin_span_start": 0,
      "origin_span_end": 49,
      "promisor": {"value": "I", "status": "supported", "source_note_id": "8f1c9a2e-4d5b-4e6f-9a1b-2c3d4e5f6a70", "span_start": 0, "span_end": 1, "change_source": "confirmation"},
      "recipient": {"value": "Priya", "status": "supported", "source_note_id": "8f1c9a2e-4d5b-4e6f-9a1b-2c3d4e5f6a70", "span_start": 11, "span_end": 16, "change_source": "confirmation"},
      "item": {"value": "the roadmap", "status": "supported", "source_note_id": "8f1c9a2e-4d5b-4e6f-9a1b-2c3d4e5f6a70", "span_start": 17, "span_end": 28, "change_source": "confirmation"},
      "due_date": {"value": "2026-12-24", "status": "supported", "source_note_id": "8f1c9a2e-4d5b-4e6f-9a1b-2c3d4e5f6a70", "span_start": 32, "span_end": 48, "change_source": "confirmation"},
      "is_overdue": false,
      "task_id": "6d8c2a11-4b5e-4c7d-9e0f-2a3b4c5d6e7f",
      "task_status": "open"
    }
  ]
}
```

### `GET /changes` (`200`)

Response returns `events[]` (`id`, `position`, `event_type`, `entity_type`, `entity_id`, `entity_version`, `payload`, `created_at`), `next_cursor`, and `has_more`. Pass `?after=<next_cursor>&limit=1..500` for subsequent pages.
