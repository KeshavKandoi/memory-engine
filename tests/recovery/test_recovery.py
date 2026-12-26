import json
import os
from unittest.mock import patch

import httpx
import pytest
from sqlalchemy import func, select

from app.database import get_session_factory
from app.models.entities import ChangeEvent, Commitment, IdempotencyKey, Task
from app.repositories import memory as repo
from tests.conftest import user_headers


def test_rollback_on_task_creation_failure(client) -> None:
    note = client.post(
        "/notes",
        json={"content": "I promised Priya the roadmap by today."},
        headers=user_headers("alice"),
    ).json()
    cand_id = client.post(
        f"/notes/{note['id']}/extract",
        json={"mode": "rules"},
        headers=user_headers("alice"),
    ).json()["candidates"][0]["id"]

    with (
        patch.object(repo, "append_change_event", side_effect=RuntimeError("boom")),
        pytest.raises(RuntimeError),
    ):
        client.post(
            f"/candidates/{cand_id}/confirm",
            json={},
            headers=user_headers("alice", **{"Idempotency-Key": "fail-event"}),
        )

    with get_session_factory()() as session:
        assert session.execute(select(func.count(Commitment.id))).scalar_one() == 0
        assert session.execute(select(func.count(Task.id))).scalar_one() == 0
        assert session.execute(select(func.count(IdempotencyKey.id))).scalar_one() == 0
        events = session.execute(
            select(func.count(ChangeEvent.id)).where(
                ChangeEvent.event_type == "commitment_confirmed"
            )
        ).scalar_one()
        assert events == 0

    retry = client.post(
        f"/candidates/{cand_id}/confirm",
        json={},
        headers=user_headers("alice", **{"Idempotency-Key": "fail-event"}),
    )
    assert retry.status_code == 201


def test_rollback_on_insert_task_failure(client) -> None:
    note = client.post(
        "/notes",
        json={"content": "I promised Priya the roadmap by today."},
        headers=user_headers("alice"),
    ).json()
    cand_id = client.post(
        f"/notes/{note['id']}/extract",
        json={"mode": "rules"},
        headers=user_headers("alice"),
    ).json()["candidates"][0]["id"]

    with (
        patch("app.services.memory_service.Task", side_effect=RuntimeError("task_boom")),
        pytest.raises(RuntimeError),
    ):
        client.post(
            f"/candidates/{cand_id}/confirm",
            json={},
            headers=user_headers("alice", **{"Idempotency-Key": "fail-task"}),
        )

    with get_session_factory()() as session:
        assert session.execute(select(func.count(Commitment.id))).scalar_one() == 0
        assert session.execute(select(func.count(Task.id))).scalar_one() == 0
        assert session.execute(select(func.count(IdempotencyKey.id))).scalar_one() == 0


def test_lost_response_and_application_restart(clean_app_factory) -> None:
    _, client1 = clean_app_factory()
    with client1:
        note = client1.post(
            "/notes",
            json={"content": "I promised Priya the roadmap by today."},
            headers=user_headers("alice"),
        ).json()
        cand_id = client1.post(
            f"/notes/{note['id']}/extract",
            json={"mode": "rules"},
            headers=user_headers("alice"),
        ).json()["candidates"][0]["id"]
        committed = client1.post(
            f"/candidates/{cand_id}/confirm",
            json={},
            headers=user_headers("alice", **{"Idempotency-Key": "lost-resp-key"}),
        )
        assert committed.status_code == 201
        comm_id = committed.json()["commitment"]["id"]
        task_id = committed.json()["task"]["id"]

    from fastapi.testclient import TestClient

    from app.config import Settings
    from app.database import reset_engine
    from app.main import create_app

    cfg = Settings(
        database_url=os.environ.get(
            "TEST_DATABASE_URL",
            "postgresql+psycopg://memory_engine:memory_engine@127.0.0.1:5432/memory_engine",
        ),
        cursor_secret="test-cursor-secret-value",
    )
    reset_engine(cfg)
    restarted = TestClient(create_app(settings=cfg))
    with restarted:
        replayed = restarted.post(
            f"/candidates/{cand_id}/confirm",
            json={},
            headers=user_headers("alice", **{"Idempotency-Key": "lost-resp-key"}),
        )
        assert replayed.status_code == 201
        assert replayed.json()["idempotency_replayed"] is True
        assert replayed.json()["commitment"]["id"] == comm_id
        assert replayed.json()["task"]["id"] == task_id


