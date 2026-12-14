"""FU4a (docs/CLIENT_FILES.md, FU4): the share manager on the hub. A share build's progress (at
most once a second) and each root's counts; Refresh (one build at a time, once a minute); hashing
on its own bounded pool (SHARING); an account's uploads (who, what, how far, by the nick alone,
the last 20 kept); its own file tags for the picker, from the hub's TX.WTF database, never
another user's; and the state pushed to the account's own subtree only where reads are scoped."""

import asyncio
import hashlib
import json
import os
import random
import threading
import time

import pytest
from nmdc_fakes import World

from sublevels.dc import download as D
from sublevels.dc import files as F
from sublevels.dc import proxy as X
from sublevels.dc import share as SH
from sublevels.dc import tth as T
from sublevels.dc import upload as U
from sublevels.nmdc import HubConfig

JOE = {"id": "txwtf:5", "account": "5", "name": "joe"}


def need_rhash():
    try:
        T._load()
    except T.RhashMissing as e:  # pragma: no cover
        if os.environ.get("SUBLEVELS_REQUIRE_RHASH"):
            raise
        pytest.skip(f"librhash: {e}")


class Files:
    """share.build's files (storage.SharedFiles) over plain files in a folder."""

    def __init__(self, tmp_path, items):
        self.dir, self.rows = tmp_path, []
        for i, (name, tags, data) in enumerate(items, 1):
            (tmp_path / f"k{i}").write_bytes(data)
            self.rows.append({"file_id": i, "name": name, "size": len(data),
                              "sha256": hashlib.sha256(data).hexdigest(), "storage_key": f"k{i}",
                              "metadata": None, "tags": list(tags)})

    async def tagged(self, user_id, tags):
        return [dict(r, tags=[t for t in r["tags"] if t in tags]) for r in self.rows
                if any(t in tags for t in r["tags"])]

    def local_path(self, key):
        return str(self.dir / key)


def test_a_build_tells_its_progress_at_most_once_a_second_and_counts_each_root(tmp_path):
    need_rhash()
    items = [(f"a{i}.flac", ["a"], random.Random(i).randbytes(2000)) for i in range(5)]
    items += [(".hidden", ["a"], b"x"), ("b.flac", ["b"], b"y" * 300), ("both.flac", ["a", "b"], b"z" * 50)]
    files = Files(tmp_path, items)
    roots = [SH.Root("Alpha", "a"), SH.Root("Beta", "b")]
    told, t = [], [0.0]

    def now():
        t[0] += 0.3  # each look at the clock: 0.3 s later
        return t[0]
    idx = asyncio.run(SH.build(files, 5, roots, progress=told.append, now=now))
    assert told[0] == {"total": 9, "done": 0, "hashed": 0, "root": "", "current": ""}
    assert told[-1]["done"] == 9 and told[-1]["current"] == "" and told[-1]["hashed"] == 7
    middle = told[1:-1]
    assert middle and len(middle) < 9  # not every file: at most once a second
    assert any(x["root"] == "Beta" for x in middle) and all(
        x["current"].startswith(("Alpha/", "Beta/")) for x in middle if x["current"])
    per = idx.per_root(roots)
    assert per["Alpha"] == {"files": 6, "size": 5 * 2000 + 50, "skipped": {"name": 1}}
    assert per["Beta"] == {"files": 2, "size": 350, "skipped": {}}
    assert idx.skipped == {"name": 1} and idx.hashed == 7


def test_share_hashing_runs_on_its_own_bounded_pool(tmp_path, monkeypatch):
    """A big first build hashes on SHARING, at most dc_proxy_hash_threads at once: neither the
    default executor nor download.py's CHECKING and STORING pools."""
    files = Files(tmp_path, [(f"f{i}", ["a"], b"x") for i in range(8)])
    lock, live, most, where = threading.Lock(), [0], [0], set()

    def slow(path):
        with lock:
            live[0] += 1
            most[0] = max(most[0], live[0])
            where.add(threading.current_thread().name.split("_")[0])
        time.sleep(0.05)
        with lock:
            live[0] -= 1
        return "tree"
    monkeypatch.setattr(T, "hash_file", slow)
    assert D.configure_hashing(2) == 2 and D.SHARING._max_workers == 2
    try:
        async def go():
            return await asyncio.gather(*(SH._hash(files, r) for r in files.rows))
        assert asyncio.run(go()) == ["tree"] * 8
        assert most[0] == 2 and where == {"dc-share"}  # bounded, and its own pool
    finally:
        D.configure_hashing(0)


