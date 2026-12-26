from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch

from fastapi.testclient import TestClient

from tests.conftest import extract_and_confirm, user_headers


def test_health_and_openapi_docs(client: TestClient) -> None:
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok", "database": "ok"}

    docs_html = client.get("/docs")
    assert docs_html.status_code == 200
    assert '"docExpansion": "list"' in docs_html.text
    assert '"defaultModelsExpandDepth": -1' in docs_html.text
    assert 'href="/static/swagger.css"' in docs_html.text
    css_res = client.get("/static/swagger.css")
    assert css_res.status_code == 200
    assert "text/css" in css_res.headers["content-type"]
    assert "#f8fafc" in css_res.text
    assert "#e7edf5" in css_res.text
    assert "#61affe" in css_res.text
    assert "#49cc90" in css_res.text
    assert "#50e3c2" in css_res.text
    assert "#fca130" in css_res.text
    assert "#f93e3e" in css_res.text
    assert "#000000" in css_res.text
    assert client.get("/redoc").status_code == 200
    spec = client.get("/openapi.json")
    assert spec.status_code == 200
    openapi = spec.json()
    assert [t["name"] for t in openapi["tags"]] == [
        "System",
        "Notes",
        "Candidates",
        "Commitments",
        "Memory",
    ]
    assert "**Quick Start**" in openapi["info"]["description"]
    assert "simulated identity" in openapi["info"]["description"]
    assert "POST /notes" not in openapi["info"]["description"]
    paths = openapi["paths"]
    for required in (
        "/health",
        "/notes",
        "/notes/{note_id}",
        "/notes/{note_id}/extract",
        "/notes/{note_id}/candidates",
        "/candidates/{candidate_id}",
        "/candidates/{candidate_id}/confirm",
        "/commitments/{commitment_id}",
        "/commitments/{commitment_id}/corrections",
        "/notes/{note_id}/revoke",
        "/brief",
        "/changes",
    ):
        assert required in paths

    assert set(paths["/health"]["get"]["responses"].keys()) == {"200", "503"}
    assert set(paths["/notes"]["post"]["responses"].keys()) == {"201", "400", "422"}
    assert set(paths["/brief"]["get"]["responses"].keys()) == {"200", "400", "422"}
    assert set(paths["/changes"]["get"]["responses"].keys()) == {"200", "400", "422"}
    assert set(paths["/notes/{note_id}/extract"]["post"]["responses"].keys()) == {
        "200",
        "400",
        "404",
        "409",
        "422",
    }
    assert set(paths["/commitments/{commitment_id}"]["patch"]["responses"].keys()) == {
        "200",
        "400",
        "404",
        "409",
        "412",
        "422",
        "428",
    }
    confirm_headers = {
        p["name"]
        for p in paths["/candidates/{candidate_id}/confirm"]["post"]["parameters"]
        if p["in"] == "header"
    }
    assert {"X-User-ID", "Idempotency-Key"}.issubset(confirm_headers)
    patch_headers = {
        p["name"]
        for p in paths["/commitments/{commitment_id}"]["patch"]["parameters"]
        if p["in"] == "header"
    }
    assert {"X-User-ID", "If-Match"}.issubset(patch_headers)


def test_immutable_raw_note_preservation(client: TestClient) -> None:
    raw = "  I promised Priya the roadmap by 24 December.  \n\n\tSecond line 🌍  "
    created = client.post("/notes", json={"content": raw}, headers=user_headers("alice"))
    assert created.status_code == 201
    note = created.json()
    assert note["content"] == raw

    fetched = client.get(f"/notes/{note['id']}", headers=user_headers("alice"))
    assert fetched.status_code == 200
    assert fetched.json()["content"] == raw


