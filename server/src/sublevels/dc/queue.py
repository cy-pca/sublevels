"""A DC proxy's download queue (D20 F1; P5 §6.5's ``sublevels.files.queue``, P8 §2.3, §4.8 step 6).

Each item is one file by TTH, from one or more NMDC users, into the account's TX.WTF storage
(storage.py). :meth:`Queue.pump` starts queued items, at most ``dc_proxy_downloads`` at once. An
attempt that fails for a reason that may pass (no slot, no connection, a broken connection) waits
§2.3's backoff (60 s, doubling to 10 minutes) and is tried again, up to ``MAX_TRIES``; one that
can't succeed from these sources (none has the file, bad data, too old a client, no room) fails.
The queue lives with the proxy: it ends when the proxy does.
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
    added: float = 0.0
    tries: int = 0
    next_try: float = 0.0
    received: int = 0  # bytes this attempt
    error: str = ""
    failed: dict[str, str] = field(default_factory=dict)
    result: dict = field(default_factory=dict)
    backoff: Backoff = field(default_factory=Backoff, repr=False)
    task: asyncio.Task | None = field(default=None, repr=False)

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

    def add(self, tth: str, size, name: str, sources, folder: str = "/Downloads") -> Item:
        """Queue one file; ValueError/StorageError for a bad request."""
        tth = T.base32(T.from_base32(str(tth)))
        size = int(size)
        if size < 0:
            raise ValueError("a negative size")
        name, folder = clean_name(name), clean_folder(folder)
        srcs = [str(s) for s in (sources if isinstance(sources, (list, tuple)) else [sources])
                if str(s).strip()]
        if not srcs:
            raise ValueError("no source to download from")
        for it in self.items.values():
            if it.tth == tth and it.state in ("queued", "running", "waiting"):
                it.sources = list(dict.fromkeys(it.sources + srcs))[:16]
                return it  # already queued: its sources grow
        if sum(1 for it in self.items.values()
               if it.state not in ("done", "failed")) >= self.max_items:
            raise ValueError(f"the queue holds {self.max_items} files at most")
        it = Item(self.next_id, tth, size, name, folder, list(dict.fromkeys(srcs))[:16],
                  added=self.clock())
        self.items[it.id] = it
        self.next_id += 1
        self._trim()
        return it

    def _trim(self) -> None:
        ended = [it for it in self.items.values() if it.state in ("done", "failed")]
        for it in sorted(ended, key=lambda i: i.id)[:-KEEP_DONE or None]:
            del self.items[it.id]

    def remove(self, item_id) -> bool:
        it = self.items.pop(int(item_id), None)
        if it is None:
            return False
        if it.task is not None:
            it.task.cancel()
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
        return it

    def list(self) -> list[dict]:
        now = self.clock()
        return [it.view(now) for it in sorted(self.items.values(), key=lambda i: i.id)]

    def running(self) -> int:
        return sum(1 for it in self.items.values() if it.state == "running")

    def pump(self) -> int:
        """Start what may start now; returns how many started."""
        now = self.clock()
        limit = max(1, self.proxy.manager.hub.config.dc_proxy_downloads)
        started = 0
        for it in sorted(self.items.values(), key=lambda i: i.id):
            if self.running() >= limit:
                break
            if it.state == "queued" or (it.state == "waiting" and it.next_try <= now):
                it.state, it.received, it.tries = "running", 0, it.tries + 1
                it.task = self.proxy.spawn(self._run(it))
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
            it.state, it.error, it.result = "done", "", out
            it.backoff.ok()
            self._trim()
            return
        it.error = out.get("error") or "the download failed"
        whys = set(it.failed.values())
        if whys & RETRY and it.tries < MAX_TRIES:
            it.state, it.next_try = "waiting", self.clock() + it.backoff.fail()
        else:
            it.state = "failed"
            self._trim()
        self.pump()

    def cancel_all(self) -> None:
        for it in self.items.values():
            if it.task is not None:
                it.task.cancel()
