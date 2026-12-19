"""Add private, owner-scoped candidate documents, facts, conflicts and preferences."""

from alembic import op
from careerops.models import metadata

revision = "0005_candidate_knowledge_base"
down_revision = "0004_ai_conversations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    metadata.create_all(bind=op.get_bind(), checkfirst=True)


def downgrade() -> None:
    # Candidate documents and confirmed facts are retained on downgrade.
    pass
