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
from dataclasses import dataclass, field
from typing import Protocol

from . import tth as T
from .peer import MaxedOut, NotAvailable, Peer, TooOld

log = logging.getLogger("sublevels.dc")

TREE_ABOVE = 64 * 1024  # files larger than this get their tree first
FIRST_REQUEST = 1 << 20
MIN_REQUEST, MAX_REQUEST = 1 << 20, 64 << 20
AIM = 60.0  # seconds per request after the first
MAX_SOURCES = 4


class Source(Protocol):
    nick: str

    async def open(self) -> Peer: ...


class BlockFailed(Exception):
    """A block didn't match its leaf, or a file with no tree didn't match its root."""


@dataclass
class Outcome:
    """How a download went. ``failed`` maps each source that failed to why: ``maxedout`` and
    ``connect`` are retried later (:class:`Backoff`); ``not_available``, ``bad_data``,
    ``too_old`` and ``bad_tree`` drop it for this file."""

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
    if isinstance(e, BlockFailed):
        return "bad_data"
    if isinstance(e, ValueError):
        return "bad_tree"
    return "protocol"


class _File:
    """The local file, written at offsets."""

    def __init__(self, path: str, size: int):
        self.fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        os.ftruncate(self.fd, size)

    def write(self, offset: int, data: bytes) -> None:
        mv = memoryview(data)
        while mv:
            n = os.pwrite(self.fd, mv, offset)
            mv, offset = mv[n:], offset + n

    def close(self) -> None:
        os.close(self.fd)


async def download(root: bytes, size: int, path: str, sources: list[Source], *,
                   max_sources: int = MAX_SOURCES, clock=time.monotonic,
                   on_data=None) -> Outcome:
    """Fetch the file with TTH ROOT and SIZE bytes into PATH from SOURCES (tried in order).
    ON_DATA, when given, is awaited with each piece's length as it arrives (counting, and a
    bandwidth cap)."""
    out = Outcome(False)
    f = _File(path, size)
    try:
        pending = deque(sources)
        leaves, block, first_peer = None, None, None
        if size > TREE_ABOVE:
            leaves, block, first_peer = await _tree(root, size, pending, out)
        if leaves is None:
            await _whole(root, size, f, first_peer, pending, out, on_data)
        else:
            out.tree = True
            await _segmented(leaves, block, size, f, first_peer, pending, out, max_sources,
                             clock, on_data)
    finally:
        f.close()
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
    except (MaxedOut, TooOld) as e:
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


async def _whole(root, size, f: _File, first, pending: deque, out: Outcome, on_data) -> None:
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

        try:
            await peer.get("file", ident, 0, size, sink, zl1=peer.config.zl1_files)
            if tree.done() != root:
                raise BlockFailed("the file doesn't match its TTH")
        except Exception as e:  # noqa: BLE001
            out.failed[src.nick] = _why(e)
            await peer.close()
            continue
        await peer.close()
        out.bytes += size
        out.complete = True
        return


async def _segmented(leaves, block, size, f: _File, first, pending: deque, out: Outcome,
                     max_sources: int, clock, on_data) -> None:
    n = len(leaves)
    state = bytearray(n)  # 0 free, 1 claimed, 2 done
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
            await peer.close()

    running: set[asyncio.Task] = set()
    if first is not None:
        running.add(asyncio.ensure_future(work(*first)))
    while True:
        while len(running) < max_sources and pending and 0 in state:
            running.add(asyncio.ensure_future(work(pending.popleft(), None)))
        if not running:
            break
        _, running = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
    out.complete = all(s == 2 for s in state)
