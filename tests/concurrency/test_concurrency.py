import contextlib
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from uuid import UUID

import pytest
from sqlalchemy import func, select, text

from app.config import Settings
from app.database import get_session_factory
from app.exceptions import ConflictError, PreconditionFailedError
from app.extraction.ollama_client import OllamaExtractorClient
from app.extraction.router import AdaptiveExtractionRouter
from app.models.entities import Candidate, ChangeEvent, Commitment, IdempotencyKey, Task
from app.repositories import memory as repo
from app.schemas.api import ConfirmCandidateRequest, CreateCorrectionRequest, PatchCommitmentRequest
from app.services.memory_service import MemoryService


def _make_service(db_settings: Settings) -> MemoryService:
    router = AdaptiveExtractionRouter(OllamaExtractorClient(db_settings))
    return MemoryService(
        settings=db_settings,
        session_factory=get_session_factory(),
        router=router,
    )


@pytest.mark.parametrize("workers", [2, 10, 100])
def test_concurrent_confirm_identical_idempotency_key(
    clean_app_factory,
    db_settings: Settings,
    workers: int,
) -> None:
    clean_app_factory()
    service = _make_service(db_settings)
    note = service.create_note(user_id="alice", content="I promised Priya the roadmap by today.")
    ext = service.extract_note(user_id="alice", note_id=note.id, mode="rules")
    cand_id = ext.candidates[0].id
    barrier = threading.Barrier(workers)

    def worker() -> tuple[int, UUID, UUID, bool]:
        barrier.wait(timeout=15)
        status_code, body = service.confirm_candidate(
            user_id="alice",
            candidate_id=cand_id,
            idempotency_key="same-concurrent-key",
            request=ConfirmCandidateRequest(task_title="Ship roadmap"),
        )
        return status_code, body.commitment.id, body.task.id, body.idempotency_replayed

    with ThreadPoolExecutor(max_workers=min(workers, 32)) as pool:
        if workers <= 32:
            results = list(pool.map(lambda _: worker(), range(workers)))
        else:
            results = []
            threads: list[threading.Thread] = []
            lock = threading.Lock()
            errors: list[BaseException] = []

            def run() -> None:
                try:
                    res = worker()
                    with lock:
                        results.append(res)
                except BaseException as exc:
                    with lock:
                        errors.append(exc)

            for _ in range(workers):
                t = threading.Thread(target=run)
                threads.append(t)
                t.start()
            for t in threads:
                t.join(timeout=30)
            assert not errors, f"Unexpected errors: {errors[:5]}"

    assert len(results) == workers
    assert all(code == 201 for code, _, _, _ in results)
    assert len({cid for _, cid, _, _ in results}) == 1
    assert len({tid for _, _, tid, _ in results}) == 1
    assert sum(1 for _, _, _, replayed in results if replayed is False) == 1
    assert sum(1 for _, _, _, replayed in results if replayed is True) == workers - 1

    expected_comm_id = results[0][1]
    expected_task_id = results[0][2]
    with get_session_factory()() as session:
        comm_count = session.execute(select(func.count(Commitment.id))).scalar_one()
        task_count = session.execute(select(func.count(Task.id))).scalar_one()
        idem_rows = session.execute(select(IdempotencyKey)).scalars().all()
        confirmed_events = (
            session.execute(
                select(ChangeEvent).where(ChangeEvent.event_type == "commitment_confirmed")
            )
            .scalars()
            .all()
        )
        cand_row = session.execute(select(Candidate).where(Candidate.id == cand_id)).scalar_one()
        assert comm_count == 1
        assert task_count == 1
        assert len(idem_rows) == 1
        assert idem_rows[0].resource_id == expected_comm_id
        assert len(confirmed_events) == 1
        assert confirmed_events[0].entity_id == expected_comm_id
        assert confirmed_events[0].payload["candidate_id"] == str(cand_id)
        assert confirmed_events[0].payload["task_id"] == str(expected_task_id)
        assert cand_row.status == "confirmed"


