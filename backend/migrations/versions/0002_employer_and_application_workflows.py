"""Add employer registry, user supplied jobs, and resumable workflow records."""

from alembic import op
from sqlalchemy import Column, Integer, inspect

from careerops.models import metadata

revision = "0002_employer_workflows"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    metadata.create_all(bind=bind, checkfirst=True)
    columns = {column["name"] for column in inspect(bind).get_columns("pending_tasks")}
    if "workflow_id" not in columns:
        with op.batch_alter_table("pending_tasks") as batch:
            batch.add_column(Column("workflow_id", Integer))
            batch.create_foreign_key("fk_pending_tasks_workflow_id_application_workflows", "application_workflows", ["workflow_id"], ["id"])


def downgrade() -> None:
    # Retain candidate and application records on downgrade.
    pass