class Tree:
    def __init__(self):
        self.values = {}

    def set_tree(self, key, value):
        self.values[key] = value


def world(scoped=True):
    tree = Tree()
    w = World(HubConfig(public_address="203.0.113.5:411"), tree=tree)
    m = X.ProxyManager(w.hub, cert="c", key="k", clock=w.clock)
    m.listener, m.address, m.port = object(), "203.0.113.5:412", 412
    w.hub.dc = m
    w.hub.read_scoped = scoped
    m.store = object()  # an account with storage here (sharing needs one)
    return w, m, tree


def entry(i, path, size=10):
    return SH.Entry(i, path, size, T.base32(hashlib.sha256(path.encode()).digest()[:24]), f"k{i}")


def test_files_share_answers_each_roots_counts_state_progress_and_push():
    w, m, tree = world()
    p, _ = m.open(JOE)
    p.roots = [SH.Root("Music", "music"), SH.Root("Photos", "photos"), SH.Root("Docs", "docs")]
    p.index = SH.ShareIndex([entry(1, "Music/a.flac", 100), entry(2, "Music/b.flac", 50),
                             entry(3, "Photos/x.jpg", 7)], {"name": 1}, 0,
                            {"Music": {"name": 1}})
    r = F.share(w.hub, JOE)
    assert r["ok"] and r["files"] == 3 and r["size"] == 157 and not r["building"]
    assert r["roots"] == [
        {"tag": "music", "name": "Music", "files": 2, "size": 150, "skipped": {"name": 1}, "state": "ready"},
        {"tag": "photos", "name": "Photos", "files": 1, "size": 7, "skipped": {}, "state": "ready"},
        {"tag": "docs", "name": "Docs", "files": 0, "size": 0, "skipped": {}, "state": "ready"}]
    assert r["push"] == "sublevels.files.u5.share" and "progress" not in r

    async def go():
        p.building = asyncio.get_running_loop().create_future()  # a build under way
        p._share_progress({"total": 9, "done": 4, "hashed": 2, "root": "Photos",
                           "current": "Photos/x.jpg"})
        r = F.share(w.hub, JOE)
        assert r["building"] and [x["state"] for x in r["roots"]] == ["ready", "indexing", "waiting"]
        assert r["progress"] == {"total": 9, "done": 4, "hashed": 2, "root": "Photos",
                                 "current": "Photos/x.jpg"}
        pushed = tree.values["sublevels.files.u5.share"]
        assert pushed["state"] == "indexing" and pushed["current"] == "Photos/x.jpg"
        # one build at a time: a refresh during one is refused, not queued
        assert F.share(w.hub, JOE, "refresh") == {
            "ok": False, "error": "your share is being built now: it'll be ready shortly"}
        p.building.set_result(None)
        p.share_state = None
    asyncio.run(go())
    w2, m2, tree2 = world(scoped=False)
    p2, _ = m2.open(JOE)
    assert "push" not in F.share(w2.hub, JOE)  # nothing pushed where reads aren't scoped


def test_refresh_at_most_once_a_minute():
    w, m, tree = world()
    p, _ = m.open(JOE)
    assert F.share(w.hub, JOE, "refresh")["error"] == "you share nothing yet"
    p.roots = [SH.Root("Music", "music")]
    builds = []
    p.rebuild = lambda: builds.append(w.clock())
    assert F.share(w.hub, JOE, "refresh")["ok"] and len(builds) == 1
    r = F.share(w.hub, JOE, "refresh")
    assert r == {"ok": False, "error": "you refreshed your share less than a minute ago: wait a little"}
    w.clock.advance(X.REFRESH_EVERY + 1)
    assert F.share(w.hub, JOE, "refresh")["ok"] and len(builds) == 2


def test_uploads_are_the_nick_alone_and_the_last_20_kept():
    clock = [100.0]
    told = []
    up = U.Uploads(clock=lambda: clock[0], on_change=told.append)
    slots = U.Slots(3, clock=lambda: clock[0])
    a = up.begin("eve", "Music/a.flac", 1000)
    up.advance(a, 400)
    clock[0] += 2
    v = up.view(slots)
    assert v["active"] == [{"nick": "eve", "path": "Music/a.flac", "size": 1000, "sent": 400,
                            "rate": 200, "seconds": 2.0}]
    assert v["slots"] == {"used": 0, "total": 3, "mini_used": 0, "mini_total": U.MINISLOTS}
    up.end(a, "done")
    for i in range(25):
        up.end(up.begin(f"u{i}", "file list", 10), "broken" if i % 2 else "done")
    v = up.view(slots)
    assert v["active"] == [] and len(v["recent"]) == U.RECENT_UPLOADS == 20
    assert v["recent"][0]["nick"] == "u24" and v["sent"] == 400
    assert all(set(x) == {"nick", "path", "size", "sent", "rate", "seconds", "outcome", "ago"}
               for x in v["recent"])  # never an address, a client id or an account
    assert told.count(True) == 52 and told.count(False) == 1  # begin and end at once


