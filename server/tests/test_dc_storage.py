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
            # the checksum stored too: find() trusts a stored file only while its bytes are these
            assert meta == {"path": info["path"], "tth": tth, "source": "nmdc",
                            "from": ["alice"], "sha256": uf.checksum_sha256}
            assert uf.checksum_sha256 == info["sha256"]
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
        with pytest.raises(ST.StorageError, match="no account for this proxy"):
            await store.room(99, 1)
        assert await store.account(5) == {"username": "joe", "enabled": True}
        assert await store.account(99) is None
        # a disabled account (#200 review, B2): no room, and the proxy's check says so
        from sqlmodel import select
        from txwtf.core.model import User
        async with store._session(5) as session:
            u = (await session.exec(select(User).where(User.id == 5))).one()
            u.enabled = False
            session.add(u)
            await session.commit()
        assert (await store.account(5))["enabled"] is False
        with pytest.raises(ST.StorageError, match="disabled"):
            await store.room(5, 1)
        await engine.dispose()

    run(go())


class _Proxy:
    """A proxy whose download writes the file it was given (or fails)."""

    def __init__(self, data, complete=True, failed=None):
        self.data, self.complete, self.paths = data, complete, []
        self.failed = failed if failed is not None else {} if complete else {"x": "bad_data"}

    async def download(self, root, size, path, sources, progress=None, live=None):
        from sublevels.dc.download import Outcome
        self.paths.append(path)
        with open(path, "wb") as f:
            f.write(self.data)
        return Outcome(self.complete, len(self.data), dict(self.failed))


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
        # not delivered: its partial file stays for the next attempt (FU2b)
        assert not out["ok"] and out["failed"] == {"x": "bad_data"}
        assert out["error"] == "no source delivered the file"
        # every source another sublevels account's: said so (FU5 isn't built)
        from sublevels.dc.peer import ACCOUNT_SOURCE
        out2 = await ST.fetch_into_txwtf(_Proxy(data, complete=False, failed={"pat": "account"}),
                                         store, 5, tth=tth, size=3000, name="g.bin",
                                         sources=["pat"], partial_dir=part)
        assert out2 == {"ok": False, "error": ACCOUNT_SOURCE, "failed": {"pat": "account"}}
        assert os.listdir(part) == [f"5-{tth}.part"]
        ST.discard_partial(part, 5, tth)
        assert os.listdir(part) == []
        # bigger than the account's whole storage: it fails, nothing starts
        with pytest.raises(ST.StorageError, match="whole storage"):
            await ST.fetch_into_txwtf(px, store, 5, tth=tth, size=60_000, name="big",
                                      sources=["alice"], partial_dir=part)
        assert len(px.paths) == 1
        with pytest.raises(ValueError):
            await ST.fetch_into_txwtf(px, store, 5, tth="short", size=1, name="n",
                                      sources=[], partial_dir=part)
        await engine.dispose()

    run(go())


def test_downloads_under_way_keep_the_disk_room_they_were_given(tmp_path, monkeypatch):
    # #200 review, S3: two downloads starting together can't both take the last free space
    async def go():
        store, engine = await _txwtf(tmp_path, limit=1 << 30, max_file=1 << 30)
        free = 3000 + ST.DISK_MARGIN + 1000  # room for one 3000-byte file, not two
        monkeypatch.setattr(ST.shutil, "disk_usage", lambda p: type("U", (), {"free": free})())
        data = os.urandom(3000)
        tth = T.base32(T.tth(data))
        gate = asyncio.Event()

        class Slow(_Proxy):
            async def download(self, *a, **kw):
                await gate.wait()
                return await super().download(*a, **kw)
        part = str(tmp_path / "partial")
        first = asyncio.create_task(ST.fetch_into_txwtf(
            Slow(data), store, 5, tth=tth, size=3000, name="a.bin", sources=["x"],
            partial_dir=part))
        await asyncio.sleep(0.05)
        with pytest.raises(ST.StorageError, match="disk space"):
            await ST.fetch_into_txwtf(_Proxy(data), store, 5, tth=tth, size=3000, name="b.bin",
                                      sources=["x"], partial_dir=part)
        gate.set()
        assert (await first)["ok"]
        assert ST._reserved[0] == 0  # given back
        out = await ST.fetch_into_txwtf(_Proxy(data), store, 5, tth=tth, size=3000, name="c.bin",
                                        sources=["x"], partial_dir=part)
        assert out["ok"]
        await engine.dispose()

    run(go())