@pytest.mark.parametrize("workers", [2, 10])
def test_concurrent_confirm_different_idempotency_keys(
    clean_app_factory,
    db_settings: Settings,
    workers: int,
) -> None:
    clean_app_factory()
    service = _make_service(db_settings)
    note = service.create_note(user_id="alice", content="I promised Priya the roadmap by today.")
    cand_id = service.extract_note(user_id="alice", note_id=note.id, mode="rules").candidates[0].id
    barrier = threading.Barrier(workers)

    def worker(idx: int) -> str:
        barrier.wait(timeout=15)
        try:
            service.confirm_candidate(
                user_id="alice",
                candidate_id=cand_id,
                idempotency_key=f"diff-key-{idx}",
                request=ConfirmCandidateRequest(),
            )
            return "created"
        except ConflictError:
            return "conflict"

    with ThreadPoolExecutor(max_workers=workers) as pool:
        outcomes = list(pool.map(worker, range(workers)))

    assert outcomes.count("created") == 1
    assert outcomes.count("conflict") == workers - 1
    with get_session_factory()() as session:
        assert session.execute(select(func.count(Commitment.id))).scalar_one() == 1
        assert session.execute(select(func.count(Task.id))).scalar_one() == 1


@pytest.mark.parametrize("workers", [2, 10])
def test_concurrent_patch_same_version(
    clean_app_factory,
    db_settings: Settings,
    workers: int,
) -> None:
    clean_app_factory()
    service = _make_service(db_settings)
    note = service.create_note(user_id="alice", content="I promised Priya the roadmap by today.")
    cand_id = service.extract_note(user_id="alice", note_id=note.id, mode="rules").candidates[0].id
    _, confirmed = service.confirm_candidate(
        user_id="alice",
        candidate_id=cand_id,
        idempotency_key="patch-race-init",
        request=ConfirmCandidateRequest(),
    )
    comm_id = confirmed.commitment.id
    barrier = threading.Barrier(workers)

    def worker(_idx: int) -> str:
        barrier.wait(timeout=15)
        try:
            service.patch_commitment(
                user_id="alice",
                commitment_id=comm_id,
                expected_version=1,
                request=PatchCommitmentRequest(task_status="completed"),
            )
            return "updated"
        except PreconditionFailedError:
            return "stale"

    with ThreadPoolExecutor(max_workers=workers) as pool:
        outcomes = list(pool.map(worker, range(workers)))

    assert outcomes.count("updated") == 1
    assert outcomes.count("stale") == workers - 1
    latest = service.get_commitment(user_id="alice", commitment_id=comm_id)
    assert latest.version == 2


def test_concurrent_patch_and_correction(clean_app_factory, db_settings: Settings) -> None:
    clean_app_factory()
    service = _make_service(db_settings)
    note = service.create_note(
        user_id="alice",
        content="I promised Priya the roadmap by 24 December 2026.",
    )
    cand_id = service.extract_note(user_id="alice", note_id=note.id, mode="rules").candidates[0].id
    _, confirmed = service.confirm_candidate(
        user_id="alice",
        candidate_id=cand_id,
        idempotency_key="pc-init",
        request=ConfirmCandidateRequest(),
    )
    comm_id = confirmed.commitment.id
    corr_text = "Moved to 28 December 2026."
    corr_note = service.create_note(user_id="alice", content=corr_text)
    d_start = corr_text.index("28 December 2026")
    barrier = threading.Barrier(2)

    def do_patch() -> str:
        barrier.wait(timeout=10)
        try:
            service.patch_commitment(
                user_id="alice",
                commitment_id=comm_id,
                expected_version=1,
                request=PatchCommitmentRequest(task_status="completed"),
            )
            return "patch_ok"
        except PreconditionFailedError:
            return "patch_412"

    def do_corr() -> str:
        barrier.wait(timeout=10)
        try:
            service.correct_commitment(
                user_id="alice",
                commitment_id=comm_id,
                header_version=1,
                request=CreateCorrectionRequest(
                    source_note_id=corr_note.id,
                    corrected_fields=[
                        {
                            "field_name": "due_date",
                            "value": "2026-12-28",
                            "span_start": d_start,
                            "span_end": d_start + len("28 December 2026"),
                        }
                    ],
                ),
            )
            return "corr_ok"
        except PreconditionFailedError:
            return "corr_412"

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(do_patch)
        f2 = pool.submit(do_corr)
        r1, r2 = f1.result(), f2.result()

    assert sorted([r1, r2]) in (["corr_412", "patch_ok"], ["corr_ok", "patch_412"])
    latest = service.get_commitment(user_id="alice", commitment_id=comm_id)
    assert latest.version == 2


