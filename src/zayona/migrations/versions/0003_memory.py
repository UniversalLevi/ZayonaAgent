"""Persistent memory store with FTS5 search.

Revision ID: 0003
Revises: 0002
"""

from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "memory_entries",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("key", sa.String(200), nullable=False, unique=True),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("tags", sa.Text(), nullable=False, server_default="[]"),  # JSON list
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    # (unique=True on the column already creates an implicit index)

    # FTS5 virtual table for full-text search (raw SQL — SQLAlchemy has no FTS5 DDL)
    op.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
            key,
            value,
            content=memory_entries,
            content_rowid=id,
            tokenize='unicode61 remove_diacritics 1'
        )
    """)
    # Keep FTS in sync via triggers
    op.execute("""
        CREATE TRIGGER memory_fts_insert AFTER INSERT ON memory_entries BEGIN
            INSERT INTO memory_fts(rowid, key, value) VALUES (new.id, new.key, new.value);
        END
    """)
    op.execute("""
        CREATE TRIGGER memory_fts_delete AFTER DELETE ON memory_entries BEGIN
            INSERT INTO memory_fts(memory_fts, rowid, key, value) VALUES ('delete', old.id, old.key, old.value);
        END
    """)
    op.execute("""
        CREATE TRIGGER memory_fts_update AFTER UPDATE ON memory_entries BEGIN
            INSERT INTO memory_fts(memory_fts, rowid, key, value) VALUES ('delete', old.id, old.key, old.value);
            INSERT INTO memory_fts(rowid, key, value) VALUES (new.id, new.key, new.value);
        END
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS memory_fts_update")
    op.execute("DROP TRIGGER IF EXISTS memory_fts_delete")
    op.execute("DROP TRIGGER IF EXISTS memory_fts_insert")
    op.execute("DROP TABLE IF EXISTS memory_fts")
    op.drop_table("memory_entries")
