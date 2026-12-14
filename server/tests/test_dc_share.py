"""The share index (sublevels.dc.share, D20 F2): an account's tagged TX.WTF files, placed under
their roots, each with its TTH, cached in the hub's database by content. Needs txwtf (cvcpkg's
txwtf-cp312); CI runs it in the step that installs it, with SUBLEVELS_REQUIRE_TXWTF set."""

import asyncio
import os
import random

import pytest

if os.environ.get("SUBLEVELS_REQUIRE_TXWTF"):
    import txwtf.core.blob_store  # noqa: F401
else:
    pytest.importorskip("txwtf.core.blob_store")

from sublevels.dc import share as SH  # noqa: E402
from sublevels.dc import storage as ST  # noqa: E402
from sublevels.dc import tth as T  # noqa: E402

try:
    T._load()
except T.RhashMissing as e:  # pragma: no cover
    if os.environ.get("SUBLEVELS_REQUIRE_RHASH"):
        raise
    pytest.skip(f"librhash: {e}", allow_module_level=True)

from test_dc_storage import _txwtf  # noqa: E402


async def _add(store, tmp_path, name, data, tags, folder="/Downloads"):
    from txwtf.core import blob_store
    import txwtf.core.db as db

    p = tmp_path / f"src-{random.random()}"
    p.write_bytes(data)
    info = await store.put(5, str(p), name, folder=folder, tth="")
    async with db.get_session(store._engine, user_id=5) as s:
        await blob_store.set_file_tags(s, user_file_id=info["file_id"], owner_user_id=5,
                                       tags=tags)
    return info["file_id"]


def test_roots_names_and_tths(tmp_path, database):
    async def go():
        store, engine = await _txwtf(tmp_path, limit=1 << 30, max_file=1 << 30)
        files = ST.SharedFiles(store)
        a = random.Random(1).randbytes(200 * 1024)
        b = random.Random(2).randbytes(5000)
        c = random.Random(3).randbytes(100)
        ida = await _add(store, tmp_path, "Song.flac", a, ["music"])
        await _add(store, tmp_path, "song.FLAC", b, ["music"])  # the same name but for case
        await _add(store, tmp_path, ".hidden", c, ["music"])  # left out (P8 §6.2)
        await _add(store, tmp_path, "got.bin", c, [ST.DOWNLOADS_TAG], folder="/Downloads/Sub")
        await _add(store, tmp_path, "private.txt", c, ["other"])  # not in a root
        roots = [SH.Root.parse({"kind": "txwtf", "tag": "music", "name": "Music"}),
                 SH.Root.parse({"tag": ST.DOWNLOADS_TAG, "name": "Downloads"})]
        idx = await SH.build(files, 5, roots, db=database)
        paths = sorted(e.path for e in idx.entries)
        assert paths == ["Downloads/Sub/got.bin", "Music/Song.flac", "Music/song (2).FLAC"]
        assert idx.skipped == {"name": 1} and idx.hashed == 3
        assert idx.by_path["music/song.flac"].tth == T.base32(T.tth(a))
        # the tthl leaves are stored with the TTH (share_files.leaves), not kept in the index
        e = idx.by_path["music/song.flac"]
        assert e.leaves is None
        await database.flush()
        stored = await SH.stored_leaves(database, 5, e)
        assert T.check_leaves(stored, len(a), T.tth(a)) == 64 * 1024
        assert idx.by_tth[T.base32(T.tth(b))].size == 5000
        assert idx.size == len(a) + len(b) + len(c)
        await database.flush()
        # again: every TTH from the cache, nothing hashed
        idx2 = await SH.build(files, 5, roots, db=database)
        assert idx2.hashed == 0 and {e.tth for e in idx2.entries} == {e.tth for e in idx.entries}
        # a changed file is hashed again (its SHA-256 differs from the cached one)
        from txwtf.core.model import UserFile
        import txwtf.core.db as db
        async with db.get_session(engine, user_id=0) as s:
            uf = await s.get(UserFile, ida)
            uf.checksum_sha256 = "0" * 64
            s.add(uf)
            await s.commit()
        assert (await SH.build(files, 5, roots, db=database)).hashed == 1
        await engine.dispose()

    asyncio.run(asyncio.wait_for(go(), 120))


