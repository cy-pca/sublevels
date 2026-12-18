"""The files calls (sublevels.dc.files, P5 §6.5) and the download queue (sublevels.dc.queue):
who may use them, a search's results grouped by TTH, and the queue's runs, retries and limits."""

import asyncio

import pytest

from nmdc_fakes import World

from sublevels.dc import files as F
from sublevels.dc import proxy as X
from sublevels.dc.storage import StorageError
from sublevels.nmdc import HubConfig

JOE = {"id": "txwtf:42", "account": "42", "name": "joe"}
A, B = "LWPNACQDBZRYXW3VHJVCJ64QBZNGHOHHHZWCLNQ", "VK54ZIEEVTWNAUI5D5RDFIL37LX2IQNSTAXFKSA"


def world(**kw):
    w = World(HubConfig(public_address="203.0.113.5:411", **kw))
    m = X.ProxyManager(w.hub, cert="c", key="k", clock=w.clock)
    m.listener, m.address, m.port = object(), "203.0.113.5:412", 412
    w.hub.dc = m
    return w, m


def test_who_may_search_and_download():
    w, m = world()
    assert F.available(w.hub, {"id": "guest:1"})["why"].startswith("sign in")
    assert F.available(w.hub, JOE) == {
        "search": True, "download": False, "why": "this hub has no storage to download into"}
    m.store = object()
    assert F.available(w.hub, {"id": "account:olive", "name": "olive"})["download"] is False
    assert F.available(w.hub, JOE) == {"search": True, "download": True, "why": ""}
    w.hub.dc = None
    assert F.available(w.hub, JOE)["search"] is False
    assert F.search(w.hub, JOE, "x") == {"ok": False, "error": "this hub has no DC proxy"}


def test_results_are_grouped_by_tth():
    w, m = world()
    a, ca = w.login("alice", ip="10.0.0.1")
    b, cb = w.login("bob", ip="10.0.0.2")
    got = F.search(w.hub, JOE, "song")
    assert got["ok"]
    sid = got["id"]
    w.send(a, f"$SR alice Music\\song.flac\x05900 1/3\x05TTH:{A} (1.2.3.4:411)\x05joe|")
    w.send(b, f"$SR bob Other\\song (copy).flac\x05900 2/2\x05TTH:{A} (1.2.3.4:411)\x05joe|")
    w.send(b, f"$SR bob x\\song.txt\x0510 2/2\x05TTH:{B} (1.2.3.4:411)\x05joe|")
    w.send(b, "$SR bob Music\\song 2/2\x05TTH:" + "A" * 39 + " (1.2.3.4:411)\x05joe|")  # a dir
    r = F.results(w.hub, JOE, sid)
    assert r["ok"] and [x["tth"] for x in r["results"]] == [A, B]
    assert r["results"][0]["sources"] == [{"nick": "alice", "free": 1, "total": 3},
                                          {"nick": "bob", "free": 2, "total": 2}]
    assert r["results"][0]["name"] == "song.flac" and r["results"][0]["size"] == 900
    assert F.results(w.hub, JOE, sid + 1)["results"] == []
    assert F.search(w.hub, JOE, "")["ok"] is False


