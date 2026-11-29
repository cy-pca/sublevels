"""sublevels' migrations (roadmap D17), with Alembic, from the first revision.

Run from the database's own loop, on its async engine (``sublevels.db.Database``), with the
connection handed to ``env.py``. The version table is ``sublevels_alembic_version``, in sublevels'
schema, so TX.WTF's own (``alembic_version``) can never be taken for it.

    python -m sublevels.db upgrade          # to the newest revision (the hub does it at startup)
    python -m sublevels.db current          # where the database is
    python -m sublevels.db check            # the models and the migrations agree
    python -m sublevels.db revision -m MSG  # a new revision, from the models (check it by hand)
"""

from __future__ import annotations

import os

HERE = os.path.dirname(os.path.abspath(__file__))


def _config(connection=None):
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", HERE)
    cfg.attributes["connection"] = connection
    return cfg


def head() -> str:
    from alembic.script import ScriptDirectory

    return ScriptDirectory.from_config(_config()).get_current_head()


def _current(conn) -> str:
    from alembic.migration import MigrationContext

    from .. import VERSION_TABLE

    return MigrationContext.configure(conn, opts={"version_table": VERSION_TABLE}) \
        .get_current_revision() or ""


async def current(db) -> str:
    async with db.connection() as conn:
        return await conn.run_sync(_current)


async def upgrade(db, target: str = "head") -> str:
    from alembic import command

    async with db.connection(begin=True) as conn:
        await conn.run_sync(lambda c: command.upgrade(_config(c), target))
    return await current(db)


async def downgrade(db, target: str) -> str:
    from alembic import command

    async with db.connection(begin=True) as conn:
        await conn.run_sync(lambda c: command.downgrade(_config(c), target))
    return await current(db)


def _diff(conn) -> list:
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    from .. import VERSION_TABLE
    from ..models import metadata

    ctx = MigrationContext.configure(conn, opts={"version_table": VERSION_TABLE,
                                                 "compare_type": True})
    return compare_metadata(ctx, metadata)


async def check(db) -> list:
    """What differs between the database (at the newest revision) and the models: [] when the
    migrations make exactly the models' tables."""
    async with db.connection() as conn:
        return await conn.run_sync(_diff)


async def revision(db, message: str) -> None:
    """Write a new revision from what the models have and ``db`` (at head) does not."""
    from alembic import command

    async with db.connection(begin=True) as conn:
        await conn.run_sync(lambda c: command.revision(_config(c), message=message,
                                                       autogenerate=True))