@pytest.mark.parametrize(
    "scenario,expected_status",
    [
        ("timeout", "timeout"),
        ("unavailable", "unavailable"),
        ("malformed_json", "invalid_response"),
        ("bad_schema", "invalid_response"),
        ("oversized", "oversized"),
    ],
)
def test_local_model_failure_modes_preserve_rule_candidates(
    clean_app_factory,
    scenario: str,
    expected_status: str,
) -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if scenario == "timeout":
            raise httpx.ReadTimeout("timed out")
        if scenario == "unavailable":
            raise httpx.ConnectError("connection refused")
        if scenario == "malformed_json":
            return httpx.Response(200, text="not-json-at-all")
        if scenario == "bad_schema":
            return httpx.Response(200, json={"message": {"content": '{"wrong": []}'}})
        big = "x" * 70000
        return httpx.Response(200, json={"message": {"content": big}})

    _, client = clean_app_factory(
        settings_override={"ollama_enabled": True, "ollama_max_response_bytes": 65536},
        ollama_transport=httpx.MockTransport(handler),
    )
    with client:
        note = client.post(
            "/notes",
            json={
                "content": (
                    "I promised Priya the roadmap by 28 December 2026.\n"
                    "I gave Ram my word that the spec lands soon."
                )
            },
            headers=user_headers("alice"),
        ).json()
        ext = client.post(
            f"/notes/{note['id']}/extract",
            json={"mode": "adaptive"},
            headers=user_headers("alice"),
        )
        assert ext.status_code == 200
        body = ext.json()
        assert calls == 1
        assert body["model_invoked"] is True
        assert body["model_status"] == expected_status
        assert body["fallback_triggered"] is True
        assert "UNCOVERED_CLAUSE" in body["routing_reasons"]
        assert body["surviving_error_count"] == 0
        assert len(body["candidates"]) == 1
        cand = body["candidates"][0]
        assert cand["status"] == "pending"
        assert cand["extraction_method"] == "rules"
        assert cand["fields"]["recipient"]["normalized_value"] == "Priya"
        assert cand["fields"]["item"]["normalized_value"] == "the roadmap"
        assert cand["fields"]["due_date"]["normalized_value"] == "2026-12-28"

        brief = client.get("/brief?date=2026-12-30", headers=user_headers("alice")).json()
        assert brief["items"] == []
        with get_session_factory()() as session:
            assert session.execute(select(func.count(Commitment.id))).scalar_one() == 0
            assert session.execute(select(func.count(Task.id))).scalar_one() == 0


def test_missing_due_date_alone_does_not_trigger_ai_fallback(clean_app_factory) -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"message": {"content": '{"candidates":[]}'}})

    _, client = clean_app_factory(
        settings_override={"ollama_enabled": True},
        ollama_transport=httpx.MockTransport(handler),
    )
    with client:
        note = client.post(
            "/notes",
            json={"content": "I promised Priya the roadmap."},
            headers=user_headers("alice"),
        ).json()
        ext = client.post(
            f"/notes/{note['id']}/extract",
            json={"mode": "adaptive"},
            headers=user_headers("alice"),
        )
        assert ext.status_code == 200
        body = ext.json()
        assert calls == 0
        assert body["model_invoked"] is False
        assert body["model_status"] == "skipped"
        assert body["fallback_triggered"] is False
        assert "MISSING_DUE_DATE" in body["routing_reasons"]
        assert len(body["candidates"]) == 1
        assert body["candidates"][0]["fields"]["recipient"]["normalized_value"] == "Priya"
        assert body["candidates"][0]["fields"]["due_date"]["value_status"] == "unknown"


def test_invalid_model_generated_evidence_is_rejected(clean_app_factory) -> None:
    note_text = "I gave Priya my word about the Q4 roadmap next week."

    def handler(_request: httpx.Request) -> httpx.Response:
        inner = {
            "candidates": [
                {
                    "span_start": 0,
                    "span_end": len(note_text),
                    "promisor": {"value": "Alice", "span_start": 0, "span_end": 1},
                    "recipient": {"value": "Mallory", "span_start": 7, "span_end": 12},
                    "item": {"value": "the Q4 roadmap", "span_start": 27, "span_end": 41},
                    "due_date": {"value": "2026-12-30", "span_start": 0, "span_end": 5},
                }
            ]
        }
        return httpx.Response(200, json={"message": {"content": json.dumps(inner)}})

    _, client = clean_app_factory(
        settings_override={"ollama_enabled": True},
        ollama_transport=httpx.MockTransport(handler),
    )
    with client:
        note = client.post(
            "/notes",
            json={"content": note_text},
            headers=user_headers("alice"),
        ).json()
        ext = client.post(
            f"/notes/{note['id']}/extract",
            json={"mode": "model"},
            headers=user_headers("alice"),
        ).json()
        assert ext["unsupported_fields_dropped"] >= 3
        if ext["candidates"]:
            cand = ext["candidates"][0]
            assert cand["fields"]["recipient"]["value_status"] == "unknown"
            assert cand["fields"]["due_date"]["value_status"] == "unknown"


@pytest.mark.ollama
def test_optional_real_ollama_smoke() -> None:
    from app.config import Settings
    from app.extraction.ollama_client import OllamaExtractorClient

    cfg = Settings(ollama_enabled=True, ollama_model="qwen2.5:3b", ollama_timeout_seconds=30.0)
    ollama = OllamaExtractorClient(cfg)
    result = ollama.extract("I promised Priya the roadmap by 28 December.", "2026-12-20")
    assert result.status == "ok"