def test_full_memory_lifecycle(client: TestClient) -> None:
    note_text = "I promised Priya the roadmap by 24 December 2026."
    note = client.post("/notes", json={"content": note_text}, headers=user_headers("alice")).json()

    ext = client.post(
        f"/notes/{note['id']}/extract",
        json={"mode": "rules"},
        headers=user_headers("alice"),
    ).json()
    assert len(ext["candidates"]) == 1
    cand_id = ext["candidates"][0]["id"]

    listed = client.get(
        f"/notes/{note['id']}/candidates",
        headers=user_headers("alice"),
    ).json()
    assert len(listed) == 1
    assert listed[0]["id"] == cand_id

    single = client.get(f"/candidates/{cand_id}", headers=user_headers("alice")).json()
    assert single["status"] == "pending"

    confirm = client.post(
        f"/candidates/{cand_id}/confirm",
        json={},
        headers=user_headers("alice", **{"Idempotency-Key": "lifecycle-1"}),
    )
    assert confirm.status_code == 201
    assert confirm.headers["etag"] == '"1"'
    comm_id = confirm.json()["commitment"]["id"]

    replay = client.post(
        f"/candidates/{cand_id}/confirm",
        json={},
        headers=user_headers("alice", **{"Idempotency-Key": "lifecycle-1"}),
    )
    assert replay.status_code == 201
    assert replay.json()["idempotency_replayed"] is True

    corr_text = "The roadmap deadline has moved to 28 December 2026."
    corr_note = client.post(
        "/notes",
        json={"content": corr_text},
        headers=user_headers("alice"),
    ).json()
    d_start = corr_text.index("28 December 2026")
    corr = client.post(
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
        headers=user_headers("alice", **{"If-Match": '"1"'}),
    )
    assert corr.status_code == 200
    assert corr.headers["etag"] == '"2"'
    assert corr.json()["due_date"] == "2026-12-28"
    assert len(corr.json()["revisions"]) == 5

    patch_ev_note = client.post(
        "/notes",
        json={"content": "Deliverable is the Q1 roadmap deck."},
        headers=user_headers("alice"),
    ).json()
    item_text = "the Q1 roadmap deck"
    i_start = patch_ev_note["content"].index(item_text)
    patched = client.patch(
        f"/commitments/{comm_id}",
        json={
            "field_updates": [
                {
                    "field_name": "item",
                    "value": item_text,
                    "source_note_id": patch_ev_note["id"],
                    "span_start": i_start,
                    "span_end": i_start + len(item_text),
                }
            ]
        },
        headers=user_headers("alice", **{"If-Match": '"2"'}),
    )
    assert patched.status_code == 200
    assert patched.json()["version"] == 3
    assert patched.json()["item"] == item_text

    brief = client.get("/brief?date=2026-12-29", headers=user_headers("alice")).json()
    assert len(brief["items"]) == 1
    assert brief["items"][0]["is_overdue"] is True
    assert brief["items"][0]["item"]["value"] == item_text
    assert brief["items"][0]["due_date"]["value"] == "2026-12-28"

    brief_no_overdue = client.get(
        "/brief?date=2026-12-29&include_overdue=false",
        headers=user_headers("alice"),
    ).json()
    assert brief_no_overdue["items"] == []

    rev = client.post(
        f"/notes/{note['id']}/revoke",
        json={"reason": "withdrawn"},
        headers=user_headers("alice"),
    )
    assert rev.status_code == 200
    assert client.get("/brief?date=2026-12-29", headers=user_headers("alice")).json()["items"] == []

    rev_repeat = client.post(
        f"/notes/{note['id']}/revoke",
        json={"reason": "withdrawn"},
        headers=user_headers("alice"),
    )
    assert rev_repeat.status_code == 200
    assert rev_repeat.json()["affected_commitment_ids"] == []

    feed_page_1 = client.get("/changes?limit=3", headers=user_headers("alice")).json()
    assert len(feed_page_1["events"]) == 3
    assert feed_page_1["has_more"] is True
    feed_page_2 = client.get(
        f"/changes?after={feed_page_1['next_cursor']}&limit=20",
        headers=user_headers("alice"),
    ).json()
    all_events = feed_page_1["events"] + feed_page_2["events"]
    positions = [e["position"] for e in all_events]
    assert positions == sorted(set(positions))
    assert [e["event_type"] for e in all_events] == [
        "note_created",
        "commitment_confirmed",
        "note_created",
        "commitment_corrected",
        "note_created",
        "commitment_updated",
        "note_revoked",
        "commitment_revoked",
    ]