def test_concurrent_confirm_and_revoke(clean_app_factory, db_settings: Settings) -> None:
    for iteration in range(10):
        clean_app_factory()
        service = _make_service(db_settings)
        note = service.create_note(
            user_id="alice",
            content="I promised Priya the roadmap by today.",
        )
        cand_id = (
            service.extract_note(user_id="alice", note_id=note.id, mode="rules").candidates[0].id
        )
        barrier = threading.Barrier(2)

        def do_confirm(
            b=barrier,
            svc=service,
            cid=cand_id,
            it=iteration,
        ) -> str:
            b.wait(timeout=10)
            try:
                svc.confirm_candidate(
                    user_id="alice",
                    candidate_id=cid,
                    idempotency_key=f"cr-{it}",
                    request=ConfirmCandidateRequest(),
                )
                return "confirmed"
            except ConflictError:
                return "rejected"

        def do_revoke(b=barrier, svc=service, n=note) -> str:
            b.wait(timeout=10)
            svc.revoke_note(user_id="alice", note_id=n.id, reason="race")
            return "revoked"

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(do_confirm)
            f2 = pool.submit(do_revoke)
            c_res, r_res = f1.result(), f2.result()

        assert r_res == "revoked"
        assert c_res in {"confirmed", "rejected"}
        brief = service.get_brief(user_id="alice")
        assert brief.items == []


def test_concurrent_correction_and_revoke(clean_app_factory, db_settings: Settings) -> None:
    for iteration in range(10):
        clean_app_factory()
        service = _make_service(db_settings)
        orig = service.create_note(
            user_id="alice",
            content="I promised Priya the roadmap by 24 December 2026.",
        )
        cand_id = (
            service.extract_note(user_id="alice", note_id=orig.id, mode="rules").candidates[0].id
        )
        _, confirmed = service.confirm_candidate(
            user_id="alice",
            candidate_id=cand_id,
            idempotency_key=f"corr-rev-{iteration}",
            request=ConfirmCandidateRequest(),
        )
        comm_id = confirmed.commitment.id
        corr_text = "New deadline 28 December 2026."
        corr_note = service.create_note(user_id="alice", content=corr_text)
        d_start = corr_text.index("28 December 2026")
        barrier = threading.Barrier(2)

        def do_correct(
            b=barrier,
            svc=service,
            cid=comm_id,
            cn=corr_note,
            ds=d_start,
        ) -> str:
            b.wait(timeout=10)
            try:
                svc.correct_commitment(
                    user_id="alice",
                    commitment_id=cid,
                    header_version=1,
                    request=CreateCorrectionRequest(
                        source_note_id=cn.id,
                        corrected_fields=[
                            {
                                "field_name": "due_date",
                                "value": "2026-12-28",
                                "span_start": ds,
                                "span_end": ds + len("28 December 2026"),
                            }
                        ],
                    ),
                )
                return "corrected"
            except (ConflictError, PreconditionFailedError):
                return "blocked"

        def do_revoke(b=barrier, svc=service, cn=corr_note) -> str:
            b.wait(timeout=10)
            svc.revoke_note(user_id="alice", note_id=cn.id, reason="retracted")
            return "revoked"

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(do_correct)
            f2 = pool.submit(do_revoke)
            c_res, r_res = f1.result(), f2.result()

        assert r_res == "revoked"
        assert c_res in {"corrected", "blocked"}
        latest = service.get_commitment(user_id="alice", commitment_id=comm_id)
        if c_res == "corrected":
            assert latest.due_date is None
            assert latest.due_date_status == "unsupported"
        else:
            assert latest.due_date is not None


