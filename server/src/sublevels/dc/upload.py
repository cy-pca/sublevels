"""A DC proxy's upload side (D20 F2; P8 §4.9, §5, §6, §8): serving an account's share index to
NMDC users.

:func:`serve` answers one connection's requests until the peer closes, idles 60 s or breaks P8:

- ``file TTH/<root>`` (any valid range), ``file /<root name>/…/<name>`` (resolved through the index,
  never a filesystem path), ``tthl TTH/<root>`` (the leaves at :func:`tth.block_size_for`'s block),
  ``file files.xml.bz2``, ``file files.xml`` and ``list /…/`` with or without ``RE1``.
  ``ZL1`` compresses ``list`` and ``files.xml`` only (P8 §4.5: the hub's CPU).
- **Serve-time check** (FILES §2.4, as approved for the interim): before every ``file`` or ``tthl``
  answer the file is read again from TX.WTF (still the account's, not deleted, not encrypted,
  still carrying a share root's tag); a file that fails is answered ``File Not Available`` and
  taken out of the index.
- **Slots** (P8 §5): :class:`Slots`, per proxy. A connection takes a normal slot at its first
  request and keeps it until it closes; lists, ``tthl`` and files of at most 64 KiB may take a
  mini-slot (3) from peers that listed ``MiniSlots``; otherwise ``$MaxedOut <position>`` and the
  connection closes. The waiting list keeps peers refused in the last 10 minutes, in the order
  they first asked.
- **Refusals** (P8 §4.4, §4.6, §4.7): a malformed request gets ``$Error Invalid request`` and a
  close; any per-item refusal ``$Error File Not Available``; a legacy command ``$Error <name> not
  supported`` and a close.
- **Reading** (:class:`Reader`): TX.WTF's filesystem backend is read in place, read-only, at
  offsets, the path resolved under its root; any other backend is read whole with ``retrieve()``,
  at most 64 MiB (a larger one is ``File Not Available``, logged) and kept in a small LRU.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
import zlib
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable

from .peer import Peer
from .share import MAX_WHOLE, Entry, ShareIndex
from .wire import ProtocolError, adc_escape, adc_unescape, split_params

log = logging.getLogger("sublevels.dc")

IDLE = 60.0
MINI_SIZE = 64 * 1024
MINISLOTS = 3
WAITING = 600.0
REQUESTS_PER_MINUTE = 600
CHUNK = 256 * 1024
LEGACY = {b"Get", b"GetListLen", b"UGetBlock", b"UGetZBlock", b"GetZBlock"}
NOT_AVAILABLE = b"$Error File Not Available|"


class Slots:
    """One uploader's slots (P8 §5): ``slots`` normal ones, ``MINISLOTS`` mini-slots, and the
    waiting list of peers refused in the last 10 minutes."""

    def __init__(self, slots: int, minislots: int = MINISLOTS, clock=time.monotonic):
        self.slots, self.minislots, self.clock = slots, minislots, clock
        self.normal: set[object] = set()
        self.mini: set[object] = set()
        self.waiting: OrderedDict[str, float] = OrderedDict()

    @property
    def free(self) -> int:
        return max(0, self.slots - len(self.normal))

    def take(self, conn: object, nick: str, cheap: bool, mini_ok: bool) -> int:
        """0 when CONN may be served now (holding a slot), else the 1-based waiting position."""
        if conn in self.normal:
            return 0
        if cheap and mini_ok and conn in self.mini:
            return 0
        if len(self.normal) < self.slots:
            self.mini.discard(conn)
            self.normal.add(conn)
            self.waiting.pop(nick, None)
            return 0
        if cheap and mini_ok and len(self.mini) < self.minislots:
            self.mini.add(conn)
            return 0
        now = self.clock()
        for k in [k for k, t in self.waiting.items() if now - t > WAITING]:
            del self.waiting[k]
        self.waiting[nick] = now  # a peer asking again keeps its place (the order of first asks)
        return list(self.waiting).index(nick) + 1

    def release(self, conn: object) -> None:
        self.normal.discard(conn)
        self.mini.discard(conn)


RECENT_UPLOADS = 20  # finished or broken uploads an account's view keeps (FU4a)


class Uploads:
    """One proxy's uploads, for its account's own view (FU4a): those under way (at most its slots
    and mini-slots: an upload begins only once it holds one) and the last RECENT_UPLOADS finished
    or broken, in memory only. An upload is the NMDC nick that asked, never its address, and the
    file's path in the share (or "file list"). ON_CHANGE(final) is told as they move: final when
    one begins or ends."""

    def __init__(self, clock=time.monotonic, on_change: Callable[[bool], None] | None = None):
        self.clock, self.on_change = clock, on_change
        self.active: dict[int, dict] = {}
        self.recent: deque = deque(maxlen=RECENT_UPLOADS)
        self.sent = 0  # bytes sent this run, every upload's
        self._next = 1

    def _tell(self, final: bool) -> None:
        if self.on_change is not None:
            try:
                self.on_change(final)
            except Exception:  # noqa: BLE001 - its view's trouble never stops an upload
                log.exception("dc share: telling of an upload failed")

    def begin(self, nick: str, path: str, size: int) -> int:
        uid = self._next
        self._next += 1
        self.active[uid] = {"nick": nick, "path": path, "size": int(size), "sent": 0,
                            "started": self.clock()}
        self._tell(True)
        return uid

    def advance(self, uid: int, n: int) -> None:
        u = self.active.get(uid)
        if u is not None:
            u["sent"] += n
            self.sent += n
            self._tell(False)

    def end(self, uid: int, outcome: str) -> None:
        """Upload UID is over: ``done`` or ``broken``."""
        u = self.active.pop(uid, None)
        if u is not None:
            self.recent.appendleft({**u, "outcome": outcome, "ended": self.clock()})
            self._tell(True)

    def view(self, slots: "Slots") -> dict:
        """What the account sees: who is downloading what, the rate, the last finished, its slots
        and how many wait for one."""
        now = self.clock()

        def row(u, live):
            t = max(1e-3, (now if live else u["ended"]) - u["started"])
            out = {"nick": u["nick"], "path": u["path"], "size": u["size"], "sent": u["sent"],
                   "rate": int(u["sent"] / t), "seconds": round(t, 1)}
            if not live:
                out["outcome"] = u["outcome"]
                out["ago"] = round(now - u["ended"], 1)
            return out
        cut = now - WAITING
        return {"active": [row(u, True) for u in self.active.values()],
                "recent": [row(u, False) for u in self.recent],
                "slots": {"used": len(slots.normal), "total": slots.slots,
                          "mini_used": len(slots.mini), "mini_total": slots.minislots},
                "waiting": sum(1 for t in slots.waiting.values() if t > cut),
                "sent": self.sent}


class Reader:
    """Stored bytes (storage.SharedFiles), by range. Never a whole file's hash: tthl is answered
    from the leaves stored at index time (Share.leaves)."""

    def __init__(self, files, *, cache_bytes: int = 128 << 20):
        self.files = files
        self.cache_bytes = cache_bytes
        self._whole: OrderedDict[str, bytes] = OrderedDict()
        self._leaves: OrderedDict[str, bytes] = OrderedDict()

    async def _bytes(self, e: Entry) -> bytes:
        if e.storage_key in self._whole:
            self._whole.move_to_end(e.storage_key)
            return self._whole[e.storage_key]
        if e.size > MAX_WHOLE:
            raise FileNotFoundError(f"{e.size} bytes is over {MAX_WHOLE} on a backend read whole")
        data = await self.files.read_all(e.storage_key)
        self._whole[e.storage_key] = data
        while sum(len(v) for v in self._whole.values()) > self.cache_bytes and len(self._whole) > 1:
            self._whole.popitem(last=False)
        return data

    async def chunks(self, e: Entry, start: int, count: int):
        """COUNT bytes from START, in pieces."""
        path = self.files.local_path(e.storage_key)
        if path is not None:
            fd = await asyncio.to_thread(os.open, path, os.O_RDONLY)
            try:
                off, left = start, count
                while left:
                    data = await asyncio.to_thread(os.pread, fd, min(CHUNK, left), off)
                    if not data:
                        raise FileNotFoundError("the stored file is shorter than the index says")
                    yield data
                    off += len(data)
                    left -= len(data)
            finally:
                os.close(fd)
            return
        data = await self._bytes(e)
        if start + count > len(data):
            raise FileNotFoundError("the stored file is shorter than the index says")
        for off in range(start, start + count, CHUNK):
            yield data[off:min(off + CHUNK, start + count)]


class Share:
    """What :func:`serve` serves for one proxy: its index, the serve-time check, its reader and
    slots, and its list CID (P8 §6.2). ``alive`` says whether it may still be served: once its
    proxy stops sharing (its client went away, FU2) every request on a connection already open is
    refused, the file list too; the answer already being sent finishes."""

    def __init__(self, index: ShareIndex, *, recheck: Callable[[Entry], Awaitable[bool]],
                 reader: Reader, slots: Slots, cid: str,
                 leaves: Callable[[Entry], Awaitable[bytes | None]] | None = None,
                 on_sent: Callable[[int], Awaitable[None]] | None = None,
                 alive: Callable[[], bool] | None = None, uploads: Uploads | None = None):
        self.index, self.recheck, self.reader = index, recheck, reader
        self.slots, self.cid, self.on_sent = slots, cid, on_sent
        self.uploads = uploads  # its account's view of them (FU4a)
        self.leaves = leaves or (lambda e: _entry_leaves(e))
        self.alive = alive or (lambda: True)


async def _entry_leaves(e: Entry) -> bytes | None:
    return e.leaves


def _entry(index: ShareIndex, ident: str) -> Entry | None:
    if ident.startswith("TTH/"):
        return index.by_tth.get(ident[4:].upper())
    if ident.startswith("/"):
        parts = ident.strip("/").split("/")
        if any(p in ("", ".", "..") or "\\" in p for p in parts):
            return None
        return index.by_path.get("/".join(parts).casefold())
    return None


async def serve(peer: Peer, share: Share, *, idle: float = IDLE, clock=time.monotonic) -> int:
    """Answer PEER's requests from SHARE until it closes, idles or breaks P8; returns the requests
    answered with data."""
    s = peer.stream
    served = 0
    recent: list[float] = []
    mini_ok = peer.has("MiniSlots")
    try:
        while True:
            try:
                cmd, args = await s.message(idle)
            except ProtocolError:
                return served
            if cmd in LEGACY:
                s.write(b"$Error " + cmd + b" not supported|")
                await s.drain()
                return served
            if cmd != b"ADCGET":
                s.malformed(cmd.decode("latin-1"))
                continue
            now = clock()
            recent = [t for t in recent if now - t < 60] + [now]
            if len(recent) > REQUESTS_PER_MINUTE:
                return served
            p = split_params(args.decode("utf-8", "replace"))
            try:
                start, count = int(p[2]), int(p[3])
            except (IndexError, ValueError):
                start = count = None
            if len(p) < 4 or start is None or start < 0 or count == 0 or count < -1 or not p[1]:
                s.write(b"$Error Invalid request|")
                await s.drain()
                return served
            type_, ident, flags = p[0], adc_unescape(p[1]), p[4:]
            try:
                ok = await _answer(peer, share, type_, ident, start, count, "ZL1" in flags,
                                   "RE1" in flags, mini_ok)
            except ProtocolError:
                return served
            if ok is None:  # $MaxedOut: the connection ends (P8 §5.5)
                return served
            served += ok
    finally:
        share.slots.release(peer.stream)
        await peer.close()


async def _answer(peer, share: Share, type_, ident, start, count, zl1, re1, mini_ok) -> int | None:
    s = peer.stream
    idx = share.index

    def refuse():
        s.write(NOT_AVAILABLE)

    if not share.alive():  # its proxy stopped sharing: nothing more, not even the list
        refuse()
        await s.drain()
        return 0

    lst = None
    entry = None
    if type_ == "file" and ident == "files.xml.bz2":
        lst = idx.files_xml_bz2(share.cid)
    elif type_ == "file" and ident == "files.xml":
        lst = idx.listing(share.cid)
    elif type_ == "list":
        if not (ident.startswith("/") and ident.endswith("/")):
            refuse()
            await s.drain()
            return 0
        lst = idx.listing(share.cid, ident, recursive=re1)
        if lst is None:
            refuse()
            await s.drain()
            return 0
    elif type_ in ("file", "tthl"):
        entry = _entry(idx, ident)
        if entry is None:
            refuse()
            await s.drain()
            return 0
    else:
        refuse()
        await s.drain()
        return 0

    if lst is not None:  # lists are cheap: a mini-slot will do
        if start != 0 or (count != -1 and count != len(lst)):
            refuse()
            await s.drain()
            return 0
        pos = share.slots.take(peer.stream, peer.nick, True, mini_ok)
        if pos:
            return await _maxed(s, pos)
        compress = zl1 and (type_ == "list" or ident == "files.xml")
        u = share.uploads.begin(peer.nick, "file list", len(lst)) if share.uploads else 0
        s.write(f"$ADCSND {type_} {adc_escape(ident)} 0 {len(lst)}{' ZL1' if compress else ''}|"
                .encode("utf-8"))
        s.write_data(zlib.compress(lst) if compress else lst)
        try:
            await s.drain()
        except BaseException:
            if u:
                share.uploads.end(u, "broken")
            raise
        if u:
            share.uploads.advance(u, len(lst))
            share.uploads.end(u, "done")
        return 1

    if type_ == "tthl" and start != 0:
        refuse()
        await s.drain()
        return 0
    if type_ == "file":
        if count == -1:
            count = entry.size - start
        if start + count > entry.size or count < 0:
            refuse()
            await s.drain()
            return 0
    cheap = type_ == "tthl" or (type_ == "file" and entry.size <= MINI_SIZE)
    pos = share.slots.take(peer.stream, peer.nick, cheap, mini_ok)
    if pos:
        return await _maxed(s, pos)
    # the serve-time check (FILES §2.4): still the account's, not deleted or encrypted, shared
    if not await share.recheck(entry):
        idx.drop(entry)
        refuse()
        await s.drain()
        return 0
    try:
        if type_ == "tthl":
            # the leaves stored at index time: a tthl never hashes or reads the file
            data = await share.leaves(entry)
            if not data:
                refuse()
                await s.drain()
                return 0
            s.write(f"$ADCSND tthl {adc_escape(ident)} 0 {len(data)}|".encode("utf-8"))
            s.write_data(data)
            await s.drain()
            return 1
        it = share.reader.chunks(entry, start, count)
        first = await it.__anext__() if count else b""  # $ADCSND only once the first bytes are here
    except (OSError, FileNotFoundError) as e:
        log.info("dc share: file %d not served: %s", entry.file_id, e)
        refuse()
        await s.drain()
        return 0
    s.write(f"$ADCSND file {adc_escape(ident)} {start} {count}|".encode("utf-8"))
    sent = 0
    u = share.uploads.begin(peer.nick, entry.path, count) if share.uploads else 0
    done = False
    try:
        if first:
            s.write_data(first)
            sent += len(first)
            await s.drain()
            if u:
                share.uploads.advance(u, len(first))
            async for piece in it:
                s.write_data(piece)
                sent += len(piece)
                await s.drain()
                if u:
                    share.uploads.advance(u, len(piece))
                if share.on_sent is not None:
                    await share.on_sent(len(piece))
        done = True
    except (OSError, FileNotFoundError) as e:  # mid-data: only closing is left (P8 §4.6)
        log.info("dc share: file %d broke off after %d bytes: %s", entry.file_id, sent, e)
        raise ProtocolError("the stored file could not be read to the end") from None
    finally:
        if u:
            share.uploads.end(u, "done" if done else "broken")
    if share.on_sent is not None and first:
        await share.on_sent(len(first))
    return 1


async def _maxed(s, pos: int) -> None:
    s.write(f"$MaxedOut {pos}|".encode())
    await s.drain()
    return None