def test_brief_ordering_is_deterministic(client: TestClient) -> None:
    today = datetime.now(UTC).date()
    tomorrow = today + timedelta(days=1)
    extract_and_confirm(client, "alice", "I promised Priya the later item by tomorrow.", "ord-1")
    extract_and_confirm(client, "alice", "I promised Ram the urgent item by today.", "ord-2")
    extract_and_confirm(client, "alice", "I promised Sam the undated item.", "ord-3")

    brief = client.get(
        f"/brief?date={tomorrow.isoformat()}",
        headers=user_headers("alice"),
    ).json()
    items = brief["items"]
    assert len(items) == 3
    assert items[0]["item"]["value"] == "the urgent item"
    assert items[1]["item"]["value"] == "the later item"
    assert items[2]["item"]["value"] == "the undated item"
    assert items[2]["due_date"]["status"] == "unknown"


def test_extract_re_run_is_idempotent_for_candidates(client: TestClient) -> None:
    note = client.post(
        "/notes",
        json={"content": "I promised Priya the roadmap by 24 December 2026."},
        headers=user_headers("alice"),
    ).json()
    first = client.post(
        f"/notes/{note['id']}/extract",
        json={"mode": "rules"},
        headers=user_headers("alice"),
    ).json()
    second = client.post(
        f"/notes/{note['id']}/extract",
        json={"mode": "rules"},
        headers=user_headers("alice"),
    ).json()
    assert len(first["candidates"]) == 1
    assert len(second["candidates"]) == 1
    assert first["candidates"][0]["id"] == second["candidates"][0]["id"]


def test_patch_manual_edit_requires_evidence_and_matching_version(client: TestClient) -> None:
    bundle = extract_and_confirm(client, "alice", "I promised Priya the roadmap by today.", "pe-1")
    comm_id = bundle["confirm"]["commitment"]["id"]
    note_id = bundle["note"]["id"]

    bad_ev = client.patch(
        f"/commitments/{comm_id}",
        json={
            "field_updates": [
                {
                    "field_name": "recipient",
                    "value": "InventedPerson",
                    "source_note_id": note_id,
                    "span_start": 11,
                    "span_end": 16,
                }
            ]
        },
        headers=user_headers("alice", **{"If-Match": '"1"'}),
    )
    assert bad_ev.status_code == 422

    still_v1 = client.get(f"/commitments/{comm_id}", headers=user_headers("alice")).json()
    assert still_v1["version"] == 1
    assert still_v1["recipient"] == "Priya"


