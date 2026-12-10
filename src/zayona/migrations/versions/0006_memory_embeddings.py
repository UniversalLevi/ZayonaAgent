"""Add optional embedding columns to memory_entries for semantic search.

Revision ID: 0006
Revises: 0005
"""

from alembic import op
import sqlalchemy as sa

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("memory_entries", sa.Column("embedding", sa.Text(), nullable=True))  # JSON list[float]
    op.add_column("memory_entries", sa.Column("embedding_model", sa.String(100), nullable=True))


def downgrade() -> None:
    op.drop_column("memory_entries", "embedding_model")
    op.drop_column("memory_entries", "embedding")
