import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Note(Base):
    __tablename__ = "notes"
    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_notes_user_id"),
        CheckConstraint("char_length(content) > 0", name="ck_notes_content_non_empty"),
        CheckConstraint(
            "(revoked_at IS NULL AND revocation_reason IS NULL) OR (revoked_at IS NOT NULL)",
            name="ck_notes_revocation_consistency",
        ),
        Index("ix_notes_user_created_at", "user_id", text("created_at DESC")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reference_date: Mapped[date] = mapped_column(Date, nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revocation_reason: Mapped[str | None] = mapped_column(String(512), nullable=True)


class Candidate(Base):
    __tablename__ = "candidates"
    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_candidates_user_id"),
        UniqueConstraint(
            "user_id",
            "source_note_id",
            "fingerprint",
            name="uq_candidates_user_note_fingerprint",
        ),
        ForeignKeyConstraint(
            ["user_id", "source_note_id"],
            ["notes.user_id", "notes.id"],
            name="fk_candidates_user_note",
        ),
        CheckConstraint("span_start >= 0 AND span_end > span_start", name="ck_candidates_span"),
        CheckConstraint(
            "extraction_method IN ('rules', 'model', 'hybrid')",
            name="ck_candidates_method",
        ),
        CheckConstraint(
            "status IN ('pending', 'confirmed', 'ambiguous', 'rejected', 'invalidated')",
            name="ck_candidates_status",
        ),
        Index("ix_candidates_user_note_status", "user_id", "source_note_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False)
    source_note_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    extraction_method: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    routing_reasons: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    conflict_details: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    span_start: Mapped[int] = mapped_column(Integer, nullable=False)
    span_end: Mapped[int] = mapped_column(Integer, nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CandidateField(Base):
    __tablename__ = "candidate_fields"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "candidate_id",
            "field_name",
            name="uq_candidate_fields_user_candidate_field",
        ),
        ForeignKeyConstraint(
            ["user_id", "candidate_id"],
            ["candidates.user_id", "candidates.id"],
            ondelete="CASCADE",
            name="fk_candidate_fields_user_candidate",
        ),
        ForeignKeyConstraint(
            ["user_id", "source_note_id"],
            ["notes.user_id", "notes.id"],
            name="fk_candidate_fields_user_note",
        ),
        CheckConstraint(
            "field_name IN ('promisor', 'recipient', 'item', 'due_date')",
            name="ck_candidate_fields_name",
        ),
        CheckConstraint(
            "value_status IN ('extracted', 'unknown', 'ambiguous', 'invalid')",
            name="ck_candidate_fields_status",
        ),
        CheckConstraint(
            "extraction_method IN ('rules', 'model', 'hybrid')",
            name="ck_candidate_fields_method",
        ),
        CheckConstraint(
            "(value_status = 'unknown' AND normalized_value IS NULL AND source_note_id IS NULL "
            "AND span_start IS NULL AND span_end IS NULL) OR "
            "(value_status != 'unknown' AND source_note_id IS NOT NULL AND span_start IS NOT NULL "
            "AND span_end IS NOT NULL AND span_start >= 0 AND span_end > span_start)",
            name="ck_candidate_fields_evidence",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False)
    candidate_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    field_name: Mapped[str] = mapped_column(String(32), nullable=False)
    raw_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    normalized_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_note_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    span_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    span_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    value_status: Mapped[str] = mapped_column(String(32), nullable=False)
    extraction_method: Mapped[str] = mapped_column(String(32), nullable=False)
    validation_error: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Commitment(Base):
    __tablename__ = "commitments"
    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_commitments_user_id"),
        UniqueConstraint("candidate_id", name="uq_commitments_candidate_id"),
        ForeignKeyConstraint(
            ["user_id", "candidate_id"],
            ["candidates.user_id", "candidates.id"],
            name="fk_commitments_user_candidate",
        ),
        ForeignKeyConstraint(
            ["user_id", "origin_note_id"],
            ["notes.user_id", "notes.id"],
            name="fk_commitments_user_origin_note",
        ),
        CheckConstraint("version >= 1", name="ck_commitments_version_positive"),
        CheckConstraint(
            "origin_span_start >= 0 AND origin_span_end > origin_span_start",
            name="ck_commitments_origin_span",
        ),
        CheckConstraint(
            "status IN ('confirmed', 'completed', 'unsupported', 'cancelled')",
            name="ck_commitments_status",
        ),
        CheckConstraint(
            "due_date_status IN ('known', 'unknown', 'unsupported')",
            name="ck_commitments_due_date_status",
        ),
        CheckConstraint(
            "support_status IN ('supported', 'revoked_origin', 'missing_required_evidence')",
            name="ck_commitments_support_status",
        ),
        Index(
            "ix_commitments_user_brief",
            "user_id",
            "support_status",
            "status",
            "due_date_value",
            "id",
        ),
        Index("ix_commitments_user_origin_note", "user_id", "origin_note_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False)
    candidate_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    origin_note_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    origin_span_start: Mapped[int] = mapped_column(Integer, nullable=False)
    origin_span_end: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    promisor_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    recipient_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    item_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    due_date_value: Mapped[date | None] = mapped_column(Date, nullable=True)
    due_date_status: Mapped[str] = mapped_column(String(32), nullable=False)
    support_status: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CommitmentField(Base):
    __tablename__ = "commitment_fields"
    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_commitment_fields_user_id"),
        UniqueConstraint(
            "user_id",
            "commitment_id",
            "field_name",
            "revision_number",
            name="uq_commitment_fields_revision",
        ),
        ForeignKeyConstraint(
            ["user_id", "commitment_id"],
            ["commitments.user_id", "commitments.id"],
            ondelete="CASCADE",
            name="fk_commitment_fields_user_commitment",
        ),
        ForeignKeyConstraint(
            ["user_id", "source_note_id"],
            ["notes.user_id", "notes.id"],
            name="fk_commitment_fields_user_note",
        ),
        ForeignKeyConstraint(
            ["user_id", "superseded_by_id"],
            ["commitment_fields.user_id", "commitment_fields.id"],
            name="fk_commitment_fields_superseded_by",
        ),
        CheckConstraint(
            "field_name IN ('promisor', 'recipient', 'item', 'due_date')",
            name="ck_commitment_fields_name",
        ),
        CheckConstraint("revision_number >= 1", name="ck_commitment_fields_rev_positive"),
        CheckConstraint(
            "change_source IN ('confirmation', 'correction', 'manual_edit', 'revocation')",
            name="ck_commitment_fields_change_source",
        ),
        CheckConstraint(
            "value_status IN ('supported', 'unknown', 'unsupported')",
            name="ck_commitment_fields_value_status",
        ),
        CheckConstraint(
            "(source_note_id IS NULL AND span_start IS NULL AND span_end IS NULL) OR "
            "(source_note_id IS NOT NULL AND span_start IS NOT NULL AND span_end IS NOT NULL "
            "AND span_start >= 0 AND span_end > span_start)",
            name="ck_commitment_fields_evidence",
        ),
        Index(
            "uq_commitment_fields_current",
            "user_id",
            "commitment_id",
            "field_name",
            unique=True,
            postgresql_where=text("is_current = TRUE"),
        ),
        Index(
            "ix_commitment_fields_current_note",
            "user_id",
            "source_note_id",
            postgresql_where=text("is_current = TRUE AND source_note_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False)
    commitment_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    field_name: Mapped[str] = mapped_column(String(32), nullable=False)
    revision_number: Mapped[int] = mapped_column(Integer, nullable=False)
    raw_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    normalized_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_note_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    span_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    span_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    change_source: Mapped[str] = mapped_column(String(32), nullable=False)
    value_status: Mapped[str] = mapped_column(String(32), nullable=False)
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("TRUE"))
    superseded_by_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_tasks_user_id"),
        UniqueConstraint("commitment_id", name="uq_tasks_commitment_id"),
        ForeignKeyConstraint(
            ["user_id", "commitment_id"],
            ["commitments.user_id", "commitments.id"],
            ondelete="CASCADE",
            name="fk_tasks_user_commitment",
        ),
        CheckConstraint(
            "status IN ('open', 'completed', 'cancelled')",
            name="ck_tasks_status",
        ),
        CheckConstraint(
            "title_source IN ('generated', 'user_label')",
            name="ck_tasks_title_source",
        ),
        Index("ix_tasks_user_status_due", "user_id", "status", "due_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False)
    commitment_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    title_source: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default=text("'generated'")
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default=text("'open'"))
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"
    __table_args__ = (
        UniqueConstraint("user_id", "idempotency_key", name="uq_idempotency_user_key"),
        Index("ix_idempotency_user_created_at", "user_id", text("created_at DESC")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    operation: Mapped[str] = mapped_column(String(64), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    response_status: Mapped[int] = mapped_column(Integer, nullable=False)
    response_body: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    resource_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class UserChangeCursor(Base):
    __tablename__ = "user_change_cursors"
    __table_args__ = (CheckConstraint("last_position >= 0", name="ck_user_change_cursors_pos"),)

    user_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    last_position: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ChangeEvent(Base):
    __tablename__ = "change_events"
    __table_args__ = (
        UniqueConstraint("user_id", "position", name="uq_change_events_user_position"),
        CheckConstraint("position >= 1", name="ck_change_events_position_positive"),
        CheckConstraint(
            "event_type IN ('note_created', 'note_revoked', 'commitment_confirmed', "
            "'commitment_updated', 'commitment_corrected', 'commitment_revoked')",
            name="ck_change_events_event_type",
        ),
        CheckConstraint(
            "entity_type IN ('note', 'commitment', 'task')",
            name="ck_change_events_entity_type",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False)
    position: Mapped[int] = mapped_column(BigInteger, nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    entity_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    entity_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
