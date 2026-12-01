"""The hub's database (roadmap D17): one database for all of sublevels' data, from one URL.

``SUBLEVELS_DB_URL`` names it. Without one, a hub with a data directory keeps
``<data_dir>/sublevels.sqlite3``, and a hub with neither keeps everything in memory, for the run,
with no database at all. The backends:

- SQLite in a file, ``sqlite+aiosqlite:///PATH`` (or ``sqlite:///PATH``), and in memory,
  ``sqlite+aiosqlite://`` (one connection, shared);
- PostgreSQL, ``postgresql+asyncpg://`` (or ``postgresql://``): sublevels' tables live in their own
  schema, ``SUBLEVELS_DB_SCHEMA`` (``sublevels``), made when it is missing;
- MySQL and MariaDB, ``mysql+aiomysql://`` (or ``mysql://``, ``mariadb://``): sublevels' tables live
  in the database the URL names, which is MySQL's schema.

TX.WTF runs against the same server with its own schema (PostgreSQL), its own database (MySQL) or
its own file (SQLite): see :func:`txwtf_url`.

**Database I/O never blocks the hub.** The database has a thread of its own, with its own event
loop, and SQLAlchemy's async engine on it (aiosqlite, asyncpg, aiomysql). The hub's loop only
queues work for it:

- :meth:`Database.write` queues a row (a connection, an operator-log entry, an analytics value),
  and :meth:`Database.op` an ordered change (a ban, a document). The writer takes up to ``batch``
  of them a transaction, so a slow database delays the writes, never the hub. A failed batch is
  tried again after 0.5, 1, 2, 4 and 8 s, and then dropped and logged; past ``max_queued`` waiting
  rows, new rows are dropped and counted (an op never is).
- :meth:`Database.read` runs a query on the database's loop and awaits it from any other loop.
- :meth:`Database.call` waits for one, and is for startup, shutdown, the command line and tests.

The schema is Alembic's (:mod:`sublevels.db.migrations`): :meth:`Database.prepare` brings the
database to the newest revision at startup (``SUBLEVELS_DB_UPGRADE=auto``, the default), or only
checks that it is there (``off``; then ``sublevels db upgrade`` does it).
"""

from __future__ import annotations

import asyncio
import collections
import concurrent.futures
import contextlib
import itertools
import logging
import os
import re
import threading
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit, urlunsplit

log = logging.getLogger("sublevels.db")

DEFAULT_SCHEMA = "sublevels"
DEFAULT_FILE = "sublevels.sqlite3"
VERSION_TABLE = "sublevels_alembic_version"
BATCH = 5000
MAX_QUEUED = 200_000
RETRIES = (0.5, 1.0, 2.0, 4.0, 8.0)
_SCHEMA = re.compile(r"[a-z_][a-z0-9_]{0,62}")


class DatabaseError(RuntimeError):
    pass


# -- URLs -----------------------------------------------------------------------------------------

NO_DATABASE = ("no database named: give --db URL, set SUBLEVELS_DB_URL, or --env-file the hub's "
               "environment file (its unit's EnvironmentFile). A default SQLite file would be a "
               "different database from the running hub's.")


def cli_database_url(given: str = "", env=None) -> str:
    """The database a command-line tool (``sublevels db``, ``sublevels accounts``) works on: the
    one it is given (``--db``) or ``SUBLEVELS_DB_URL``, never a default file, so it can't open
    another database than the running hub's without saying so. "" when none is named."""
    env = os.environ if env is None else env
    return resolve_url((given or env.get("SUBLEVELS_DB_URL", "")).strip())


