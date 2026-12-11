"""The DC proxy's upload side (sublevels.dc.upload, D20 F2; P8 §4.9, §5, §6): a share index
served to a downloader (sublevels.dc itself), over TLS: file lists, partial lists, files by TTH and
by path, tthl, ZL1, refusals, the serve-time check, and slots."""

import asyncio
import bz2
import os
import random

import pytest

from sublevels.dc import tth as T

try:
    T._load()
except T.RhashMissing as e:  # pragma: no cover
    if os.environ.get("SUBLEVELS_REQUIRE_RHASH"):
        raise
    pytest.skip(f"librhash: {e}", allow_module_level=True)

from sublevels.dc import download as D  # noqa: E402
from sublevels.dc import filelist as FL  # noqa: E402
from sublevels.dc import peer as P  # noqa: E402
from sublevels.dc import tls  # noqa: E402
from sublevels.dc import upload as U  # noqa: E402
from sublevels.dc.share import Entry, ShareIndex  # noqa: E402

KIB = 1024


@pytest.fixture(scope="module")
def cert(tmp_path_factory):
    return tls.ensure_cert(str(tmp_path_factory.mktemp("tls")))


class Files:
    """storage.SharedFiles' reading side over a directory (or, local=False, read whole)."""

    def __init__(self, root, local=True):
        self.root, self.local = root, local

    def local_path(self, key):
        return os.path.join(self.root, key) if self.local else None

    async def read_all(self, key):
        return open(os.path.join(self.root, key), "rb").read()


def make_share(tmp_path, local=True, slots=3):
    files = {"Music/Album/01 Intro.flac": random.Random(1).randbytes(300 * KIB),
             "Music/small.txt": b"tiny file\n",
             "Downloads/x y.bin": random.Random(2).randbytes(70 * KIB)}
    entries = []
    for i, (path, data) in enumerate(files.items()):
        key = f"k{i}"
        (tmp_path / key).write_bytes(data)
        t = T.Tree(T.block_size_for(len(data)))  # the leaves stored at index time
        t.update(data)
        t.done()
        entries.append(Entry(i + 1, path, len(data), T.base32(T.tth(data)), key,
                             b"".join(t.leaves)))
    shared = {e.file_id for e in entries}

    async def recheck(e):
        return e.file_id in shared

    idx = ShareIndex(entries)
    share = U.Share(idx, recheck=recheck, reader=U.Reader(Files(str(tmp_path), local)),
                    slots=U.Slots(slots), cid="CIDCID")
    return share, files, shared


async def uploader(cert, share, port_box):
    cfg = P.Config(nick="joe", cert=cert[0], key=cert[1])
    expected = P.Expected()

    async def matched(inb):
        peer = await P.handshake(inb.stream, cfg, side="accepting", want_download=False,
                                 peer_nick=inb.expect.nick)
        await U.serve(peer, share)

    lst = P.Listener(cfg, expected, matched, check_address=False)
    port_box.append(await lst.start("127.0.0.1", 0))
    return lst, expected


async def downloader(cert, port, nick="eve", expected=None):
    expected.add(nick, owner="test")
    return await P.connect("127.0.0.1", port, True,
                           P.Config(nick=nick, cert=cert[0], key=cert[1]), want_download=True)


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