def test_delayed_transaction_never_causes_skipped_change_feed_event(
    clean_app_factory,
    db_settings: Settings,
) -> None:
    clean_app_factory()
    service = _make_service(db_settings)
    factory = get_session_factory()

    first_locked = threading.Event()
    release_first = threading.Event()
    second_done = threading.Event()
    tx1_error: list[BaseException] = []
    tx2_error: list[BaseException] = []

    def slow_writer() -> None:
        try:
            with factory() as session, session.begin():
                now = repo.utc_now()
                repo.append_change_event(
                    session,
                    user_id="alice",
                    event_type="note_created",
                    entity_type="note",
                    entity_id=UUID("00000000-0000-0000-0000-000000000001"),
                    entity_version=1,
                    payload={"marker": "slow_tx"},
                    now=now,
                )
                first_locked.set()
                release_first.wait(timeout=10)
        except BaseException as exc:
            tx1_error.append(exc)

    def fast_writer() -> None:
        try:
            first_locked.wait(timeout=10)
            service.create_note(user_id="alice", content="Fast transaction note.")
            second_done.set()
        except BaseException as exc:
            tx2_error.append(exc)

    t1 = threading.Thread(target=slow_writer)
    t2 = threading.Thread(target=fast_writer)
    t1.start()
    t2.start()

    assert first_locked.wait(timeout=5)
    assert not second_done.wait(timeout=0.3)

    mid_feed = service.get_changes(user_id="alice")
    assert mid_feed.events == []

    release_first.set()
    t1.join(timeout=10)
    t2.join(timeout=10)
    assert not tx1_error
    assert not tx2_error

    page1 = service.get_changes(user_id="alice", limit=1)
    assert len(page1.events) == 1
    assert page1.events[0].position == 1
    assert page1.events[0].payload["marker"] == "slow_tx"

    page2 = service.get_changes(user_id="alice", after=page1.next_cursor, limit=10)
    assert len(page2.events) == 1
    assert page2.events[0].position == 2


def test_concurrent_change_feed_writers_and_independent_users(
    clean_app_factory,
    db_settings: Settings,
) -> None:
    clean_app_factory()
    service = _make_service(db_settings)
    per_user = 20
    users = ["alice", "bob", "carol"]
    barrier = threading.Barrier(len(users) * per_user)

    def writer(user_id: str, idx: int) -> None:
        barrier.wait(timeout=15)
        service.create_note(
            user_id=user_id,
            content=f"I promised Priya item {idx} by today.",
        )

    tasks = [(u, i) for u in users for i in range(per_user)]
    with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
        futures = [pool.submit(writer, u, i) for u, i in tasks]
        for f in futures:
            f.result()

    for user_id in users:
        feed = service.get_changes(user_id=user_id, limit=100)
        positions = [e.position for e in feed.events]
        assert positions == list(range(1, per_user + 1))

    with get_session_factory()() as session:
        total = session.execute(select(func.count(ChangeEvent.id))).scalar_one()
        assert total == per_user * len(users)


def test_brief_snapshot_consistent_during_concurrent_correction_and_revocation(
    clean_app_factory,
    db_settings: Settings,
) -> None:
    clean_app_factory()
    service = _make_service(db_settings)
    orig = service.create_note(
        user_id="alice",
        content="I promised Priya the roadmap by 24 December 2026.",
    )
    cand_id = service.extract_note(user_id="alice", note_id=orig.id, mode="rules").candidates[0].id
    _, confirmed = service.confirm_candidate(
        user_id="alice",
        candidate_id=cand_id,
        idempotency_key="snap-init",
        request=ConfirmCandidateRequest(),
    )
    comm_id = confirmed.commitment.id
    corr_text = "Moved to 28 December 2026."
    corr_note = service.create_note(user_id="alice", content=corr_text)
    d_start = corr_text.index("28 December 2026")
    barrier = threading.Barrier(3)
    observed: list[tuple[int, str | None, str | None]] = []
    snapshot_brief_date = date(2026, 12, 30)

    def reader() -> None:
        barrier.wait(timeout=10)
        for _ in range(15):
            brief = service.get_brief(user_id="alice", brief_date=snapshot_brief_date)
            for item in brief.items:
                observed.append((item.version, item.due_date.value, item.due_date.status))

    def corrector() -> None:
        barrier.wait(timeout=10)
        with contextlib.suppress(ConflictError, PreconditionFailedError):
            service.correct_commitment(
                user_id="alice",
                commitment_id=comm_id,
                header_version=1,
                request=CreateCorrectionRequest(
                    source_note_id=corr_note.id,
                    corrected_fields=[
                        {
                            "field_name": "due_date",
                            "value": "2026-12-28",
                            "span_start": d_start,
                            "span_end": d_start + len("28 December 2026"),
                        }
                    ],
                ),
            )

    def revoker() -> None:
        barrier.wait(timeout=10)
        service.revoke_note(user_id="alice", note_id=orig.id, reason="retracted")

    with ThreadPoolExecutor(max_workers=3) as pool:
        f1 = pool.submit(reader)
        f2 = pool.submit(corrector)
        f3 = pool.submit(revoker)
        f1.result()
        f2.result()
        f3.result()

    for version, due_val, due_status in observed:
        assert due_status == "supported"
        if version == 1:
            assert due_val == "2026-12-24"
        elif version == 2:
            assert due_val == "2026-12-28"

    after = service.get_brief(user_id="alice", brief_date=snapshot_brief_date)
    assert after.items == []


