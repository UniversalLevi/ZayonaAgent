"""Skills (reusable prompt templates) and scheduled tasks.

Revision ID: 0004
Revises: 0003
"""

from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"


def upgrade() -> None:
    # Named, reusable prompt templates the user (or agent) can invoke by name.
    op.create_table(
        "skills",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False, unique=True),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("prompt", sa.Text(), nullable=False),
        sa.Column("system_prompt", sa.Text(), nullable=True),  # None → use global default
        sa.Column("tools_json", sa.Text(), nullable=False, server_default="[]"),  # JSON list of allowed tool names; [] = all
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    # (unique=True on "name" already creates an implicit index; no explicit index needed)

    # Scheduled agent tasks: fire a skill (or raw prompt) on a schedule.
    op.create_table(
        "scheduled_tasks",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("prompt", sa.Text(), nullable=False),          # what to send
        sa.Column("skill_id", sa.String(36), nullable=True),     # optional skill to load first
        sa.Column("model", sa.String(100), nullable=True),       # None → default
        sa.Column("schedule_type", sa.String(16), nullable=False),   # interval | daily | once
        sa.Column("interval_s", sa.Integer(), nullable=True),    # for interval tasks
        sa.Column("time_of_day", sa.String(5), nullable=True),   # "HH:MM" for daily tasks
        sa.Column("run_at", sa.DateTime(), nullable=True),       # for one-shot tasks (UTC)
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column("last_run_at", sa.DateTime(), nullable=True),
        sa.Column("next_run_at", sa.DateTime(), nullable=True),
        sa.Column("last_status", sa.String(20), nullable=True),  # completed|failed|cancelled|skipped
        sa.Column("last_result", sa.Text(), nullable=True),      # short summary from last run
        sa.Column("run_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )

    # Notification log: a lightweight feed the dashboard polls.
    op.create_table(
        "notifications",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("kind", sa.String(32), nullable=False),   # task_run | task_error | info
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("body", sa.Text(), nullable=False, server_default=""),
        sa.Column("read", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_notifications_created_at", "notifications", ["created_at"])


def downgrade() -> None:
    op.drop_table("notifications")
    op.drop_table("scheduled_tasks")
    op.drop_table("skills")
