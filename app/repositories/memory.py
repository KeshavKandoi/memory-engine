from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, or_, select, union
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models.entities import (
    Candidate,
    CandidateField,
    ChangeEvent,
    Commitment,
    CommitmentField,
    IdempotencyKey,
    Note,
    Task,
    UserChangeCursor,
)


def utc_now() -> datetime:
    return datetime.now(UTC)


def allocate_change_position(session: Session, user_id: str, now: datetime) -> int:
    stmt = (
        pg_insert(UserChangeCursor)
        .values(user_id=user_id, last_position=1, updated_at=now)
        .on_conflict_do_update(
            index_elements=[UserChangeCursor.user_id],
            set_={
                "last_position": UserChangeCursor.last_position + 1,
                "updated_at": now,
            },
        )
        .returning(UserChangeCursor.last_position)
    )
    return int(session.execute(stmt).scalar_one())


def append_change_event(
    session: Session,
    *,
    user_id: str,
    event_type: str,
    entity_type: str,
    entity_id: UUID,
    entity_version: int | None,
    payload: dict[str, Any],
    now: datetime,
) -> ChangeEvent:
    position = allocate_change_position(session, user_id, now)
    event = ChangeEvent(
        user_id=user_id,
        position=position,
        event_type=event_type,
        entity_type=entity_type,
        entity_id=entity_id,
        entity_version=entity_version,
        payload=payload,
        created_at=now,
    )
    session.add(event)
    return event


def get_note_by_id(
    session: Session,
    user_id: str,
    note_id: UUID,
    *,
    lock_mode: str | None = None,
) -> Note | None:
    stmt = select(Note).where(Note.user_id == user_id, Note.id == note_id)
    if lock_mode == "update":
        stmt = stmt.with_for_update()
    elif lock_mode == "share":
        stmt = stmt.with_for_update(read=True)
    return session.execute(stmt).scalar_one_or_none()


def lock_notes_sorted(
    session: Session,
    user_id: str,
    note_ids: set[UUID],
    *,
    for_update: bool = False,
) -> dict[UUID, Note]:
    if not note_ids:
        return {}
    ordered_ids = sorted(note_ids)
    stmt = (
        select(Note)
        .where(Note.user_id == user_id, Note.id.in_(ordered_ids))
        .order_by(Note.id.asc())
        .with_for_update(read=not for_update)
    )
    rows = session.execute(stmt).scalars().all()
    return {row.id: row for row in rows}


def get_candidate_by_id(
    session: Session,
    user_id: str,
    candidate_id: UUID,
    *,
    for_update: bool = False,
) -> Candidate | None:
    stmt = select(Candidate).where(Candidate.user_id == user_id, Candidate.id == candidate_id)
    if for_update:
        stmt = stmt.with_for_update()
    return session.execute(stmt).scalar_one_or_none()


def get_candidate_fields(
    session: Session,
    user_id: str,
    candidate_ids: list[UUID],
) -> dict[UUID, list[CandidateField]]:
    if not candidate_ids:
        return {}
    rows = (
        session.execute(
            select(CandidateField).where(
                CandidateField.user_id == user_id,
                CandidateField.candidate_id.in_(candidate_ids),
            )
        )
        .scalars()
        .all()
    )
    grouped: dict[UUID, list[CandidateField]] = {cid: [] for cid in candidate_ids}
    for row in rows:
        grouped.setdefault(row.candidate_id, []).append(row)
    return grouped


def list_candidates_for_note(
    session: Session,
    user_id: str,
    note_id: UUID,
) -> list[Candidate]:
    return list(
        session.execute(
            select(Candidate)
            .where(Candidate.user_id == user_id, Candidate.source_note_id == note_id)
            .order_by(Candidate.span_start.asc(), Candidate.span_end.asc(), Candidate.id.asc())
        )
        .scalars()
        .all()
    )


def get_idempotency_record(
    session: Session,
    user_id: str,
    idempotency_key: str,
) -> IdempotencyKey | None:
    return session.execute(
        select(IdempotencyKey).where(
            IdempotencyKey.user_id == user_id,
            IdempotencyKey.idempotency_key == idempotency_key,
        )
    ).scalar_one_or_none()


def get_commitment_by_id(
    session: Session,
    user_id: str,
    commitment_id: UUID,
    *,
    for_update: bool = False,
) -> Commitment | None:
    stmt = select(Commitment).where(
        Commitment.user_id == user_id,
        Commitment.id == commitment_id,
    )
    if for_update:
        stmt = stmt.with_for_update()
    return session.execute(stmt).scalar_one_or_none()


