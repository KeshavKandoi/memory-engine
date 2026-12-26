# Testing Strategy and Reproduction

All database-backed tests run against real PostgreSQL — never SQLite substitutes. Automated tests require no running Ollama instance or internet access once dependencies are installed.

> **Database warning**: Test fixtures truncate tables before running tests. Always point `TEST_DATABASE_URL` at a dedicated disposable test database, never at a development or benchmark database.

## Setup and Commands

```bash
python3 -m venv .venv  # Python 3.12+
.venv/bin/python -m pip install -e '.[dev]'
docker compose exec postgres sh -c 'createdb -U "$POSTGRES_USER" memory_engine_test'
export TEST_DATABASE_URL="postgresql+psycopg://memory_engine:memory_engine@localhost:5432/memory_engine_test"

# Lint and formatting
.venv/bin/ruff check app migrations tests evaluation scripts
.venv/bin/ruff format --check app migrations tests evaluation scripts

# Unit + property-based (no DB required)
.venv/bin/pytest tests/unit tests/property_based

# Full mandatory suite against real PostgreSQL
REQUIRE_POSTGRES=1 TEST_DATABASE_URL="$TEST_DATABASE_URL" \
  .venv/bin/pytest -m "not ollama and not destructive"

# Targeted concurrency suite
TEST_DATABASE_URL="$TEST_DATABASE_URL" .venv/bin/pytest tests/concurrency

# Optional real local Ollama smoke test
.venv/bin/pytest -m ollama
```

## Verified Suite Inventory

Verified against PostgreSQL 16 with Python 3.15: **141 tests** across 94 functions. The mandatory suite passed 140 cases (73 unit, 20 concurrency, 13 recovery, 11 security, 9 invariants, 11 integration, 3 property-based). The optional live Ollama test passed separately. Ruff checked 48 files.

| File | Mandatory Cases | Optional (`ollama`) | Functions |
| --- | ---: | ---: | ---: |
| `tests/unit/test_extraction.py` | 73 | 0 | 34 |
| `tests/concurrency/test_concurrency.py` | 20 | 0 | 16 |
| `tests/recovery/test_recovery.py` | 13 | 1 | 10 |
| `tests/security/test_security.py` | 11 | 0 | 11 |
| `tests/invariants/test_invariants.py` | 9 | 0 | 9 |
| `tests/integration/test_api.py` | 11 | 0 | 11 |
| `tests/property_based/test_properties.py` | 3 | 0 | 3 |
| **Total** | **140** | **1** | **94** |

## Coverage by Category

### Mandatory Invariants (`tests/invariants/test_invariants.py`)

- `test_invariant_1_extraction_never_confirms_or_creates_tasks`
- `test_invariant_2_idempotent_confirm_and_conflict`
- `test_invariant_3_every_brief_claim_has_valid_evidence`
- `test_invariant_4_honest_candidate_unknown_and_task_statuses`
- `test_invariant_5_revoked_claims_disappear_and_correction_does_not_keep_alive`
- `test_invariant_6_correction_supersedes_only_specified_field`
- `test_invariant_7_stale_update_returns_412`
- `test_invariant_8_prompt_injection_cannot_mutate_state`
- `test_invariant_9_cross_user_isolation`

### Concurrency (`tests/concurrency/test_concurrency.py`)

Uses independent PostgreSQL sessions and synchronization barriers / controlled lock interleaving rather than relying solely on sleep timing:

- Same-key and different-key concurrent confirmation (`test_concurrent_confirm_identical_idempotency_key`, `test_concurrent_confirm_different_idempotency_keys`, `test_confirm_same_key_deterministic_lock_interleaving`)
- Conflicting payloads, same key across different candidates, identical key across independent users (`test_concurrent_confirm_conflicting_request_bodies`, `test_concurrent_confirm_same_key_different_candidates`, `test_concurrent_confirm_identical_key_different_users`)
- Stale version races (`test_concurrent_patch_same_version`, `test_concurrent_patch_and_correction`)
- Confirmation/correction vs revocation (`test_concurrent_confirm_and_revoke`, `test_concurrent_correction_and_revoke`)
- Snapshot-coherent brief reads under concurrent correction/revocation (`test_brief_snapshot_consistent_during_concurrent_correction_and_revocation`)
- Duplicate concurrent extraction (`test_duplicate_concurrent_extraction_and_independent_commitments`)
- Delayed transaction vs change-feed ordering (`test_delayed_transaction_never_causes_skipped_change_feed_event`, `test_concurrent_change_feed_writers_and_independent_users`)
- Rollback recovery and post-restart replay (`test_confirm_rollback_leaves_no_idempotency_reservation_and_retry_succeeds`, `test_confirm_idempotency_replay_after_api_restart`)

