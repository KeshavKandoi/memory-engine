from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261225_initial"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "notes",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.String(length=128), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reference_date", sa.Date(), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revocation_reason", sa.String(length=512), nullable=True),
        sa.CheckConstraint("char_length(content) > 0", name="ck_notes_content_non_empty"),
        sa.CheckConstraint(
            "(revoked_at IS NULL AND revocation_reason IS NULL) OR (revoked_at IS NOT NULL)",
            name="ck_notes_revocation_consistency",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "id", name="uq_notes_user_id"),
    )
    op.create_index(
        "ix_notes_user_created_at",
        "notes",
        ["user_id", sa.text("created_at DESC")],
        unique=False,
    )

    op.create_table(
        "candidates",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.String(length=128), nullable=False),
        sa.Column("source_note_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("extraction_method", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column(
            "routing_reasons",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "conflict_details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("span_start", sa.Integer(), nullable=False),
        sa.Column("span_end", sa.Integer(), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("span_start >= 0 AND span_end > span_start", name="ck_candidates_span"),
        sa.CheckConstraint(
            "extraction_method IN ('rules', 'model', 'hybrid')",
            name="ck_candidates_method",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'confirmed', 'ambiguous', 'rejected', 'invalidated')",
            name="ck_candidates_status",
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "source_note_id"],
            ["notes.user_id", "notes.id"],
            name="fk_candidates_user_note",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "id", name="uq_candidates_user_id"),
        sa.UniqueConstraint(
            "user_id",
            "source_note_id",
            "fingerprint",
            name="uq_candidates_user_note_fingerprint",
        ),
    )
    op.create_index(
        "ix_candidates_user_note_status",
        "candidates",
        ["user_id", "source_note_id", "status"],
        unique=False,
    )

    op.create_table(
        "candidate_fields",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.String(length=128), nullable=False),
        sa.Column("candidate_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("field_name", sa.String(length=32), nullable=False),
        sa.Column("raw_value", sa.Text(), nullable=True),
        sa.Column("normalized_value", sa.Text(), nullable=True),
        sa.Column("source_note_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("span_start", sa.Integer(), nullable=True),
        sa.Column("span_end", sa.Integer(), nullable=True),
        sa.Column("value_status", sa.String(length=32), nullable=False),
        sa.Column("extraction_method", sa.String(length=32), nullable=False),
        sa.Column("validation_error", sa.String(length=256), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "field_name IN ('promisor', 'recipient', 'item', 'due_date')",
            name="ck_candidate_fields_name",
        ),
        sa.CheckConstraint(
            "value_status IN ('extracted', 'unknown', 'ambiguous', 'invalid')",
            name="ck_candidate_fields_status",
        ),
        sa.CheckConstraint(
            "extraction_method IN ('rules', 'model', 'hybrid')",
            name="ck_candidate_fields_method",
        ),
        sa.CheckConstraint(
            "(value_status = 'unknown' AND normalized_value IS NULL AND source_note_id IS NULL "
            "AND span_start IS NULL AND span_end IS NULL) OR "
            "(value_status != 'unknown' AND source_note_id IS NOT NULL AND span_start IS NOT NULL "
            "AND span_end IS NOT NULL AND span_start >= 0 AND span_end > span_start)",
            name="ck_candidate_fields_evidence",
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "candidate_id"],
            ["candidates.user_id", "candidates.id"],
            name="fk_candidate_fields_user_candidate",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "source_note_id"],
            ["notes.user_id", "notes.id"],
            name="fk_candidate_fields_user_note",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "user_id",
            "candidate_id",
            "field_name",
            name="uq_candidate_fields_user_candidate_field",
        ),
    )

    op.create_table(
        "commitments",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.String(length=128), nullable=False),
        sa.Column("candidate_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("origin_note_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("origin_span_start", sa.Integer(), nullable=False),
        sa.Column("origin_span_end", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("promisor_value", sa.Text(), nullable=True),
        sa.Column("recipient_value", sa.Text(), nullable=True),
        sa.Column("item_value", sa.Text(), nullable=True),
        sa.Column("due_date_value", sa.Date(), nullable=True),
        sa.Column("due_date_status", sa.String(length=32), nullable=False),
        sa.Column("support_status", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("version >= 1", name="ck_commitments_version_positive"),
        sa.CheckConstraint(
            "origin_span_start >= 0 AND origin_span_end > origin_span_start",
            name="ck_commitments_origin_span",
        ),
        sa.CheckConstraint(
            "status IN ('confirmed', 'completed', 'unsupported', 'cancelled')",
            name="ck_commitments_status",
        ),
        sa.CheckConstraint(
            "due_date_status IN ('known', 'unknown', 'unsupported')",
            name="ck_commitments_due_date_status",
        ),
        sa.CheckConstraint(
            "support_status IN ('supported', 'revoked_origin', 'missing_required_evidence')",
            name="ck_commitments_support_status",
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "candidate_id"],
            ["candidates.user_id", "candidates.id"],
            name="fk_commitments_user_candidate",
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "origin_note_id"],
            ["notes.user_id", "notes.id"],
            name="fk_commitments_user_origin_note",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("candidate_id", name="uq_commitments_candidate_id"),
        sa.UniqueConstraint("user_id", "id", name="uq_commitments_user_id"),
    )
    op.create_index(
        "ix_commitments_user_brief",
        "commitments",
        ["user_id", "support_status", "status", "due_date_value", "id"],
        unique=False,
    )
    op.create_index(
        "ix_commitments_user_origin_note",
        "commitments",
        ["user_id", "origin_note_id"],
        unique=False,
    )

    op.create_table(
        "commitment_fields",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.String(length=128), nullable=False),
        sa.Column("commitment_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("field_name", sa.String(length=32), nullable=False),
        sa.Column("revision_number", sa.Integer(), nullable=False),
        sa.Column("raw_value", sa.Text(), nullable=True),
        sa.Column("normalized_value", sa.Text(), nullable=True),
        sa.Column("source_note_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("span_start", sa.Integer(), nullable=True),
        sa.Column("span_end", sa.Integer(), nullable=True),
        sa.Column("change_source", sa.String(length=32), nullable=False),
        sa.Column("value_status", sa.String(length=32), nullable=False),
        sa.Column("is_current", sa.Boolean(), server_default=sa.text("TRUE"), nullable=False),
        sa.Column("superseded_by_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "field_name IN ('promisor', 'recipient', 'item', 'due_date')",
            name="ck_commitment_fields_name",
        ),
        sa.CheckConstraint("revision_number >= 1", name="ck_commitment_fields_rev_positive"),
        sa.CheckConstraint(
            "change_source IN ('confirmation', 'correction', 'manual_edit', 'revocation')",
            name="ck_commitment_fields_change_source",
        ),
        sa.CheckConstraint(
            "value_status IN ('supported', 'unknown', 'unsupported')",
            name="ck_commitment_fields_value_status",
        ),
        sa.CheckConstraint(
            "(source_note_id IS NULL AND span_start IS NULL AND span_end IS NULL) OR "
            "(source_note_id IS NOT NULL AND span_start IS NOT NULL AND span_end IS NOT NULL "
            "AND span_start >= 0 AND span_end > span_start)",
            name="ck_commitment_fields_evidence",
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "commitment_id"],
            ["commitments.user_id", "commitments.id"],
            name="fk_commitment_fields_user_commitment",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "source_note_id"],
            ["notes.user_id", "notes.id"],
            name="fk_commitment_fields_user_note",
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "superseded_by_id"],
            ["commitment_fields.user_id", "commitment_fields.id"],
            name="fk_commitment_fields_superseded_by",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "user_id",
            "commitment_id",
            "field_name",
            "revision_number",
            name="uq_commitment_fields_revision",
        ),
        sa.UniqueConstraint("user_id", "id", name="uq_commitment_fields_user_id"),
    )
    op.create_index(
        "uq_commitment_fields_current",
        "commitment_fields",
        ["user_id", "commitment_id", "field_name"],
        unique=True,
        postgresql_where=sa.text("is_current = TRUE"),
    )
    op.create_index(
        "ix_commitment_fields_current_note",
        "commitment_fields",
        ["user_id", "source_note_id"],
        unique=False,
        postgresql_where=sa.text("is_current = TRUE AND source_note_id IS NOT NULL"),
    )

    op.create_table(
        "tasks",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.String(length=128), nullable=False),
        sa.Column("commitment_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=32), server_default=sa.text("'open'"), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('open', 'completed', 'cancelled')",
            name="ck_tasks_status",
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "commitment_id"],
            ["commitments.user_id", "commitments.id"],
            name="fk_tasks_user_commitment",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("commitment_id", name="uq_tasks_commitment_id"),
        sa.UniqueConstraint("user_id", "id", name="uq_tasks_user_id"),
    )
    op.create_index(
        "ix_tasks_user_status_due",
        "tasks",
        ["user_id", "status", "due_date"],
        unique=False,
    )

    op.create_table(
        "idempotency_keys",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.String(length=128), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column("operation", sa.String(length=64), nullable=False),
        sa.Column("request_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("response_status", sa.Integer(), nullable=False),
        sa.Column("response_body", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("resource_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "idempotency_key", name="uq_idempotency_user_key"),
    )
    op.create_index(
        "ix_idempotency_user_created_at",
        "idempotency_keys",
        ["user_id", sa.text("created_at DESC")],
        unique=False,
    )

    op.create_table(
        "user_change_cursors",
        sa.Column("user_id", sa.String(length=128), nullable=False),
        sa.Column("last_position", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("last_position >= 0", name="ck_user_change_cursors_pos"),
        sa.PrimaryKeyConstraint("user_id"),
    )

    op.create_table(
        "change_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.String(length=128), nullable=False),
        sa.Column("position", sa.BigInteger(), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("entity_type", sa.String(length=32), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("entity_version", sa.Integer(), nullable=True),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("position >= 1", name="ck_change_events_position_positive"),
        sa.CheckConstraint(
            "event_type IN ('note_created', 'note_revoked', 'commitment_confirmed', "
            "'commitment_updated', 'commitment_corrected', 'commitment_revoked')",
            name="ck_change_events_event_type",
        ),
        sa.CheckConstraint(
            "entity_type IN ('note', 'commitment', 'task')",
            name="ck_change_events_entity_type",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "position", name="uq_change_events_user_position"),
    )
    op.create_index(
        "ix_change_events_user_position",
        "change_events",
        ["user_id", "position"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_change_events_user_position", table_name="change_events")
    op.drop_table("change_events")
    op.drop_table("user_change_cursors")
    op.drop_index("ix_idempotency_user_created_at", table_name="idempotency_keys")
    op.drop_table("idempotency_keys")
    op.drop_index("ix_tasks_user_status_due", table_name="tasks")
    op.drop_table("tasks")
    op.drop_index("ix_commitment_fields_current_note", table_name="commitment_fields")
    op.drop_index("uq_commitment_fields_current", table_name="commitment_fields")
    op.drop_table("commitment_fields")
    op.drop_index("ix_commitments_user_origin_note", table_name="commitments")
    op.drop_index("ix_commitments_user_brief", table_name="commitments")
    op.drop_table("commitments")
    op.drop_table("candidate_fields")
    op.drop_index("ix_candidates_user_note_status", table_name="candidates")
    op.drop_table("candidates")
    op.drop_index("ix_notes_user_created_at", table_name="notes")
    op.drop_table("notes")
