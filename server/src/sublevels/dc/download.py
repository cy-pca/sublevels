"""Downloading one file by TTH from NMDC peers (spec/nmdc/P8-client.md §4.8, §2.3; P12).

:func:`download` writes the file at its offsets into a local file, from up to 4 sources at once:

- **Tree first.** For a file over 64 KiB it asks a source that lists ``TTHL`` for the tree
  (``tthl``), checks it against the root (:func:`sublevels.dc.tth.check_leaves`) and segments on its
  blocks. Each block is hashed as it streams to disk and recorded as done only once it matches its
  leaf; a block that fails drops that source for the file.
- **No tree** (a small file, or no source has one): the file whole from one source, hashed as it
  arrives and checked against the root at the end; a mismatch throws it all away.
- **Request sizes.** 1 MiB (rounded up to whole blocks) first; after that about 60 s at the
  source's measured rate, between 1 and 64 MiB, in whole blocks except at the end of the file.
- **Resume** (FU2b): the local file is kept between attempts, with its tree beside it
  (``<path>.tthl``). An attempt that finds both hashes the blocks already on disk against their
  leaves (in a thread) and fetches only the rest; a file found whole needs no source at all. A
  local file of another size is started again.
- **What it's doing** (:class:`Live`): the sources sending now, the bytes verified (those found on
  disk included) and the stage, for the queue's reports.

A source is anything with a ``nick`` and an ``open()`` that returns a handshaken downloader
:class:`~sublevels.dc.peer.Peer`: the DC proxy's sources ask the hub for a connection and wait for
the peer to connect in. :class:`Backoff` is §2.3's wait before asking a failed source again.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Protocol

from . import tth as T
from .peer import AccountSource, MaxedOut, NotAvailable, Peer, TooOld

log = logging.getLogger("sublevels.dc")

TREE_ABOVE = 64 * 1024  # files larger than this get their tree first
FIRST_REQUEST = 1 << 20
MIN_REQUEST, MAX_REQUEST = 1 << 20, 64 << 20
AIM = 60.0  # seconds per request after the first
MAX_SOURCES = 4
# Hashing what's on disk, off the loop and off asyncio's default executor: CHECKING for a resume's
# blocks (download), STORING for the stored file's TTH (storage.put), SHARING for a share's files
# (share.build, FU4a). Three pools, so a burst of big resumes never holds up storing finished
# files, nor an account's first big share build either, and none of them the default executor's
# other work (browsed lists, FU3a). librhash is called through ctypes.CDLL, which lets go of the
# GIL, so their threads hash in parallel. Sized by configure_hashing (dc_proxy_hash_threads, the
# threads of each pool; 0: from the CPUs).


def hash_threads(n: int = 0) -> int:
    """Threads for each hashing pool: N, or for 0 half the CPUs, at least 2 and at most 8."""
    return int(n) if int(n) > 0 else max(2, min(8, (os.cpu_count() or 2) // 2))


CHECKING = ThreadPoolExecutor(max_workers=hash_threads(), thread_name_prefix="dc-check")
STORING = ThreadPoolExecutor(max_workers=hash_threads(), thread_name_prefix="dc-store")
SHARING = ThreadPoolExecutor(max_workers=hash_threads(), thread_name_prefix="dc-share")


def configure_hashing(threads: int = 0) -> int:
    """Size the three hashing pools (the hub's dc_proxy_hash_threads); returns the threads each
    has. Work already given to the old pools finishes there."""
    global CHECKING, STORING, SHARING
    n = hash_threads(threads)
    if n != CHECKING._max_workers:
        old = (CHECKING, STORING, SHARING)
        CHECKING = ThreadPoolExecutor(max_workers=n, thread_name_prefix="dc-check")
        STORING = ThreadPoolExecutor(max_workers=n, thread_name_prefix="dc-store")
        SHARING = ThreadPoolExecutor(max_workers=n, thread_name_prefix="dc-share")
        for pool in old:
            pool.shutdown(wait=False)
    return n


class Source(Protocol):
    nick: str

    async def open(self) -> Peer: ...


@dataclass
class Live:
    """A download as it goes (FU2b): the sources sending now, the bytes verified so far (those
    found on disk from an earlier attempt included, and counted in ``resumed`` too) and its stage:
    ``checking`` (hashing what's on disk), ``downloading``, then the caller's own (``storing``)."""

    active: set[str] = field(default_factory=set)
    done: int = 0
    resumed: int = 0
    stage: str = ""


class BlockFailed(Exception):
    """A block didn't match its leaf, or a file with no tree didn't match its root."""


@dataclass
class Outcome:
    """How a download went. ``failed`` maps each source that failed to why: ``maxedout`` and
    ``connect`` are retried later (:class:`Backoff`); ``not_available``, ``bad_data``,
    ``too_old``, ``bad_tree`` and ``account`` (another sublevels account, peer.ACCOUNT_SOURCE)
    drop it for this file."""

    complete: bool
    bytes: int = 0
    failed: dict[str, str] = field(default_factory=dict)
    tree: bool = False
    peers: dict[str, dict] = field(default_factory=dict)  # each source's connection, as opened

    RETRY = ("maxedout", "connect", "protocol")


class Backoff:
    """§2.3: at least 60 s after a failure, doubling with each one in a row, at most 10 minutes;
    a ``$MaxedOut`` counts as a failure."""

    def __init__(self, first: float = 60.0, cap: float = 600.0):
        self.first, self.cap = first, cap
        self.failures = 0

    def fail(self) -> float:
        self.failures += 1
        return min(self.cap, self.first * 2 ** (self.failures - 1))

    def ok(self) -> None:
        self.failures = 0


def _why(e: BaseException) -> str:
    if isinstance(e, MaxedOut):
        return "maxedout"
    if isinstance(e, NotAvailable):
        return "not_available"
    if isinstance(e, TooOld):
        return "too_old"
    if isinstance(e, AccountSource):
        return "account"
    if isinstance(e, BlockFailed):
        return "bad_data"
    if isinstance(e, ValueError):
        return "bad_tree"
    return "protocol"


class FileClosed(Exception):
    """A write after the download's file was closed: a stale writer of an attempt that ended."""


class _File:
    """The local file, written at offsets. One of the right size is kept as it is (a resume);
    one of another size is emptied first. Once closed it refuses every write: its descriptor
    number may already be another file's (#202 review, B1)."""

    def __init__(self, path: str, size: int):
        self.path = path
        self.fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        self.kept = os.fstat(self.fd).st_size == size and size > 0
        if not self.kept:
            os.ftruncate(self.fd, 0)
        os.ftruncate(self.fd, size)

    def write(self, offset: int, data: bytes) -> None:
        if self.fd < 0:
            raise FileClosed("the download's file is closed")
        mv = memoryview(data)
        while mv:
            n = os.pwrite(self.fd, mv, offset)
            mv, offset = mv[n:], offset + n

    def close(self) -> None:
        if self.fd >= 0:
            fd, self.fd = self.fd, -1
            os.close(fd)


def _kept_tree(path: str, size: int, root: bytes):
    """The tree kept beside PATH by an earlier attempt, when it is still this file's: (leaves,
    block), or (None, None)."""
    try:
        with open(path + ".tthl", "rb") as fh:
            raw = fh.read(T.DIGEST * max(1, -(-size // T.LEAF)) + 1)
        block = T.check_leaves(raw, size, root)
    except (OSError, ValueError):  # none, or not this file's (check_leaves: ValueError)
        return None, None
    return [raw[i:i + T.DIGEST] for i in range(0, len(raw), T.DIGEST)], block


def _keep_tree(path: str, leaves: list[bytes]) -> None:
    try:
        fd = os.open(path + ".tthl", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, b"".join(leaves))
        finally:
            os.close(fd)
    except OSError as e:  # the next attempt asks a source for the tree again
        log.info("dc: tree not kept beside %s: %s", path, e)


def file_root(path: str) -> bytes:
    """The TTH root of the file at PATH (in a thread: STORING)."""
    t = T.Tree()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1 << 20)
            if not chunk:
                break
            t.update(chunk)
    return t.done()


def _verified(path: str, leaves: list[bytes], block: int, size: int) -> list[int]:
    """The blocks of the file at PATH that match their leaves (a thread: it reads the file)."""
    ok = []
    with open(path, "rb") as fh:
        for j, leaf in enumerate(leaves):
            fh.seek(j * block)
            t = T.Tree(block)
            left = min(block, size - j * block)
            while left > 0:
                chunk = fh.read(min(left, 1 << 20))
                if not chunk:
                    break
                t.update(chunk)
                left -= len(chunk)
            if left == 0 and t.done() == leaf:
                ok.append(j)
    return ok


async def download(root: bytes, size: int, path: str, sources: list[Source], *,
                   max_sources: int = MAX_SOURCES, clock=time.monotonic,
                   on_data=None, live: Live | None = None) -> Outcome:
    """Fetch the file with TTH ROOT and SIZE bytes into PATH from SOURCES (tried in order),
    taking up what an earlier attempt left there. ON_DATA, when given, is awaited with each
    piece's length as it arrives (counting, and a bandwidth cap); LIVE is kept up to date."""
    out = Outcome(False)
    live = live if live is not None else Live()
    f = _File(path, size)
    try:
        pending = deque(sources)
        leaves, block, first_peer = None, None, None
        if size > TREE_ABOVE:
            if f.kept:
                leaves, block = _kept_tree(path, size, root)
            if leaves is None:
                live.stage = "downloading"
                leaves, block, first_peer = await _tree(root, size, pending, out)
                if leaves is not None:
                    _keep_tree(path, leaves)
        if leaves is None:
            live.stage = "downloading"
            await _whole(root, size, f, first_peer, pending, out, on_data, live)
        else:
            out.tree = True
            done: list[int] = []
            if f.kept:
                live.stage = "checking"
                done = await asyncio.get_running_loop().run_in_executor(
                    CHECKING, _verified, path, leaves, block, size)
                live.resumed = sum(min(block, size - j * block) for j in done)
                live.done = live.resumed
            live.stage = "downloading"
            await _segmented(leaves, block, size, f, first_peer, pending, out, max_sources,
                             clock, on_data, live, done)
    finally:
        f.close()
        live.active.clear()
    if not out.complete:
        log.info("dc: %s: not complete (%s)", T.base32(root),
                 ", ".join(f"{n}: {w}" for n, w in out.failed.items()) or "no sources")
    return out


async def _open(src: Source, out: Outcome) -> Peer | None:
    try:
        peer = await src.open()
        out.peers[src.nick] = {"tls": peer.tls, "keyprint": peer.keyprint,
                               "supports": sorted(peer.supports), "key_ok": peer.key_ok}
        return peer
    except (MaxedOut, TooOld, AccountSource) as e:
        out.failed[src.nick] = _why(e)
    except Exception:  # noqa: BLE001 - no connection, or no handshake: retried later
        out.failed[src.nick] = "connect"
    return None


async def _tree(root, size, pending: deque, out: Outcome):
    """The tree from the first source that has one. Returns (leaves, block, peer): the peer that
    gave it (kept open, to download from), or the first opened peer when nobody had a tree."""
    ident = "TTH/" + T.base32(root)
    keep = None
    tried = []
    while pending:
        src = pending.popleft()
        peer = await _open(src, out)
        if peer is None:
            continue
        if not peer.has("TTHL"):
            tried.append((src, peer))
            continue
        try:
            raw = await peer.fetch("tthl", ident, max_bytes=T.DIGEST * max(1, -(-size // T.LEAF)))
            block = T.check_leaves(raw, size, root)
        except NotAvailable:  # no tree there: it can still send the file
            tried.append((src, peer))
            continue
        except Exception as e:  # noqa: BLE001
            out.failed[src.nick] = _why(e)
            await peer.close()
            continue
        leaves = [raw[i:i + T.DIGEST] for i in range(0, len(raw), T.DIGEST)]
        for _, p in tried:  # back in the queue for data, reconnected when their turn comes
            await p.close()
        pending.extendleft(reversed([s for s, _ in tried]))
        return leaves, block, (src, peer)
    # nobody had a tree: the first one opened downloads it whole
    if tried:
        keep = tried[0]
        for _, p in tried[1:]:
            await p.close()
        pending.extendleft(reversed([s for s, _ in tried[1:]]))
    return None, None, keep


async def _whole(root, size, f: _File, first, pending: deque, out: Outcome, on_data,
                 live: Live) -> None:
    ident = "TTH/" + T.base32(root)
    while first is not None or pending:
        if first is not None:
            src, peer = first
            first = None
        else:
            src = pending.popleft()
            peer = await _open(src, out)
            if peer is None:
                continue
        tree = T.Tree()
        pos = 0

        async def sink(data: bytes):
            nonlocal pos
            f.write(pos, data)
            tree.update(data)
            pos += len(data)
            if on_data is not None:
                await on_data(len(data))

        live.active.add(src.nick)
        try:
            await peer.get("file", ident, 0, size, sink, zl1=peer.config.zl1_files)
            if tree.done() != root:
                raise BlockFailed("the file doesn't match its TTH")
        except Exception as e:  # noqa: BLE001
            out.failed[src.nick] = _why(e)
            await peer.close()
            continue
        finally:
            live.active.discard(src.nick)
        await peer.close()
        out.bytes += size
        live.done = size
        out.complete = True
        return


async def _segmented(leaves, block, size, f: _File, first, pending: deque, out: Outcome,
                     max_sources: int, clock, on_data, live: Live, done: list[int]) -> None:
    n = len(leaves)
    state = bytearray(n)  # 0 free, 1 claimed, 2 done
    for j in done:  # verified on disk already (a resume)
        state[j] = 2
    ident = "TTH/" + T.base32(T.combine(leaves))

    def claim(want: int) -> tuple[int, int] | None:
        """The first free run of blocks, up to WANT bytes (whole blocks): (first, count)."""
        try:
            i = state.index(0)
        except ValueError:
            return None
        k = 0
        limit = max(1, want // block)
        while i + k < n and state[i + k] == 0 and k < limit:
            state[i + k] = 1
            k += 1
        return i, k

    async def work(src: Source, peer: Peer | None) -> None:
        if peer is None:
            peer = await _open(src, out)
            if peer is None:
                return
        want = -(-FIRST_REQUEST // block) * block
        live.active.add(src.nick)
        try:
            while True:
                got = claim(want)
                if got is None:
                    return
                i, k = got
                start = i * block
                end = min(size, (i + k) * block)
                cur = [i, T.Tree(block), start]  # the block being filled, its hash, the offset

                async def sink(data: bytes):
                    if on_data is not None:
                        await on_data(len(data))
                    mv = memoryview(data)
                    while mv:
                        j, t, off = cur
                        bend = min(size, (j + 1) * block)
                        take = min(len(mv), bend - off)
                        f.write(off, mv[:take])
                        t.update(mv[:take])
                        off += take
                        mv = mv[take:]
                        cur[2] = off
                        if off == bend:
                            if t.done() != leaves[j]:
                                raise BlockFailed(f"block {j} doesn't match its leaf")
                            state[j] = 2
                            out.bytes += bend - j * block
                            live.done += bend - j * block
                            cur[0], cur[1] = j + 1, T.Tree(block)

                t0 = clock()
                try:
                    await peer.get("file", ident, start, end - start, sink,
                                   zl1=peer.config.zl1_files)
                finally:
                    for j in range(i, i + k):  # whatever wasn't verified is free again
                        if state[j] == 1:
                            state[j] = 0
                rate = (end - start) / max(clock() - t0, 1e-3)
                want = min(MAX_REQUEST, max(MIN_REQUEST, int(rate * AIM)))
                want = -(-want // block) * block
        except Exception as e:  # noqa: BLE001 - recorded, and the source dropped for this file
            out.failed[src.nick] = _why(e)
        finally:
            live.active.discard(src.nick)
            await peer.close()

    running: set[asyncio.Task] = set()
    if 0 not in state:  # whole on disk already: nobody to ask
        if first is not None:
            await first[1].close()
        out.complete = True
        return
    try:
        if first is not None:
            running.add(asyncio.ensure_future(work(*first)))
        while True:
            while len(running) < max_sources and pending and 0 in state:
                running.add(asyncio.ensure_future(work(pending.popleft(), None)))
            if not running:
                break
            _, running = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
    finally:
        # the attempt ends (done, failed, paused or removed): no worker outlives it to write into
        # a file that is closed, or reopened by the next attempt (#202 review, B1)
        for t in running:
            t.cancel()
        if running:
            await asyncio.gather(*running, return_exceptions=True)
    out.complete = all(s == 2 for s in state)
