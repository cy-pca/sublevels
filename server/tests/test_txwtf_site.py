"""The embedded TX.WTF's name, description and logos follow the hub's (docs/SERVER_SETUP.md §5b):
against TX.WTF itself (txwtf-cp312, when it is installed) on SQLite, through its own HTTP API. A
logo on another site is fetched through the hub's media relay from test_media's sites on loopback
(nothing leaves the machine). CI runs this in the step that installs TX.WTF, with
SUBLEVELS_REQUIRE_TXWTF set."""

import asyncio
import logging
import os
import secrets
import socket
import subprocess
import sys
import threading
import time

import pytest

from nmdc_fakes import World
from sublevels.nmdc import HubConfig
from sublevels.txwtf_site import (LOGO_MAX, PURPOSE, SiteSync, copied_from_elsewhere, logo_kind,
                                  wanted)

if os.environ.get("SUBLEVELS_REQUIRE_TXWTF"):
    import txwtf.api  # noqa: F401

PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 8
ICO = b"\x00\x00\x01\x00\x01\x00\x10\x10" + b"\x00" * 200
HTML = b"<!doctype html><title>a page, not a picture</title>" + b" " * 600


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
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            httpx.get(base + "/docs", timeout=1)
            break
        except httpx.HTTPError:
            time.sleep(0.1)
    yield base, db
    srv.should_exit = True
    # its shutdown resets TX.WTF's storage backend, which the next test's TX.WTF has set up
    thread.join(30)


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


def site_info(base):
    import httpx

    return httpx.get(f"{base}/social/site-info", timeout=10).json()


async def file_url(db, file_id):
    """Where TX.WTF serves the file FILE_ID, as site-info resolves a logo's: its storage
    backend's URL for it (None for no file, or a deleted one)."""
    from sqlmodel import select
    import txwtf.core.db as tdb
    from txwtf.core.model import UserFile
    from txwtf.core.storage import get_storage_backend

    if file_id is None:
        return None
    engine = tdb.get_engine(db)
    try:
        async with tdb.get_session(engine, user_id=tdb.SYSTEM_USER_ID) as s:
            uf = (await s.exec(select(UserFile).where(
                UserFile.id == file_id, UserFile.deleted == False))).first()  # noqa: E712
    finally:
        await engine.dispose()
    return None if uf is None else await get_storage_backend().get_url(uf.storage_key)


async def shown(base, db):
    """GET /social/site-info, each ``*_file_url`` as TX.WTF resolves it. TX.WTF 0.7.2's own
    site-info gives none (test_site_info_gives_the_copy_as_logo_file_url)."""
    info = site_info(base)
    for f in ("logo", "logo_small"):
        info[f"{f}_file_url"] = await file_url(db, info[f"{f}_file_id"])
    return info


def signed_out(base, path):
    """PATH from TX.WTF with no session, as nicotina's sign-in form fetches the logo."""
    import httpx

    return httpx.get(base + path, timeout=10)


class Pictures:
    """Other sites, fetched through the hub's media relay as SiteSync fetches a logo: test_media's
    rig, where names resolve to public addresses and the connection to a checked one goes to a
    server on loopback. ``fetched(path)``: how often PATH was asked for."""

    async def __aenter__(self):
        from test_media import PUBLIC, Connector, Resolver, Upstream
        from sublevels.media import MediaRelay, MediaSettings

        async def no_sessions(token):
            return None

        self.up = Upstream()
        await self.up.start()
        connector = Connector()
        for ips in PUBLIC.values():
            for ip in ips:
                connector.ports[(ip, 80)] = self.up.port
        self.relay = MediaRelay(MediaSettings, no_sessions, resolve=Resolver(PUBLIC),
                                connector=connector)
        return self

    async def __aexit__(self, *exc):
        await self.relay.aclose()
        await self.up.close()

    def serve(self, path, body, ctype="image/png"):
        from test_media import static

        self.up.route("pics.example", path, static(body, ctype))

    def fetched(self, path):
        return sum(1 for _, p, _ in self.up.seen if p == path)