### Security and Validation (`tests/security/test_security.py`)

- Missing/invalid `X-User-ID` (`test_missing_and_invalid_user_id_header`)
- SQL injection stored verbatim as plain text (`test_sql_injection_payloads_are_stored_as_plain_text`)
- Malformed requests, oversized inputs, bad JSON, Unicode (`test_malformed_requests_and_oversized_inputs`, `test_multilingual_unicode_and_bad_json`, `test_invalid_wire_values`)
- Missing `Idempotency-Key`, invalid `If-Match`, header/body mismatch, tampered cursor, negative/out-of-range spans (`test_missing_idempotency_key_and_invalid_if_match`, `test_invalid_span_evidence_rejected_on_correction`, `test_negative_span_and_version_header_mismatch_and_tampered_cursor`)
- Safe validation error serialization stripping non-serializable `ValueError` objects (`test_custom_validation_errors_serialize_safely_without_mutating_state`, `test_validation_handler_strips_non_serializable_ctx_and_input`, `test_direct_validation_error_with_custom_exception_object`)

### Recovery and Fault Injection (`tests/recovery/test_recovery.py`)

- Rollback on task creation, correction, and revocation failures (`test_rollback_on_task_creation_failure`, `test_rollback_on_insert_task_failure`, `test_rollback_on_correction_and_revocation_failure`)
- Lost HTTP response and restart replay (`test_lost_response_and_application_restart`)
- Mocked local model failures (timeout, unavailable, malformed JSON, schema violation, oversized response, empty response) preserving valid rule candidates (`test_local_model_failure_modes_preserve_rule_candidates`, `test_empty_model_response_and_connection_pool_recovery`)
- Missing due date alone does not trigger fallback (`test_missing_due_date_alone_does_not_trigger_ai_fallback`)
- Invalid model-generated evidence rejected (`test_invalid_model_generated_evidence_is_rejected`)
- Optional live Ollama smoke check (`test_optional_real_ollama_smoke`, marked `@pytest.mark.ollama`)

### Integration and Property-Based

- `tests/integration/test_api.py`: health/OpenAPI, immutable notes, full lifecycle, deterministic brief ordering, idempotent re-extraction, evidence-backed manual edits, controlled-clock yearless rollover and overdue checks.
- `tests/property_based/test_properties.py`: Hypothesis checks for valid Unicode spans, Unicode prefix invariance, and ISO date round-trips.

## Destructive Container Restart Check (Manual Only)

Run **only** against a disposable PostgreSQL container — never against development or benchmark volumes:

```bash
docker run --rm --name me-disposable-pg \
  -e POSTGRES_USER=memory_engine -e POSTGRES_PASSWORD=memory_engine -e POSTGRES_DB=memory_engine \
  -p 55433:5432 postgres:16-alpine

DATABASE_URL=postgresql+psycopg://memory_engine:memory_engine@127.0.0.1:55433/memory_engine \
  .venv/bin/alembic upgrade head

TEST_DATABASE_URL=postgresql+psycopg://memory_engine:memory_engine@127.0.0.1:55433/memory_engine \
  .venv/bin/pytest tests/recovery -m "not ollama"

docker restart me-disposable-pg
```

## CI Workflow

[.github/workflows/ci.yml](../.github/workflows/ci.yml) runs on `push` to `main` and pull requests using `postgres:16-alpine` with `REQUIRE_POSTGRES=1` and `OLLAMA_ENABLED=false`:

1. `ruff check` and `ruff format --check`
2. `alembic upgrade head`
3. `tests/unit`, `tests/property_based`, `tests/integration`, `tests/invariants`, `tests/security`, `tests/concurrency`, and `tests/recovery -m "not ollama and not destructive"`
4. `python -m evaluation.evaluator --help`
5. `docker build -t memory-engine:ci .`
