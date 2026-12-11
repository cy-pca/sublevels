"""What the hub keeps of each account's DC proxy (FU2, sublevels.dc.keep): its queue and its
settings in the hub's database; downloads into TX.WTF storage going on while the client is away
and after a restart (CLIENT_FILES Q1); the account's settings on every device."""

import asyncio
import time

import pytest

from nmdc_fakes import World
from sublevels.dc import files
from sublevels.dc import proxy as X
from sublevels.dc import tls
from sublevels.dc.keep import Kept
from sublevels.dc.queue import Item, Queue
from sublevels.nmdc import HubConfig

JOE = {"id": "txwtf:42", "name": "joe", "account": "42"}
TTH = "LWPNACQDBZRYXW3VHJVCJ64QBZNGHOHHHZWCLNQ"


@pytest.fixture(scope="module")
def cert(tmp_path_factory):
    return tls.ensure_cert(str(tmp_path_factory.mktemp("tls")))


def world(cert, kept=None, **kw):
    w = World(HubConfig(public_address="203.0.113.5:411", **kw))
    m = X.ProxyManager(w.hub, cert=cert[0], key=cert[1], clock=w.clock)
    m.listener, m.address, m.port = object(), "203.0.113.5:412", 412
    if kept is not None:
        m.kept = kept
    w.hub.dc = m
    return w, m


def item(i, state="queued", **kw):
    it = Item(i, TTH, 1000, f"file{i}.flac", "/Downloads", ["alice", "bob"], state=state, **kw)
    return it.row()


def test_the_queue_and_settings_outlive_a_restart(database):
    k = Kept(database)
    k.save_item("joe", "Joe", 42, item(1))
    k.save_item("joe", "Joe", 42, item(2, state="done", result={"file_id": 7}))
    k.save_item("joe", "Joe", 42, item(3, state="running"))
    k.drop_item("joe", 2)
    k.save_settings("joe", 42, downloads_folder="/Music", share_roots=[{"tag": "music",
                                                                        "name": "Music"}])
    k.save_item("ann", "ann", 7, item(1, state="failed", error="nobody has it"))
    database.flush_sync()
    again = Kept(database)
    asyncio.run(again.load())
    assert [r["id"] for r in again.queues["joe"]] == [1, 3]
    assert again.queues["joe"][0]["sources"] == ["alice", "bob"]
    assert again.settings["joe"] == {"user_id": 42, "downloads_folder": "/Music",
                                     "share_roots": [{"tag": "music", "name": "Music"}]}
    # only an account with a download still to do comes back at startup
    assert again.pending() == {"joe": ("Joe", 42)}


def test_a_restored_queue_takes_up_where_it_was():
    class P:
        key, account, user_id, manager = "joe", "joe", 42, None
    q = Queue(P(), clock=time.monotonic)
    left = q.restore([item(1), item(4, state="running", tries=2), item(5, state="done"),
                      item(6, state="waiting")])
    assert left == 3 and q.next_id == 7 and q.busy()
    assert q.items[4].state == "queued" and q.items[4].tries == 2  # the attempt that was cut off
    assert q.items[6].state == "queued"  # its wait is over
    assert q.items[5].state == "done"
    q2 = Queue(P(), clock=time.monotonic)
    q2.restore([item(1, state="done"), item(2, state="failed")])
    assert not q2.busy()


def hold(monkeypatch):
    """Downloads that start and then wait, as one waits for its sources."""
    gate = asyncio.Event()

    async def fetch(self, *a, **kw):
        await gate.wait()
        return {"ok": False, "error": "stopped", "failed": {}}
    monkeypatch.setattr(X.Proxy, "fetch", fetch)
    return gate