def resolve_url(url: str = "", data_dir: str = "") -> str:
    """The async URL for ``url``, or for the data directory's file when ``url`` is empty; "" when
    there is neither (no database). Plain driver names get their async drivers."""
    url = (url or "").strip()
    if not url:
        if not data_dir:
            return ""
        os.makedirs(data_dir, exist_ok=True)
        return "sqlite+aiosqlite:///" + os.path.join(os.path.abspath(data_dir), DEFAULT_FILE)
    scheme, sep, rest = url.partition("://")
    if not sep:
        raise DatabaseError(f"{redact(url)} is not a database URL")
    base = scheme.split("+", 1)[0]
    if base == "sqlite":
        scheme = "sqlite+aiosqlite"
    elif base in ("postgresql", "postgres"):
        scheme = "postgresql+asyncpg"
    elif base in ("mysql", "mariadb"):
        scheme = "mysql+aiomysql"
        if "charset=" not in rest:
            rest += ("&" if "?" in rest else "?") + "charset=utf8mb4"
    else:
        raise DatabaseError(f"{scheme}: not a backend sublevels runs on (sqlite, postgresql, "
                            "mysql, mariadb)")
    return f"{scheme}://{rest}"


def backend(url: str) -> str:
    """``sqlite``, ``postgresql`` or ``mysql``."""
    base = url.split("://", 1)[0].split("+", 1)[0]
    return {"postgres": "postgresql", "mariadb": "mysql"}.get(base, base)


def redact(url: str) -> str:
    """The URL with its password hidden, for logs."""
    try:
        p = urlsplit(url)
    except ValueError:
        return "(a database URL)"
    if p.password is None:
        return url
    netloc = p.netloc.replace(":" + p.password + "@", ":…@", 1)
    return urlunsplit((p.scheme, netloc, p.path, p.query, p.fragment))


def is_memory(url: str) -> bool:
    if backend(url) != "sqlite":
        return False
    path = url.split("://", 1)[1].split("?", 1)[0]
    return path in ("", "/", "/:memory:")


def txwtf_url(url: str, schema: str = "txwtf") -> tuple[str, str]:
    """TX.WTF's URL and schema on the same server as sublevels' ``url``: the same server and
    credentials, with its own schema (PostgreSQL), database (MySQL) or file beside sublevels'
    (SQLite). ("", "") for an in-memory sublevels database, which TX.WTF cannot share."""
    kind = backend(url)
    if kind == "postgresql":
        return url, schema
    if kind == "mysql":
        p = urlsplit(url)
        return urlunsplit((p.scheme, p.netloc, "/" + schema, p.query, p.fragment)), ""
    if is_memory(url):
        return "", ""
    path = url.split("://", 1)[1].split("?", 1)[0]
    return f"{url.split('://', 1)[0]}://{os.path.join(os.path.dirname(path), schema)}.sqlite3", ""


# -- the database ---------------------------------------------------------------------------------