def test_duplicate_concurrent_extraction_and_independent_commitments(
    clean_app_factory,
    db_settings: Settings,
) -> None:
    clean_app_factory()
    service = _make_service(db_settings)
    note = service.create_note(
        user_id="alice",
        content=(
            "I promised Priya the roadmap by 24 December 2026.\n"
            "I promised Priya the budget by 28 December 2026."
        ),
    )
    barrier = threading.Barrier(6)

    def do_extract(_idx: int) -> list[UUID]:
        barrier.wait(timeout=10)
        res = service.extract_note(user_id="alice", note_id=note.id, mode="rules")
        return [c.id for c in res.candidates]

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(do_extract, range(6)))

    assert all(len(ids) == 2 for ids in results)
    assert len({tuple(ids) for ids in results}) == 1
    cand_a, cand_b = results[0]

    barrier2 = threading.Barrier(2)

    def confirm_one(cid: UUID, key: str) -> UUID:
        barrier2.wait(timeout=10)
        _, body = service.confirm_candidate(
            user_id="alice",
            candidate_id=cid,
            idempotency_key=key,
            request=ConfirmCandidateRequest(),
        )
        return body.commitment.id

    with ThreadPoolExecutor(max_workers=2) as pool:
        fa = pool.submit(confirm_one, cand_a, "indep-a")
        fb = pool.submit(confirm_one, cand_b, "indep-b")
        comm_a, comm_b = fa.result(), fb.result()

    assert comm_a != comm_b
    with get_session_factory()() as session:
        assert session.execute(select(func.count(Commitment.id))).scalar_one() == 2
        assert session.execute(select(func.count(Task.id))).scalar_one() == 2


def test_confirm_same_key_deterministic_lock_interleaving(
    clean_app_factory,
    db_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clean_app_factory()
    service = _make_service(db_settings)
    note = service.create_note(
        user_id="alice",
        content="I promised Priya the roadmap by 30 December 2026.",
    )
    cand_id = service.extract_note(user_id="alice", note_id=note.id, mode="rules").candidates[0].id

    original_append = repo.append_change_event
    original_get_idem = repo.get_idempotency_record
    holder_locked = threading.Event()
    waiter_missed_precheck = threading.Event()
    release_holder = threading.Event()
    lock = threading.Lock()
    state = {"append_paused": False, "holder_tid": None}

    def intercepted_get_idem(session, user_id: str, idempotency_key: str):
        row = original_get_idem(session, user_id, idempotency_key)
        if (
            state["holder_tid"] is not None
            and threading.get_ident() != state["holder_tid"]
            and row is None
        ):
            waiter_missed_precheck.set()
        return row

    def intercepted_append(session, **kwargs):
        event = original_append(session, **kwargs)
        should_pause = False
        if kwargs.get("event_type") == "commitment_confirmed":
            with lock:
                if not state["append_paused"]:
                    state["append_paused"] = True
                    state["holder_tid"] = threading.get_ident()
                    should_pause = True
        if should_pause:
            holder_locked.set()
            assert release_holder.wait(timeout=10)
        return event

    monkeypatch.setattr(repo, "get_idempotency_record", intercepted_get_idem)
    monkeypatch.setattr(repo, "append_change_event", intercepted_append)

    results: list[tuple[int, UUID, UUID, bool]] = []
    errors: list[BaseException] = []

    def invoke_confirm() -> None:
        try:
            status_code, body = service.confirm_candidate(
                user_id="alice",
                candidate_id=cand_id,
                idempotency_key="interleaved-key",
                request=ConfirmCandidateRequest(task_title="Ship roadmap"),
            )
            with lock:
                results.append(
                    (status_code, body.commitment.id, body.task.id, body.idempotency_replayed)
                )
        except BaseException as exc:
            with lock:
                errors.append(exc)

    first = threading.Thread(target=invoke_confirm)
    second = threading.Thread(target=invoke_confirm)
    first.start()
    assert holder_locked.wait(timeout=10)

    second.start()
    assert waiter_missed_precheck.wait(timeout=10)
    with get_session_factory()() as monitor:
        lock_observed = False
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            waiting = monitor.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE wait_event_type = 'Lock' AND datname = current_database()"
                )
            ).scalar_one()
            if waiting >= 1:
                lock_observed = True
                break
            time.sleep(0.01)
    assert lock_observed is True
    assert second.is_alive()

    release_holder.set()
    first.join(timeout=10)
    second.join(timeout=10)

    assert not errors, f"Unexpected errors: {errors}"
    assert len(results) == 2
    assert all(code == 201 for code, _, _, _ in results)
    assert len({cid for _, cid, _, _ in results}) == 1
    assert len({tid for _, _, tid, _ in results}) == 1
    assert sorted(replayed for _, _, _, replayed in results) == [False, True]

    with get_session_factory()() as session:
        assert session.execute(select(func.count(Commitment.id))).scalar_one() == 1
        assert session.execute(select(func.count(Task.id))).scalar_one() == 1
        assert session.execute(select(func.count(IdempotencyKey.id))).scalar_one() == 1
        assert (
            session.execute(
                select(func.count(ChangeEvent.id)).where(
                    ChangeEvent.event_type == "commitment_confirmed"
                )
            ).scalar_one()
            == 1
        )


