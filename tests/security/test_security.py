from fastapi.testclient import TestClient

from tests.conftest import extract_and_confirm, user_headers


def test_missing_and_invalid_user_id_header(client: TestClient) -> None:
    assert client.get("/brief").status_code == 400
    assert client.post("/notes", json={"content": "hello"}).status_code == 400
    assert (
        client.get("/brief", headers={"X-User-ID": "bad user; DROP TABLE notes;"}).status_code
        == 400
    )
    assert client.get("/brief", headers={"X-User-ID": "a" * 200}).status_code == 400


def test_sql_injection_payloads_are_stored_as_plain_text(client: TestClient) -> None:
    sqli = "I promised Priya '; DROP TABLE commitments; -- by today."
    resp = client.post("/notes", json={"content": sqli}, headers=user_headers("alice"))
    assert resp.status_code == 201
    note = resp.json()
    assert note["content"] == sqli

    health = client.get("/health")
    assert health.status_code == 200


def test_malformed_requests_and_oversized_inputs(client: TestClient) -> None:
    assert (
        client.post("/notes", json={"content": ""}, headers=user_headers("alice")).status_code
        == 422
    )
    assert (
        client.post(
            "/notes",
            json={"content": "a" * 25000},
            headers=user_headers("alice"),
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/notes",
            json={"content": "hello", "extra": True},
            headers=user_headers("alice"),
        ).status_code
        == 422
    )
    assert client.get("/notes/not-a-uuid", headers=user_headers("alice")).status_code == 422
    assert (
        client.get("/changes?after=invalid-cursor", headers=user_headers("alice")).status_code
        == 400
    )
    assert client.get("/changes?limit=10000", headers=user_headers("alice")).status_code == 422


def test_missing_idempotency_key_and_invalid_if_match(client: TestClient) -> None:
    note = client.post(
        "/notes",
        json={"content": "I promised Priya the roadmap by today."},
        headers=user_headers("alice"),
    ).json()
    cand = client.post(
        f"/notes/{note['id']}/extract",
        json={"mode": "rules"},
        headers=user_headers("alice"),
    ).json()["candidates"][0]

    assert (
        client.post(
            f"/candidates/{cand['id']}/confirm",
            json={},
            headers=user_headers("alice"),
        ).status_code
        == 400
    )

    bundle = extract_and_confirm(client, "alice", "I promised Ram the deck by today.", "sec-ok")
    comm_id = bundle["confirm"]["commitment"]["id"]
    bad_if_match = client.patch(
        f"/commitments/{comm_id}",
        json={"task_status": "completed"},
        headers=user_headers("alice", **{"If-Match": "not-a-version"}),
    )
    assert bad_if_match.status_code == 400


def test_invalid_span_evidence_rejected_on_correction(client: TestClient) -> None:
    bundle = extract_and_confirm(
        client,
        "alice",
        "I promised Priya the roadmap by 24 December 2026.",
        "sec-ev-1",
    )
    comm_id = bundle["confirm"]["commitment"]["id"]
    corr_note = client.post(
        "/notes",
        json={"content": "Moved to 28 December 2026."},
        headers=user_headers("alice"),
    ).json()

    resp = client.post(
        f"/commitments/{comm_id}/corrections",
        json={
            "source_note_id": corr_note["id"],
            "expected_version": 1,
            "corrected_fields": [
                {
                    "field_name": "due_date",
                    "value": "2026-12-28",
                    "span_start": 0,
                    "span_end": 999,
                }
            ],
        },
        headers=user_headers("alice"),
    )
    assert resp.status_code == 422

    mismatch = client.post(
        f"/commitments/{comm_id}/corrections",
        json={
            "source_note_id": corr_note["id"],
            "expected_version": 1,
            "corrected_fields": [
                {
                    "field_name": "due_date",
                    "value": "2027-01-15",
                    "span_start": 9,
                    "span_end": 25,
                }
            ],
        },
        headers=user_headers("alice"),
    )
    assert mismatch.status_code == 422


