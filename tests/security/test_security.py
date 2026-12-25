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
        "I promised Priya the roadmap by 24 December.",
        "sec-ev-1",
    )
    comm_id = bundle["confirm"]["commitment"]["id"]
    corr_note = client.post(
        "/notes",
        json={"content": "Moved to 28 December."},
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
                    "span_end": 20,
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
        "I promised Priya the roadmap by 24 December.",
        "sec-adv-1",
    )
    comm_id = bundle["confirm"]["commitment"]["id"]
    corr_note = client.post(
        "/notes",
        json={"content": "Moved to 28 December."},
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
                {"field_name": "due_date", "value": "2026-12-28", "span_start": 9, "span_end": 20}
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