def test_a_file_stored_before_its_done_was_written_isnt_downloaded_twice(tmp_path):
    # FU2b: a crash after store.put but before the queue's "done" landed; the next attempt finds
    # the file in the account's storage, at the same path with the same TTH, and stores nothing
    async def go():
        store, engine = await _txwtf(tmp_path, limit=50_000)
        data = os.urandom(3000)
        tth = T.base32(T.tth(data))
        part = str(tmp_path / "partial")
        out = await ST.fetch_into_txwtf(_Proxy(data), store, 5, tth=tth, size=3000,
                                        name="f.bin", sources=["alice"], partial_dir=part)
        assert out["ok"] and not out.get("already")
        px = _Proxy(data)
        again = await ST.fetch_into_txwtf(px, store, 5, tth=tth, size=3000, name="f.bin",
                                          sources=["alice"], partial_dir=part)
        assert again["ok"] and again["already"] and again["file_id"] == out["file_id"]
        assert px.paths == []  # not downloaded
        assert await store.find(5, tth, "f.bin", "/Downloads") is not None
        assert await store.find(5, tth, "f.bin", "/Elsewhere") is None  # another path: a new one
        other = await ST.fetch_into_txwtf(_Proxy(data), store, 5, tth=tth, size=3000,
                                          name="f.bin", sources=["alice"], partial_dir=part,
                                          folder="/Elsewhere")
        assert other["ok"] and not other.get("already") and other["file_id"] != out["file_id"]
        await engine.dispose()

    run(go())


def test_an_attempt_leaves_its_partial_file_for_the_next(tmp_path):
    async def go():
        store, engine = await _txwtf(tmp_path, limit=50_000)
        data = os.urandom(3000)
        tth = T.base32(T.tth(data))
        part = str(tmp_path / "partial")
        cut = _Proxy(data[:1000] + bytes(2000), complete=False)
        out = await ST.fetch_into_txwtf(cut, store, 5, tth=tth, size=3000, name="g.bin",
                                        sources=["x"], partial_dir=part)
        assert not out["ok"]
        assert cut.paths == [ST.partial_path(part, 5, tth)]  # where every attempt writes
        assert os.path.exists(cut.paths[0])
        nxt = _Proxy(data)
        out = await ST.fetch_into_txwtf(nxt, store, 5, tth=tth, size=3000, name="g.bin",
                                        sources=["x"], partial_dir=part)
        assert out["ok"] and nxt.paths == cut.paths and os.listdir(part) == []
        await engine.dispose()

    run(go())


def test_bytes_that_arent_the_files_are_never_stored(tmp_path):
    # #202 review, B1: whatever wrote the partial file, put() hashes what it stores
    async def go():
        store, engine = await _txwtf(tmp_path, limit=50_000)
        data = os.urandom(3000)
        tth = T.base32(T.tth(data))
        part = str(tmp_path / "partial")
        out = await ST.fetch_into_txwtf(_Proxy(bytes(3000)), store, 5, tth=tth, size=3000,
                                        name="z.bin", sources=["x"], partial_dir=part)
        assert not out["ok"] and out["retry"] and "doesn't match its TTH" in out["error"]
        assert os.listdir(part) == [] and await store.find(5, tth, "z.bin") is None
        await engine.dispose()

    run(go())


def test_a_stored_file_whose_bytes_changed_is_downloaded_again(tmp_path):
    # TX.WTF can replace a file's bytes in place (FILES §2.4a): find() checks the checksum too
    async def go():
        store, engine = await _txwtf(tmp_path, limit=50_000)
        data = os.urandom(3000)
        tth = T.base32(T.tth(data))
        part = str(tmp_path / "partial")
        out = await ST.fetch_into_txwtf(_Proxy(data), store, 5, tth=tth, size=3000,
                                        name="f.bin", sources=["x"], partial_dir=part)
        assert await store.find(5, tth, "f.bin") is not None
        import txwtf.core.db as db
        from txwtf.core.model import UserFile
        async with db.get_session(engine, user_id=db.SYSTEM_USER_ID) as s:
            uf = await s.get(UserFile, out["file_id"])
            uf.checksum_sha256 = "0" * 64
            s.add(uf)
            await s.commit()
        assert await store.find(5, tth, "f.bin") is None
        await engine.dispose()

    run(go())