async def copies(db):
    """The hub's copies in TX.WTF: {file id: (setting, source URL, deleted)}."""
    from sqlmodel import select
    import txwtf.core.db as tdb
    from txwtf.core import blob_store
    from txwtf.core.model import UserFile

    engine = tdb.get_engine(db)
    try:
        async with tdb.get_session(engine, user_id=tdb.SYSTEM_USER_ID) as s:
            rows = (await s.exec(select(UserFile).where(UserFile.purpose == PURPOSE))).all()
            out = {}
            for uf in rows:
                assert uf.user_id == tdb.SYSTEM_USER_ID and not uf.is_private
                meta = blob_store.parse_metadata(uf.blob_metadata)
                out[uf.id] = (meta["setting"], meta["source"], uf.deleted)
            return out
    finally:
        await engine.dispose()


def test_the_hub_sets_txwtfs_name_description_and_logos(txwtf):
    base, db = txwtf
    h = hub(hub_logo_url="http://pics.example/logo.png",
            hub_icon_url="http://pics.example/icon.png")
    clock = Clock()

    async def go():
        async with Pictures() as pics:
            pics.serve("/logo.png", PNG)
            pics.serve("/icon.png", PNG)
            sync = SiteSync(h, db, clock=clock, media=pics.relay)
            assert await sync.step() == ["site_description", "site_logo", "site_logo_small",
                                         "site_title", "site_logo_file_id",
                                         "site_logo_small_file_id"]
            assert await sync.step() == []  # nothing changed, and the pass isn't due
            await sync.close()

    asyncio.run(go())
    assert site(base, "title") == "Site Hub"  # the name alone, no " - topic"
    assert site(base, "description") == "the topic"  # no description: the topic, as lists get it
    assert site(base, "logo") == "http://pics.example/logo.png"
    assert site(base, "logo/small") == "http://pics.example/icon.png"
    assert wanted(h)["site_title"] == "Site Hub"


def test_a_logo_elsewhere_is_copied_and_served_from_the_hubs_origin_signed_out(txwtf):
    """thistledown's case: its logo and icon are on its WordPress site, which the browser page may
    not reach, and the icon's server calls it text/html. The sign-in form, signed out, gets both
    from TX.WTF's own origin; site_logo stays the URL; a restart fetches nothing again."""
    base, db = txwtf
    logo, icon = "http://pics.example/wp-content/logo.png", "http://pics.example/favicon.ico"
    h = hub(hub_logo_url=logo, hub_icon_url=icon)

    async def go():
        async with Pictures() as pics:
            pics.serve("/wp-content/logo.png", PNG)
            pics.serve("/favicon.ico", ICO, "text/html; charset=UTF-8")
            sync = SiteSync(h, db, clock=Clock(), media=pics.relay)
            assert (await sync.step())[-2:] == ["site_logo_file_id", "site_logo_small_file_id"]
            info = await shown(base, db)
            assert info["logo"] == logo and info["logo_small"] == icon  # the URLs, as before
            for field, body in (("logo_file_url", PNG), ("logo_small_file_url", ICO)):
                assert info[field].startswith("/uploads/"), info  # the hub's own origin
                r = signed_out(base, info[field])
                assert r.status_code == 200 and r.content == body, field
            assert [pics.fetched("/wp-content/logo.png"), pics.fetched("/favicon.ico")] == [1, 1]
            assert all("authorization" not in hd and "cookie" not in hd
                       for _, _, hd in pics.up.seen)
            await sync.close()
            assert {(st, src) for st, src, gone in (await copies(db)).values() if not gone} == \
                {("site_logo", logo), ("site_logo_small", icon)}
            # The hub restarts: its copies are found in TX.WTF, not fetched again.
            again = SiteSync(h, db, clock=Clock(), media=pics.relay)
            assert await again.step() == []
            assert [pics.fetched("/wp-content/logo.png"), pics.fetched("/favicon.ico")] == [1, 1]
            await again.close()
            assert (await shown(base, db))["logo_file_url"] == info["logo_file_url"]

    asyncio.run(go())


def _txwtf_version() -> tuple:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return tuple(int(x) for x in version("txwtf").split("+")[0].split(".")[:3])
    except (PackageNotFoundError, ValueError):
        return ()