def test_concurrent_confirm_conflicting_request_bodies(
    clean_app_factory,
    db_settings: Settings,
) -> None:
    clean_app_factory()
    service = _make_service(db_settings)
    note = service.create_note(
        user_id="alice",
        content="I promised Priya the roadmap by 30 December 2026.",
    )
    cand_id = service.extract_note(user_id="alice", note_id=note.id, mode="rules").candidates[0].id
    workers = 10
    barrier = threading.Barrier(workers)

    def worker(idx: int):
        title = "Title A" if idx % 2 == 0 else "Title B"
        barrier.wait(timeout=15)
        try:
            code, body = service.confirm_candidate(
                user_id="alice",
                candidate_id=cand_id,
                idempotency_key="shared-conflict-body-key",
                request=ConfirmCandidateRequest(task_title=title),
            )
            return (
                "ok",
                code,
                body.commitment.id,
                body.task.id,
                body.task.title,
                body.idempotency_replayed,
            )
        except ConflictError as exc:
            return ("conflict", exc.status_code, exc.code)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        outcomes = list(pool.map(worker, range(workers)))

    ok_items = [o for o in outcomes if o[0] == "ok"]
    conflict_items = [o for o in outcomes if o[0] == "conflict"]
    assert len(ok_items) == 5
    assert len(conflict_items) == 5
    assert all(item[1] == 201 for item in ok_items)
    assert len({item[2] for item in ok_items}) == 1
    assert len({item[3] for item in ok_items}) == 1
    assert len({item[4] for item in ok_items}) == 1
    assert sum(1 for item in ok_items if item[5] is False) == 1
    assert sum(1 for item in ok_items if item[5] is True) == 4
    assert all(item[1] == 409 and item[2] == "idempotency_key_conflict" for item in conflict_items)

    with get_session_factory()() as session:
        assert session.execute(select(func.count(Commitment.id))).scalar_one() == 1
        assert session.execute(select(func.count(Task.id))).scalar_one() == 1
        assert session.execute(select(func.count(IdempotencyKey.id))).scalar_one() == 1
        assert (
            session.execute(
                select(func.count(ChangeEvent.id)).where(
                    ChangeEvent.event_type == "commitment_confirmed"
                )
            ).scalar_one()
            == 1
        )


