"""FU2b (docs/CLIENT_FILES.md): a download's partial file kept between attempts and over a restart;
pause, resume, priority and move; what the queue reports of each download."""

import asyncio
import os
import time

import pytest

from nmdc_fakes import World
from sublevels.dc import files as F
from sublevels.dc import proxy as X
from sublevels.dc import storage as ST
from sublevels.dc import tls
from sublevels.dc import tth as T
from sublevels.dc.download import Live
from sublevels.dc.keep import Kept
from sublevels.dc.queue import Item
from sublevels.nmdc import HubConfig

JOE = {"id": "txwtf:42", "name": "Joe", "account": "42"}
A, B, C = (T.base32(T.from_base32(x)) for x in ("LWPNACQDBZRYXW3VHJVCJ64QBZNGHOHHHZWCLNQ",
                                                  "B" * 39, "C" * 39))


@pytest.fixture(scope="module")
def cert(tmp_path_factory):
    return tls.ensure_cert(str(tmp_path_factory.mktemp("tls")))


class Fetches:
    """Proxy.fetch, held until the test answers: each call's live status, set as a download
    would set it."""

    def __init__(self):
        self.calls, self.waiting, self.lives = [], {}, {}

    async def __call__(self, tth, size, name, sources, folder="/Downloads", progress=None,
                       live=None):
        self.calls.append((tth, name, folder))
        fut = asyncio.get_running_loop().create_future()
        self.waiting[tth] = fut
        self.lives[tth] = live
        live.stage, live.active = "downloading", set(sources[:2])
        live.done = max(live.done, size // 4)
        if progress:
            progress(size // 4)
        return await fut


def world(cert, tmp_path=None, **kw):
    w = World(HubConfig(public_address="203.0.113.5:411", **kw))
    m = X.ProxyManager(w.hub, cert=cert[0], key=cert[1], clock=w.clock)
    m.listener, m.address, m.port = object(), "203.0.113.5:412", 412
    m.kept, m.store = Kept(), object()
    if tmp_path is not None:
        m.partial_dir = str(tmp_path / "partial")
        os.makedirs(m.partial_dir)
    w.hub.dc = m
    return w, m


async def settle():
    for _ in range(10):
        await asyncio.sleep(0)


def add(w, tth, name, srcs=("alice", "bob", "carol")):
    r = F.queue(w.hub, JOE, "add", {"tth": tth, "size": 4000, "name": name, "sources": list(srcs)})
    assert r["ok"], r
    return r["item"]["id"]


def items(w):
    return {i["name"]: i for i in F.queue(w.hub, JOE)["items"]}


def test_pause_and_resume_keep_what_was_verified(cert):
    async def go():
        w, m = world(cert, dc_proxy_downloads=1)
        p, _ = m.open(JOE)
        f = Fetches()
        p.fetch = f
        a = add(w, A, "a.flac")
        add(w, B, "b.flac")
        await settle()
        assert items(w)["a.flac"]["state"] == "running" and items(w)["b.flac"]["state"] == "queued"
        assert F.queue(w.hub, JOE, "pause", a)["ok"]
        await settle()
        it = p.queue.items[a]
        assert it.state == "paused" and it.done == 1000 and it.task is None
        assert m.kept.queues[42][0]["state"] == "paused"
        assert m.kept.queues[42][0]["done_bytes"] == 1000
        assert items(w)["b.flac"]["state"] == "running"  # its slot went on
        assert items(w)["a.flac"]["done"] == 1000  # what it verified stays shown
        f.waiting[B].set_result({"ok": True, "file_id": 2, "failed": {}})
        await settle()
        assert F.queue(w.hub, JOE, "resume", a)["ok"]
        await settle()
        assert items(w)["a.flac"]["state"] == "running" and f.lives[A].done >= 1000
        # paused alone doesn't keep a proxy whose client is gone
        F.queue(w.hub, JOE, "pause", a)
        w.clock.advance(X.IDLE + 1)
        m.sweep()
        assert "joe" not in m.proxies
    asyncio.run(go())


def test_a_download_being_stored_isnt_paused(cert):
    async def go():
        w, m = world(cert)
        p, _ = m.open(JOE)
        f = Fetches()
        p.fetch = f
        a = add(w, A, "a.flac")
        await settle()
        f.lives[A].stage = "storing"
        r = F.queue(w.hub, JOE, "pause", a)
        assert not r["ok"] and "stored" in r["error"]
        f.waiting[A].set_result({"ok": True, "file_id": 1, "failed": {}})
        await settle()
        assert items(w)["a.flac"]["state"] == "done"
    asyncio.run(go())


def test_priority_orders_the_accounts_queue(cert):
    async def go():
        w, m = world(cert, dc_proxy_downloads=1)
        p, _ = m.open(JOE)
        f = Fetches()
        p.fetch = f
        add(w, A, "a.flac")
        b, c = add(w, B, "b.flac"), add(w, C, "c.flac")
        await settle()
        assert F.queue(w.hub, JOE, "priority", {"id": c, "priority": "high"})["ok"]
        assert F.queue(w.hub, JOE, "priority", {"id": b, "priority": "low"})["ok"]
        bad = F.queue(w.hub, JOE, "priority", {"id": b, "priority": "urgent"})
        assert not bad["ok"] and "low, normal or high" in bad["error"]
        assert m.kept.queues[42][2]["priority"] == 1
        f.waiting[A].set_result({"ok": True, "file_id": 1, "failed": {}})
        await settle()
        assert items(w)["c.flac"]["state"] == "running" and items(w)["b.flac"]["state"] == "queued"
        assert items(w)["c.flac"]["priority"] == "high" and items(w)["b.flac"]["priority"] == "low"
    asyncio.run(go())


def test_move_before_it_is_stored(cert):
    async def go():
        w, m = world(cert, dc_proxy_downloads=1)
        p, _ = m.open(JOE)
        f = Fetches()
        p.fetch = f
        a, b = add(w, A, "a.flac"), add(w, B, "b.flac")
        await settle()
        r = F.queue(w.hub, JOE, "move", {"id": a, "folder": "/Music"})
        assert not r["ok"] and "pause it first" in r["error"]
        r = F.queue(w.hub, JOE, "move", {"id": b, "folder": "Music//Floyd/", "name": "b2.flac"})
        assert r["ok"]
        assert p.queue.items[b].folder == "/Music/Floyd" and p.queue.items[b].name == "b2.flac"
        assert m.kept.queues[42][1]["folder"] == "/Music/Floyd"
        assert not F.queue(w.hub, JOE, "move", {"id": b, "folder": "/a/../b"})["ok"]
        f.waiting[A].set_result({"ok": True, "file_id": 1, "failed": {}})
        await settle()
        assert f.calls[-1] == (B, "b2.flac", "/Music/Floyd")  # stored where it was moved
        r = F.queue(w.hub, JOE, "move", {"id": a, "folder": "/x"})
        assert not r["ok"] and "stored already" in r["error"]
    asyncio.run(go())


def test_what_a_download_reports(cert):
    async def go():
        w, m = world(cert)
        p, _ = m.open(JOE)
        f = Fetches()
        p.fetch = f
        t0 = time.time()
        a = add(w, A, "a.flac")
        await settle()
        it = p.queue.items[a]
        it.samples.clear()
        it.samples.extend([(w.clock() - 4, 0), (w.clock(), 8000)])
        v = items(w)["a.flac"]
        assert v["active"] == ["alice", "bob"] and len(v["sources"]) == 3  # "from 2 of 3"
        assert v["stage"] == "downloading" and v["done"] == 1000 and v["rate"] == 2000
        assert v["started_at"] >= t0 and v["finished_at"] == 0 and v["priority"] == "normal"
        f.waiting[A].set_result({"ok": True, "file_id": 1, "failed": {}, "already": True})
        await settle()
        v = items(w)["a.flac"]
        assert v["state"] == "done" and v["done"] == 4000 and v["finished_at"] >= v["started_at"]
        assert v["already"] is True and "active" not in v
        row = m.kept.queues[42][0]
        assert row["started_at"] == v["started_at"] and row["finished_at"] == v["finished_at"]
    asyncio.run(go())


def test_the_partial_file_goes_when_the_download_wont_be_tried_again(cert, tmp_path):
    async def go():
        w, m = world(cert, tmp_path)
        p, _ = m.open(JOE)
        f = Fetches()
        p.fetch = f
        a = add(w, A, "a.flac")
        await settle()
        part = ST.partial_path(m.partial_dir, 42, A)
        for x in (part, part + ".tthl"):
            open(x, "wb").write(b"x")
        # a retry later keeps it
        f.waiting[A].set_result({"ok": False, "error": "busy", "failed": {"alice": "maxedout"}})
        await settle()
        assert p.queue.items[a].state == "waiting" and os.path.exists(part)
        # removed: it goes, the tree too
        assert F.queue(w.hub, JOE, "remove", a)["ok"]
        assert not os.path.exists(part) and not os.path.exists(part + ".tthl")
        # failed for good: it goes
        b = add(w, B, "b.flac")
        await settle()
        bpart = ST.partial_path(m.partial_dir, 42, B)
        open(bpart, "wb").write(b"x")
        f.waiting[B].set_result({"ok": False, "error": "gone", "failed": {"alice": "not_available"}})
        await settle()
        assert p.queue.items[b].state == "failed" and not os.path.exists(bpart)
    asyncio.run(go())


def test_at_startup_partial_files_no_download_owns_go(tmp_path):
    d = tmp_path / "partial"
    d.mkdir()
    keep = {(42, A), (42, B)}
    names = [f"42-{A}.part", f"42-{A}.part.tthl", f"42-{B}.part", f"77-{A}.part",
             f"42-{C}.part.tthl", f"{A}-1a2b3c4d.part", "notes.txt"]
    for n in names:
        (d / n).write_bytes(b"x")
    assert ST.sweep_partials(str(d), keep) == 3
    assert sorted(os.listdir(d)) == sorted([f"42-{A}.part", f"42-{A}.part.tthl",
                                            f"42-{B}.part", "notes.txt"])


def test_the_kept_rows_carry_priority_progress_and_times_and_paused_ones_come_back(database):
    k = Kept(database)
    it = Item(1, A, 4000, "a.flac", "/D", ["alice"], state="paused", priority=1, done=1000,
              started_at=100.0)
    k.save_item(42, "Joe", it.row())
    k.save_item(42, "Joe", Item(2, B, 10, "b.flac", "/D", ["bob"], state="done",
                                finished_at=200.0).row())
    database.flush_sync()
    again = Kept(database)
    assert asyncio.run(again.load())
    assert [r["id"] for r in again.queues[42]] == [1]  # paused: read at startup, its file kept
    r = again.queues[42][0]
    assert (r["state"], r["priority"], r["done_bytes"], r["started_at"]) == ("paused", 1, 1000,
                                                                            100.0)
    assert again.pending() == {} and again.partials() == {(42, A)}  # nothing to do while paused
    back = Item.from_row(r)
    assert back.state == "paused" and back.priority == 1 and back.done == 1000
    new = asyncio.run(again.load_history(42))
    assert new[0]["finished_at"] == 200.0 and new[0]["done_bytes"] == 10


def test_a_live_download_counts_what_it_resumed():
    live = Live(done=500)
    it = Item(1, A, 4000, "a", "/D", ["x"], state="running", done=200)
    it.live = live
    assert it.verified() == 500
    it.live = None
    assert it.verified() == 200