@pytest.mark.xfail(_txwtf_version() and _txwtf_version() <= (0, 7, 2), strict=True,
                   reason="TX.WTF 0.7.2's /social/site-info gives no *_file_url: its get_site_info "
                          "has no select in scope (cy-pca/txwtf#87)")
def test_site_info_gives_the_copy_as_logo_file_url(txwtf):
    """What nicotina's sign-in reads: site-info's own logo_file_url, the hub's copy."""
    base, db = txwtf
    h = hub(hub_logo_url="http://pics.example/logo.png")

    async def go():
        async with Pictures() as pics:
            pics.serve("/logo.png", PNG)
            sync = SiteSync(h, db, clock=Clock(), media=pics.relay)
            await sync.step()
            await sync.close()
            info = site_info(base)
            assert info["logo_file_url"] == await file_url(db, info["logo_file_id"])
            assert signed_out(base, info["logo_file_url"]).content == PNG

    asyncio.run(go())


def test_a_logo_too_large_or_not_a_picture_is_not_copied(txwtf, caplog):
    base, db = txwtf
    h = hub(hub_logo_url="http://pics.example/huge.png", hub_icon_url="http://pics.example/x.ico")

    async def go():
        async with Pictures() as pics:
            pics.serve("/huge.png", PNG + b"\x00" * LOGO_MAX)  # over 1 MiB
            pics.serve("/x.ico", HTML, "image/x-icon")  # a page, whatever it says it is
            sync = SiteSync(h, db, clock=Clock(), media=pics.relay)
            with caplog.at_level(logging.WARNING, logger="sublevels"):
                await sync.step()
                await sync.step()
            info = await shown(base, db)
            assert info["logo_file_url"] is None and info["logo_small_file_url"] is None
            assert info["logo"] == "http://pics.example/huge.png"  # shown from there, as before
            assert [pics.fetched("/huge.png"), pics.fetched("/x.ico")] == [1, 1]
            await sync.close()

    asyncio.run(go())
    assert caplog.text.count("could not copy the hub's logo from pics.example") == 1
    assert "more than 1,048,576" in caplog.text
    assert caplog.text.count("could not copy the hub's icon from pics.example") == 1
    assert "not a picture" in caplog.text
    assert "TX.WTF shows it from that site" in caplog.text


def test_a_failed_fetch_keeps_the_last_good_copy_and_the_pass_tries_again(txwtf, caplog):
    base, db = txwtf
    a, b = "http://pics.example/a.png", "http://pics.example/b.png"
    h = hub(hub_logo_url=a)
    clock = Clock()

    async def go():
        async with Pictures() as pics:
            pics.serve("/a.png", PNG)
            sync = SiteSync(h, db, clock=clock, media=pics.relay)
            await sync.step()
            first = (await shown(base, db))["logo_file_url"]
            assert first and signed_out(base, first).content == PNG
            h.config = h.config.with_(hub_logo_url=b)  # b isn't there yet: 404
            with caplog.at_level(logging.WARNING, logger="sublevels"):
                assert await sync.step() == ["site_logo"]  # the file setting is kept
                assert await sync.step() == []  # not tried again before the pass
                assert pics.fetched("/b.png") == 1
                clock.t += 301  # the pass tries again, and says nothing new
                assert await sync.step() == []
                assert pics.fetched("/b.png") == 2
            assert caplog.text.count("could not copy the hub's logo") == 1
            assert "the last copy stays" in caplog.text and "HTTP 404" in caplog.text
            info = await shown(base, db)
            assert info["logo"] == b and info["logo_file_url"] == first  # the last good one
            pics.serve("/b.png", PNG[:8] + PNG[8:][::-1])  # b is up: other bytes
            clock.t += 301
            assert await sync.step() == ["site_logo_file_id"]
            now = (await shown(base, db))["logo_file_url"]
            assert now != first and signed_out(base, now).content == PNG[:8] + PNG[8:][::-1]
            assert signed_out(base, first).status_code == 404  # a's copy is deleted
            assert sorted((src, gone) for _, src, gone in (await copies(db)).values()) == \
                [(a, True), (b, False)]
            await sync.close()

    asyncio.run(go())