def test_concurrent_confirm_same_key_different_candidates(
    clean_app_factory,
    db_settings: Settings,
) -> None:
    clean_app_factory()
    service = _make_service(db_settings)
    note = service.create_note(
        user_id="alice",
        content=(
            "I promised Priya the roadmap by 24 December 2026.\n"
            "I promised Ram the budget by 28 December 2026."
        ),
    )
    cands = service.extract_note(user_id="alice", note_id=note.id, mode="rules").candidates
    assert len(cands) == 2
    barrier = threading.Barrier(2)

    def worker(cid: UUID):
        barrier.wait(timeout=10)
        try:
            code, body = service.confirm_candidate(
                user_id="alice",
                candidate_id=cid,
                idempotency_key="same-key-diff-cand",
                request=ConfirmCandidateRequest(task_title="Shared title"),
            )
            return ("ok", code, cid, body.commitment.id, body.idempotency_replayed)
        except ConflictError as exc:
            return ("conflict", exc.status_code, cid, exc.code)

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(worker, [cands[0].id, cands[1].id]))

    ok_items = [o for o in outcomes if o[0] == "ok"]
    conflict_items = [o for o in outcomes if o[0] == "conflict"]
    assert len(ok_items) == 1
    assert len(conflict_items) == 1
    assert ok_items[0][1] == 201 and ok_items[0][4] is False
    assert conflict_items[0][1] == 409 and conflict_items[0][3] == "idempotency_key_conflict"

    winner_cid = ok_items[0][2]
    loser_cid = conflict_items[0][2]
    with get_session_factory()() as session:
        assert session.execute(select(func.count(Commitment.id))).scalar_one() == 1
        assert session.execute(select(func.count(Task.id))).scalar_one() == 1
        assert session.execute(select(func.count(IdempotencyKey.id))).scalar_one() == 1
        assert (
            session.execute(
                select(func.count(ChangeEvent.id)).where(
                    ChangeEvent.event_type == "commitment_confirmed"
                )
            ).scalar_one()
            == 1
        )
        winner = session.execute(select(Candidate).where(Candidate.id == winner_cid)).scalar_one()
        loser = session.execute(select(Candidate).where(Candidate.id == loser_cid)).scalar_one()
        assert winner.status == "confirmed"
        assert loser.status == "pending"


