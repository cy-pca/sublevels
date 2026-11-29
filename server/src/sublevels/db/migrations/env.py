"""Alembic's environment for sublevels' database: run through ``sublevels.db.migrations``, which
hands it a connection (on the async engine, through ``run_sync``), never from alembic.ini."""

from alembic import context

from sublevels.db import VERSION_TABLE
from sublevels.db.models import metadata

conn = context.config.attributes.get("connection")
if conn is None:
    raise RuntimeError("sublevels' migrations run through `python -m sublevels.db upgrade`")
context.configure(connection=conn, target_metadata=metadata, version_table=VERSION_TABLE,
                  render_as_batch=conn.dialect.name == "sqlite", compare_type=True)
with context.begin_transaction():
    context.run_migrations()
