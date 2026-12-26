"""Recover caller labels recorded before tasks had a title source."""

from alembic import op

revision = "20261226_restore_task_labels"
down_revision = "20261226_task_title_source"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Match the original canonical confirmation request, even if the label equals a generated title.
    op.execute(
        """
        WITH labels AS (
            UPDATE tasks t SET title_source = 'user_label'
            FROM commitments c JOIN idempotency_keys k
              ON (k.user_id, k.resource_id) = (c.user_id, c.id)
            WHERE (t.user_id, t.commitment_id) = (c.user_id, c.id)
              AND k.operation = 'confirm_candidate'
              AND k.response_body #>> '{task,title_source}' IS NULL
              AND k.request_fingerprint = encode(sha256(convert_to(
                  '{"operation":"confirm_candidate","payload":{"task_title":'
                  || to_json(k.response_body #>> '{task,title}')::text
                  || '},"target_id":"' || c.candidate_id::text || '"}', 'UTF8')), 'hex')
            RETURNING k.id
        )
        UPDATE idempotency_keys k
        SET response_body = jsonb_set(
            jsonb_set(k.response_body, '{task,title_source}', '"user_label"'),
            '{commitment,task,title_source}', '"user_label"')
        FROM labels WHERE k.id = labels.id
        """
    )


def downgrade() -> None:
    # The prior schema supports user labels. Preserve recovered provenance.
    pass