def test_rollback_on_correction_and_revocation_failure(client) -> None:
    from tests.conftest import extract_and_confirm

    bundle = extract_and_confirm(
        client,
        "alice",
        "I promised Priya the roadmap by 24 December 2026.",
        "rec-corr-init",
    )
    comm_id = bundle["confirm"]["commitment"]["id"]
    orig_note_id = bundle["note"]["id"]
    corr_text = "Moved to 28 December 2026."
    corr_note = client.post(
        "/notes",
        json={"content": corr_text},
        headers=user_headers("alice"),
    ).json()
    d_start = corr_text.index("28 December 2026")

    before_note = client.get(f"/notes/{orig_note_id}", headers=user_headers("alice")).json()
    before_comm = client.get(f"/commitments/{comm_id}", headers=user_headers("alice")).json()
    before_events = client.get("/changes?limit=100", headers=user_headers("alice")).json()["events"]
    assert before_comm["due_date"] == "2026-12-24"
    assert before_comm["version"] == 1
    assert len(before_comm["revisions"]) == 4
    assert before_note["revoked_at"] is None

    with (
        patch.object(repo, "append_change_event", side_effect=RuntimeError("corr_boom")),
        pytest.raises(RuntimeError),
    ):
        client.post(
            f"/commitments/{comm_id}/corrections",
            json={
                "source_note_id": corr_note["id"],
                "expected_version": 1,
                "corrected_fields": [
                    {
                        "field_name": "due_date",
                        "value": "2026-12-28",
                        "span_start": d_start,
                        "span_end": d_start + len("28 December 2026"),
                    }
                ],
            },
            headers=user_headers("alice"),
        )

    after_corr_note = client.get(f"/notes/{orig_note_id}", headers=user_headers("alice")).json()
    after_corr_comm = client.get(f"/commitments/{comm_id}", headers=user_headers("alice")).json()
    after_corr_events = client.get("/changes?limit=100", headers=user_headers("alice")).json()[
        "events"
    ]
    assert after_corr_comm == before_comm
    assert after_corr_note == before_note
    assert after_corr_events == before_events

    with (
        patch.object(repo, "append_change_event", side_effect=RuntimeError("rev_boom")),
        pytest.raises(RuntimeError),
    ):
        client.post(
            f"/notes/{orig_note_id}/revoke",
            json={"reason": "abort"},
            headers=user_headers("alice"),
        )

    after_rev_note = client.get(f"/notes/{orig_note_id}", headers=user_headers("alice")).json()
    after_rev_comm = client.get(f"/commitments/{comm_id}", headers=user_headers("alice")).json()
    after_rev_events = client.get("/changes?limit=100", headers=user_headers("alice")).json()[
        "events"
    ]
    assert after_rev_note == before_note
    assert after_rev_comm == before_comm
    assert after_rev_events == before_events


def test_empty_model_response_and_connection_pool_recovery(clean_app_factory) -> None:
    def empty_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"message": {"content": ""}})

    _, client = clean_app_factory(
        settings_override={"ollama_enabled": True},
        ollama_transport=httpx.MockTransport(empty_handler),
    )
    with client:
        note = client.post(
            "/notes",
            json={"content": "I gave Priya my word that the spec lands on 28 December."},
            headers=user_headers("alice"),
        ).json()
        ext = client.post(
            f"/notes/{note['id']}/extract",
            json={"mode": "adaptive"},
            headers=user_headers("alice"),
        ).json()
        assert ext["model_status"] == "empty_response"
        assert ext["raw_errors_by_reason"].get("empty_message_content") == 1

        from app.database import get_engine

        get_engine().dispose()
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json() == {"status": "ok", "database": "ok"}


def test_legacy_label_backfill_preserves_generated_titles_and_replay(client) -> None:
    from importlib import import_module

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import text

    migration = import_module("migrations.versions.20261226_restore_task_labels")
    label = 'Q1 "launch" — तैयारी'
    headers = user_headers("alice")
    for key, body in (("custom", {"task_title": label}), ("automatic", {})):
        note = client.post(
            "/notes", json={"content": "I promised Priya the roadmap by today."}, headers=headers
        ).json()
        candidate = client.post(
            f"/notes/{note['id']}/extract", json={"mode": "rules"}, headers=headers
        ).json()["candidates"][0]
        result = client.post(
            f"/candidates/{candidate['id']}/confirm",
            json=body,
            headers=user_headers("alice", **{"Idempotency-Key": key}),
        )
        assert result.status_code == 201

    with get_session_factory()() as session:
        session.execute(text("UPDATE tasks SET title_source = 'generated'"))
        session.execute(
            text(
                "UPDATE idempotency_keys SET response_body = response_body "
                "#- '{task,title_source}' #- '{commitment,task,title_source}'"
            )
        )
        with Operations.context(MigrationContext.configure(session.connection())):
            migration.upgrade()
        tasks = session.scalars(select(Task)).all()
        assert len(tasks) == 2
        for task in tasks:
            assert task.title_source == ("user_label" if task.title == label else "generated")
        response = session.scalar(
            select(IdempotencyKey.response_body).where(IdempotencyKey.idempotency_key == "custom")
        )
        assert response["task"]["title_source"] == "user_label"
        assert response["commitment"]["task"]["title_source"] == "user_label"