class FakeFetch:
    """Proxy.fetch, answered by the test."""

    def __init__(self):
        self.calls = []
        self.waiting: list[asyncio.Future] = []

    async def __call__(self, tth, size, name, sources, folder="/Downloads", progress=None,
                       live=None):
        self.calls.append((tth, name, list(sources)))
        fut = asyncio.get_running_loop().create_future()
        self.waiting.append(fut)
        if progress:
            progress(size // 2)
        out = await fut
        if isinstance(out, Exception):
            raise out
        return out


def test_the_queue():
    async def go():
        w, m = world(dc_proxy_downloads=2)
        m.store = object()
        p, _ = m.open(JOE)
        fake = FakeFetch()
        p.fetch = fake
        add = lambda tth, n, srcs: F.queue(w.hub, JOE, "add", {  # noqa: E731
            "tth": tth, "size": 1000, "name": n, "sources": srcs})
        assert add(A, "a.bin", ["alice"])["ok"]
        assert add(A, "a.bin", ["bob"])["item"]["sources"] == ["alice", "bob"]  # grows
        assert add(B, "b.bin", ["bob"])["ok"]
        c = add("C" * 39, "c.bin", ["carol"])
        await asyncio.sleep(0)
        states = {i["name"]: i["state"] for i in c["items"]}
        assert states == {"a.bin": "running", "b.bin": "running", "c.bin": "queued"}  # 2 at once
        assert [i["received"] for i in F.queue(w.hub, JOE)["items"]][:2] == [500, 500]
        for bad, why in [({"tth": "x", "size": 1, "name": "n", "sources": ["a"]}, "TTH"),
                         ({"tth": A, "size": 1, "name": "n", "sources": []}, "no source"),
                         ({"tth": A, "size": 1, "name": "..", "sources": ["a"]}, "name")]:
            got = F.queue(w.hub, JOE, "add", bad)
            assert not got["ok"] and why in got["error"], got
        # a.bin: done; b.bin: no slot (retried later); c.bin starts in its place
        fake.waiting[0].set_result({"ok": True, "file_id": 7, "path": "/Downloads/a.bin",
                                    "url": "/u/7", "sha256": "s", "failed": {}})
        fake.waiting[1].set_result({"ok": False, "error": "no source delivered the file",
                                    "failed": {"bob": "maxedout"}})
        for _ in range(5):
            await asyncio.sleep(0)
        items = {i["name"]: i for i in F.queue(w.hub, JOE)["items"]}
        assert items["a.bin"]["state"] == "done" and items["a.bin"]["file_id"] == 7
        assert items["b.bin"]["state"] == "waiting" and items["b.bin"]["retry_in"] == 60
        assert items["c.bin"]["state"] == "running"
        # c.bin: no room, a failure for good; b.bin's retry comes when it's due
        fake.waiting[2].set_result(StorageError("no room"))
        for _ in range(5):
            await asyncio.sleep(0)
        items = {i["name"]: i for i in F.queue(w.hub, JOE)["items"]}
        assert items["c.bin"]["state"] == "failed" and items["c.bin"]["error"] == "no room"
        w.clock.advance(61)
        m.sweep()  # pumps the queue
        await asyncio.sleep(0)
        assert {i["name"]: i["state"] for i in F.queue(w.hub, JOE)["items"]}["b.bin"] == "running"
        fake.waiting[3].set_result({"ok": False, "error": "x", "failed": {"bob": "not_available"}})
        for _ in range(5):
            await asyncio.sleep(0)
        items = {i["name"]: i for i in F.queue(w.hub, JOE)["items"]}
        assert items["b.bin"]["state"] == "failed"  # nobody has it: not retried
        cid = items["c.bin"]["id"]
        assert F.queue(w.hub, JOE, "retry", cid)["ok"]
        await asyncio.sleep(0)
        assert fake.calls[-1][1] == "c.bin"
        assert F.queue(w.hub, JOE, "remove", cid)["ok"]
        assert F.queue(w.hub, JOE, "remove", cid) == {"ok": False, "error": "no such download"}
        assert F.queue(w.hub, JOE, "frob")["ok"] is False
        # a hub account (no TX.WTF storage) can't queue
        assert F.queue(w.hub, {"id": "account:olive", "name": "olive"}, "add", {
            "tth": A, "size": 1, "name": "n", "sources": ["a"]})["ok"] is False

    asyncio.run(asyncio.wait_for(go(), 30))


def test_a_dropped_proxy_cancels_its_downloads():
    async def go():
        w, m = world()
        m.store = object()
        p, _ = m.open(JOE)
        fake = FakeFetch()
        p.fetch = fake
        F.queue(w.hub, JOE, "add", {"tth": A, "size": 10, "name": "a", "sources": ["x"]})
        await asyncio.sleep(0)
        task = next(iter(p.queue.items.values())).task
        m.drop(p, "test")
        await asyncio.sleep(0)
        assert task.cancelled()

    asyncio.run(asyncio.wait_for(go(), 30))


@pytest.mark.parametrize("op", ["list", "remove"])
def test_queue_without_a_proxy(op):
    w, m = world(dc_proxy=False)
    assert F.queue(w.hub, JOE, op, 1)["ok"] is False


# -- F2: search answers from a share, and the share roots ---------------------------------------

def _index():
    from sublevels.dc.share import Entry, ShareIndex
    return ShareIndex([Entry(1, "Music/Pink Floyd/01 Speak.flac", 900, A, "k1"),
                       Entry(2, "Music/notes.txt", 10, B, "k2"),
                       Entry(3, "Video/floyd live.mkv", 5000, "C" * 39, "k3")])


def test_matching_a_search_against_a_share():
    idx = _index()
    q = lambda *a: [(p, s) for p, s, _ in idx.search(*a)]  # noqa: E731
    assert q("F?F?0?1?floyd", 10) == [("Music/Pink Floyd", None),
                                     ("Music/Pink Floyd/01 Speak.flac", 900),
                                     ("Video/floyd live.mkv", 5000)]
    assert q("F?F?0?2?floyd", 10) == [("Music/Pink Floyd/01 Speak.flac", 900)]  # audio only
    assert q("F?F?0?8?floyd", 10) == [("Music/Pink Floyd", None)]  # folders only
    assert q("T?T?1000?1?floyd", 10) == [("Music/Pink Floyd", None),
                                        ("Music/Pink Floyd/01 Speak.flac", 900)]  # at most 1000
    assert q("T?F?1000?1?floyd", 10) == [("Video/floyd live.mkv", 5000)]  # at least: no dirs
    assert q("F?F?0?1?music$speak", 10) == [("Music/Pink Floyd/01 Speak.flac", 900)]
    assert q("F?F?0?1?pink floyd/speak", 10) == []  # a term never spans names
    assert q(f"F?T?0?9?TTH:{B}", 10) == [("Music/notes.txt", 10)]
    assert q("F?F?0?1?floyd", 1) == [("Music/Pink Floyd", None)]  # the limit
    assert q("garbage", 10) == []


def test_proxies_answer_searches():
    w, m = world()
    p, _ = m.open(JOE)
    p.index = _index()
    sent = []

    class Udp:
        def sendto(self, data, addr):
            sent.append((data, addr))
    m._udp = Udp()
    a, ca = w.login("alice", ip="10.0.0.1", mode="P")
    b, cb = w.login("bob", ip="10.0.0.2")
    ca.take(), cb.take()
    w.send(a, "$Search Hub:alice F?F?0?2?floyd|")  # passive: through the hub, to alice
    got = [x for x in ca.take() if x.startswith("$SR joe ")]
    assert got == [f"$SR joe Music\\Pink Floyd\\01 Speak.flac\x05900 3/3\x05TTH:{A} "
                   "(203.0.113.5:411)|"]
    w.send(b, "$Search 10.0.0.2:4000 F?F?0?8?floyd|")  # active: by UDP, to bob's address
    assert sent == [(b"$SR joe Music\\Pink Floyd 3/3\x05TTH:" + b"A" * 39 + b" (203.0.113.5:411)|",
                     ("10.0.0.2", 4000))]
    # another proxy's search: answered straight into it, not by UDP
    q, _ = m.open({"id": "txwtf:7", "account": "7", "name": "olive"})
    sid = q.search("floyd")
    assert {r.path for r in q.results_of(sid)} == {"Music/Pink Floyd",
                                                   "Music/Pink Floyd/01 Speak.flac",
                                                   "Video/floyd live.mkv"}
    assert len(sent) == 1 and p.results_of(p.search_id) == []  # nobody answers its own


def test_the_share_roots_call():
    async def go():
        w, m = world()
        m.store = object()
        built = []

        async def fake_build(files, user_id, roots, db=None, **kw):  # kw: FU4a's progress, now
            built.append((user_id, [r.tag for r in roots]))
            return _index()

        import sublevels.dc.share as SH
        orig, SH.build = SH.build, fake_build
        try:
            assert F.share(w.hub, JOE) == {"ok": True, "roots": [], "files": 0, "size": 0,
                                           "skipped": {}, "building": False}
            got = F.share(w.hub, JOE, "set", [{"tag": "Music", "name": "My Music"}, "photos"])
            assert got["ok"] and [(r["tag"], r["name"]) for r in got["roots"]] == [
                ("music", "My Music"), ("photos", "photos")]
            assert {r["state"] for r in got["roots"]} == {"indexing"}  # FU4a: being built
            p = m.get("joe")
            await p.building
            assert built == [(42, ["music", "photos"])]
            got = F.share(w.hub, JOE)
            assert got["files"] == 3 and got["size"] == 5910 and not got["building"]
            assert F.share(w.hub, JOE, "set", [{"tag": "a", "name": "x"},
                                               {"tag": "b", "name": "X"}])["ok"] is False
            assert F.share(w.hub, JOE, "set", [{"tag": f"t{i}"} for i in range(17)])["ok"] is False
            assert F.share(w.hub, {"id": "account:olive", "name": "olive"}, "set",
                           [{"tag": "x"}])["ok"] is False
            assert F.share(w.hub, JOE, "frob")["ok"] is False
        finally:
            SH.build = orig

    asyncio.run(asyncio.wait_for(go(), 30))


def test_a_proxy_whose_nick_an_nmdc_user_holds_never_answers():
    """Unlisted (an NMDC user holds its nick), a proxy answers no search by any path: a result
    under that nick would send the searcher's $ConnectToMe to the NMDC user instead."""
    w, m = world()
    j, _ = w.login("joe", ip="10.0.0.9")  # online first: holds the nick the proxy would take
    assert j.state != "closed"
    got, why = m.open(JOE)
    assert got is None and "online over NMDC" in why
    p = m.get("joe")  # it exists, unlisted
    p.index = _index()
    sent = []

    class Udp:
        def sendto(self, data, addr):
            sent.append((data, addr))
    m._udp = Udp()
    a, ca = w.login("alice", ip="10.0.0.1", mode="P")
    b, cb = w.login("bob", ip="10.0.0.2")
    ca.take(), cb.take()
    w.send(b, "$Search 10.0.0.2:4000 F?F?0?1?floyd|")  # active: no UDP $SR from the proxy
    w.send(a, "$Search Hub:alice F?F?0?1?floyd|")  # passive: none through the hub
    q, _ = m.open({"id": "txwtf:7", "account": "7", "name": "olive"})
    sid = q.search("floyd")  # proxy to proxy: none either
    assert sent == []
    assert not [x for x in ca.take() if x.startswith("$SR joe ")]
    assert q.results_of(sid) == []


def test_another_accounts_proxy_is_no_download_source_yet(tmp_path):
    """Between sublevels clients the bytes go client to client (FILES §2.5, Q6; FU5), which isn't
    built: the hub refuses another account's proxy as a source in plain words, when a download
    is added, when a folder is added from that account's list, and when an earlier one connects."""
    from sublevels.dc import download as D
    from sublevels.dc import peer as P
    from sublevels.dc import queue as Q
    w, m = world()
    m.store = object()  # downloads are possible (its storage isn't touched here)
    alice, _ = w.login("alice", ip="10.0.0.1")
    w.login("olive", ip="10.0.0.3")  # online over NMDC first: an olive proxy stays unlisted
    joe, _ = m.open(JOE)
    pat, _ = m.open({"id": "txwtf:8", "account": "8", "name": "pat"})
    m.open({"id": "txwtf:9", "account": "9", "name": "olive"})
    joe.queue.pump = lambda: None
    assert m.account_source(joe, "pat") == P.ACCOUNT_SOURCE
    assert m.account_source(joe, "PAT") == P.ACCOUNT_SOURCE  # the nick folds
    assert m.account_source(joe, "joe") == P.OWN_SOURCE
    assert m.account_source(joe, "alice") is None  # an NMDC user
    assert m.account_source(joe, "olive") is None  # the NMDC user holding the nick, as listed
    assert m.account_source(joe, "nobody") is None  # no one: "isn't online", as before
    # added alone: refused in those words; beside an NMDC user: left out
    r = F.queue(w.hub, JOE, "add", {"tth": A, "size": 10, "name": "x", "sources": ["pat"]})
    assert r == {"ok": False, "error": P.ACCOUNT_SOURCE}
    r = F.queue(w.hub, JOE, "add", {"tth": B, "size": 10, "name": "y", "sources": ["joe"]})
    assert r == {"ok": False, "error": P.OWN_SOURCE}
    r = F.queue(w.hub, JOE, "add", {"tth": A, "size": 10, "name": "x",
                                    "sources": ["pat", "alice"]})
    assert r["ok"] and r["item"]["sources"] == ["alice"]
    with pytest.raises(ValueError, match="need both apps"):  # queued already: still refused
        joe.queue.add(A, 10, "x", ["pat"])
    assert joe.queue.add(A, 10, "x", ["pat", "bob"]).sources == ["alice", "bob"]  # pat left out
    # a folder from that account's list (browsed from its index): refused before the walk
    r = asyncio.run(F.add_folder(w.hub, JOE, {"user": "pat", "path": ["Music"]}))
    assert r == {"ok": False, "error": P.ACCOUNT_SOURCE}
    assert len(joe.queue.items) == 1
    # one queued before (kept from an earlier run): its attempt drops the source, not retried

    async def go():
        with pytest.raises(P.AccountSource, match="need both apps"):
            await m.connect_source(joe, "pat")
        with pytest.raises(P.PeerError, match="isn't online"):
            await m.connect_source(joe, "nobody")
        out = await D.download(bytes(24), 10, str(tmp_path / "part"), [X.Source(joe, "pat")])
        return out
    out = asyncio.run(go())
    assert not out.complete and out.failed == {"pat": "account"}
    assert "account" not in Q.RETRY and "account" not in D.Outcome.RETRY
    assert pat.queue is not joe.queue
