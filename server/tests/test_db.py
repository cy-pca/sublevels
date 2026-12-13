"""D17: the hub's database. One URL, SQLModel models, Alembic from the first revision, a writer
that never makes the hub wait, the import of what came before, and TX.WTF on the same server.

Every test here runs on SUBLEVELS_TEST_DB's backend (conftest.py), so CI runs them on SQLite in
memory and in a file, PostgreSQL and MySQL.
"""

import asyncio
import json
import os
import sqlite3
import statistics
import time

import pytest

pytest.importorskip("sqlmodel")
pytest.importorskip("alembic")

import sqlalchemy as sa  # noqa: E402

from nmdc_client import Client  # noqa: E402
from nmdc_fakes import World  # noqa: E402
from sublevels.db import (Database, DatabaseError, backend, open_database, redact,  # noqa: E402
                          resolve_url, txwtf_url)
from sublevels.db import migrations  # noqa: E402
from sublevels.db.legacy import import_files, legacy_files  # noqa: E402
from sublevels.db.models import Ban, Connection, HublistEntry, metadata  # noqa: E402
from sublevels.hublist.store import Store  # noqa: E402
from sublevels.nmdc import Hub, HubConfig, Limits, start_listeners  # noqa: E402
from sublevels.nmdc.accounts import Accounts, hash_password, main as accounts_main  # noqa: E402


def count(db, table) -> int:
    async def go(conn):
        return (await conn.execute(sa.select(sa.func.count()).select_from(table))).scalar()
    return db.read_sync(go)


def reopen(db):
    """A second Database on the same data, as after a restart (not for SQLite in memory)."""
    if backend(db.url) == "sqlite" and db.url.rstrip("/").endswith("aiosqlite:"):
        pytest.skip("SQLite in memory: nothing outlives its Database")
    return Database(db.url, schema=db.schema or "sublevels").start()


# -- URLs -----------------------------------------------------------------------------------------

def test_urls(tmp_path):
    assert resolve_url("", "") == ""
    assert resolve_url("", str(tmp_path)) == \
        f"sqlite+aiosqlite:///{tmp_path}/sublevels.sqlite3"
    assert resolve_url("sqlite:///x.db") == "sqlite+aiosqlite:///x.db"
    assert resolve_url("postgresql://u:p@h/db") == "postgresql+asyncpg://u:p@h/db"
    assert resolve_url("postgres://u:p@h/db") == "postgresql+asyncpg://u:p@h/db"
    assert resolve_url("mysql://u:p@h/db") == "mysql+aiomysql://u:p@h/db?charset=utf8mb4"
    assert resolve_url("mariadb://h/db?x=1") == "mysql+aiomysql://h/db?x=1&charset=utf8mb4"
    with pytest.raises(DatabaseError):
        resolve_url("oracle://h/db")
    assert redact("postgresql+asyncpg://u:s3cret@h/db") == "postgresql+asyncpg://u:…@h/db"
    assert "s3cret" not in repr(Database("postgresql://u:s3cret@h/db"))
    with pytest.raises(DatabaseError, match="SCHEMA"):
        Database("postgresql://h/db", schema="Robert'); DROP")