def test_yearless_rollover_and_overdue_with_controlled_note_clock(client: TestClient) -> None:
    with patch(
        "app.repositories.memory.utc_now",
        return_value=datetime(2026, 12, 24, 12, 0, tzinfo=UTC),
    ):
        before = extract_and_confirm(
            client,
            "user-before",
            "I promised Priya the roadmap by 24 December.",
            "roll-before",
        )
        assert before["confirm"]["commitment"]["due_date"] == "2026-12-24"

    with patch(
        "app.repositories.memory.utc_now",
        return_value=datetime(2026, 12, 25, 12, 0, tzinfo=UTC),
    ):
        mid_roll = extract_and_confirm(
            client,
            "user-mid",
            "I promised Priya the roadmap by 24 December.",
            "roll-mid-past",
        )
        mid_same_year = extract_and_confirm(
            client,
            "user-mid",
            "I promised Ram the budget by 28 December.",
            "roll-mid-upcoming",
        )
        assert mid_roll["confirm"]["commitment"]["due_date"] == "2027-12-24"
        assert mid_same_year["confirm"]["commitment"]["due_date"] == "2026-12-28"

    with patch(
        "app.repositories.memory.utc_now",
        return_value=datetime(2026, 12, 29, 12, 0, tzinfo=UTC),
    ):
        after_roll = extract_and_confirm(
            client,
            "user-after",
            "I promised Priya the roadmap by 28 December.",
            "roll-after",
        )
        after_explicit = extract_and_confirm(
            client,
            "user-after",
            "I promised Ram the budget by 28 December 2026.",
            "roll-after-explicit",
        )
        assert after_roll["confirm"]["commitment"]["due_date"] == "2027-12-28"
        assert after_explicit["confirm"]["commitment"]["due_date"] == "2026-12-28"

        brief_with_overdue = client.get(
            "/brief?date=2026-12-29",
            headers=user_headers("user-after"),
        ).json()
        assert len(brief_with_overdue["items"]) == 1
        assert brief_with_overdue["items"][0]["due_date"]["value"] == "2026-12-28"
        assert brief_with_overdue["items"][0]["is_overdue"] is True

        brief_without_overdue = client.get(
            "/brief?date=2026-12-29&include_overdue=false",
            headers=user_headers("user-after"),
        ).json()
        assert brief_without_overdue["items"] == []

    with patch(
        "app.repositories.memory.utc_now",
        return_value=datetime(2026, 12, 31, 23, 30, tzinfo=UTC),
    ):
        nye = extract_and_confirm(
            client,
            "user-nye",
            "I committed to sending the proposal tomorrow.",
            "roll-nye",
        )
        assert nye["confirm"]["commitment"]["due_date"] == "2027-01-01"
        assert nye["note"]["reference_date"] == "2026-12-31"
        brief_jan1 = client.get(
            f"/brief?date={date(2027, 1, 1).isoformat()}",
            headers=user_headers("user-nye"),
        ).json()
        assert len(brief_jan1["items"]) == 1
        assert brief_jan1["items"][0]["is_overdue"] is False


