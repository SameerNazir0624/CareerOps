"""Persist owner-scoped assistant conversations and messages."""

from alembic import op
from careerops.models import metadata

revision = "0004_ai_conversations"
down_revision = "0003_user_job_application_url"
branch_labels = None
depends_on = None


def upgrade() -> None:
    metadata.create_all(bind=op.get_bind(), checkfirst=True)


def downgrade() -> None:
    # Keep user conversation history when rolling back an application version.
    pass