def test_an_embedded_txwtf_gets_the_hubs_server(tmp_path, monkeypatch):
    """TX.WTF's own app (txwtf-cp312, when installed) opens the database database_env names: its
    accounts outlive a restart, on the hub's server."""
    pytest.importorskip("txwtf.api")
    from sublevels.txwtf_service import database_env

    for k in ("TXWTF_API_DB_URL", "TXWTF_DB_URL", "TXWTF_DB_SCHEMA", "TXWTF_API_JWT_SECRET",
              "TXWTF_JWT_SECRET"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("TXWTF_STORAGE_PATH", str(tmp_path / "storage"))
    (tmp_path / "storage").mkdir()
    for k, v in database_env(f"sqlite+aiosqlite:///{tmp_path}/sublevels.sqlite3", {}).items():
        monkeypatch.setenv(k, v)
    import txwtf.api as api

    opened = []
    real = api.get_engine
    monkeypatch.setattr(api, "get_engine", lambda url, **kw: opened.append(url) or real(url, **kw))
    api.create_app()
    assert opened == [f"sqlite+aiosqlite:///{tmp_path}/txwtf.sqlite3"]


def test_txwtf_on_the_same_server(tmp_path):
    from sublevels.txwtf_service import database_env

    pg = "postgresql+asyncpg://u:p@db.example/hubs"
    assert txwtf_url(pg) == (pg, "txwtf")
    assert txwtf_url("mysql+aiomysql://u:p@db.example/sublevels?charset=utf8mb4") == \
        ("mysql+aiomysql://u:p@db.example/txwtf?charset=utf8mb4", "")
    assert txwtf_url(f"sqlite+aiosqlite:///{tmp_path}/sublevels.sqlite3") == \
        (f"sqlite+aiosqlite:///{tmp_path}/txwtf.sqlite3", "")
    assert txwtf_url("sqlite+aiosqlite://") == ("", "")
    # TX.WTF's app reads TXWTF_API_DB_URL, its command line TXWTF_DB_URL: both, the same.
    assert database_env(pg, {}) == {"TXWTF_API_DB_URL": pg, "TXWTF_DB_URL": pg,
                                    "TXWTF_DB_SCHEMA": "txwtf"}
    assert database_env(pg, {"SUBLEVELS_TXWTF_DB_SCHEMA": "tx"})["TXWTF_DB_SCHEMA"] == "tx"
    own = "postgresql+asyncpg://tx@db.example/tx"
    assert database_env(pg, {"TXWTF_DB_URL": own}) == {"TXWTF_API_DB_URL": own}  # theirs wins
    assert database_env(pg, {"TXWTF_API_DB_URL": own, "TXWTF_DB_URL": own}) == {}
    # The JWT secret, likewise: one given under either name goes to both.
    got = database_env(pg, {"TXWTF_JWT_SECRET": "s"})
    assert got["TXWTF_API_JWT_SECRET"] == "s" and "TXWTF_JWT_SECRET" not in got


# -- the schema -----------------------------------------------------------------------------------

def test_the_models_and_the_migrations_agree(database):
    assert database.call(migrations.current, database) == migrations.head()
    assert database.call(migrations.check, database) == []
    assert set(metadata.tables) == {"accounts", "analytics", "bans", "connections", "dc_accounts",
                                    "dc_queue", "documents", "hublist_entries", "hublist_pings",
                                    "meta", "operator_log", "share_files"}


def test_down_and_up_again(database):
    assert database.call(migrations.downgrade, database, "base") == ""
    with pytest.raises(DatabaseError, match="sublevels db upgrade"):
        database.prepare("off")
    assert database.prepare("auto") == migrations.head()
    assert database.prepare("off") == migrations.head()


def test_0005_renames_the_stored_analytics_to_the_shared_names(database):
    """P11 §6.2: the series shared with txwtf are stored under txwtf's names, history included."""
    from sublevels.db.models import AnalyticsSample

    t = AnalyticsSample.__table__

    def metrics() -> list[str]:
        async def go(conn):
            return sorted(r[0] for r in await conn.execute(sa.select(t.c.metric)))
        return database.read_sync(go)

    assert database.call(migrations.downgrade, database, "0004") == "0004"
    old = ["users", "country.GB", "country.?", "client.EiskaltDC++", "connections.nmdc",
           "connections.nmdcs", "logins", "bytes_in", "bytes_out", "blocked.flood", "blocked.ban",
           "refusal.flood", "refusal.banned", "refusal.location", "refusal.nick_reserved",
           "refusals", "proto.in", "users.peak", "share"]
    for i, m in enumerate(old):
        database.write(t, {"hub": "main", "res": "10s", "t": 1_800_000_000.0 + i, "metric": m,
                           "value": 1.0})
    database.flush_sync()
    assert database.call(migrations.upgrade, database) == migrations.head()
    assert metrics() == sorted([
        "sessions.active", "sessions.active{country=GB}", "sessions.active{country=ZZ}",
        "clients{family=EiskaltDC++}", "connections.live{proto=nmdc}",
        "connections.live{proto=nmdcs}", "logins{result=ok}", "bytes.in", "bytes.out",
        "refusals{reason=rate_limit}", "refusals{reason=ban}", "refusals{reason=country}",
        "refusals{reason=nick_reserved}", "refusals", "proto.in", "users.peak", "share"])
    assert database.call(migrations.downgrade, database, "0004") == "0004"
    assert metrics() == sorted(m for m in old if m not in ("refusal.flood", "refusal.banned"))
    assert database.call(migrations.upgrade, database) == migrations.head()


def test_postgres_keeps_sublevels_in_its_own_schema(database):
    if database.kind != "postgresql":
        pytest.skip("PostgreSQL only")

    async def go(conn):
        rows = await conn.execute(sa.text(
            "SELECT table_schema, table_name FROM information_schema.tables "
            "WHERE table_name IN ('connections', 'sublevels_alembic_version') "
            "AND table_schema = current_schema()"))
        return {tuple(r) for r in rows}, (await conn.execute(sa.text("SHOW search_path"))).scalar()
    got, path = database.read_sync(go)
    assert got == {(database.schema, "connections"),
                   (database.schema, "sublevels_alembic_version")}
    assert path == database.schema  # nothing of sublevels' lands in public


def test_tx_wtf_models_stay_out():
    """TX.WTF's models live in SQLModel's default registry; sublevels' metadata is its own."""
    from sqlmodel import Field, SQLModel

    class Elsewhere(SQLModel, table=True):
        __tablename__ = "d17_elsewhere"
        id: int = Field(primary_key=True)
    assert "d17_elsewhere" in SQLModel.metadata.tables
    assert "d17_elsewhere" not in metadata.tables


# -- the writer -----------------------------------------------------------------------------------

def row(i, **kw):
    return {"hub": "main", "opened_at": 1000.0 + i, "closed_at": 1001.0 + i, "nick": f"u{i}",
            **kw}


def test_rows_are_batched_and_ops_keep_their_order(database):
    t = Connection.__table__
    for i in range(12000):
        database.write(t, row(i))

    async def clear(conn):
        await conn.execute(t.delete().where(t.c.nick == "u5"))
    database.op(clear)
    database.write(t, row(5))
    database.flush_sync(120)
    assert count(database, t) == 12000
    assert database.stats()["batches"] >= 3 and database.stats()["failed"] == 0


def test_a_long_string_is_cut_and_a_bad_row_costs_only_itself(database):
    t = Connection.__table__
    database.retries = (0.01,)
    database.write(t, row(1, nick="n" * 500, close_reason="r" * 500))
    database.write(t, {"opened_at": 5.0})  # no hub: refused by NOT NULL
    database.write(t, row(2))
    database.flush_sync()
    rows = database.read_sync(lambda conn: _all(conn, t))
    assert sorted(r["nick"] for r in rows) == ["n" * 64, "u2"]
    assert database.stats()["failed"] == 1


async def _all(conn, t):
    return [dict(r._mapping) for r in await conn.execute(sa.select(t))]


def test_past_the_limit_rows_are_dropped_not_waited_for(database):
    t = Connection.__table__
    db = Database(database.url, schema=database.schema or "sublevels", max_queued=10)
    # Not started: nothing writes, as with a database that has stopped answering.
    for i in range(25):
        db.write(t, row(i))
    assert len(db.pending) == 10 and db.dropped == 15


# -- never waiting for the database ---------------------------------------------------------------

def test_a_slow_database_never_delays_the_hub(database):
    """Every statement takes 300 ms. The hub's chat round trips stay at loopback speed while it
    logs connections and an operator reads the log; the writes all land afterwards."""
    slow = {"on": True, "statements": 0}

    def crawl(*_a, **_k):
        if slow["on"]:
            slow["statements"] += 1
            time.sleep(0.3)  # on the database's thread
    sa.event.listen(database.engine.sync_engine, "before_cursor_execute", crawl)

    async def go():
        hub = Hub(HubConfig(nmdc_listen="127.0.0.1:0", nmdcs_listen="off", transport="asyncio",
                            password_requires_tls=False,
                            limits=Limits(chat_lines=1000, chat_burst=1000)), db=database)
        await hub.load_async()
        listeners = await start_listeners(hub)
        port = {p: n for p, _, n in listeners.addresses()}["nmdc"]
        try:
            a, b = Client("alice"), Client("bob")
            for c in (a, b):
                await c.connect("127.0.0.1", port)
                await c.login()
            reading = asyncio.ensure_future(hub.connections(limit=50))
            t_read = time.monotonic()
            rtts = []
            for i in range(30):
                churn = Client(f"churn{i}")  # each one a row for the log, queued as it leaves
                await churn.connect("127.0.0.1", port)
                await churn.login()
                await churn.close()
                t0 = time.monotonic()
                a.send(f"<alice> ping {i}|")
                await b.read_until(lambda m, i=i: m == f"<alice> ping {i}|", timeout=5)
                rtts.append(time.monotonic() - t0)
            got = await reading
            read_took = time.monotonic() - t_read
            await a.close()
            await b.close()
            return rtts, got, read_took, hub
        finally:
            await listeners.close(hub)

    try:
        rtts, got, read_took, hub = asyncio.run(asyncio.wait_for(go(), 120))
        assert slow["statements"] > 0 and read_took >= 0.3  # the database really was slow
        assert max(rtts) < 0.15, f"chat round trips {statistics.median(rtts) * 1000:.1f} ms " \
                                 f"median, {max(rtts) * 1000:.1f} ms worst"
        assert got["kept"]
    finally:
        slow["on"] = False
    database.flush_sync(120)
    assert count(database, Connection.__table__) >= 30


# -- what survives a restart ----------------------------------------------------------------------

def test_everything_survives_a_restart(database):
    w = World(HubConfig(password_requires_tls=False), db=database)
    acc = Accounts(database)
    acc.put("Boss", hash_password("pw"), "admin")
    w.hub.bans.add("ip", "10.1.1.1", None, "spam", "boss")
    w.hub.set_document("motd", "kept motd", "boss")
    w.hub.set_topic("kept topic")
    s, _ = w.login("alice", ip="10.2.2.2")
    w.hub.disconnect(s)
    st = Store(database, clock=lambda: 1_800_000_000.0)
    st.register("dchub://hub.example:411", "1.2.3.4", {"name": "x", "users": 3})
    st.record_ping("dchub://hub.example:411", True, {"users": 4}, 1_800_000_900.0)
    database.flush_sync()
    db2 = reopen(database)
    try:
        acc2 = Accounts(db2)
        w2 = World(HubConfig(password_requires_tls=False), accounts=acc2, db=db2)
        assert acc2.role("boss") == "admin" and acc2.check("BOSS", "pw")
        assert [b.target for b in w2.hub.bans.in_force()] == ["ip:10.1.1.1"]
        assert w2.hub.documents.lines("motd") == ["kept motd"] and w2.hub.topic == "kept topic"
        assert [r["nick"] for r in w2.hub.recent] == ["alice"]  # for !info, from the log
        st2 = Store(db2, clock=lambda: 1_800_000_000.0)
        st2.load(db2.read_sync(lambda c: Store.fetch(c, 1_800_000_000.0)))
        e = st2.get("dchub://hub.example:411")
        assert e["state"] == "listed" and e["users"] == 4
        assert st2.reliability("dchub://hub.example:411") == 100.0
    finally:
        db2.close()


def test_a_ban_widens_from_the_whole_log(database):
    """The ban covers the recent connections' addresses at once, and the older ones the log has
    once the database answers."""
    class Ops:
        def is_registered(self, nick):
            return nick == "boss"

        def check(self, nick, password):
            return True

        def role(self, nick):
            return "admin" if nick == "boss" else "user"

        def is_operator(self, nick):
            return nick == "boss"

    async def go():
        w = World(HubConfig(password_requires_tls=False), accounts=Ops(), db=database)
        g, _ = w.login("guest", ip="10.3.0.1")
        gid = g.identity
        w.hub.disconnect(g)
        w.hub.connlog.record({"hub": "main", "opened_at": 1.0, "closed_at": 2.0, "nick": "old",
                              "client_id": gid, "address": "10.3.9.9"})  # long ago
        await database.flush()
        w.hub.recent.clear()
        w.hub.recent.append(w.hub.log_row(g))
        r = w.hub.ops.ban("boss", "admin", f"id:{gid}", "1h", "")
        assert r["ban"]["extra"]["addresses"] == ["10.3.0.1"]
        for _ in range(100):
            await asyncio.sleep(0.05)
            if "10.3.9.9" in w.hub.bans.bans[r["ban"]["id"]].extra["addresses"]:
                break
        return w.hub.bans.bans[r["ban"]["id"]].extra["addresses"]
    assert asyncio.run(go()) == ["10.3.0.1", "10.3.9.9"]
    database.flush_sync()
    stored = database.read_sync(lambda conn: _all(conn, Ban.__table__))
    assert stored[0]["extra"]["addresses"] == ["10.3.0.1", "10.3.9.9"]


def test_accounts_are_read_again_while_the_hub_runs(database):
    from sublevels.nmdc.accounts import _row, put_account

    async def go():
        loop = asyncio.get_running_loop()
        acc = Accounts(database, recheck=0.05)
        changed = asyncio.Event()
        acc.on_change = changed.set
        acc.start(loop.call_later, loop)
        row = _row("newop", hash_password("pw"), "op", False)
        database.op(lambda conn: put_account(conn, row))  # as the command line does
        await asyncio.wait_for(changed.wait(), 10)
        acc.stop()
        return acc.role("newop")
    assert asyncio.run(go()) == "op"


# -- the command line, and the server's startup ---------------------------------------------------

def test_the_accounts_command_line_on_the_database(tmp_path, monkeypatch, capsys):
    import io

    url = f"sqlite:///{tmp_path / 'sublevels.sqlite3'}"
    monkeypatch.setattr("sys.stdin", io.StringIO("s3cret\n"))
    assert accounts_main(["--db", url, "add", "Eve", "--role", "op"]) == 0
    assert accounts_main(["--db", url, "exempt", "eve", "on"]) == 0
    assert accounts_main(["--db", url, "role", "eve", "admin"]) == 0
    assert accounts_main(["--db", url, "list"]) == 0
    assert "Eve\tadmin\tlocation-exempt" in capsys.readouterr().out
    assert accounts_main(["--db", url, "remove", "nobody"]) == 1
    db = Database(url).start()
    try:
        acc = Accounts(db)
        acc.load(db.read_sync(Accounts.fetch))
        assert acc.check("eve", "s3cret") and acc.location_exempt("EVE")
    finally:
        db.close()
    assert accounts_main(["--db", url, "remove", "eve"]) == 0


def test_the_db_command_line(tmp_path, capsys):
    from sublevels.db.__main__ import main

    url = f"sqlite:///{tmp_path / 'd.sqlite3'}"
    assert main(["--db", url, "upgrade"]) == 0
    assert main(["--db", url, "check"]) == 0
    assert "agree" in capsys.readouterr().out
    assert main(["--db", url, "downgrade", "base"]) == 0
    assert main(["--db", url, "current"]) == 0
    assert "at none" in capsys.readouterr().out


def old_files(d):
    """A data directory as sublevels kept it before D17."""
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "accounts.json"), "w") as f:
        json.dump({"accounts": {"Boss": {"password": hash_password("pw"), "role": "admin",
                                         "location_exempt": True}}}, f)
    with open(os.path.join(d, "bans.json"), "w") as f:
        json.dump({"next_id": 3, "bans": [
            {"id": 2, "kind": "net", "value": "10.9.0.0/16", "start": 1.5, "end": None,
             "reason": "abuse", "by": "boss", "client_id": "", "extra": {}}]}, f)
    with open(os.path.join(d, "documents.json"), "w") as f:
        json.dump({"motd": {"text": "old motd", "updated": 2.0, "by": "boss"},
                   "topic": {"text": "old topic", "updated": 3.0, "by": "boss"}}, f)
    c = sqlite3.connect(os.path.join(d, "connections.sqlite3"))
    c.executescript("""
        CREATE TABLE connections (id INTEGER PRIMARY KEY, hub VARCHAR(64) NOT NULL,
            opened_at FLOAT NOT NULL, closed_at FLOAT, nick VARCHAR(64), account VARCHAR(64),
            client_id VARCHAR(64), address VARCHAR(64), port INTEGER, country VARCHAR(2),
            region VARCHAR(128), city VARCHAR(128), client VARCHAR(64), version VARCHAR(32),
            protocol VARCHAR(16), tls BOOLEAN, bytes_in INTEGER, bytes_out INTEGER,
            pinger BOOLEAN, close_reason VARCHAR(128));
        CREATE TABLE operator_log (id INTEGER PRIMARY KEY, at FLOAT NOT NULL, hub VARCHAR(64),
            action VARCHAR(32), actor VARCHAR(128), target VARCHAR(256), reason TEXT,
            duration FLOAT, extra JSON);
        CREATE TABLE analytics (hub VARCHAR(64) NOT NULL, res VARCHAR(4) NOT NULL,
            t FLOAT NOT NULL, metric VARCHAR(128) NOT NULL, value FLOAT NOT NULL);
        INSERT INTO connections (hub, opened_at, closed_at, nick, address, tls, pinger)
            VALUES ('main', 1700000000.25, 1700000100.5, 'oldtimer', '10.9.1.1', 0, 0);
        INSERT INTO operator_log (at, hub, action, actor, target, extra)
            VALUES (1700000050.0, 'main', 'kick', 'boss', 'oldtimer', '{"closed": ["x"]}');
        INSERT INTO analytics VALUES ('main', '1h', 1699999200.0, 'users', 7.0);
    """)
    c.commit()
    c.close()
    c = sqlite3.connect(os.path.join(d, "hublist.sqlite3"))
    c.executescript("""
        CREATE TABLE hublist_entries (address VARCHAR(300) PRIMARY KEY, state VARCHAR(16),
            source VARCHAR(64), registered_at FLOAT, updated_at FLOAT, last_ping_at FLOAT,
            last_ok_at FLOAT, failing_since FLOAT, fails INTEGER, next_ping_at FLOAT,
            last_error TEXT, name TEXT, users BIGINT);
        CREATE TABLE hublist_pings (id INTEGER PRIMARY KEY, address VARCHAR(300), at FLOAT,
            ok BOOLEAN);
        INSERT INTO hublist_entries (address, state, name, users, fails)
            VALUES ('dchub://old.example:411', 'listed', 'Old', 12, 0);
        INSERT INTO hublist_pings (address, at, ok) VALUES ('dchub://old.example:411', 5.0, 1);
    """)
    c.commit()
    c.close()


