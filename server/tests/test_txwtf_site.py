"""The embedded TX.WTF's name, description and logos follow the hub's (docs/SERVER_SETUP.md §5b):
against TX.WTF itself (txwtf-cp312, when it is installed) on SQLite, through its own HTTP API."""

import asyncio
import logging
import secrets
import socket
import subprocess
import sys
import threading
import time

import pytest

from nmdc_fakes import World
from sublevels.nmdc import HubConfig
from sublevels.txwtf_site import SiteSync, wanted


@pytest.fixture
def txwtf(tmp_path, monkeypatch):
    """TX.WTF served on loopback from a fresh SQLite database: (base URL, database URL)."""
    pytest.importorskip("txwtf.api")
    import httpx
    import uvicorn

    db = f"sqlite+aiosqlite:///{tmp_path / 'txwtf.sqlite3'}"
    for k, v in {"TXWTF_DB_URL": db, "TXWTF_API_DB_URL": db,
                 "TXWTF_STORAGE_PATH": str(tmp_path / "storage"),
                 "TXWTF_API_JWT_SECRET": secrets.token_urlsafe(24)}.items():
        monkeypatch.setenv(k, v)
    (tmp_path / "storage").mkdir()
    subprocess.run([sys.executable, "-m", "txwtf", "init-db", "--skip-root-user"], check=True,
                   capture_output=True, cwd=tmp_path)
    from txwtf.api import create_app

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(create_app(), host="127.0.0.1", port=port,
                                        log_level="warning"))
    threading.Thread(target=srv.run, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            httpx.get(base + "/docs", timeout=1)
            break
        except httpx.HTTPError:
            time.sleep(0.1)
    yield base, db
    srv.should_exit = True


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def site(base, what):
    import httpx

    return httpx.get(f"{base}/site/{what}", timeout=10).json()


def hub(**cfg):
    return World(HubConfig(name="Site Hub", topic="the topic", **cfg)).hub


def test_the_hub_sets_txwtfs_name_description_and_logos(txwtf):
    base, db = txwtf
    h = hub(hub_logo_url="https://hub.example/logo.png", hub_icon_url="https://hub.example/icon.png")
    clock = Clock()
    sync = SiteSync(h, db, clock=clock)

    async def go():
        assert sorted(await sync.step()) == ["site_description", "site_logo", "site_logo_small",
                                             "site_title"]
        assert await sync.step() == []  # nothing changed, and the pass isn't due
        await sync.close()

    asyncio.run(go())
    assert site(base, "title") == "Site Hub"  # the name alone, no " - topic"
    assert site(base, "description") == "the topic"  # no description: the topic, as lists get it
    assert site(base, "logo") == "https://hub.example/logo.png"
    assert site(base, "logo/small") == "https://hub.example/icon.png"
    assert wanted(h)["site_title"] == "Site Hub"


def test_a_topic_change_moves_the_description_and_a_description_wins(txwtf):
    base, db = txwtf
    h = hub()
    sync = SiteSync(h, db, clock=Clock())

    async def go():
        await sync.step()
        h.set_topic("a newer topic")  # as !topic does
        assert await sync.step() == ["site_description"]
        assert site(base, "description") == "a newer topic"
        h.config = h.config.with_(description="the hub's own description")
        assert await sync.step() == ["site_description"]
        await sync.close()

    asyncio.run(go())
    assert site(base, "description") == "the hub's own description"


def test_a_logo_from_a_url_clears_an_uploaded_one_and_an_empty_url_is_txwtfs_own(txwtf):
    base, db = txwtf
    import txwtf.core as core
    import txwtf.core.db as tdb

    h = hub(hub_logo_url="https://hub.example/a.png")
    sync = SiteSync(h, db, clock=Clock())

    async def go():
        await sync.step()
        engine = tdb.get_engine(db)
        async with tdb.get_session(engine, user_id=tdb.SYSTEM_USER_ID) as s:  # an uploaded logo
            await core.set_setting(s, "site_logo_file_id", 7)  # (its file needn't exist here)
        h.config = h.config.with_(hub_logo_url="https://hub.example/b.png")
        assert await sync.step() == ["site_logo"]
        async with tdb.get_session(engine, user_id=tdb.SYSTEM_USER_ID) as s:
            assert await core.get_site_logo_file_id(s) is None
        h.config = h.config.with_(hub_logo_url="")
        assert await sync.step() == ["site_logo"]
        await engine.dispose()
        await sync.close()

    asyncio.run(go())
    assert site(base, "logo") == sync._default("site_logo")  # TX.WTF's own image


def test_an_edit_in_txwtf_is_put_back_by_the_next_pass(txwtf, caplog):
    base, db = txwtf
    import httpx

    h = hub()
    clock = Clock()
    sync = SiteSync(h, db, clock=clock, every=300.0)
    asyncio.run(sync.step())
    # TX.WTF's first account is its site admin; it renames the site in TX.WTF's own admin API
    pw = "Aa1$" + secrets.token_urlsafe(12)
    httpx.post(base + "/user/register", timeout=10, json={
        "username": "siteadmin", "password": pw, "verify_password": pw, "name": "siteadmin",
        "email": "siteadmin@example.org"}).raise_for_status()
    token = httpx.post(base + "/user/login", json={"username": "siteadmin", "password": pw},
                       timeout=10).json()["token"]
    r = httpx.put(base + "/site/title", json={"title": "Renamed in TX.WTF"}, timeout=10,
                  headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200, r.text
    assert site(base, "title") == "Renamed in TX.WTF"

    async def go():
        assert await sync.step() == []  # the hub's own values haven't changed; no pass yet
        clock.t += 301  # the 5-minute pass
        with caplog.at_level(logging.INFO, logger="sublevels"):
            assert await sync.step() == ["site_title"]
        await sync.close()

    asyncio.run(go())
    assert site(base, "title") == "Site Hub"
    assert 'txwtf: site_title was "Renamed in TX.WTF", set to the hub\'s' in caplog.text


def test_a_failure_is_logged_once_and_never_stops_the_hub(caplog):
    class Broken:  # stands in for txwtf.core.db: its database is down
        SYSTEM_USER_ID = 0

        @staticmethod
        def get_engine(url):
            raise ConnectionError("the database is down")

    import types

    core = types.SimpleNamespace(get_site_title=lambda session, default="tx.wtf": None)
    h = hub()
    clock = Clock()
    sync = SiteSync(h, "sqlite+aiosqlite:///nowhere", clock=clock, core=core, db=Broken)
    with caplog.at_level(logging.WARNING, logger="sublevels"):
        assert asyncio.run(sync.step()) == []
        clock.t += 301
        assert asyncio.run(sync.step()) == []
    assert caplog.text.count("could not set its name, description and logos") == 1
    assert sync.pushed is None  # retried on the next pass


def test_only_an_embedded_txwtf_with_a_database_is_followed(caplog):
    from sublevels.server import follow_hub_in_txwtf
    from sublevels.txwtf_service import TxwtfPlan

    class Loop:
        def __init__(self):
            self.later, self.tasks = [], []

        def call_later(self, delay, fn):
            self.later.append((delay, fn))

        def create_task(self, coro):
            self.tasks.append(coro)
            coro.close()  # not run here

    h = hub()
    loop = Loop()
    with caplog.at_level(logging.WARNING, logger="sublevels"):
        assert follow_hub_in_txwtf(h, TxwtfPlan("embedded", "http://127.0.0.1:8086"), "", loop) is None
    assert "no database URL" in caplog.text
    sync = follow_hub_in_txwtf(h, TxwtfPlan("embedded", "http://127.0.0.1:8086"),
                               "sqlite+aiosqlite:///x", loop)
    assert isinstance(sync, SiteSync) and not loop.tasks  # its first step after a few seconds
    assert loop.later[-1][0] == sync.first
    loop.later[-1][1]()
    assert len(loop.tasks) == 1
    assert follow_hub_in_txwtf(h, TxwtfPlan("off"), "", loop) is None
    assert follow_hub_in_txwtf(h, TxwtfPlan("external", "https://tx.example"), "", loop) is None
    assert len(loop.tasks) == 2  # the external one is only compared, once


def test_nothing_is_written_before_txwtf_answers(txwtf):
    base, db = txwtf
    import socket as sk

    with sk.socket() as s:  # a port nothing listens on: a TX.WTF still starting
        s.bind(("127.0.0.1", 0))
        down = f"http://127.0.0.1:{s.getsockname()[1]}"
    h = hub()
    sync = SiteSync(h, db, clock=Clock(), ready_url=down)

    async def go():
        assert await sync.step() == [] and sync.pushed is None  # not up: nothing written
        sync.ready_url = base  # it has started
        assert "site_title" in await sync.step()
        await sync.close()

    asyncio.run(go())
    assert site(base, "title") == "Site Hub"


def test_a_locked_sqlite_database_is_logged_once_and_retried(txwtf, caplog):
    base, db = txwtf
    import sqlite3

    path = db.split("///", 1)[1]
    lock = sqlite3.connect(path, timeout=10, isolation_level=None)  # waits out TX.WTF's own jobs
    lock.execute("BEGIN EXCLUSIVE")  # another writer holds the file, as TX.WTF's startup can
    clock = Clock()
    sync = SiteSync(hub(), db, clock=clock, busy_timeout=0.2)

    async def go():
        with caplog.at_level(logging.WARNING, logger="sublevels"):
            assert await sync.step() == []
            clock.t += 301
            assert await sync.step() == []
        assert caplog.text.count("could not set its name, description and logos") == 1
        # the reason, as TX.WTF words it: 0.7.1 passes SQLite's "database is locked" on, 0.7.2
        # says "the database refused the write"
        assert "locked" in caplog.text or "the database refused the write" in caplog.text
        lock.execute("ROLLBACK")  # the other writer is done
        clock.t += 301
        assert "site_title" in await sync.step()  # retried on the next pass
        await sync.close()

    try:
        asyncio.run(go())
    finally:
        lock.close()
    assert site(base, "title") == "Site Hub"
