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
