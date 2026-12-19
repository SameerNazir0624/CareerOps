"""Store an optional user-provided employer application URL."""

from alembic import op
from sqlalchemy import Column, Text, inspect

revision = "0003_user_job_application_url"
down_revision = "0002_employer_workflows"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {column["name"] for column in inspect(bind).get_columns("user_submitted_jobs")}
    if "application_url" not in columns:
        with op.batch_alter_table("user_submitted_jobs") as batch:
            batch.add_column(Column("application_url", Text, nullable=True))


def downgrade() -> None:
    # Preserve user-supplied job records and links on downgrade.
    pass