def test_an_account_with_downloads_to_do_gets_its_proxy_back(cert, monkeypatch):
    async def go():
        hold(monkeypatch)
        k = Kept()
        k.save_item("joe", "joe", 42, item(1))
        k.save_item("ann", "ann", 7, item(1, state="done"))
        k.save_settings("joe", 42, downloads_folder="/Music")
        w, m = world(cert, kept=k)
        watcher, cw = w.login("watcher")
        cw.take()
        assert m.restore() == 1
        p = m.proxies["joe"]
        assert p.user_id == 42 and "ann" not in m.proxies
        assert p.queue.items[1].state == "running" and p.queue.items[1].tries == 1  # going on
        assert any(x.startswith("$MyINFO $ALL joe ") for x in cw.take())  # listed for its sources
        assert m.open(JOE)[0] is p  # its client, back, takes the same proxy
        m.drop(p, "the test is over")
    asyncio.run(go())


def test_a_busy_proxy_outlives_its_client_and_an_idle_one_doesnt(cert, monkeypatch):
    async def go():
        hold(monkeypatch)
        w, m = world(cert, kept=Kept())
        p, _ = m.open(JOE)
        p.queue.restore([item(1)])
        p.queue.pump()
        m.open({"id": "txwtf:7", "name": "ann", "account": "7"})
        w.clock.advance(X.IDLE + 1)
        m.sweep()
        assert "joe" in m.proxies and "ann" not in m.proxies
        m.drop(p, "the test is over")  # (its kept row still says running: the next proxy resumes it)
        m.kept = Kept()
        p2, _ = m.open(JOE)
        p2.queue.restore([item(2, state="done")])
        w.clock.advance(X.IDLE + 1)
        m.sweep()
        assert "joe" not in m.proxies
    asyncio.run(go())


def test_the_settings_are_the_accounts_on_every_device(cert):
    w, m = world(cert, kept=Kept())
    r = files.settings(w.hub, JOE)
    assert r == {"ok": True, "kept": False, "downloads_folder": "", "share_roots": []}
    r = files.settings(w.hub, JOE, "set", {"downloads_folder": "Music//Pink Floyd/"})
    assert r["ok"] and r["kept"] and r["downloads_folder"] == "/Music/Pink Floyd"
    assert not files.settings(w.hub, JOE, "set", {"downloads_folder": "/a/../b"})["ok"]
    assert files.settings(w.hub, {"id": "guest:x", "name": "g"})["ok"] is False
    # from another device (another principal of the same account): the same settings
    other = {"id": "txwtf:42", "name": "joe", "account": "42"}
    assert files.settings(w.hub, other)["downloads_folder"] == "/Music/Pink Floyd"


def test_the_share_roots_are_kept_and_shared_again_when_the_proxy_starts(cert, monkeypatch):
    shared = []
    monkeypatch.setattr(X.Proxy, "set_roots", lambda self, roots: (shared.append(
        [(r.tag, r.name) for r in roots]), setattr(self, "roots", list(roots))))
    w, m = world(cert, kept=Kept())
    m.store = object()  # a TX.WTF to share from (set_roots is the fake above)
    r = files.share(w.hub, JOE, "set", [{"tag": "music", "name": "Music"}])
    assert r["ok"] and m.kept.settings["joe"]["share_roots"] == [{"tag": "music", "name": "Music"}]
    m.drop(m.proxies["joe"], "its client is gone")
    shared.clear()
    p, _ = m.open(JOE)  # from any device: the account's share comes back
    assert shared == [[("music", "Music")]]
    assert files.settings(w.hub, JOE)["share_roots"] == [{"tag": "music", "name": "Music"}]


def test_switching_the_proxy_off_and_on_brings_back_the_downloads_to_do(cert, monkeypatch):
    async def go():
        hold(monkeypatch)
        w, m = world(cert, kept=Kept())
        p, _ = m.open(JOE)
        p.queue.add(TTH, 1000, "a.flac", ["alice"])
        p.queue.pump()
        w.hub.set_setting("dc_proxy", False)
        assert "joe" not in m.proxies
        assert m.restore() == 0  # not while it's off
        w.hub.set_setting("dc_proxy", True)
        p2 = m.proxies["joe"]
        assert p2 is not p and p2.queue.items[1].state == "running"
        m.drop(p2, "the test is over")
    asyncio.run(go())