def get_current_commitment_fields(
    session: Session,
    user_id: str,
    commitment_ids: list[UUID],
) -> dict[UUID, dict[str, CommitmentField]]:
    if not commitment_ids:
        return {}
    rows = (
        session.execute(
            select(CommitmentField).where(
                CommitmentField.user_id == user_id,
                CommitmentField.commitment_id.in_(commitment_ids),
                CommitmentField.is_current.is_(True),
            )
        )
        .scalars()
        .all()
    )
    grouped: dict[UUID, dict[str, CommitmentField]] = {cid: {} for cid in commitment_ids}
    for row in rows:
        grouped.setdefault(row.commitment_id, {})[row.field_name] = row
    return grouped


def get_commitment_field_revisions(
    session: Session,
    user_id: str,
    commitment_id: UUID,
) -> list[CommitmentField]:
    return list(
        session.execute(
            select(CommitmentField)
            .where(
                CommitmentField.user_id == user_id,
                CommitmentField.commitment_id == commitment_id,
            )
            .order_by(CommitmentField.field_name.asc(), CommitmentField.revision_number.asc())
        )
        .scalars()
        .all()
    )


def get_tasks_for_commitments(
    session: Session,
    user_id: str,
    commitment_ids: list[UUID],
) -> dict[UUID, Task]:
    if not commitment_ids:
        return {}
    rows = (
        session.execute(
            select(Task).where(
                Task.user_id == user_id,
                Task.commitment_id.in_(commitment_ids),
            )
        )
        .scalars()
        .all()
    )
    return {row.commitment_id: row for row in rows}


def get_affected_commitments_for_note(
    session: Session,
    user_id: str,
    note_id: UUID,
) -> list[Commitment]:
    origin_ids = select(Commitment.id.label("commitment_id")).where(
        Commitment.user_id == user_id,
        Commitment.origin_note_id == note_id,
    )
    field_ids = select(CommitmentField.commitment_id.label("commitment_id")).where(
        CommitmentField.user_id == user_id,
        CommitmentField.source_note_id == note_id,
        CommitmentField.is_current.is_(True),
    )
    affected_ids = union(origin_ids, field_ids).subquery()
    stmt = (
        select(Commitment)
        .where(
            Commitment.user_id == user_id,
            Commitment.id.in_(select(affected_ids.c.commitment_id)),
        )
        .order_by(Commitment.id.asc())
        .with_for_update()
    )
    return list(session.execute(stmt).scalars().all())


def get_pending_candidates_for_note(
    session: Session,
    user_id: str,
    note_id: UUID,
) -> list[Candidate]:
    stmt = (
        select(Candidate)
        .where(
            Candidate.user_id == user_id,
            Candidate.source_note_id == note_id,
            Candidate.status.in_(("pending", "ambiguous")),
        )
        .order_by(Candidate.id.asc())
        .with_for_update()
    )
    return list(session.execute(stmt).scalars().all())


def list_brief_commitments(
    session: Session,
    *,
    user_id: str,
    brief_date: date,
    include_overdue: bool,
) -> list[Commitment]:
    date_filter = (
        or_(Commitment.due_date_value <= brief_date, Commitment.due_date_value.is_(None))
        if include_overdue
        else or_(Commitment.due_date_value == brief_date, Commitment.due_date_value.is_(None))
    )
    stmt = (
        select(Commitment)
        .where(
            Commitment.user_id == user_id,
            Commitment.support_status == "supported",
            Commitment.status == "confirmed",
            date_filter,
        )
        .order_by(Commitment.due_date_value.asc().nulls_last(), Commitment.id.asc())
    )
    return list(session.execute(stmt).scalars().all())


def list_change_events(
    session: Session,
    *,
    user_id: str,
    after_position: int,
    limit: int,
) -> list[ChangeEvent]:
    stmt = (
        select(ChangeEvent)
        .where(ChangeEvent.user_id == user_id, ChangeEvent.position > after_position)
        .order_by(ChangeEvent.position.asc())
        .limit(limit + 1)
    )
    return list(session.execute(stmt).scalars().all())


def get_max_field_revision(
    session: Session,
    user_id: str,
    commitment_id: UUID,
    field_name: str,
) -> int:
    value = session.execute(
        select(func.coalesce(func.max(CommitmentField.revision_number), 0)).where(
            CommitmentField.user_id == user_id,
            CommitmentField.commitment_id == commitment_id,
            CommitmentField.field_name == field_name,
        )
    ).scalar_one()
    return int(value)


def get_max_field_revisions_batch(
    session: Session,
    user_id: str,
    commitment_ids: list[UUID],
) -> dict[tuple[UUID, str], int]:
    if not commitment_ids:
        return {}
    rows = session.execute(
        select(
            CommitmentField.commitment_id,
            CommitmentField.field_name,
            func.max(CommitmentField.revision_number),
        )
        .where(
            CommitmentField.user_id == user_id,
            CommitmentField.commitment_id.in_(commitment_ids),
        )
        .group_by(CommitmentField.commitment_id, CommitmentField.field_name)
    ).all()
    return {(row[0], row[1]): int(row[2]) for row in rows}
