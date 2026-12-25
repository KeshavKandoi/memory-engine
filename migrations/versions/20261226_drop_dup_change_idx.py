from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261226_drop_dup_change_idx"
down_revision: str | None = "20261225_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    index_names = {idx["name"] for idx in inspector.get_indexes("change_events")}
    if "ix_change_events_user_position" in index_names:
        op.drop_index("ix_change_events_user_position", table_name="change_events")


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    index_names = {idx["name"] for idx in inspector.get_indexes("change_events")}
    if "ix_change_events_user_position" not in index_names:
        op.create_index(
            "ix_change_events_user_position",
            "change_events",
            ["user_id", "position"],
            unique=False,
        )