class Database:
    def __init__(self, url: str, *, schema: str = DEFAULT_SCHEMA, batch: int = BATCH,
                 max_queued: int = MAX_QUEUED, retries: tuple[float, ...] = RETRIES):
        self.url = resolve_url(url)
        self.kind = backend(self.url)
        if self.kind == "postgresql" and not _SCHEMA.fullmatch(schema):
            raise DatabaseError(f"SUBLEVELS_DB_SCHEMA {schema!r}: lower-case letters, digits "
                                "and _, at most 63")
        self.schema = schema if self.kind == "postgresql" else ""
        self.batch, self.max_queued, self.retries = batch, max_queued, retries
        self.loop: asyncio.AbstractEventLoop | None = None
        self.engine = None
        self.thread: threading.Thread | None = None
        self.pending: collections.deque = collections.deque()
        self._wake: asyncio.Event | None = None
        self._woken = False
        self._writer: asyncio.Task | None = None
        self._closing = False
        self._serial: asyncio.Lock | None = None
        self.queued = itertools.count()  # next() is atomic: rows queued from any thread
        self.written = self.dropped = self.failed = self.batches = 0
        self.last_error = ""

    def __repr__(self) -> str:
        return f"Database({redact(self.url)!r})"

    # -- the thread ------------------------------------------------------------------------------

    def start(self) -> "Database":
        if self.thread is not None:
            return self
        ready = threading.Event()
        boom: list[BaseException] = []

        def run():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self.loop = loop
            try:
                self.engine = self._make_engine()
                # In memory, every checkout is the one connection: one at a time, or a reader's
                # rollback would undo the writer's open transaction.
                self._serial = asyncio.Lock() if is_memory(self.url) else None
                self._wake = asyncio.Event()
                self._writer = loop.create_task(self._write_loop())
            except BaseException as e:  # a missing driver, a bad URL: said by start()
                boom.append(e)
                ready.set()
                loop.close()
                return
            ready.set()
            loop.run_forever()
            loop.run_until_complete(loop.shutdown_asyncgens())
            loop.close()

        self.thread = threading.Thread(target=run, name="sublevels-db", daemon=True)
        self.thread.start()
        ready.wait()
        if boom:
            self.thread = None
            raise DatabaseError(f"the database {redact(self.url)}: {boom[0]}") from boom[0]
        return self

    def _make_engine(self):
        import sqlalchemy as sa
        from sqlalchemy.ext.asyncio import create_async_engine

        kw: dict[str, Any] = {}
        if self.kind == "sqlite":
            kw["connect_args"] = {"check_same_thread": False}
            if is_memory(self.url):
                kw["poolclass"] = sa.pool.StaticPool  # one connection: one database
            else:
                path = self.url.split("://", 1)[1].split("?", 1)[0][1:]
                os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
        else:
            kw["pool_pre_ping"] = True
            kw["pool_recycle"] = 3600
        if self.kind == "postgresql":
            kw["connect_args"] = {"server_settings": {"search_path": self.schema}}
        engine = create_async_engine(self.url, **kw)
        if self.kind == "sqlite":
            @sa.event.listens_for(engine.sync_engine, "connect")
            def _pragmas(conn, _record):  # readers while the writer writes; no fsync a commit
                cur = conn.cursor()
                if not is_memory(self.url):
                    cur.execute("PRAGMA journal_mode=WAL")
                cur.execute("PRAGMA synchronous=NORMAL")
                cur.execute("PRAGMA foreign_keys=ON")
                cur.close()
        return engine

    @contextlib.asynccontextmanager
    async def connection(self, begin: bool = False):
        """A connection (in a transaction with ``begin``), on the database's loop."""
        async with self._serial if self._serial is not None else contextlib.nullcontext():
            async with (self.engine.begin() if begin else self.engine.connect()) as conn:
                yield conn

    def _in_thread(self) -> bool:
        return threading.current_thread() is self.thread

    def submit(self, fn: Callable[..., Awaitable], *args) -> concurrent.futures.Future:
        """Run coroutine function ``fn(*args)`` on the database's loop."""
        if self.loop is None:
            raise DatabaseError("the database is not started")
        return asyncio.run_coroutine_threadsafe(fn(*args), self.loop)

    def call(self, fn: Callable[..., Awaitable], *args, timeout: float | None = 120.0):
        """Wait for ``fn(*args)``: for startup, shutdown, the command line and tests, never the
        hub's loop while it serves."""
        if self._in_thread():
            raise DatabaseError("Database.call from the database's own thread")
        return self.submit(fn, *args).result(timeout)

    async def run(self, fn: Callable[..., Awaitable], *args):
        """Await ``fn(*args)``, run on the database's loop, from any other loop."""
        return await asyncio.wrap_future(self.submit(fn, *args))

    async def read(self, fn: Callable[[Any], Awaitable]):
        """Await ``fn(conn)`` with a connection, on the database's loop."""
        async def go():
            async with self.connection() as conn:
                return await fn(conn)
        return await self.run(go)

    def read_sync(self, fn: Callable[[Any], Awaitable]):
        async def go():
            async with self.connection() as conn:
                return await fn(conn)
        return self.call(go)

    # -- writes ------------------------------------------------------------------------------------

    def _enqueue(self, item: tuple) -> None:
        self.pending.append(item)
        next(self.queued)
        if not self._woken and self.loop is not None:
            self._woken = True
            try:
                self.loop.call_soon_threadsafe(self._wake.set)
            except RuntimeError:  # the loop is closed: nothing will write it
                pass

    def write(self, table, row: dict) -> None:
        """Queue ``row`` for ``table`` (a model's ``__table__``). Never blocks; past
        ``max_queued`` waiting items the row is dropped and counted."""
        if len(self.pending) >= self.max_queued:
            self.dropped += 1
            if self.dropped == 1 or self.dropped % 10000 == 0:
                log.error("database: %d row(s) dropped: the writer is %d behind (%s)",
                          self.dropped, len(self.pending), self.last_error or "slow")
            return
        self._enqueue(("row", table, _fit(table, row)))

    def op(self, fn: Callable[[Any], Awaitable]) -> None:
        """Queue ``fn(conn)``, run in order with the rows, in the writer's transaction."""
        self._enqueue(("op", fn, None))

    async def flush(self) -> None:
        """Wait (from any loop) until everything queued before now is written."""
        if self.loop is None:
            return
        done = self.loop.create_future() if self._in_thread() else concurrent.futures.Future()
        self._enqueue(("barrier", done, None))
        if self._in_thread():
            await done
        else:
            await asyncio.wrap_future(done)

    def flush_sync(self, timeout: float = 30.0) -> None:
        if self.loop is None:
            return
        done: concurrent.futures.Future = concurrent.futures.Future()
        self._enqueue(("barrier", done, None))
        try:
            done.result(timeout)
        except concurrent.futures.TimeoutError:
            log.error("database: %d write(s) still queued after %.0f s", len(self.pending),
                      timeout)

    async def _write_loop(self) -> None:
        while True:
            await self._wake.wait()
            self._wake.clear()
            self._woken = False
            while self.pending:
                n = min(len(self.pending), self.batch)
                items = [self.pending.popleft() for _ in range(n)]
                await self._write(items)
            if self._closing and not self.pending:
                return

    async def _write(self, items: list[tuple]) -> None:
        work = [i for i in items if i[0] != "barrier"]
        for attempt, wait in enumerate((0.0,) + tuple(self.retries)):
            if wait:
                await asyncio.sleep(wait)
            if not work:
                break
            try:
                async with self.connection(begin=True) as conn:
                    i = 0
                    while i < len(work):
                        kind, a, b = work[i]
                        if kind == "op":
                            await a(conn)
                            i += 1
                            continue
                        j = i
                        while j < len(work) and work[j][0] == "row" and work[j][1] is a:
                            j += 1
                        await conn.execute(a.insert(), [w[2] for w in work[i:j]])
                        i = j
                self.written += len(work)
                self.batches += 1
                self.last_error = ""
                break
            except Exception as e:
                self.last_error = f"{type(e).__name__}: {str(e)[:200]}"
                if attempt == len(self.retries):
                    await self._one_by_one(work)
                else:
                    log.warning("database: a write failed (%s); trying again in %.1f s",
                                self.last_error, self.retries[attempt])
        for kind, fut, _ in items:
            if kind == "barrier" and not fut.done():
                fut.set_result(None)

    async def _one_by_one(self, work: list[tuple]) -> None:
        """The last try: each item alone, so one bad row costs only itself."""
        for kind, a, b in work:
            try:
                async with self.connection(begin=True) as conn:
                    if kind == "op":
                        await a(conn)
                    else:
                        await conn.execute(a.insert(), [b])
                self.written += 1
            except Exception as e:
                self.failed += 1
                log.error("database: a write dropped after %d tries: %s: %s",
                          len(self.retries) + 1, type(e).__name__, str(e)[:300])

    # -- the schema ------------------------------------------------------------------------------

    def prepare(self, upgrade: str = "auto") -> str:
        """Make the schema (PostgreSQL) and bring the database to the newest revision (``auto``),
        or check that it is there (``off``). Returns the revision."""
        from . import migrations

        if upgrade not in ("auto", "off"):
            raise DatabaseError(f"SUBLEVELS_DB_UPGRADE {upgrade!r}: auto or off")
        if upgrade == "auto":
            if self.kind == "postgresql":
                self.call(self._make_schema)
            return self.call(migrations.upgrade, self)
        rev, head = self.call(migrations.current, self), migrations.head()
        if rev != head:
            raise DatabaseError(f"the database is at revision {rev or 'none'}, and this sublevels "
                                f"needs {head}: run `sublevels db upgrade` (or set "
                                "SUBLEVELS_DB_UPGRADE=auto)")
        return rev

    async def _make_schema(self) -> None:
        import sqlalchemy as sa

        async with self.connection(begin=True) as conn:
            await conn.execute(sa.text(f'CREATE SCHEMA IF NOT EXISTS "{self.schema}"'))

    # -- the end ---------------------------------------------------------------------------------

    def close(self, timeout: float = 30.0) -> None:
        """Write what is queued, then stop the thread."""
        if self.thread is None or self.loop is None:
            return
        self.flush_sync(timeout)
        self._closing = True

        async def stop():
            self._wake.set()
            if self._writer is not None:
                try:
                    await asyncio.wait_for(self._writer, 5)
                except (asyncio.TimeoutError, Exception):
                    pass
            await self.engine.dispose()

        try:
            asyncio.run_coroutine_threadsafe(stop(), self.loop).result(timeout)
        except Exception as e:
            log.warning("database: closing: %s", e)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(timeout)
        self.thread = None

    def stats(self) -> dict:
        return {"backend": self.kind, "schema": self.schema or None,
                "queued": len(self.pending), "written": self.written, "dropped": self.dropped,
                "failed": self.failed, "batches": self.batches,
                "last_error": self.last_error or None}


