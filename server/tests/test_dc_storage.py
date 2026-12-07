"""Downloads into TX.WTF storage (sublevels.dc.storage, D20 F1): against TX.WTF's own models,
storage backend and tags, on SQLite. Needs txwtf (cvcpkg's txwtf-cp312); CI runs it in the step
that installs it, with SUBLEVELS_REQUIRE_TXWTF set."""

import asyncio
import datetime
import os
import random

import pytest

if os.environ.get("SUBLEVELS_REQUIRE_TXWTF"):
    import txwtf.core.blob_store  # noqa: F401
else:
    pytest.importorskip("txwtf.core.blob_store")

from sublevels.dc import storage as ST  # noqa: E402
from sublevels.dc import tth as T  # noqa: E402

try:
    T._load()
except T.RhashMissing as e:  # pragma: no cover
    if os.environ.get("SUBLEVELS_REQUIRE_RHASH"):
        raise
    pytest.skip(f"librhash: {e}", allow_module_level=True)


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


async def _txwtf(tmp_path, *, limit=None, max_file=1 << 20):
    """A TX.WTF database with user 5 (joe), and a filesystem storage backend."""
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlmodel import SQLModel
    from txwtf.core.model import User, UserFile, UserFileTag
    from txwtf.core.storage import FilesystemStorageBackend, StorageConfig

    url = f"sqlite+aiosqlite:///{tmp_path / 'txwtf.db'}"
    engine = create_async_engine(url)
    tables = [m.__table__ for m in (User, UserFile, UserFileTag)]  # what this writes, not all 105
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: SQLModel.metadata.create_all(c, tables=tables))
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    import txwtf.core.db as db
    async with db.get_session(engine, user_id=db.SYSTEM_USER_ID) as s:
        s.add(User(id=5, username="joe", email="joe@example.org", password="x", name="Joe",
                   created_time=now, modified_time=now, accessed_time=now, storage_limit=limit))
        await s.commit()
    backend = FilesystemStorageBackend(StorageConfig(fs_base_path=str(tmp_path / "up"),
                                                     max_file_size=max_file))
    return ST.TxwtfStore(engine=engine, backend=backend), engine


def test_names_and_folders():
    assert ST.clean_name("a/b\\c.txt") == "c.txt"
    assert ST.clean_name("x\x01y") == "x_y"
    assert len(ST.clean_name("é" * 300).encode()) <= 255
    for bad in ("", "..", "dir/"):
        with pytest.raises(ST.StorageError):
            ST.clean_name(bad)
    assert ST.clean_folder("Downloads//Music/") == "/Downloads/Music"
    with pytest.raises(ST.StorageError):
        ST.clean_folder("/a/../b")
    assert ST.txwtf_user({"id": "txwtf:42", "account": "42"}) == 42
    assert ST.txwtf_user({"id": "account:joe"}) is None


def test_a_file_is_stored_tagged_with_its_path(tmp_path):
    async def go():
        store, engine = await _txwtf(tmp_path)
        data = random.Random(1).randbytes(5000)
        src = tmp_path / "part"
        src.write_bytes(data)
        tth = T.base32(T.tth(data))
        info = await store.put(5, str(src), "Song (live).flac", folder="/Downloads/Music",
                               tth=tth, sources=["alice"])
        assert info["path"] == "/Downloads/Music/Song (live).flac" and info["size"] == 5000

        import txwtf.core.db as db
        from txwtf.core import blob_store
        from txwtf.core.model import UserFile
        async with db.get_session(engine, user_id=db.SYSTEM_USER_ID) as s:
            uf = await s.get(UserFile, info["file_id"])
            assert uf.user_id == 5 and uf.is_private and uf.purpose == ST.PURPOSE
            assert uf.file_size == 5000 and uf.mime_type == "audio/flac"
            meta = blob_store.parse_metadata(uf.blob_metadata)
            assert meta == {"path": info["path"], "tth": tth, "source": "nmdc",
                            "from": ["alice"]}
            assert await blob_store.get_file_tags(s, uf.id) == [ST.DOWNLOADS_TAG]
        assert await store.backend().retrieve(uf.storage_key) == data
        # markup is kept only as text (TX.WTF's upload rule)
        src.write_bytes(b"<html><script>x</script></html>")
        info = await store.put(5, str(src), "page.html")
        async with db.get_session(engine, user_id=db.SYSTEM_USER_ID) as s:
            assert (await s.get(UserFile, info["file_id"])).mime_type == "text/plain"
        await engine.dispose()

    run(go())


def test_room_is_checked_first(tmp_path):
    async def go():
        store, engine = await _txwtf(tmp_path, limit=10_000, max_file=8_000)
        assert await store.room(5, 4000) == 6000
        with pytest.raises(ST.StorageError, match="file size limit"):
            await store.room(5, 9000)
        src = tmp_path / "p"
        src.write_bytes(bytes(7000))
        await store.put(5, str(src), "a.bin")
        with pytest.raises(ST.StorageError, match="3,000 bytes left"):
            await store.room(5, 4000)
        with pytest.raises(ST.StorageError, match="no TX.WTF account"):
            await store.room(99, 1)
        await engine.dispose()

    run(go())


class _Proxy:
    """A proxy whose download writes the file it was given (or fails)."""

    def __init__(self, data, complete=True):
        self.data, self.complete, self.paths = data, complete, []

    async def download(self, root, size, path, sources, progress=None):
        from sublevels.dc.download import Outcome
        self.paths.append(path)
        with open(path, "wb") as f:
            f.write(self.data)
        return Outcome(self.complete, len(self.data), {} if self.complete else {"x": "bad_data"})


def test_fetch_into_txwtf(tmp_path):
    async def go():
        store, engine = await _txwtf(tmp_path, limit=50_000)
        data = os.urandom(3000)
        tth = T.base32(T.tth(data))
        part = str(tmp_path / "partial")
        px = _Proxy(data)
        out = await ST.fetch_into_txwtf(px, store, 5, tth=tth.lower(), size=3000,
                                        name="dir/f.bin", sources=["alice"], partial_dir=part)
        assert out["ok"] and out["path"] == "/Downloads/f.bin" and out["tth"] == tth
        assert os.listdir(part) == []  # the partial file is gone
        out = await ST.fetch_into_txwtf(_Proxy(data, complete=False), store, 5, tth=tth,
                                        size=3000, name="g.bin", sources=["x"], partial_dir=part)
        assert not out["ok"] and out["failed"] == {"x": "bad_data"} and os.listdir(part) == []
        with pytest.raises(ST.StorageError, match="left"):  # nothing starts without room
            await ST.fetch_into_txwtf(px, store, 5, tth=tth, size=60_000, name="big",
                                      sources=["alice"], partial_dir=part)
        assert len(px.paths) == 1
        with pytest.raises(ValueError):
            await ST.fetch_into_txwtf(px, store, 5, tth="short", size=1, name="n",
                                      sources=[], partial_dir=part)
        await engine.dispose()

    run(go())
