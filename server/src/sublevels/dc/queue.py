"""A DC proxy's download queue (D20 F1; P5 §6.5's ``sublevels.files.queue``, P8 §2.3, §4.8 step 6).

Each item is one file by TTH, from one or more NMDC users, into the account's TX.WTF storage
(storage.py). :meth:`Queue.pump` starts queued items, at most ``dc_proxy_downloads`` at once. An
attempt that fails for a reason that may pass (no slot, no connection, a broken connection) waits
§2.3's backoff (60 s, doubling to 10 minutes) and is tried again, up to ``MAX_TRIES``; one that
can't succeed from these sources (none has the file, bad data, too old a client, no room) fails.

The queue is kept in the hub's database (keep.py, FU2), by the account's TX.WTF user id: each
change of an item is written through, and a proxy starting takes its account's rows back
(:meth:`Queue.restore`). Since every download goes into TX.WTF storage, the proxy is kept while one
is still to do (:meth:`Queue.busy`), with or without its client, and comes back at startup
(CLIENT_FILES Q1). Without its client it waits ``hold_until`` after a restart (NMDC users reconnect
first) and shares the hub-wide ``AWAY_DOWNLOADS`` (proxy.py); a download waiting longer than
keep.MAX_AGE fails.

What a user sends is bounded before it is kept: a file name (255 bytes), a folder (512
characters), at most 16 sources of at most ``NICK_MAX`` characters.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field

from . import tth as T
from .download import Backoff
from .storage import StorageError, clean_folder, clean_name

log = logging.getLogger("sublevels.dc")

MAX_ITEMS = 200
MAX_TRIES = 5
NICK_MAX = 64  # a source's nick (as participants.nick_safe bounds ours)
KEEP_DONE = 100  # finished and failed items kept for the client to see
RETRY = frozenset({"maxedout", "connect", "protocol"})


@dataclass
class Item:
    id: int
    tth: str
    size: int
    name: str
    folder: str
    sources: list[str]
    state: str = "queued"  # queued, running, waiting, done, failed
    added: float = 0.0  # on the queue's clock
    created: float = field(default_factory=time.time)  # wall time, kept (keep.py)
    tries: int = 0
    next_try: float = 0.0
    received: int = 0  # bytes this attempt
    error: str = ""
    failed: dict[str, str] = field(default_factory=dict)
    result: dict = field(default_factory=dict)
    backoff: Backoff = field(default_factory=Backoff, repr=False)
    task: asyncio.Task | None = field(default=None, repr=False)

    def row(self) -> dict:
        """What the hub keeps of it (keep.py): a running attempt is queued again on a restore. The
        stored file's URL isn't kept: on an S3 backend it is a presigned link (#200 review, S5)."""
        return {"id": self.id, "tth": self.tth, "size": self.size, "name": self.name,
                "folder": self.folder, "sources": list(self.sources)[:16], "state": self.state,
                "tries": self.tries, "added_at": self.created, "error": str(self.error)[:500],
                "failed": {str(k)[:NICK_MAX]: str(v)[:200]
                           for k, v in list(self.failed.items())[:16]},
                "result": {k: v for k, v in self.result.items() if k != "url"}}

    @classmethod
    def from_row(cls, r: dict) -> "Item":
        state = r["state"] if r["state"] in ("queued", "done", "failed") else "queued"
        return cls(int(r["id"]), r["tth"], int(r["size"]), r["name"], r["folder"],
                   list(r["sources"]), state=state, created=float(r["added_at"]),
                   tries=int(r["tries"]), error=r["error"] if state == "failed" else "",
                   failed=dict(r["failed"]), result=dict(r["result"]))

    def view(self, now: float) -> dict:
        out = {"id": self.id, "tth": self.tth, "size": self.size, "name": self.name,
               "folder": self.folder, "sources": list(self.sources), "state": self.state,
               "tries": self.tries, "received": self.received, "error": self.error,
               "failed": dict(self.failed)}
        if self.state == "waiting":
            out["retry_in"] = max(0, round(self.next_try - now))
        if self.result:
            out.update({k: self.result[k] for k in ("file_id", "path", "url", "sha256")
                        if k in self.result})
        return out


class Queue:
    def __init__(self, proxy, *, clock=time.monotonic, max_items: int = MAX_ITEMS):
        self.proxy, self.clock, self.max_items = proxy, clock, max_items
        self.items: dict[int, Item] = {}
        self.next_id = 1

    # -- what the hub keeps (keep.py) --------------------------------------------------------------

    def _kept(self):
        return getattr(getattr(self.proxy, "manager", None), "kept", None)

    def _keep(self, it: Item) -> None:
        kept = self._kept()
        if kept is not None:
            kept.save_item(self.proxy.user_id, self.proxy.account, it.row())

    def _forget(self, item_id: int) -> None:
        kept = self._kept()
        if kept is not None:
            kept.drop_item(self.proxy.user_id, item_id)

    def restore(self, rows: list[dict]) -> int:
        """The account's kept rows back into the queue (an attempt that was running is queued
        again; one already here stays as it is); returns how many are still to do."""
        for r in rows:
            try:
                it = Item.from_row(r)
            except (KeyError, TypeError, ValueError):
                continue
            if it.id in self.items:
                continue
            it.added = self.clock() - max(0.0, time.time() - it.created)  # on this clock
            self.items[it.id] = it
            self.next_id = max(self.next_id, it.id + 1)
        return sum(1 for it in self.items.values() if it.state in ("queued", "waiting"))

    def busy(self) -> bool:
        """Whether a download is still to do: then the proxy is kept, its client there or not."""
        return any(it.state in ("queued", "running", "waiting") for it in self.items.values())

    def fail_all(self, why: str) -> int:
        """Every download still to do fails with WHY (the account didn't pass its check)."""
        n = 0
        for it in self.items.values():
            if it.state in ("queued", "running", "waiting"):
                if it.task is not None:
                    it.task.cancel()
                    it.task = None
                it.state, it.error = "failed", why
                self._keep(it)
                n += 1
        return n

    def add(self, tth: str, size, name: str, sources, folder: str = "/Downloads") -> Item:
        """Queue one file; ValueError/StorageError for a bad request."""
        tth = T.base32(T.from_base32(str(tth)))
        size = int(size)
        if size < 0:
            raise ValueError("a negative size")
        name, folder = clean_name(name), clean_folder(folder)
        srcs = [str(s).strip() for s in (sources if isinstance(sources, (list, tuple))
                                         else [sources]) if str(s).strip()][:16]
        if not srcs:
            raise ValueError("no source to download from")
        if any(len(n) > NICK_MAX for n in srcs):
            raise ValueError(f"a source's nick is at most {NICK_MAX} characters")
        kept = self._kept()
        if kept is not None and not kept.ok:
            raise ValueError("the hub can't read its kept downloads right now: try again shortly")
        for it in self.items.values():
            if it.tth == tth and it.state in ("queued", "running", "waiting"):
                it.sources = list(dict.fromkeys(it.sources + srcs))[:16]
                self._keep(it)
                return it  # already queued: its sources grow
        if sum(1 for it in self.items.values()
               if it.state not in ("done", "failed")) >= self.max_items:
            raise ValueError(f"the queue holds {self.max_items} files at most")
        it = Item(self.next_id, tth, size, name, folder, list(dict.fromkeys(srcs))[:16],
                  added=self.clock())
        self.items[it.id] = it
        self.next_id += 1
        self._keep(it)
        self._trim()
        return it

    def _trim(self) -> None:
        ended = [it for it in self.items.values() if it.state in ("done", "failed")]
        for it in sorted(ended, key=lambda i: i.id)[:-KEEP_DONE or None]:
            del self.items[it.id]
            self._forget(it.id)

    def remove(self, item_id) -> bool:
        it = self.items.pop(int(item_id), None)
        if it is None:
            return False
        if it.task is not None:
            it.task.cancel()
        self._forget(it.id)
        return True

    def retry(self, item_id) -> Item:
        it = self.items.get(int(item_id))
        if it is None:
            raise ValueError("no such download")
        if it.state in ("failed", "waiting"):
            if it.state == "failed":
                it.tries = 0
            it.state, it.next_try, it.error = "queued", 0.0, ""
            it.backoff.ok()
            self._keep(it)
        return it

    def list(self) -> list[dict]:
        now = self.clock()
        return [it.view(now) for it in sorted(self.items.values(), key=lambda i: i.id)]

    def running(self) -> int:
        return sum(1 for it in self.items.values() if it.state == "running")

    def expire(self) -> int:
        """Fail the downloads still to do that were queued more than keep.MAX_AGE ago (their
        sources are gone). Run before any slot is handed out, so the age is checked whether or
        not a slot is free (#200 re-review, S-1)."""
        from .keep import MAX_AGE

        old = time.time() - MAX_AGE
        n = 0
        for it in self.items.values():
            if it.state in ("queued", "waiting") and it.created < old:
                it.state, it.error = "failed", "it waited more than 7 days for its sources"
                self._keep(it)
                n += 1
        return n

    def due(self, now: float) -> Item | None:
        """The next download that may start now, oldest first."""
        for it in sorted(self.items.values(), key=lambda i: i.id):
            if it.state == "queued" or (it.state == "waiting" and it.next_try <= now):
                return it
        return None

    def start(self, it: Item) -> None:
        it.state, it.received, it.tries = "running", 0, it.tries + 1
        self._keep(it)
        it.task = self.proxy.spawn(self._run(it))

    def pump(self) -> int:
        """Start what may start now; returns how many started. A proxy without its client
        (away) gets its downloads from the hub-wide share (``ProxyManager.pump_away``), handed
        out fairly, so a download finishing here frees a slot for whoever was served least
        recently, not for this proxy again."""
        self.expire()
        m = self.proxy.manager
        if getattr(self.proxy, "away", False):
            return m.pump_away()
        now = self.clock()
        if now < getattr(self.proxy, "hold_until", 0.0):
            return 0  # just restored: the NMDC users reconnect first
        limit = max(1, m.hub.config.dc_proxy_downloads)
        started = 0
        while self.running() < limit:
            it = self.due(now)
            if it is None:
                break
            self.start(it)
            started += 1
        return started

    async def _run(self, it: Item) -> None:
        def progress(n: int) -> None:
            it.received += n

        try:
            out = await self.proxy.fetch(it.tth, it.size, it.name, it.sources, it.folder,
                                         progress=progress)
        except StorageError as e:
            it.state, it.error = "failed", str(e)
            self._keep(it)
            return
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - reported on the item
            log.exception("dc: download %s failed", it.tth)
            out = {"ok": False, "error": f"{type(e).__name__}: {e}", "failed": {}}
        finally:
            it.task = None
        it.failed = dict(out.get("failed") or {})
        if out.get("ok"):
            it.state, it.error = "done", ""
            it.result = {k: out[k] for k in ("file_id", "path", "url", "sha256") if k in out}
            it.backoff.ok()
            self._keep(it)
            self._trim()
            self.pump()  # its slot goes on at once (to whoever's turn it is, when away)
            return
        it.error = str(out.get("error") or "the download failed")[:500]
        whys = set(it.failed.values())
        if whys & RETRY and it.tries < MAX_TRIES:
            it.state, it.next_try = "waiting", self.clock() + it.backoff.fail()
        else:
            it.state = "failed"
        self._keep(it)
        if it.state == "failed":
            self._trim()
        self.pump()

    def cancel_all(self) -> None:
        for it in self.items.values():
            if it.task is not None:
                it.task.cancel()
