"""Fixtures. The service and HTTP tests need only fastapi and httpx. The Host and harness tests
need pycvc (from cvcpkg: pycvc-cp312), and the harness tests libcvc S7's
``pycvc.ariadne.testing``. Without them those tests skip, unless the environment asks for them:

    SUBLEVELS_REQUIRE_PYCVC=1     fail instead of skipping when pycvc is missing
    SUBLEVELS_REQUIRE_HARNESS=1   fail instead of skipping when pycvc.ariadne.testing is missing

The ``database`` fixture is the hub's database (D17) on the backend ``SUBLEVELS_TEST_DB`` names, so
CI runs the whole suite on each:

    SUBLEVELS_TEST_DB=memory      SQLite in memory (the default)
    SUBLEVELS_TEST_DB=file        SQLite in a file, one a test
    SUBLEVELS_TEST_DB=postgresql://USER:PASS@HOST/DB   a fresh schema for the run, dropped after
    SUBLEVELS_TEST_DB=mysql://USER:PASS@HOST/DB        a fresh database for the run (USER may
                                                       make databases), dropped after

On PostgreSQL and MySQL the run's schema is migrated once, and each test starts with its tables
emptied: MySQL takes some 20 s to migrate one.
"""

from __future__ import annotations

import os
import uuid

import pytest


def _need(what: str, env: str, why: str):
    if os.environ.get(env) == "1":
        pytest.fail(f"{what}: {why} ({env}=1)")
    pytest.skip(f"{what}: {why}")


def _ariadne():
    try:
        import pycvc.ariadne as ariadne
    except ImportError as e:
        _need("pycvc.ariadne", "SUBLEVELS_REQUIRE_PYCVC", f"not importable ({e})")
    return ariadne


@pytest.fixture(scope="session")
def server():
    """The service on this process's one pycvc.ariadne Host, started (published), as
    ``python -m sublevels.server`` makes it. A program has one Host, so the session shares it."""
    _ariadne()
    from sublevels.server import build

    s = build()
    s.service.start()
    return s


@pytest.fixture(scope="session")
def harness(server):
    """libcvc S7's ServerHarness over the service's Host, publishing what the server document
    publishes."""
    try:
        from pycvc.ariadne.testing import ServerHarness
    except ImportError as e:
        _need("pycvc.ariadne.testing", "SUBLEVELS_REQUIRE_HARNESS",
              f"this pycvc has no ServerHarness (libcvc S7; {e})")
    from sublevels import NAMESPACE

    h = ServerHarness(server.host, publish=[NAMESPACE])
    yield h
    h.close()


def test_db_url(tmp_path) -> tuple[str, str]:
    """(URL, schema) for one test's database on SUBLEVELS_TEST_DB's backend."""
    spec = os.environ.get("SUBLEVELS_TEST_DB", "memory")
    name = "t_" + uuid.uuid4().hex[:12]
    if spec == "memory":
        return "sqlite+aiosqlite://", "sublevels"
    if spec == "file":
        return f"sqlite+aiosqlite:///{tmp_path / 'sublevels.sqlite3'}", "sublevels"
    if spec.split(":", 1)[0].startswith("postgres"):
        return spec, name
    if spec.split(":", 1)[0].startswith(("mysql", "mariadb")):
        base, _, _ = spec.rpartition("/")
        _admin(spec, f"CREATE DATABASE {name} CHARACTER SET utf8mb4")
        return f"{base}/{name}", ""
    raise ValueError(f"SUBLEVELS_TEST_DB {spec!r}: memory, file, or a postgresql:// or mysql:// URL")


def _admin(url: str, sql: str) -> None:
    import sqlalchemy as sa

    from sublevels.db import Database

    db = Database(url).start()
    try:
        async def go():
            async with db.connection(begin=True) as conn:
                await conn.execute(sa.text(sql))
        db.call(go)
    finally:
        db.close()


def make_database(url: str, schema: str):
    from sublevels.db import Database

    db = Database(url, schema=schema or "sublevels").start()
    db.prepare()
    return db


def drop_database(db) -> None:
    import sqlalchemy as sa

    if db.kind == "postgresql":
        async def go():
            async with db.connection(begin=True) as conn:
                await conn.execute(sa.text(f'DROP SCHEMA IF EXISTS "{db.schema}" CASCADE'))
        db.call(go)
        db.close()
    elif db.kind == "mysql":
        name = db.url.rsplit("/", 1)[1].split("?", 1)[0]
        db.close()
        _admin(os.environ["SUBLEVELS_TEST_DB"], f"DROP DATABASE IF EXISTS {name}")
    else:
        db.close()


def _empty(db) -> None:
    from sublevels.db.models import metadata

    async def go():
        async with db.connection(begin=True) as conn:
            for t in reversed(metadata.sorted_tables):
                await conn.execute(t.delete())
    db.call(go)


@pytest.fixture(scope="session")
def _server_database(tmp_path_factory):
    if os.environ.get("SUBLEVELS_TEST_DB", "memory") in ("memory", "file"):
        yield None
        return
    pytest.importorskip("sqlmodel")
    pytest.importorskip("alembic")
    db = make_database(*test_db_url(tmp_path_factory.mktemp("db")))
    try:
        yield db
    finally:
        drop_database(db)


@pytest.fixture
def database(tmp_path, _server_database):
    """The hub's database, started and at the newest revision, on SUBLEVELS_TEST_DB's backend."""
    pytest.importorskip("sqlmodel")
    pytest.importorskip("alembic")
    if _server_database is not None:
        _empty(_server_database)
        yield _server_database
        _server_database.flush_sync()
        return
    db = make_database(*test_db_url(tmp_path))
    try:
        yield db
    finally:
        drop_database(db)
