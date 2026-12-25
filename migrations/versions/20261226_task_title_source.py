from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261226_task_title_source"
down_revision: str | None = "20261226_drop_dup_change_idx"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {col["name"] for col in inspector.get_columns("tasks")}
    if "title_source" not in columns:
        op.add_column(
            "tasks",
            sa.Column(
                "title_source",
                sa.String(length=32),
                nullable=False,
                server_default=sa.text("'generated'"),
            ),
        )
    constraints = {ck["name"] for ck in inspector.get_check_constraints("tasks")}
    if "ck_tasks_title_source" not in constraints:
        op.create_check_constraint(
            "ck_tasks_title_source",
            "tasks",
            "title_source IN ('generated', 'user_label')",
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    constraints = {ck["name"] for ck in inspector.get_check_constraints("tasks")}
    if "ck_tasks_title_source" in constraints:
        op.drop_constraint("ck_tasks_title_source", "tasks", type_="check")
    columns = {col["name"] for col in inspector.get_columns("tasks")}
    if "title_source" in columns:
        op.drop_column("tasks", "title_source")
