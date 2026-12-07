"""Alembic environment. Migrations are run in-process by zayona.db.run_migrations()."""

from alembic import context

from zayona.models import Base

config = context.config
connection = config.attributes.get("connection")
if connection is None:
    raise RuntimeError("Run migrations through zayona.db.run_migrations(), not the alembic CLI.")

context.configure(connection=connection, target_metadata=Base.metadata, render_as_batch=True)
with context.begin_transaction():
    context.run_migrations()