def test_concurrent_confirm_identical_key_different_users(
    clean_app_factory,
    db_settings: Settings,
) -> None:
    clean_app_factory()
    service = _make_service(db_settings)
    note_a = service.create_note(
        user_id="alice",
        content="I promised Priya the roadmap by 30 December 2026.",
    )
    note_b = service.create_note(
        user_id="bob",
        content="I promised Priya the roadmap by 30 December 2026.",
    )
    cand_a = service.extract_note(user_id="alice", note_id=note_a.id, mode="rules").candidates[0].id
    cand_b = service.extract_note(user_id="bob", note_id=note_b.id, mode="rules").candidates[0].id
    barrier = threading.Barrier(2)

    def worker(user_id: str, cid: UUID):
        barrier.wait(timeout=10)
        return service.confirm_candidate(
            user_id=user_id,
            candidate_id=cid,
            idempotency_key="cross-user-same-key",
            request=ConfirmCandidateRequest(task_title="Ship roadmap"),
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        fa = pool.submit(worker, "alice", cand_a)
        fb = pool.submit(worker, "bob", cand_b)
        code_a, body_a = fa.result()
        code_b, body_b = fb.result()

    assert code_a == 201 and body_a.idempotency_replayed is False
    assert code_b == 201 and body_b.idempotency_replayed is False
    assert body_a.commitment.id != body_b.commitment.id
    assert body_a.task.id != body_b.task.id

    with get_session_factory()() as session:
        assert session.execute(select(func.count(Commitment.id))).scalar_one() == 2
        assert session.execute(select(func.count(Task.id))).scalar_one() == 2
        assert session.execute(select(func.count(IdempotencyKey.id))).scalar_one() == 2
        assert (
            session.execute(
                select(func.count(ChangeEvent.id)).where(
                    ChangeEvent.event_type == "commitment_confirmed"
                )
            ).scalar_one()
            == 2
        )

    with pytest.raises(Exception) as exc_info:
        service.get_commitment(user_id="bob", commitment_id=body_a.commitment.id)
    assert getattr(exc_info.value, "status_code", None) == 404


def test_confirm_rollback_leaves_no_idempotency_reservation_and_retry_succeeds(
    clean_app_factory,
    db_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clean_app_factory()
    service = _make_service(db_settings)
    note = service.create_note(
        user_id="alice",
        content="I promised Priya the roadmap by 30 December 2026.",
    )
    cand_id = service.extract_note(user_id="alice", note_id=note.id, mode="rules").candidates[0].id
    original_append = repo.append_change_event

    def failing_append(session, **kwargs):
        if kwargs.get("event_type") == "commitment_confirmed":
            raise RuntimeError("injected_change_event_failure")
        return original_append(session, **kwargs)

    monkeypatch.setattr(repo, "append_change_event", failing_append)
    with pytest.raises(RuntimeError, match="injected_change_event_failure"):
        service.confirm_candidate(
            user_id="alice",
            candidate_id=cand_id,
            idempotency_key="retry-after-fail",
            request=ConfirmCandidateRequest(task_title="Ship roadmap"),
        )

    with get_session_factory()() as session:
        assert session.execute(select(func.count(Commitment.id))).scalar_one() == 0
        assert session.execute(select(func.count(Task.id))).scalar_one() == 0
        assert session.execute(select(func.count(IdempotencyKey.id))).scalar_one() == 0
        assert (
            session.execute(
                select(func.count(ChangeEvent.id)).where(
                    ChangeEvent.event_type == "commitment_confirmed"
                )
            ).scalar_one()
            == 0
        )
        cand = session.execute(select(Candidate).where(Candidate.id == cand_id)).scalar_one()
        assert cand.status == "pending"

    monkeypatch.setattr(repo, "append_change_event", original_append)
    code1, body1 = service.confirm_candidate(
        user_id="alice",
        candidate_id=cand_id,
        idempotency_key="retry-after-fail",
        request=ConfirmCandidateRequest(task_title="Ship roadmap"),
    )
    code2, body2 = service.confirm_candidate(
        user_id="alice",
        candidate_id=cand_id,
        idempotency_key="retry-after-fail",
        request=ConfirmCandidateRequest(task_title="Ship roadmap"),
    )
    assert code1 == 201 and body1.idempotency_replayed is False
    assert code2 == 201 and body2.idempotency_replayed is True
    assert body1.commitment.id == body2.commitment.id
    assert body1.task.id == body2.task.id


def test_confirm_idempotency_replay_after_api_restart(
    clean_app_factory,
    db_settings: Settings,
) -> None:
    from fastapi.testclient import TestClient

    from app.database import reset_engine
    from app.main import create_app

    _, client1 = clean_app_factory()
    headers = {"X-User-ID": "alice"}
    with client1:
        note_res = client1.post(
            "/notes",
            json={"content": "I promised Priya the roadmap by 30 December 2026."},
            headers=headers,
        )
        assert note_res.status_code == 201
        ext_res = client1.post(
            f"/notes/{note_res.json()['id']}/extract",
            json={"mode": "rules"},
            headers=headers,
        )
        assert ext_res.status_code == 200
        cand_id = ext_res.json()["candidates"][0]["id"]
        confirm_res = client1.post(
            f"/candidates/{cand_id}/confirm",
            json={"task_title": "Ship roadmap"},
            headers={**headers, "Idempotency-Key": "restart-replay-key"},
        )
        assert confirm_res.status_code == 201
        assert confirm_res.headers["etag"] == '"1"'
        original = confirm_res.json()
        assert original["idempotency_replayed"] is False

    reset_engine()
    restarted_app = create_app(settings=db_settings)
    with TestClient(restarted_app) as client2:
        replay_res = client2.post(
            f"/candidates/{cand_id}/confirm",
            json={"task_title": "Ship roadmap"},
            headers={**headers, "Idempotency-Key": "restart-replay-key"},
        )
        assert replay_res.status_code == 201
        assert replay_res.headers["etag"] == '"1"'
        replayed = replay_res.json()
        assert replayed["idempotency_replayed"] is True
        assert replayed["commitment"]["id"] == original["commitment"]["id"]
        assert replayed["task"]["id"] == original["task"]["id"]

    with get_session_factory()() as session:
        assert session.execute(select(func.count(Commitment.id))).scalar_one() == 1
        assert session.execute(select(func.count(Task.id))).scalar_one() == 1
        assert session.execute(select(func.count(IdempotencyKey.id))).scalar_one() == 1
        assert (
            session.execute(
                select(func.count(ChangeEvent.id)).where(
                    ChangeEvent.event_type == "commitment_confirmed"
                )
            ).scalar_one()
            == 1
        )