def test_the_one_time_import(database, tmp_path):
    d = str(tmp_path / "data")
    old_files(d)
    done = database.call(import_files, database, legacy_files(d))
    assert sorted(os.path.basename(p) for p in done) == sorted(
        ["accounts.json", "bans.json", "documents.json", "connections.sqlite3",
         "hublist.sqlite3"])
    assert database.call(import_files, database, legacy_files(d)) == {}  # once
    acc = Accounts(database)
    w = World(HubConfig(password_requires_tls=False), accounts=acc, db=database)
    assert acc.role("boss") == "admin" and acc.location_exempt("boss")
    assert [b.target for b in w.hub.bans.in_force()] == ["net:10.9.0.0/16"]
    assert w.hub.bans.next_id == 3
    assert w.hub.documents.lines("motd") == ["old motd"] and w.hub.topic == "old topic"
    rows = w.hub.connlog.query_sync(nick="oldtimer")
    assert rows[0]["opened_at"] == 1700000000.25 and rows[0]["tls"] is False
    acts = asyncio.run(w.hub.connlog.query_actions(action="kick"))
    assert acts[0]["extra"] == {"closed": ["x"]}
    pts = asyncio.run(w.hub.analytics.query("users", "1h", since=0, until=2e9))["points"]
    assert pts == [[1699999200.0, 7.0]]
    assert count(database, HublistEntry.__table__) == 1
    # accounts.json changed: imported again (a deployment that still writes it keeps working)
    with open(os.path.join(d, "accounts.json"), "w") as f:
        json.dump({"accounts": {"Boss": {"password": hash_password("pw"), "role": "op"}}}, f)
    assert list(database.call(import_files, database, legacy_files(d))) == \
        [os.path.join(d, "accounts.json")]


def test_a_damaged_old_file_is_skipped_and_tried_again(database, tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    (d / "documents.json").write_text("{not json")
    assert database.call(import_files, database, legacy_files(str(d))) == {}
    (d / "documents.json").write_text(json.dumps({"rules": {"text": "fixed", "by": "x"}}))
    assert len(database.call(import_files, database, legacy_files(str(d)))) == 1


def test_the_server_opens_the_data_directorys_database(tmp_path):
    d = str(tmp_path / "data")
    old_files(d)
    cfg = HubConfig(data_dir=d)
    db = open_database(cfg)
    try:
        assert db.url == f"sqlite+aiosqlite:///{d}/sublevels.sqlite3"
        assert count(db, Ban.__table__) == 1
    finally:
        db.close()
    assert open_database(HubConfig()) is None  # no data directory, no URL: no database
    with pytest.raises(ValueError, match="SUBLEVELS_CONNLOG"):
        HubConfig.from_env({"SUBLEVELS_CONNLOG": "sqlite:///x"})
    assert HubConfig.from_env({"SUBLEVELS_DB_URL": "postgresql://h/d",
                               "SUBLEVELS_DB_SCHEMA": "hub2"}).db_schema == "hub2"