def test_lists_files_and_tthl(cert, tmp_path):
    async def go():
        share, files, _ = make_share(tmp_path)
        box = []
        lst, expected = await uploader(cert, share, box)
        try:
            peer = await downloader(cert, box[0], expected=expected)
            listing = FL.parse(await peer.fetch("file", "files.xml.bz2"))
            assert listing.generator.startswith("sublevels ")
            got = {p: (f.size, f.tth) for p, f in listing.files()}
            assert got == {p: (len(d), T.base32(T.tth(d))) for p, d in files.items()}
            # partial lists (P8 §6.4): the top, one level, and a subtree
            top = await peer.fetch("list", "/", zl1=True)
            assert b'<Directory Name="Music" Incomplete="1"/>' in top and b"<File " not in top
            music = FL.parse(await peer.fetch("list", "/Music/"), compressed=False)
            assert [f.name for f in music.root.files] == ["small.txt"]
            assert music.root.dirs[0].incomplete and music.base == "/Music/"
            deep = FL.parse(await peer.fetch("list", "/Music/", flags=("RE1",)), compressed=False)
            assert sorted(p for p, _ in deep.files()) == ["Album/01 Intro.flac", "small.txt"]
            with pytest.raises(P.NotAvailable):
                await peer.fetch("list", "/Nothing/")
            assert bz2.decompress(await peer.fetch("file", "files.xml.bz2")) == \
                await peer.fetch("file", "files.xml")
            # files by TTH (a range) and by path (escaped space), tthl against the root
            d = files["Music/Album/01 Intro.flac"]
            root = T.base32(T.tth(d))
            got = bytearray()
            await peer.get("file", "TTH/" + root, 1000, 5000, got.extend, zl1=True)
            assert bytes(got) == d[1000:6000]  # ZL1 asked: file data goes uncompressed
            assert await peer.fetch("file", "/Downloads/x y.bin") == files["Downloads/x y.bin"]
            leaves = await peer.fetch("tthl", "TTH/" + root)
            assert T.check_leaves(leaves, len(d), T.from_base32(root)) == 64 * KIB
            for ident in ("TTH/" + "A" * 39, "/Music/../Music/small.txt", "/nope"):
                with pytest.raises(P.NotAvailable):
                    await peer.fetch("file", ident)
            with pytest.raises(P.NotAvailable):  # past the end
                await peer.get("file", "TTH/" + root, len(d) - 10, 20, lambda b: None)
            with pytest.raises(P.NotAvailable):
                await peer.fetch("file", "MyList.bz2")
            await peer.close()
        finally:
            await lst.close()

    run(go())


def test_the_serve_time_check_and_a_whole_read_backend(cert, tmp_path):
    async def go():
        share, files, shared = make_share(tmp_path, local=False)
        box = []
        lst, expected = await uploader(cert, share, box)
        try:
            peer = await downloader(cert, box[0], expected=expected)
            d = files["Music/small.txt"]
            assert await peer.fetch("file", "/Music/small.txt") == d  # read whole, not in place
            shared.discard(2)  # deleted, untagged or encrypted in TX.WTF meanwhile
            with pytest.raises(P.NotAvailable):
                await peer.fetch("file", "/Music/small.txt")
            assert "music/small.txt" not in share.index.by_path  # dropped from the index
            assert b"small.txt" not in bz2.decompress(await peer.fetch("file", "files.xml.bz2"))
            await peer.close()
        finally:
            await lst.close()

    run(go())


def test_a_share_that_stopped_refuses_an_open_connection_even_its_list(cert, tmp_path):
    # Joe, 2026-12-11: "no sharing while offline". A proxy whose client went away stops sharing;
    # a connection already open gets nothing more from its next request on, the file list too.
    async def go():
        share, files, _ = make_share(tmp_path)
        live = [True]
        share.alive = lambda: live[0]
        box = []
        lst, expected = await uploader(cert, share, box)
        try:
            peer = await downloader(cert, box[0], expected=expected)
            assert await peer.fetch("file", "/Music/small.txt") == files["Music/small.txt"]
            assert FL.parse(await peer.fetch("file", "files.xml.bz2")).files()
            live[0] = False
            root = T.base32(T.tth(files["Music/small.txt"]))
            for type_, ident in (("file", "files.xml.bz2"), ("file", "files.xml"), ("list", "/"),
                                 ("file", "/Music/small.txt"), ("file", "TTH/" + root),
                                 ("tthl", "TTH/" + root)):
                with pytest.raises(P.NotAvailable):
                    await peer.fetch(type_, ident)
            await peer.close()
        finally:
            await lst.close()

    run(go())


