"""FU3a (docs/CLIENT_FILES.md, FU3): browsing a user's files through the caller's DC proxy. An NMDC
user's list fetched over P2P (a fake peer here), a proxy's own share and another account's read
from their index with no network; one folder at a time, paged; Find in this list; the caps (a list's
bytes, the hub-wide entries, two lists an account, the idle expiry, the failure hold, ten fetches a
minute, one at a time); downloading a folder from a hostile list, every destination cleaned and
under the folder asked for; and one account never reading another's lists or state."""

import asyncio
import bz2
import hashlib
from xml.sax.saxutils import quoteattr

import pytest
from nmdc_fakes import World

from sublevels.dc import browse as B
from sublevels.dc import filelist as FL
from sublevels.dc import files as F
from sublevels.dc import proxy as X
from sublevels.dc import tth as T
from sublevels.dc.share import Entry, ShareIndex
from sublevels.nmdc import HubConfig

JOE = {"id": "txwtf:42", "account": "42", "name": "joe"}
ANN = {"id": "txwtf:7", "account": "7", "name": "ann"}


def tth(i) -> str:
    return T.base32(hashlib.sha256(f"file {i}".encode()).digest()[:24])


def xml(tree: dict) -> bytes:
    """A files.xml.bz2 of TREE: {name: subtree} folders, {name: (size, i)} files."""
    def walk(t, out):
        for name, v in t.items():
            if isinstance(v, dict):
                out.append(f"<Directory Name={quoteattr(name)}>")
                walk(v, out)
                out.append("</Directory>")
            else:
                out.append(f"<File Name={quoteattr(name)} Size=\"{v[0]}\" TTH=\"{tth(v[1])}\"/>")
    out = ['<?xml version="1.0" encoding="utf-8" standalone="yes"?>',
           '<FileListing Version="1" CID="X" Base="/" Generator="test">']
    walk(tree, out)
    out.append("</FileListing>")
    return bz2.compress("".join(out).encode())


LIST = {"Music": {"Album": {"01 Intro.flac": (100, 1), "02 Song.flac": (200, 2)},
                  "single song.mp3": (50, 3)},
        "readme.txt": (5, 4)}


class FakePeer:
    def __init__(self, data: bytes, fail=None):
        self.data, self.fail, self.closed = data, fail, False

    async def get(self, type_, ident, start, count, sink, *, zl1=False, flags=(), max_bytes=None):
        assert (type_, ident, start, count) == ("file", "files.xml.bz2", 0, -1)
        if self.fail is not None:
            raise self.fail
        for i in range(0, len(self.data), 512):
            await sink(self.data[i:i + 512])

    async def close(self):
        self.closed = True


def world(**kw):
    w = World(HubConfig(public_address="203.0.113.5:411", **kw))
    m = X.ProxyManager(w.hub, cert="c", key="k", clock=w.clock)
    m.listener, m.address, m.port = object(), "203.0.113.5:412", 412
    w.hub.dc = m
    m.calls = []
    m.lists = {}  # nick -> the bytes its fake peer sends (or an exception)

    async def connect_source(p, nick):
        m.calls.append((p.nick, nick))
        got = m.lists.get(nick.casefold(), xml(LIST))
        return FakePeer(b"", got) if isinstance(got, Exception) else FakePeer(got)
    m.connect_source = connect_source
    return w, m


def run(coro):
    return asyncio.run(coro)


async def ready(w, who, user, **kw):
    """files.list until its fetch is done (the fake peer answers at once)."""
    r = F.browse(w.hub, who, user, **kw)
    p = w.hub.dc.proxies[who["name"]]
    await asyncio.gather(*p.tasks, return_exceptions=True)  # a replaced one was cancelled
    return F.browse(w.hub, who, user, **kw)