def test_a_logo_on_the_hubs_own_host_or_relative_needs_no_copy(txwtf):
    base, db = txwtf
    h = hub(hub_logo_url="http://pics.example/logo.png")
    h.txwtf_host = "thistledown.example"

    async def go():
        async with Pictures() as pics:
            pics.serve("/logo.png", PNG)
            sync = SiteSync(h, db, clock=Clock(), media=pics.relay)
            await sync.step()
            assert (await shown(base, db))["logo_file_url"]
            # its own host, then a path: shown as it is, nothing fetched, the copy deleted
            for url in ("https://thistledown.example/static/logo.png", "/static/logo.png"):
                h.config = h.config.with_(hub_logo_url=url)
                await sync.step()
                info = await shown(base, db)
                assert info["logo"] == url and info["logo_file_url"] is None, url
            assert [p for _, p, _ in pics.up.seen] == ["/logo.png"]
            assert [gone for *_, gone in (await copies(db)).values()] == [True]
            await sync.close()

    asyncio.run(go())


def test_which_logos_are_copied_and_what_they_are():
    site = "thistledown.sublevels.net"
    for url, host, copied in (("https://sublevels.net/logo.png", site, True),
                              ("http://cdn.example/a.png", "", True),  # the hub's host unknown
                              ("https://thistledown.sublevels.net/x.png", site, False),
                              ("https://ThistleDown.Sublevels.NET./x.png", site, False),
                              ("/static/logo.png", site, False),
                              ("", "", False), ("data:image/png;base64,AAAA", "", False),
                              ("https://[::1/x.png", "", False)):
        assert copied_from_elsewhere(url, host) is copied, url
    assert [logo_kind(b) for b in (PNG, ICO, b"\xff\xd8\xff\xe0", b"GIF89a", HTML,
                                   b"\x00\x00\x02\x00", b"\x00\x00\x00\x18ftypisom")] == \
        ["png", "ico", "jpeg", "gif", None, None, None]  # no cursor, no video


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


def test_an_uploaded_logo_gives_way_to_the_hubs_and_an_empty_url_is_txwtfs_own(txwtf, caplog):
    """The hub is the source of truth: a file set in TX.WTF's admin page gives way to the hub's
    copy at the next pass, or is cleared when the hub has none (a fetch that fails, a logo that
    needs no copy); an empty URL is TX.WTF's own image."""
    base, db = txwtf
    import txwtf.core as core
    import txwtf.core.db as tdb

    h = hub(hub_logo_url="http://pics.example/a.png")
    clock = Clock()

    async def go():
        async with Pictures() as pics:
            pics.serve("/a.png", PNG)
            sync = SiteSync(h, db, clock=clock, media=pics.relay)
            await sync.step()
            ours = site_info(base)["logo_file_id"]
            engine = tdb.get_engine(db)

            async def upload(file_id):  # as TX.WTF's admin page sets one (its file needn't exist)
                async with tdb.get_session(engine, user_id=tdb.SYSTEM_USER_ID) as s:
                    await core.set_setting(s, "site_logo_file_id", file_id)

            async def file_id():
                async with tdb.get_session(engine, user_id=tdb.SYSTEM_USER_ID) as s:
                    return await core.get_site_logo_file_id(s)

            await upload(7)
            assert await sync.step() == []  # the hub's values haven't changed; no pass yet
            clock.t += 301
            with caplog.at_level(logging.INFO, logger="sublevels"):
                assert await sync.step() == ["site_logo_file_id"]
            assert 'txwtf: site_logo_file_id was "7", set to the hub\'s' in caplog.text
            assert await file_id() == ours
            await upload(7)
            h.config = h.config.with_(hub_logo_url="http://pics.example/b.png")  # it fails: 404
            assert await sync.step() == ["site_logo", "site_logo_file_id"]
            assert await file_id() == ours  # the last good copy, not the upload
            h.config = h.config.with_(hub_logo_url="")
            assert await sync.step() == ["site_logo", "site_logo_file_id"]
            assert await file_id() is None
            await engine.dispose()
            await sync.close()
            assert site(base, "logo") == sync._default("site_logo")  # TX.WTF's own image

    asyncio.run(go())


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