def test_negative_span_and_version_header_mismatch_and_tampered_cursor(client: TestClient) -> None:
    bundle = extract_and_confirm(
        client,
        "alice",
        "I promised Priya the roadmap by 24 December 2026.",
        "sec-adv-1",
    )
    comm_id = bundle["confirm"]["commitment"]["id"]
    corr_note = client.post(
        "/notes",
        json={"content": "Moved to 28 December 2026."},
        headers=user_headers("alice"),
    ).json()

    neg_span = client.post(
        f"/commitments/{comm_id}/corrections",
        json={
            "source_note_id": corr_note["id"],
            "expected_version": 1,
            "corrected_fields": [
                {"field_name": "due_date", "value": "2026-12-28", "span_start": -1, "span_end": 5}
            ],
        },
        headers=user_headers("alice"),
    )
    assert neg_span.status_code == 422

    inverted_span = client.post(
        f"/commitments/{comm_id}/corrections",
        json={
            "source_note_id": corr_note["id"],
            "expected_version": 1,
            "corrected_fields": [
                {"field_name": "due_date", "value": "2026-12-28", "span_start": 10, "span_end": 5}
            ],
        },
        headers=user_headers("alice"),
    )
    assert inverted_span.status_code == 422

    mismatch_ver = client.post(
        f"/commitments/{comm_id}/corrections",
        json={
            "source_note_id": corr_note["id"],
            "expected_version": 1,
            "corrected_fields": [
                {"field_name": "due_date", "value": "2026-12-28", "span_start": 9, "span_end": 25}
            ],
        },
        headers=user_headers("alice", **{"If-Match": '"2"'}),
    )
    assert mismatch_ver.status_code == 422

    assert (
        client.get(
            "/changes?after=eyJwIjoxLCJzIjoiYmFkIn0", headers=user_headers("alice")
        ).status_code
        == 400
    )
    assert (
        client.post(
            f"/candidates/{bundle['candidate']['id']}/confirm",
            json={},
            headers=user_headers("alice", **{"Idempotency-Key": "x" * 300}),
        ).status_code
        == 400
    )


def test_multilingual_unicode_and_bad_json(client: TestClient) -> None:
    content = "日本語メモ 🚀\nI promised Priya the naïve résumé by 28 December."
    created = client.post("/notes", json={"content": content}, headers=user_headers("alice"))
    assert created.status_code == 201
    assert created.json()["content"] == content

    bad_json = client.post(
        "/notes",
        content=b"{not valid json",
        headers={**user_headers("alice"), "Content-Type": "application/json"},
    )
    assert bad_json.status_code == 422