def test_an_nmdc_users_list_one_folder_at_a_time():
    w, m = world()
    w.login("alice", share=1 << 30)

    async def go():
        r = F.browse(w.hub, JOE, "alice")
        assert r["ok"] and r["state"] == "fetching" and r["dirs"] == []  # answered at once
        assert "push" not in r  # the relay doesn't scope reads here: nothing is pushed
        r = await ready(w, JOE, "alice")
        assert r["state"] == "ready" and r["files"] == [{"name": "readme.txt", "size": 5,
                                                         "tth": tth(4)}]
        assert r["dirs"] == [{"name": "Music", "size": 350, "files": 3, "dirs": 1}]
        assert r["total"] == 2 and not r["more"] and (r["all_files"], r["all_size"]) == (4, 355)
        r = F.browse(w.hub, JOE, "alice", ["Music"], limit=1)
        assert [d["name"] for d in r["dirs"]] == ["Album"] and r["files"] == [] and r["more"]
        r = F.browse(w.hub, JOE, "alice", "/Music/", offset=1, limit=1)
        assert [f["name"] for f in r["files"]] == ["single song.mp3"] and not r["more"]
        assert not F.browse(w.hub, JOE, "alice", ["Nope"])["ok"]
        f = await F.browse_find(w.hub, JOE, "alice", "song")
        assert sorted((x["path"], x["name"]) for x in f["files"]) == [
            (["Music"], "single song.mp3"), (["Music", "Album"], "02 Song.flac")]
        assert m.calls == [("joe", "alice")]  # fetched once, then kept
        assert w.hub.counters.totals["proxy_lists"] == 1
    run(go())


def test_your_own_share_and_another_accounts_are_read_with_no_network():
    w, m = world()

    async def go():
        p, _ = m.open(JOE)
        p.index = ShareIndex([Entry(1, "Shared/a.flac", 10, tth(1), "k1"),
                              Entry(2, "Shared/sub/b.flac", 20, tth(2), "k2")])
        r = await ready(w, JOE, "")
        assert r["state"] == "ready" and [d["name"] for d in r["dirs"]] == ["Shared"]
        a, _ = m.open(ANN)
        r = await ready(w, ANN, "joe")  # joe's proxy's share, as NMDC users get it
        assert r["state"] == "ready" and r["dirs"][0] == {"name": "Shared", "size": 30,
                                                         "files": 2, "dirs": 1}
        a.index = None
        r = await ready(w, JOE, "ann")
        assert r["state"] == "failed" and "shares nothing" in r["error"]
        assert m.calls == []
    run(go())


def test_failures_are_said_and_held_30_seconds():
    w, m = world()
    w.login("alice", share=1 << 30)
    w.login("bob", share=0)
    m.lists["alice"] = __import__("sublevels.dc.peer", fromlist=["MaxedOut"]).MaxedOut(None)

    async def go():
        r = await ready(w, JOE, "alice")
        assert r["state"] == "failed" and "no free slot" in r["error"]
        r = await ready(w, JOE, "alice")  # held: answered again, not fetched again
        assert r["state"] == "failed" and len(m.calls) == 1
        w.clock.advance(B.FAILED_HOLD + 1)
        m.lists["alice"] = xml(LIST)
        assert (await ready(w, JOE, "alice"))["state"] == "ready" and len(m.calls) == 2
        assert "shares nothing" in (await ready(w, JOE, "bob"))["error"]
        assert "isn't online" in (await ready(w, JOE, "carol"))["error"]
        assert w.hub.counters.totals["proxy_lists_failed.maxedout"] == 1
    run(go())


def test_the_caps(monkeypatch):
    w, m = world(dc_proxy_list_entries=8)
    for n in ("alice", "bob", "cyd", "dee"):
        w.login(n, share=1 << 30)
    small = {"a.flac": (1, 1), "b.flac": (1, 2), "c.flac": (1, 3)}  # 3 entries
    for n in ("alice", "bob", "cyd"):
        m.lists[n] = xml(small)
    m.lists["dee"] = xml({f"f{i}.flac": (1, i) for i in range(9)})  # 9: over the hub's cap

    async def go():
        assert (await ready(w, JOE, "alice"))["state"] == "ready"
        w.clock.advance(1)
        assert (await ready(w, ANN, "bob"))["state"] == "ready"
        w.clock.advance(1)
        r = await ready(w, ANN, "dee")
        assert r["state"] == "failed" and r["error"] == B.TOO_LARGE
        assert "alice" in m.proxies["joe"].browser.lists  # it evicted nobody's
        w.clock.advance(1)
        assert (await ready(w, ANN, "cyd"))["state"] == "ready"  # 3 + 3 + 3 > 8
        assert "alice" not in m.proxies["joe"].browser.lists  # the least recently used went
        assert "bob" in m.proxies["ann"].browser.lists
        # two lists an account: a third pushes out its least recently used
        assert list(m.proxies["ann"].browser.lists) == ["bob", "cyd"]
        # unused for LIST_IDLE seconds: gone (the proxies' sweep asks each browser)
        b = m.proxies["ann"].browser
        w.clock.advance(B.LIST_IDLE + 1)
        b.expire()
        assert not b.lists
    run(go())
    w, m = world()  # filelist's own limit on the XML inflated (300 bytes here): too large too
    w.login("alice", share=1 << 30)
    m.lists["alice"] = xml({f"a long song name number {i}.flac": (1, i) for i in range(20)})
    orig = FL.parse
    monkeypatch.setattr(FL, "parse", lambda data, **kw: orig(data, **{**kw, "max_xml": 300}))
    assert run(ready(w, JOE, "alice"))["error"] == B.TOO_LARGE
    monkeypatch.setattr(FL, "parse", orig)
    monkeypatch.setattr(B, "LIST_BYTES", 100)
    w, m = world()
    w.login("alice", share=1 << 30)
    m.lists["alice"] = xml({f"song number {i}.flac": (1, i) for i in range(50)})
    assert run(ready(w, JOE, "alice"))["error"] == B.TOO_LARGE  # over the compressed cap