def test_partial_files_count_against_the_quota_and_the_hubs_cap(tmp_path):
    # #202 review, B2: what an account's other unfinished downloads hold on the hub's disk counts
    # against its TX.WTF storage, and every account's together against dc_proxy_partials_max
    async def go():
        store, engine = await _txwtf(tmp_path, limit=50_000, max_file=1 << 20)
        data = os.urandom(20_000)
        tth = T.base32(T.tth(data))
        part = tmp_path / "partial"
        part.mkdir()
        other = T.base32(T.tth(b"other"))
        (part / f"5-{other}.part").write_bytes(os.urandom(40_000))  # 40 kB held already
        with pytest.raises(ST.StorageError, match="other unfinished downloads hold"):
            await ST.fetch_into_txwtf(_Proxy(data), store, 5, tth=tth, size=20_000, name="a",
                                      sources=["x"], partial_dir=str(part))
        os.unlink(part / f"5-{other}.part")
        (part / f"6-{other}.part").write_bytes(os.urandom(40_000))  # another account's

        class Capped(_Proxy):
            class manager:
                class hub:
                    class config:
                        dc_proxy_partials_max = 50_000
        with pytest.raises(ST.Later, match="unfinished downloads"):
            await ST.fetch_into_txwtf(Capped(data), store, 5, tth=tth, size=20_000, name="a",
                                      sources=["x"], partial_dir=str(part))
        assert ST.partial_bytes(str(part)) >= 40_000 and ST.partial_bytes(str(part), 5) == 0
        out = await ST.fetch_into_txwtf(_Proxy(data), store, 5, tth=tth, size=20_000, name="a",
                                        sources=["x"], partial_dir=str(part))  # no cap
        assert out["ok"]
        await engine.dispose()

    run(go())


def test_a_full_storage_waits_with_the_file_kept_and_a_too_big_one_fails(tmp_path):
    # the account can free space, so a download that doesn't fit now waits (NoRoom, a Later) with
    # its partial file kept; one that could never fit (over the whole storage) fails
    async def go():
        from sublevels.dc import download as D
        store, engine = await _txwtf(tmp_path, limit=300_000, max_file=1 << 20)
        with pytest.raises(ST.StorageError) as e:
            await store.room(5, 400_000)
        assert not isinstance(e.value, ST.Later) and "whole storage" in str(e.value)
        block = 64 * 1024
        data = os.urandom(200 * 1024)
        leaves = []
        for j in range(0, len(data), block):
            t = T.Tree(block)
            t.update(data[j:j + block])
            leaves.append(t.done())
        tth = T.base32(T.combine(leaves))
        part = str(tmp_path / "partial")
        os.makedirs(part)
        path = ST.partial_path(part, 5, tth)
        open(path, "wb").write(data)  # downloaded whole, with its tree
        open(path + ".tthl", "wb").write(b"".join(leaves))

        class FromDisk:  # the real downloader, with no source to ask
            calls = 0

            async def download(self, root, size, p, sources, progress=None, live=None):
                FromDisk.calls += 1
                return await D.download(root, size, p, [], live=live)
        real_room, seen = store.room, []

        async def room(user_id, size, partials=0):  # full by the time it is stored
            seen.append(size)
            if len(seen) == 2:
                raise ST.NoRoom("your storage has 0 bytes left of 300,000; this file is "
                                "204,800: it waits until there's room")
            return await real_room(user_id, size, partials)
        store.room = room
        with pytest.raises(ST.Later, match="waits until there's room"):
            await ST.fetch_into_txwtf(FromDisk(), store, 5, tth=tth, size=len(data),
                                      name="big.bin", sources=[], partial_dir=part)
        assert open(path, "rb").read() == data  # kept, whole
        out = await ST.fetch_into_txwtf(FromDisk(), store, 5, tth=tth, size=len(data),
                                        name="big.bin", sources=[], partial_dir=part)
        assert out["ok"] and FromDisk.calls == 2 and os.listdir(part) == []
        await engine.dispose()

    run(go())