def test_a_segmented_download_from_the_share(cert, tmp_path):
    """sublevels.dc's own downloader against the uploader: the tree first, every block checked."""
    async def go():
        share, files, _ = make_share(tmp_path)
        box = []
        lst, expected = await uploader(cert, share, box)

        class Src:
            nick = "joe"

            async def open(self):
                return await downloader(cert, box[0], expected=expected)

        try:
            d = files["Music/Album/01 Intro.flac"]
            out = await D.download(T.tth(d), len(d), str(tmp_path / "out"), [Src()])
            assert out.complete and out.tree and (tmp_path / "out").read_bytes() == d
        finally:
            await lst.close()

    run(go())


def test_slots_and_refusals(cert, tmp_path):
    async def go():
        share, files, _ = make_share(tmp_path, slots=1)
        box = []
        lst, expected = await uploader(cert, share, box)
        big = "TTH/" + T.base32(T.tth(files["Music/Album/01 Intro.flac"]))
        try:
            first = await downloader(cert, box[0], "eve", expected)
            await first.get("file", big, 0, 1000, lambda b: None)  # holds the one slot
            second = await downloader(cert, box[0], "mallory", expected)
            assert len(await second.fetch("file", "files.xml.bz2")) > 0  # a mini-slot will do
            with pytest.raises(P.MaxedOut) as e:
                await second.get("file", big, 0, 1000, lambda b: None)
            assert e.value.position == 1 and second.stream.closed
            third = await downloader(cert, box[0], "trudy", expected)
            with pytest.raises(P.MaxedOut) as e:
                await third.get("file", big, 0, 1000, lambda b: None)
            assert e.value.position == 2
            await first.close()
            for _ in range(50):  # the slot is free once eve's connection is gone
                if not share.slots.normal:
                    break
                await asyncio.sleep(0.02)
            again = await downloader(cert, box[0], "mallory", expected)
            await again.get("file", big, 0, 1000, lambda b: None)
            assert "mallory" not in share.slots.waiting
            await again.close()
            # a malformed request, and a legacy one
            bad = await downloader(cert, box[0], "bad", expected)
            with pytest.raises(P.Refused, match="Invalid request"):
                await bad.get("file", big, -5, 10, lambda b: None)
        finally:
            await lst.close()

    run(go())


def test_tthl_never_reads_the_file(cert, tmp_path):
    """tthl is answered from the leaves stored at index time: with the stored bytes gone it is
    still answered, and with no leaves stored it is File Not Available, never a re-hash."""
    async def go():
        share, files, _ = make_share(tmp_path)
        for i in range(3):
            os.unlink(tmp_path / f"k{i}")  # nothing left to read
        reads = []
        orig = share.reader.chunks

        def counting(*a, **k):
            reads.append(a)
            return orig(*a, **k)
        share.reader.chunks = counting
        box = []
        lst, expected = await uploader(cert, share, box)
        try:
            peer = await downloader(cert, box[0], expected=expected)
            d = files["Music/Album/01 Intro.flac"]
            root = T.base32(T.tth(d))
            leaves = await peer.fetch("tthl", "TTH/" + root)
            assert T.check_leaves(leaves, len(d), T.from_base32(root)) == 64 * KIB
            e = share.index.by_tth[root]
            share.index.entries[share.index.entries.index(e)] = bare = Entry(
                e.file_id, e.path, e.size, e.tth, e.storage_key)  # no leaves stored
            share.index.by_tth[root] = bare
            with pytest.raises(P.NotAvailable):
                await peer.fetch("tthl", "TTH/" + root)
            assert reads == []
            await peer.close()
        finally:
            await lst.close()

    run(go())


def test_slots_unit():
    now = [0.0]
    s = U.Slots(1, minislots=1, clock=lambda: now[0])
    a, b, c = object(), object(), object()
    assert s.take(a, "a", False, True) == 0 and s.free == 0
    assert s.take(b, "b", True, True) == 0  # a mini-slot
    assert s.take(b, "b", False, True) == 1  # wants a normal slot now: waits
    assert s.take(c, "c", True, True) == 2  # mini-slots taken too
    assert s.take(b, "b", False, True) == 1  # asking again keeps the place
    now[0] = 700
    assert s.take(c, "c", False, True) == 1  # b's place expired after 10 minutes
    s.release(a)
    assert s.take(c, "c", False, True) == 0 and "c" not in s.waiting