def test_ten_fetches_a_minute_and_one_at_a_time():
    w, m = world()
    for i in range(12):
        w.login(f"u{i}", share=1 << 30)

    async def go():
        for i in range(10):
            assert (await ready(w, JOE, f"u{i}"))["state"] == "ready"
        r = F.browse(w.hub, JOE, "u10")
        assert not r["ok"] and "10 lists in the last minute" in r["error"]
        w.clock.advance(61)
        # one at a time: a connected fetch keeps its turn; one not connected yet is replaced
        gate = asyncio.Event()

        async def slow(p, nick):
            m.calls.append((p.nick, nick))
            await gate.wait()
            return FakePeer(xml(LIST))
        m.connect_source = slow
        assert F.browse(w.hub, JOE, "u10")["state"] == "fetching"
        await asyncio.sleep(0)
        assert F.browse(w.hub, JOE, "u11")["state"] == "fetching"  # u10 hadn't connected
        await asyncio.sleep(0)
        assert "u10" not in m.proxies["joe"].browser.lists
        m.proxies["joe"].browser.lists["u11"].connected = True
        r = F.browse(w.hub, JOE, "u0")
        assert not r["ok"] and r["error"].startswith("still getting u11's list")
        gate.set()
        await asyncio.gather(*m.proxies["joe"].tasks, return_exceptions=True)
        assert F.browse(w.hub, JOE, "u11")["state"] == "ready"
    run(go())


def kept(tree: FL.Directory, user="mallory") -> B.Kept:
    k = B.Kept(user, state="ready", root=tree)
    k.sums = B._prepare(tree)
    return k


def D(name, *kids):
    d = FL.Directory(name)
    for x in kids:
        (d.dirs if isinstance(x, FL.Directory) else d.files).append(x)
    return d


def Fi(name, i):
    return FL.File(name, 10, tth(i))


def test_a_folder_from_a_hostile_list_lands_under_the_folder_asked_for():
    """Names a remote user controls, cleaned as a single file's are: no `..`, `.` or empty parts,
    no slashes, backslashes, NUL or control characters, 255 bytes a name, 32 parts deep; names
    that clean alike told apart, never overwritten."""
    w, m = world()
    m.store = object()  # downloads are possible (its storage isn't touched here)
    deep = D("d0")
    cur = deep
    for i in range(1, 100):  # depth 100
        nxt = D(f"d{i}")
        cur.dirs.append(nxt)
        cur = nxt
    cur.files.append(Fi("bottom.flac", 99))
    tree = D("", D("Hostile",
                   D("../../x", Fi("passwd", 1)),
                   D("..", Fi("up.flac", 2)),
                   D(".", Fi("dot.flac", 3)),
                   D("/etc", Fi("shadow", 4)),
                   D("a\\b", Fi("back.flac", 5)),
                   D("b", Fi("plain.flac", 6)),
                   D("nul\x00name\x01", Fi("ctl\x7f.flac", 7)),
                   D("x" * 300, Fi("y" * 300 + ".flac", 8)),
                   Fi("same.flac", 9), Fi("a/same.flac", 10), Fi("SAME.flac", 11),
                   deep))
    p, _ = m.open(JOE)
    p.queue.pump = lambda: None
    p.browser.lists["mallory"] = kept(tree)
    r = run(F.add_folder(w.hub, JOE, {"user": "mallory", "path": ["Hostile"],
                                            "folder": "/Downloads"}))
    assert r["ok"], r
    items = list(p.queue.items.values())
    places = [(it.folder, it.name) for it in items]
    assert len(places) == len(set(p_.casefold() for p_ in map(str, places)))  # none overwritten
    for folder, name in places:
        parts = folder.split("/")[1:]
        assert folder.startswith("/Downloads/Hostile") and parts[:2] == ["Downloads", "Hostile"]
        assert not any(x in ("", ".", "..") for x in parts), folder
        assert not any(c in folder + name for c in "\\\x00\x01\x7f"), (folder, name)
        assert "/" not in name and name not in ("", ".", "..")
        assert all(len(x.encode()) <= 255 for x in parts + [name]) and len(folder) <= 512
        assert len(parts) <= 32
    names = {it.name.casefold() for it in items}
    assert {"same.flac", "same (2).flac", "same (3).flac"} <= names  # three that clean alike
    folders = {it.folder for it in items}
    assert "/Downloads/Hostile/b" in folders and "/Downloads/Hostile/b (2)" in folders  # a\b, b
    assert r["left_out"] == {"too_deep": 1}  # the file 100 folders down
    assert r["queued"] == len(items) == 11