def test_a_file_in_two_roots_is_hashed_once(tmp_path, database):
    """A file tagged into two roots is listed under both, but hashed once a build: the TTH just
    computed is the build's too, with or without the hub's database."""
    async def go():
        store, engine = await _txwtf(tmp_path, limit=1 << 30, max_file=1 << 30)
        files = ST.SharedFiles(store)
        a = random.Random(7).randbytes(100 * 1024)
        await _add(store, tmp_path, "both.flac", a, ["music", "best"])
        roots = [SH.Root.parse({"tag": "music", "name": "Music"}),
                 SH.Root.parse({"tag": "best", "name": "Best"})]
        hashed = []
        real = SH._hash

        async def counting(fs, f):
            hashed.append(f["file_id"])
            return await real(fs, f)
        SH._hash = counting
        try:
            # with no database: nothing cached, and the leaves kept in each entry
            idx = await SH.build(files, 5, roots, db=None)
            assert sorted(e.path for e in idx.entries) == ["Best/both.flac", "Music/both.flac"]
            assert {e.tth for e in idx.entries} == {T.base32(T.tth(a))}
            assert len(hashed) == 1 and idx.hashed == 1, hashed
            assert all(e.leaves for e in idx.entries)
            # with the hub's database: hashed once, and the next build takes it from the cache
            hashed.clear()
            idx = await SH.build(files, 5, roots, db=database)
            assert len(idx.entries) == 2 and len(hashed) == 1 and idx.hashed == 1, hashed
            await database.flush()
            hashed.clear()
            assert (await SH.build(files, 5, roots, db=database)).hashed == 0 and not hashed
        finally:
            SH._hash = real
        await engine.dispose()

    asyncio.run(asyncio.wait_for(go(), 120))


def test_an_unreadable_file_is_left_out(tmp_path):
    async def go():
        store, engine = await _txwtf(tmp_path)
        files = ST.SharedFiles(store)
        fid = await _add(store, tmp_path, "gone.bin", b"x" * 10, ["music"])
        assert files.local_path("../../etc/passwd") is None  # never outside the storage root
        from txwtf.core.model import UserFile
        import txwtf.core.db as db
        async with db.get_session(engine, user_id=0) as s:
            uf = await s.get(UserFile, fid)
            os.unlink(files.local_path(uf.storage_key))
        idx = await SH.build(files, 5, [SH.Root("Music", "music")])
        assert idx.entries == [] and idx.skipped == {"unreadable": 1}
        await engine.dispose()

    asyncio.run(asyncio.wait_for(go(), 60))


def test_root_and_name_rules():
    assert SH.Root.parse({"tag": "Sublevels:Downloads"}) == SH.Root("downloads",
                                                                    "sublevels:downloads")
    for bad in ({"kind": "local", "tag": "x"}, {"kind": "txwtf"}, "x"):
        with pytest.raises(ValueError):
            SH.Root.parse(bad)
    assert SH.clean("a|b") == "" and SH.clean("..") == "" and SH.clean(" ok ") == "ok"
    r = SH.Root("Music", "music")
    assert SH.place(r, "x.flac", '{"path": "/Music/Album/x.flac"}') == ["Music", "Album", "x.flac"]
    assert SH.place(r, "x.flac", '{"path": "/Downloads/x.flac"}') == ["Music", "x.flac"]
    assert SH.place(r, "x.flac", "not json") == ["Music", "x.flac"]
    assert SH.place(r, "a|b", None) is None  # a name that can't be shared