_LENGTHS: dict = {}


def _str_length(t) -> int:
    """A string column's length (SQLModel's AutoString is a String underneath), else 0."""
    import sqlalchemy as sa

    impl = getattr(t, "impl_instance", None) or getattr(t, "impl", None)
    for x in (t, impl):
        if isinstance(x, sa.String) and not isinstance(x, sa.Text) and x.length:
            return x.length
    return 0


def _fit(table, row: dict) -> dict:
    """``row`` with its strings cut to their columns' lengths (PostgreSQL and strict MySQL refuse
    a longer one, and with it the batch)."""
    lengths = _LENGTHS.get(table.name)
    if lengths is None:
        lengths = _LENGTHS[table.name] = {c.name: n for c in table.columns
                                           if (n := _str_length(c.type))}
    for k, n in lengths.items():
        v = row.get(k)
        if isinstance(v, str) and len(v) > n:
            row = {**row, k: v[:n]}
    return row


def open_database(cfg):
    """The hub's database (D17): started, migrated (or checked), and with the files sublevels
    kept before D17 imported; None when there is no data directory and no SUBLEVELS_DB_URL."""
    from .legacy import import_files, legacy_files

    url = resolve_url(cfg.db_url, cfg.data_dir)
    if not url:
        log.info("database: none (no data directory and no SUBLEVELS_DB_URL): bans, documents "
                 "and the topic last for the run, and connections are not logged")
        return None
    db = Database(url, schema=cfg.db_schema).start()
    try:
        rev = db.prepare(cfg.db_upgrade)
        db.call(import_files, db, legacy_files(cfg.data_dir, cfg.accounts_file))
    except BaseException:
        db.close()
        raise
    log.info("database: %s%s, at revision %s", redact(url),
             f" (schema {db.schema})" if db.schema else "", rev)
    return db