def test_generated_task_title_syncs_on_correction_edit_and_revocation(client: TestClient) -> None:
    bundle = extract_and_confirm(
        client,
        "alice",
        "I promised Priya the roadmap by 24 December 2026.",
        "task-sync-1",
    )
    comm_id = bundle["confirm"]["commitment"]["id"]
    orig_note_id = bundle["note"]["id"]
    assert bundle["confirm"]["task"]["title_source"] == "generated"
    assert bundle["confirm"]["task"]["title"] == "the roadmap (for Priya)"

    rec_note = client.post(
        "/notes",
        json={"content": "Owner changed to Ram."},
        headers=user_headers("alice"),
    ).json()
    r_s = rec_note["content"].index("Ram")
    corr_rec = client.post(
        f"/commitments/{comm_id}/corrections",
        json={
            "source_note_id": rec_note["id"],
            "expected_version": 1,
            "corrected_fields": [
                {"field_name": "recipient", "value": "Ram", "span_start": r_s, "span_end": r_s + 3}
            ],
        },
        headers=user_headers("alice", **{"If-Match": '"1"'}),
    )
    assert corr_rec.status_code == 200
    assert corr_rec.json()["task"]["title"] == "the roadmap (for Ram)"

    item_note = client.post(
        "/notes",
        json={"content": "Deliverable is the Q1 roadmap deck."},
        headers=user_headers("alice"),
    ).json()
    item_text = "the Q1 roadmap deck"
    i_s = item_note["content"].index(item_text)
    patched = client.patch(
        f"/commitments/{comm_id}",
        json={
            "field_updates": [
                {
                    "field_name": "item",
                    "value": item_text,
                    "source_note_id": item_note["id"],
                    "span_start": i_s,
                    "span_end": i_s + len(item_text),
                }
            ]
        },
        headers=user_headers("alice", **{"If-Match": '"2"'}),
    )
    assert patched.status_code == 200
    assert patched.json()["task"]["title"] == "the Q1 roadmap deck (for Ram)"

    due_note = client.post(
        "/notes",
        json={"content": "Deadline moved to 28 December 2026."},
        headers=user_headers("alice"),
    ).json()
    d_text = "28 December 2026"
    d_s = due_note["content"].index(d_text)
    corr_due = client.post(
        f"/commitments/{comm_id}/corrections",
        json={
            "source_note_id": due_note["id"],
            "expected_version": 3,
            "corrected_fields": [
                {
                    "field_name": "due_date",
                    "value": "2026-12-28",
                    "span_start": d_s,
                    "span_end": d_s + len(d_text),
                }
            ],
        },
        headers=user_headers("alice", **{"If-Match": '"3"'}),
    )
    assert corr_due.status_code == 200
    assert corr_due.json()["task"]["due_date"] == "2026-12-28"

    client.post(
        f"/notes/{rec_note['id']}/revoke",
        json={"reason": "wrong recipient"},
        headers=user_headers("alice"),
    )
    after_rec_rev = client.get(f"/commitments/{comm_id}", headers=user_headers("alice")).json()
    assert after_rec_rev["support_status"] == "supported"
    assert after_rec_rev["recipient"] is None
    assert after_rec_rev["task"]["title"] == "the Q1 roadmap deck"

    client.post(
        f"/notes/{orig_note_id}/revoke",
        json={"reason": "origin retracted"},
        headers=user_headers("alice"),
    )
    after_orig_rev = client.get(f"/commitments/{comm_id}", headers=user_headers("alice")).json()
    assert after_orig_rev["support_status"] == "revoked_origin"
    assert after_orig_rev["status"] == "unsupported"
    assert after_orig_rev["task"]["title"] == "Follow up on unsupported commitment"
    assert after_orig_rev["task"]["due_date"] is None
    assert client.get("/brief?date=2026-12-28", headers=user_headers("alice")).json()["items"] == []


def test_user_label_task_title_distinguished_and_blank_rejected(client: TestClient) -> None:
    note = client.post(
        "/notes",
        json={"content": "I promised Priya the roadmap by 24 December 2026."},
        headers=user_headers("alice"),
    ).json()
    cand_id = client.post(
        f"/notes/{note['id']}/extract",
        json={"mode": "rules"},
        headers=user_headers("alice"),
    ).json()["candidates"][0]["id"]

    blank = client.post(
        f"/candidates/{cand_id}/confirm",
        json={"task_title": "   "},
        headers=user_headers("alice", **{"Idempotency-Key": "label-blank"}),
    )
    assert blank.status_code == 422

    first = client.post(
        f"/candidates/{cand_id}/confirm",
        json={"task_title": "Q1 prep label"},
        headers=user_headers("alice", **{"Idempotency-Key": "label-ok"}),
    )
    assert first.status_code == 201
    comm_id = first.json()["commitment"]["id"]
    assert first.json()["task"]["title"] == "Q1 prep label"
    assert first.json()["task"]["title_source"] == "user_label"

    replay = client.post(
        f"/candidates/{cand_id}/confirm",
        json={"task_title": "Q1 prep label"},
        headers=user_headers("alice", **{"Idempotency-Key": "label-ok"}),
    )
    assert replay.status_code == 201
    assert replay.json()["idempotency_replayed"] is True
    assert replay.json()["task"]["title_source"] == "user_label"

    brief = client.get("/brief?date=2026-12-24", headers=user_headers("alice")).json()
    assert len(brief["items"]) == 1
    assert "title" not in brief["items"][0]

    client.post(
        f"/notes/{note['id']}/revoke",
        json={"reason": "retracted"},
        headers=user_headers("alice"),
    )
    after = client.get(f"/commitments/{comm_id}", headers=user_headers("alice")).json()
    assert after["task"]["title"] == "Q1 prep label"
    assert after["task"]["title_source"] == "user_label"
    assert after["task"]["due_date"] is None
    assert client.get("/brief?date=2026-12-24", headers=user_headers("alice")).json()["items"] == []


