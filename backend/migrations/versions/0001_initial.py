"""Create CareerOps tables for local and hosted databases."""
from alembic import op
from sqlalchemy import inspect
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from careerops.models import metadata

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None

def upgrade() -> None:
    bind = op.get_bind()
    # Adopt an existing local CareerOps SQLite database without dropping its data.
    metadata.create_all(bind=bind, checkfirst=True)
    existing = set(inspect(bind).get_table_names())
    if "jobs" in existing:
        columns = {column["name"] for column in inspect(bind).get_columns("jobs")}
        additions = {
            "department": "TEXT NOT NULL DEFAULT ''",
            "description_html": "TEXT NOT NULL DEFAULT ''",
            "source_provider": "TEXT NOT NULL DEFAULT 'fixture'",
            "source_board_id": "TEXT NOT NULL DEFAULT ''",
            "source_url": "TEXT NOT NULL DEFAULT ''",
            "fetched_at": "TEXT NOT NULL DEFAULT ''",
        }
        for name, declaration in additions.items():
            if name not in columns:
                op.execute(f"ALTER TABLE jobs ADD COLUMN {name} {declaration}")
    if "candidate_facts" in existing:
        columns = {column["name"] for column in inspect(bind).get_columns("candidate_facts")}
        if "updated_at" not in columns:
            op.execute("ALTER TABLE candidate_facts ADD COLUMN updated_at TEXT NOT NULL DEFAULT ''")

def downgrade() -> None:
    # Keep user data intact; this initial migration is intentionally irreversible.
    pass