def test_files_uploads_and_its_push_at_most_once_a_second():
    w, m, tree = world()
    p, _ = m.open(JOE)
    r = F.uploads(w.hub, JOE)
    assert r["ok"] and r["active"] == [] and r["push"] == "sublevels.files.u5.uploads"
    u = p.uploads.begin("eve", "Music/a.flac", 100)  # a begin: pushed at once
    got = json.loads(tree.values["sublevels.files.u5.uploads"]["json"])
    assert got["active"][0]["nick"] == "eve"
    at = tree.values["sublevels.files.u5.uploads"]["at"]
    p.uploads.advance(u, 10)  # within the second: not pushed again
    assert tree.values["sublevels.files.u5.uploads"]["at"] == at
    w.clock.advance(1.5)
    p.uploads.advance(u, 10)
    assert json.loads(tree.values["sublevels.files.u5.uploads"]["json"])["active"][0]["sent"] == 20
    p.uploads.end(u, "done")
    assert json.loads(tree.values["sublevels.files.u5.uploads"]["json"])["recent"][0]["outcome"] == "done"
    m.drop(p, "its client is gone")
    assert tree.values["sublevels.files.u5"] == {}  # its state goes with it


def test_your_tags_from_the_hubs_txwtf_database_never_anothers(tmp_path):
    """share op=tags: the caller's own file tags with counts, the most files first, deleted and
    encrypted files left out; another user's tags never counted; where the hub has no TX.WTF
    database, said."""
    pytest.importorskip("txwtf.core.blob_store")
    need_rhash()
    import datetime

    from test_dc_share import _add
    from test_dc_storage import _txwtf
    from txwtf.core import blob_store
    from txwtf.core.model import User, UserFile
    import txwtf.core.db as db

    from sublevels.dc import storage as ST

    async def go():
        store, engine = await _txwtf(tmp_path, limit=1 << 30, max_file=1 << 30)
        for i in range(3):
            await _add(store, tmp_path, f"m{i}.flac", b"m" * (10 + i), ["music"])
        await _add(store, tmp_path, "p.jpg", b"p" * 5, ["photos", "music"])
        gone = await _add(store, tmp_path, "gone.flac", b"g" * 7, ["music"])
        secret = await _add(store, tmp_path, "secret.bin", b"s" * 9, ["secret"])
        now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        async with db.get_session(engine, user_id=db.SYSTEM_USER_ID) as s:
            s.add(User(id=6, username="ann", email="ann@example.org", password="x", name="Ann",
                       created_time=now, modified_time=now, accessed_time=now))
            await s.commit()
        async with db.get_session(engine, user_id=0) as s:
            uf = await s.get(UserFile, gone)
            uf.deleted = True
            s.add(uf)
            uf2 = await s.get(UserFile, secret)
            uf2.is_encrypted = True
            s.add(uf2)
            # another user's file, tagged: never in user 5's counts
            other = UserFile(**{**{c: getattr(uf, c) for c in ("file_size", "mime_type",
                                                                "checksum_sha256")},
                                "user_id": 6, "original_name": "ann.flac",
                                "storage_key": "ann-key", "deleted": False,
                                "is_encrypted": False})
            s.add(other)
            await s.commit()
            await s.refresh(other)
            await blob_store.set_file_tags(s, user_file_id=other.id, owner_user_id=6,
                                           tags=["music", "anns"])
            await s.commit()
        tags = await ST.SharedFiles(store).tag_counts(5)
        assert tags == [{"tag": "music", "files": 4, "size": 10 + 11 + 12 + 5},
                        {"tag": "photos", "files": 1, "size": 5}]
        assert await ST.SharedFiles(store).tag_counts(5, limit=1) == tags[:1]
        w, m, tree = world()
        m.store = store
        assert (await F.share_tags(w.hub, JOE))["tags"] == tags  # the principal's own id
        m.store = None
        assert (await F.share_tags(w.hub, JOE)) == {
            "ok": False, "error": "your tags aren't listed on this hub: type one"}
        await engine.dispose()

    asyncio.run(asyncio.wait_for(go(), 120))