def test_a_folder_is_capped_and_the_queue_limits_still_apply():
    w, m = world()
    m.store = object()
    big = D("", D("Big", *[Fi(f"f{i}.flac", i) for i in range(2005)]))
    p, _ = m.open(JOE)
    p.queue.pump = lambda: None
    p.browser.lists["mallory"] = kept(big)
    r = run(F.add_folder(w.hub, JOE, {"user": "mallory", "path": ["Big"]}))
    # the queue's own limit (200) first; past add_folder's 2000, the rest wasn't gone through
    assert r["queued"] == 200 and r["left_out"] == {"queue_full": 1800, "over_cap": 5}
    p.queue.items.clear()
    p.queue.max_items = 10_000
    r = run(F.add_folder(w.hub, JOE, {"user": "mallory", "path": ["Big"]}))
    assert r["queued"] == B.FOLDER_FILES and r["left_out"] == {"over_cap": 5}
    r = run(F.add_folder(w.hub, JOE, {"user": "mallory", "path": ["Big"]}))
    # again: the 5 left over the cap go in, the 2000 queued already aren't queued twice
    assert (r["queued"], r["already"], r["left_out"]) == (5, B.FOLDER_FILES, {})
    assert not run(F.add_folder(w.hub, JOE, {"user": "nobody", "path": []}))["ok"]


class Tree:
    def __init__(self):
        self.values = {}

    def set_tree(self, key, value):
        self.values[key] = value


def test_one_account_never_reads_anothers_lists_or_state():
    tree = Tree()
    w = World(HubConfig(public_address="203.0.113.5:411"), tree=tree)
    m = X.ProxyManager(w.hub, cert="c", key="k", clock=w.clock)
    m.listener, m.address, m.port = object(), "203.0.113.5:412", 412
    w.hub.dc = m
    w.hub.read_scoped = True
    calls = []

    async def connect_source(p, nick):
        calls.append(p.nick)
        return FakePeer(xml(LIST))
    m.connect_source = connect_source
    w.login("alice", share=1 << 30)

    async def go():
        r = await ready(w, JOE, "alice")
        assert r["state"] == "ready" and r["push"] == "sublevels.files.u42.browse"  # read it there
        assert (await ready(w, ANN, "alice"))["push"] == "sublevels.files.u7.browse"
        assert calls == ["joe", "ann"]  # each account its own fetch, never another's copy
        assert tree.values["sublevels.files.u42.browse"]["state"] == "ready"
        assert tree.values["sublevels.files.u7.browse"]["user"] == "alice"
        assert (await F.browse_find(w.hub, ANN, "nobody", "x"))["state"] == "fetching"
        # a folder from a list the account hasn't got: refused, even if another account has it
        m.proxies["ann"].browser.lists.clear()
        m.store = object()
        assert not (await F.add_folder(w.hub, ANN, {"user": "alice", "path": []}))["ok"]
    run(go())
    m.drop(m.proxies["joe"], "its client is gone")
    assert tree.values["sublevels.files.u42"] == {}  # its state goes with it


def test_a_deep_or_long_folder_asked_for_is_refused():
    with pytest.raises(Exception):
        B.folder_items(D("x", Fi("a", 1)), "x", "/" + "/".join(["d"] * 40))