def test_custom_validation_errors_serialize_safely_without_mutating_state(
    client: TestClient,
) -> None:
    bundle = extract_and_confirm(
        client,
        "alice",
        "I promised Priya the roadmap by 24 December 2026.",
        "sec-val-state-1",
    )
    comm_id = bundle["confirm"]["commitment"]["id"]
    corr_note = client.post(
        "/notes",
        json={"content": "Moved to 28 December 2026."},
        headers=user_headers("alice"),
    ).json()

    before_comm = client.get(f"/commitments/{comm_id}", headers=user_headers("alice")).json()
    before_events = client.get("/changes?limit=100", headers=user_headers("alice")).json()["events"]

    responses = [
        client.post(
            f"/commitments/{comm_id}/corrections",
            json={
                "source_note_id": corr_note["id"],
                "expected_version": 1,
                "corrected_fields": [
                    {
                        "field_name": "due_date",
                        "value": "2026-12-28",
                        "span_start": 12,
                        "span_end": 5,
                    }
                ],
            },
            headers=user_headers("alice"),
        ),
        client.post(
            f"/commitments/{comm_id}/corrections",
            json={
                "source_note_id": corr_note["id"],
                "expected_version": 1,
                "corrected_fields": [
                    {
                        "field_name": "due_date",
                        "value": "2026-12-28",
                        "span_start": 9,
                        "span_end": 25,
                    },
                    {
                        "field_name": "due_date",
                        "value": "2026-12-29",
                        "span_start": 9,
                        "span_end": 25,
                    },
                ],
            },
            headers=user_headers("alice"),
        ),
        client.patch(
            f"/commitments/{comm_id}",
            json={},
            headers=user_headers("alice", **{"If-Match": '"1"'}),
        ),
        client.patch(
            f"/commitments/{comm_id}",
            json={
                "field_updates": [
                    {
                        "field_name": "item",
                        "value": "sensitive-marker-value",
                        "source_note_id": corr_note["id"],
                        "span_start": 8,
                        "span_end": 8,
                    }
                ]
            },
            headers=user_headers("alice", **{"If-Match": '"1"'}),
        ),
        client.patch(
            f"/commitments/{comm_id}",
            json={
                "field_updates": [
                    {
                        "field_name": "item",
                        "value": "Moved",
                        "source_note_id": corr_note["id"],
                        "span_start": 0,
                        "span_end": 5,
                    },
                    {
                        "field_name": "item",
                        "value": "December",
                        "source_note_id": corr_note["id"],
                        "span_start": 12,
                        "span_end": 20,
                    },
                ]
            },
            headers=user_headers("alice", **{"If-Match": '"1"'}),
        ),
    ]

    for resp in responses:
        assert resp.status_code == 422
        body = resp.json()
        assert body["code"] == "request_validation_error"
        assert body["message"] == "Request payload or parameters failed validation"
        errors = body["details"]["errors"]
        assert isinstance(errors, list) and errors
        for err in errors:
            assert set(err.keys()).issubset({"type", "loc", "msg", "ctx"})
            assert "input" not in err
            if "ctx" in err:
                assert "error" not in err["ctx"]
        assert "sensitive-marker-value" not in resp.text

    after_comm = client.get(f"/commitments/{comm_id}", headers=user_headers("alice")).json()
    after_events = client.get("/changes?limit=100", headers=user_headers("alice")).json()["events"]
    assert after_comm["version"] == before_comm["version"]
    assert after_comm["due_date"] == before_comm["due_date"]
    assert after_comm["item"] == before_comm["item"]
    assert after_comm["revisions"] == before_comm["revisions"]
    assert after_comm["task"] == before_comm["task"]
    assert len(after_events) == len(before_events)


def test_validation_handler_strips_non_serializable_ctx_and_input(client: TestClient) -> None:
    resp = client.post(
        "/notes",
        content=b'{"content":"secret-note-payload","extra":123}',
        headers={**user_headers("alice"), "Content-Type": "application/json"},
    )
    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == "request_validation_error"
    assert "secret-note-payload" not in resp.text
    for err in body["details"]["errors"]:
        assert "input" not in err
        assert "ctx" not in err or "error" not in err["ctx"]


def test_direct_validation_error_with_custom_exception_object() -> None:
    from app.main import _sanitize_validation_errors

    sanitized = _sanitize_validation_errors(
        [
            {
                "type": "value_error",
                "loc": ("body", "corrected_fields", 0),
                "msg": "Value error, span_end must be greater than span_start",
                "input": {"secret": "do-not-expose"},
                "ctx": {
                    "error": ValueError("internal stack detail"),
                    "limit_value": 1,
                    "nested": {"bad": object()},
                },
            }
        ]
    )
    assert sanitized == [
        {
            "type": "value_error",
            "loc": ["body", "corrected_fields", 0],
            "msg": "Value error, span_end must be greater than span_start",
            "ctx": {"limit_value": 1},
        }
    ]


def test_invalid_wire_values(client: TestClient) -> None:
    import base64

    headers = user_headers("audit")
    cursor = base64.urlsafe_b64encode('{"p":1,"s":"é"}'.encode()).decode()
    assert client.get("/changes", params={"after": cursor}, headers=headers).status_code == 400
    for version in ['"1', '1"', "9" * 5000]:
        response = client.patch(
            "/commitments/00000000-0000-0000-0000-000000000001",
            headers={**headers, "If-Match": version},
            json={"status": "cancelled"},
        )
        assert response.status_code == 400
    assert client.post("/notes", json={"content": "x\x00y"}, headers=headers).status_code == 422