def test_patch_restores_missing_required_evidence_on_valid_item_update(client: TestClient) -> None:
    bundle = extract_and_confirm(
        client,
        "alice",
        "I promised Priya the roadmap by 24 December 2026.",
        "patch-restore-1",
    )
    comm_id = bundle["confirm"]["commitment"]["id"]

    note_b = client.post(
        "/notes",
        json={"content": "Deliverable changed to the rollout plan."},
        headers=user_headers("alice"),
    ).json()
    b_item = "the rollout plan"
    b_s = note_b["content"].index(b_item)
    client.post(
        f"/commitments/{comm_id}/corrections",
        json={
            "source_note_id": note_b["id"],
            "expected_version": 1,
            "corrected_fields": [
                {
                    "field_name": "item",
                    "value": b_item,
                    "span_start": b_s,
                    "span_end": b_s + len(b_item),
                }
            ],
        },
        headers=user_headers("alice", **{"If-Match": '"1"'}),
    )

    client.post(
        f"/notes/{note_b['id']}/revoke",
        json={"reason": "wrong item"},
        headers=user_headers("alice"),
    )
    revoked_view = client.get(f"/commitments/{comm_id}", headers=user_headers("alice")).json()
    assert revoked_view["support_status"] == "missing_required_evidence"
    assert revoked_view["status"] == "unsupported"
    assert revoked_view["task"]["title"] == "Follow up on unsupported commitment"
    assert revoked_view["task"]["due_date"] is None

    still_blocked = client.patch(
        f"/commitments/{comm_id}",
        json={"status": "confirmed"},
        headers=user_headers("alice", **{"If-Match": '"3"'}),
    )
    assert still_blocked.status_code == 409

    note_c = client.post(
        "/notes",
        json={"content": "Confirmed deliverable is the migration spec."},
        headers=user_headers("alice"),
    ).json()
    c_item = "the migration spec"
    c_s = note_c["content"].index(c_item)
    restored = client.patch(
        f"/commitments/{comm_id}",
        json={
            "status": "confirmed",
            "field_updates": [
                {
                    "field_name": "item",
                    "value": c_item,
                    "source_note_id": note_c["id"],
                    "span_start": c_s,
                    "span_end": c_s + len(c_item),
                }
            ],
        },
        headers=user_headers("alice", **{"If-Match": '"3"'}),
    )
    assert restored.status_code == 200
    assert restored.json()["support_status"] == "supported"
    assert restored.json()["status"] == "confirmed"
    assert restored.json()["item"] == c_item
    assert restored.json()["task"]["due_date"] == restored.json()["due_date"] == "2026-12-24"
    assert restored.json()["task"]["title"] == "the migration spec (for Priya)"
    brief = client.get("/brief?date=2026-12-24", headers=user_headers("alice")).json()
    assert len(brief["items"]) == 1
    assert brief["items"][0]["item"]["source_note_id"] == note_c["id"]


def test_gerund_commitment_end_to_end_confirm_and_brief(client: TestClient) -> None:
    text = "Action log: I committed to delivering Priya the report by 6 January 2027."
    bundle = extract_and_confirm(client, "alice", text, "gerund-e2e-1")
    comm = bundle["confirm"]["commitment"]
    assert comm["recipient"] == "Priya"
    assert comm["item"] == "delivering the report"
    assert comm["due_date"] == "2027-01-06"
    brief = client.get("/brief?date=2027-01-06", headers=user_headers("alice")).json()
    assert len(brief["items"]) == 1
    assert brief["items"][0]["item"]["value"] == "delivering the report"