def big_kept(n=300_000):
    """A list of N files in one folder, as a fetch leaves it (sorted and summed)."""
    files = [FL.File(f"track {i:06d}.flac", 10, tth(i % 97)) for i in range(n)]
    files.reverse()  # out of order, as a peer may send them
    root = D("", D("All", *files))
    k = B.Kept("mallory", state="ready", root=root, entries=n + 1)
    k.sums = B._prepare(root)
    return k


def test_a_300000_file_list_leaves_the_hubs_loop_free(monkeypatch):
    """The hub's loop serves every account's NMDC sessions and calls: a page of a 300,000-file
    folder is a slice (sorted once, at the fetch), and Find in the whole list runs in a thread,
    one at a time an account, while the loop goes on."""
    import time
    k = big_kept()
    d = k.find(["All"])
    assert d.files[0].name == "track 000000.flac"  # sorted, once, by _prepare
    t = time.perf_counter()
    r = B.page(k, d, 150_000, 1000)
    assert time.perf_counter() - t < 0.05 and len(r["files"]) == 1000 and r["more"]
    assert r["files"][0]["name"] == "track 150000.flac"
    used = []
    real = asyncio.to_thread
    monkeypatch.setattr(B.asyncio, "to_thread", lambda fn, *a, **kw: (used.append(fn), real(fn, *a, **kw))[1])

    class Fake:
        finding = False

    async def go():
        b = Fake()
        ticks = 0
        stop = False

        async def ticker():
            nonlocal ticks
            while not stop:
                ticks += 1
                await asyncio.sleep(0)
        t = asyncio.ensure_future(ticker())
        refused = None

        async def second():
            nonlocal refused
            await asyncio.sleep(0)
            refused = await B.find_async(b, k, "nothing matches this", 0, 10)
        s2 = asyncio.ensure_future(second())
        got = await B.find_async(b, k, "nothing matches this", 0, 10)
        await s2
        stop = True
        await t
        return got, ticks, refused
    got, ticks, refused = run(go())
    assert got["files"] == [] and got["total"] == 0
    assert used == [B.find] and ticks > 5  # in a thread: the loop ticked on meanwhile
    assert refused == "still finding in a list: try again in a moment"  # one at a time


def test_a_folder_walk_stops_at_the_cap_and_skips_whats_queued():
    files = [Fi(f"f{i:04d}.flac", i) for i in range(2005)]
    d = D("Big", *files)
    B._prepare(d)
    items, already, deep, seen = B.folder_items(d, "Big", "/Downloads", B.FOLDER_FILES)
    assert len(items) == B.FOLDER_FILES and seen == B.FOLDER_FILES  # the rest never built
    known = frozenset(tth(i) for i in range(10))
    items, already, deep, seen = B.folder_items(d, "Big", "/Downloads", 3, known)
    assert [f.name for _, f, _ in items] == ["f0010.flac", "f0011.flac", "f0012.flac"]
    assert already == 10 and seen == 13


def test_one_folder_added_at_a_time_an_account():
    """add_folder's walk runs in a thread, and the hub's threads are every account's: a second
    while one is under way is refused, in plain words."""
    w, m = world()
    m.store = object()
    big = D("", D("Big", *[Fi(f"f{i}.flac", i) for i in range(50)]))
    p, _ = m.open(JOE)
    p.queue.pump = lambda: None
    p.browser.lists["mallory"] = kept(big)
    gate = __import__("threading").Event()
    real = B.folder_items

    def slow(*a, **kw):
        gate.wait(5)
        return real(*a, **kw)

    async def go():
        B_folder_items, B.folder_items = B.folder_items, slow
        try:
            first = asyncio.ensure_future(F.add_folder(w.hub, JOE, {"user": "mallory", "path": ["Big"]}))
            await asyncio.sleep(0.05)  # the first is in its thread
            second = await F.add_folder(w.hub, JOE, {"user": "mallory", "path": ["Big"]})
            gate.set()
            return await first, second
        finally:
            B.folder_items = B_folder_items
    first, second = run(go())
    assert first["ok"] and first["queued"] == 50
    assert second == {"ok": False, "error": "still adding a folder: try again in a moment"}
    assert not p.browser.adding  # the flag goes with the call
    assert run(F.add_folder(w.hub, JOE, {"user": "mallory", "path": ["Big"]}))["already"] == 50