def test_an_nmdc_user_downloads_from_a_proxys_share(tmp_path):
    """End to end (F2): the account shares a tag; the proxy's $MyINFO shows the share; a passive
    NMDC user asks for a connection ($RevConnectToMe), connects in, reads the list and downloads a
    file, TTH-checked; a file untagged in TX.WTF meanwhile is refused at serve time."""
    import time

    from nmdc_fakes import World

    from sublevels.dc import download as D
    from sublevels.dc import filelist as FL
    from sublevels.dc import peer as P
    from sublevels.dc import proxy as X
    from sublevels.dc import tls
    from sublevels.nmdc import HubConfig

    async def go():
        store, engine = await _txwtf(tmp_path, limit=1 << 30, max_file=1 << 30)
        data = random.Random(9).randbytes(150 * 1024)
        fid = await _add(store, tmp_path, "Track.flac", data, ["music"])
        cert = tls.ensure_cert(str(tmp_path / "tls"))
        w = World(HubConfig(public_address="127.0.0.1:411", dc_proxy_listen="127.0.0.1:0",
                            dc_proxy_allow_private=True))
        m = X.ProxyManager(w.hub, cert=cert[0], key=cert[1], clock=time.monotonic)
        m.store = store
        await m.start()
        w.hub.dc = m
        try:
            eve, ce = w.login("eve", ip="127.0.0.1", mode="P", flag="\x11")
            p, why = m.open({"id": "txwtf:5", "account": "5", "name": "joe"})
            assert why == ""
            p.set_roots([SH.Root("Music", "music")])
            await p.building
            assert len(p.index.entries) == 1
            assert any(x.startswith("$MyINFO $ALL joe ") and x.endswith(f"${len(data)}$|")
                       for x in ce.take())  # the share size, to NMDC users
            w.send(eve, "$RevConnectToMe eve joe|")
            ctm = [x for x in ce.take() if x.startswith("$ConnectToMe eve ")]
            assert ctm == [f"$ConnectToMe eve 127.0.0.1:{m.port}S|"]
            cfg = P.Config(nick="eve", cert=cert[0], key=cert[1])

            class Src:
                nick = "joe"

                async def open(self):
                    return await P.connect("127.0.0.1", m.port, True, cfg, want_download=True)

            peer = await Src().open()
            lst = FL.parse(await peer.fetch("file", "files.xml.bz2"))
            assert [(path, f.size) for path, f in lst.files()] == [("Music/Track.flac",
                                                                    len(data))]
            await peer.close()
            w.send(eve, "$RevConnectToMe eve joe|")
            out = await D.download(T.tth(data), len(data), str(tmp_path / "got"), [Src()])
            assert out.complete and (tmp_path / "got").read_bytes() == data
            # FU4a: the account's uploads view saw both, by the nick alone (never an address)
            v = p.uploads.view(p.up_slots)
            assert v["active"] == [] and ("eve", "file list", "done") in [
                (u["nick"], u["path"], u["outcome"]) for u in v["recent"]]
            track = [u for u in v["recent"] if u["path"] == "Music/Track.flac"]
            assert track and all(u["nick"] == "eve" and u["outcome"] == "done" for u in track)
            assert sum(u["sent"] for u in track) == len(data) and v["sent"] >= len(data)
            assert all(set(u) <= {"nick", "path", "size", "sent", "rate", "seconds", "outcome",
                                  "ago"} for u in v["recent"])
            # untagged in TX.WTF: refused at serve time, and out of the index
            from txwtf.core import blob_store
            import txwtf.core.db as db
            async with db.get_session(engine, user_id=5) as s:
                await blob_store.set_file_tags(s, user_file_id=fid, owner_user_id=5, tags=[])
            w.send(eve, "$RevConnectToMe eve joe|")
            peer = await Src().open()
            with pytest.raises(P.NotAvailable):
                await peer.fetch("file", "TTH/" + T.base32(T.tth(data)))
            assert p.index.entries == []
            await peer.close()
        finally:
            await m.close()
            await engine.dispose()

    asyncio.run(asyncio.wait_for(go(), 120))


def test_the_serve_time_check_compares_the_bytes(tmp_path):
    """TX.WTF can replace a file's bytes in place under the same storage key: the serve-time check
    refuses a file whose SHA-256 is no longer the one its TTH was computed from."""
    async def go():
        store, engine = await _txwtf(tmp_path)
        files = ST.SharedFiles(store)
        fid = await _add(store, tmp_path, "a.bin", b"x" * 100, ["music"])
        idx = await SH.build(files, 5, [SH.Root("Music", "music")])
        e = idx.entries[0]
        assert e.sha256 and await files.still_shared(5, fid, ["music"], e.sha256)
        from txwtf.core.model import UserFile
        import txwtf.core.db as db
        async with db.get_session(engine, user_id=0) as s:
            uf = await s.get(UserFile, fid)
            uf.checksum_sha256 = "f" * 64  # replaced in place
            s.add(uf)
            await s.commit()
        assert not await files.still_shared(5, fid, ["music"], e.sha256)
        assert await files.still_shared(5, fid, ["music"])  # without a SHA-256: tags etc. only
        await engine.dispose()

    asyncio.run(asyncio.wait_for(go(), 60))
