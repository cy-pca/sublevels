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

FU2b: an attempt takes up what the last one left in the partial file (storage.py), so a retry or
a restart costs only the blocks still missing. A download can be **paused** (its partial file
kept; a paused one doesn't keep a proxy without its client alive) and resumed, given a
**priority** (low, normal or high: the order within the account's queue) and **moved** to another
folder or name before it is done. Its view reports the bytes verified (those resumed included),
the rate over the last ``RATE_WINDOW`` seconds, the sources sending now, the stage, and when it
started and finished.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field

from collections import deque

from . import tth as T
from .download import Backoff, Live
from .storage import StorageError, clean_folder, clean_name

log = logging.getLogger("sublevels.dc")

MAX_ITEMS = 200
MAX_TRIES = 5
NICK_MAX = 64  # a source's nick (as participants.nick_safe bounds ours)
KEEP_DONE = 100  # finished and failed items kept for the client to see
RETRY = frozenset({"maxedout", "connect", "protocol"})
PRIORITIES = {"low": -1, "normal": 0, "high": 1}
RATE_WINDOW = 10.0  # seconds the reported rate is measured over
TO_DO = ("queued", "running", "waiting")  # keep.PENDING: these keep a proxy busy


def _current() -> asyncio.Task | None:
    try:
        return asyncio.current_task()
    except RuntimeError:  # no running loop
        return None


@dataclass
class Item:
    id: int
    tth: str
    size: int
    name: str
    folder: str
    sources: list[str]
    state: str = "queued"  # queued, running, waiting, paused, done, failed
    added: float = 0.0  # on the queue's clock
    created: float = field(default_factory=time.time)  # wall time, kept (keep.py)
    tries: int = 0
    next_try: float = 0.0
    received: int = 0  # bytes this attempt
    error: str = ""
    failed: dict[str, str] = field(default_factory=dict)
    result: dict = field(default_factory=dict)
    priority: int = 0  # -1 low, 0 normal, 1 high (FU2b)
    done: int = 0  # bytes verified in its partial file, kept between attempts
    started_at: float = 0.0  # wall time of its first attempt
    finished_at: float = 0.0  # wall time it was stored, or failed for good
    paused_at: float = 0.0  # wall time it was last paused: a paused one expires keep.MAX_AGE on
    backoff: Backoff = field(default_factory=Backoff, repr=False)
    task: asyncio.Task | None = field(default=None, repr=False)
    live: Live | None = field(default=None, repr=False)  # the attempt under way
    samples: deque = field(default_factory=lambda: deque(maxlen=64), repr=False)  # (t, received)

    def row(self) -> dict:
        """What the hub keeps of it (keep.py): a running attempt is queued again on a restore. The
        stored file's URL isn't kept: on an S3 backend it is a presigned link (#200 review, S5)."""
        return {"id": self.id, "tth": self.tth, "size": self.size, "name": self.name,
                "folder": self.folder, "sources": list(self.sources)[:16], "state": self.state,
                "tries": self.tries, "added_at": self.created, "error": str(self.error)[:500],
                "failed": {str(k)[:NICK_MAX]: str(v)[:200]
                           for k, v in list(self.failed.items())[:16]},
                "result": {k: v for k, v in self.result.items() if k != "url"},
                "priority": self.priority, "done_bytes": self.verified(),
                "started_at": self.started_at, "finished_at": self.finished_at,
                "paused_at": self.paused_at}

    @classmethod
    def from_row(cls, r: dict) -> "Item":
        state = r["state"] if r["state"] in ("queued", "paused", "done", "failed") else "queued"
        return cls(int(r["id"]), r["tth"], int(r["size"]), r["name"], r["folder"],
                   list(r["sources"]), state=state, created=float(r["added_at"]),
                   tries=int(r["tries"]), error=r["error"] if state == "failed" else "",
                   failed=dict(r["failed"]), result=dict(r["result"]),
                   priority=max(-1, min(1, int(r.get("priority") or 0))),
                   done=int(r.get("done_bytes") or 0),
                   started_at=float(r.get("started_at") or 0),
                   finished_at=float(r.get("finished_at") or 0),
                   paused_at=float(r.get("paused_at") or 0))

    def verified(self) -> int:
        """Bytes verified so far: the attempt under way's, or what the partial file holds."""
        if self.state == "done":
            return self.size
        return max(self.done, self.live.done if self.live is not None else 0)

    def rate(self, now: float) -> float:
        """Bytes a second over the last RATE_WINDOW seconds of the attempt under way."""
        if self.state != "running" or not self.samples:
            return 0.0
        recent = [(t, b) for t, b in self.samples if now - t <= RATE_WINDOW]
        if not recent or now - recent[-1][0] > RATE_WINDOW / 2:
            return 0.0  # nothing came for a while
        t0, b0 = recent[0]
        t1, b1 = recent[-1]
        if t1 - t0 < 1.0:
            return 0.0
        return (b1 - b0) / (t1 - t0)

    def view(self, now: float) -> dict:
        out = {"id": self.id, "tth": self.tth, "size": self.size, "name": self.name,
               "folder": self.folder, "sources": list(self.sources), "state": self.state,
               "tries": self.tries, "received": self.received, "error": self.error,
               "failed": dict(self.failed),
               "priority": next(k for k, v in PRIORITIES.items() if v == self.priority),
               "done": self.verified(), "rate": round(self.rate(now)),
               "started_at": self.started_at, "finished_at": self.finished_at}
        if self.live is not None and self.state == "running":
            out.update({"active": sorted(self.live.active), "stage": self.live.stage,
                        "resumed": self.live.resumed})
        if self.state == "waiting":
            out["retry_in"] = max(0, round(self.next_try - now))
        if self.result:
            out.update({k: self.result[k] for k in ("file_id", "path", "url", "sha256", "already")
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

    def _discard(self, it: Item) -> None:
        """IT won't be tried again: its partial file goes (storage.discard_partial)."""
        m = getattr(self.proxy, "manager", None)
        uid = getattr(self.proxy, "user_id", None)
        if uid is None or not getattr(m, "partial_dir", ""):
            return
        if any(o is not it and o.tth == it.tth and o.state in TO_DO + ("paused",)
               for o in self.items.values()):
            return  # another of this account's downloads of the file has it
        from .storage import discard_partial
        discard_partial(m.partial_dir, uid, it.tth)
        it.done = 0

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
        """Whether a download is still to do: then the proxy is kept, its client there or not. A
        paused one isn't: it waits for its user, not for its sources."""
        return any(it.state in TO_DO for it in self.items.values())

    def _fail(self, it: Item, why: str) -> None:
        """IT fails for good: the attempt under way stops, and its partial file goes."""
        if it.task is not None and it.task is not _current():
            it.task.cancel()
        it.task = None
        it.state, it.error, it.finished_at = "failed", why, time.time()
        self._discard(it)
        self._keep(it)

    def fail_all(self, why: str) -> int:
        """Every download still to do (or paused) fails with WHY (the account didn't pass its
        check)."""
        n = 0
        for it in self.items.values():
            if it.state in TO_DO + ("paused",):
                self._fail(it, why)
                n += 1
        return n

    def _get(self, item_id) -> Item:
        it = self.items.get(int(item_id))
        if it is None:
            raise ValueError("no such download")
        return it

    def pause(self, item_id) -> Item:
        """Stop IT for now (FU2b): an attempt under way stops, and what it has verified stays in
        its partial file for when it is resumed."""
        it = self._get(item_id)
        if it.state in ("done", "failed", "paused"):
            return it
        if it.live is not None and it.live.stage == "storing":
            raise ValueError("it is being stored now: it can't be paused")
        it.done = it.verified()
        it.state, it.paused_at = "paused", time.time()
        if it.task is not None:
            it.task.cancel()
            it.task = None
        it.live = None
        self._keep(it)
        self.pump()  # its slot goes on
        return it

    def resume(self, item_id) -> Item:
        it = self._get(item_id)
        if it.state == "paused":
            it.state, it.next_try = "queued", 0.0
            it.backoff.ok()
            self._keep(it)
        return it

    def set_priority(self, item_id, priority) -> Item:
        """``low``, ``normal`` or ``high`` (or -1, 0, 1): the order within the account's queue."""
        it = self._get(item_id)
        p = PRIORITIES.get(str(priority)) if not isinstance(priority, int) else priority
        if p not in PRIORITIES.values():
            raise ValueError("a priority is low, normal or high")
        if it.state == "done":
            raise ValueError("it is stored already")
        it.priority = p
        self._keep(it)
        return it

    def move(self, item_id, folder: str, name: str = "") -> Item:
        """Store IT in FOLDER (and as NAME, when given) once it is downloaded. Not while it is
        downloading: pause it first."""
        it = self._get(item_id)
        if it.state == "done":
            raise ValueError("it is stored already")
        if it.state == "running":
            raise ValueError("it is downloading now: pause it first")
        it.folder = clean_folder(folder)
        if name:
            it.name = clean_name(name)
        self._keep(it)
        return it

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
        # another sublevels account's proxy is no source (peer.ACCOUNT_SOURCE): left out, and with
        # nothing else to download from the add is refused in those words
        check = getattr(getattr(self.proxy, "manager", None), "account_source", None)
        if check is not None:
            whys = [check(self.proxy, n) for n in srcs]
            if all(whys):
                raise ValueError(whys[0])
            srcs = [n for n, w in zip(srcs, whys) if not w]
        kept = self._kept()
        if kept is not None and not kept.ok:
            raise ValueError("the hub can't read its kept downloads right now: try again shortly")
        for it in self.items.values():
            if it.tth == tth and it.state in TO_DO + ("paused",):
                it.sources = list(dict.fromkeys(it.sources + srcs))[:16]
                self._keep(it)
                return it  # already queued (or paused): its sources grow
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
        self._discard(it)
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
        for it in list(self.items.values()):
            if it.state in ("queued", "waiting") and it.created < old:
                self._fail(it, "it waited more than 7 days for its sources")
                n += 1
            elif it.state == "paused" and (it.paused_at or it.created) < old:  # B2: it goes
                self._fail(it, "it was paused for more than 7 days")
                n += 1
        return n

    def due(self, now: float) -> Item | None:
        """The next download that may start now: the highest priority first, then the oldest."""
        for it in sorted(self.items.values(), key=lambda i: (-i.priority, i.id)):
            if it.state == "queued" or (it.state == "waiting" and it.next_try <= now):
                return it
        return None

    def start(self, it: Item) -> None:
        it.state, it.received, it.tries = "running", 0, it.tries + 1
        it.started_at = it.started_at or time.time()
        it.live, it.samples = Live(done=it.done), deque(maxlen=64)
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
        live = it.live if it.live is not None else Live(done=it.done)
        me = asyncio.current_task()
        # one attempt at a time per (account, file): one stopped (paused, removed, its proxy
        # dropped) may still be unwinding, its partial file open; wait for it (#202 review, B1)
        m = getattr(self.proxy, "manager", None)
        attempts = getattr(m, "attempts", None)
        key = (getattr(self.proxy, "user_id", None), it.tth)
        if attempts is not None:
            prev = attempts.get(key)
            if prev is not None and prev is not me and not prev.done():
                await asyncio.wait({prev})
            attempts[key] = me
        try:
            await self._attempt(it, live)
        finally:
            if attempts is not None and attempts.get(key) is me:
                del attempts[key]

    async def _attempt(self, it: Item, live: Live) -> None:
        me = asyncio.current_task()

        def progress(n: int) -> None:
            it.received += n
            now = self.clock()
            if not it.samples or now - it.samples[-1][0] >= 1.0:  # the rate's samples, 1 a second
                it.samples.append((now, it.received))

        try:
            out = await self.proxy.fetch(it.tth, it.size, it.name, it.sources, it.folder,
                                         progress=progress, live=live)
        except StorageError as e:
            it.live = None
            from .storage import Later
            if isinstance(e, Later):
                # the hub's room, not the file's: no try used up (it never downloaded) and its
                # partial file kept; it waits as long as its age allows (#202 re-review, S-2)
                it.tries = max(0, it.tries - 1)
                it.error, it.failed = str(e), {}
                it.state, it.next_try = "waiting", self.clock() + it.backoff.fail()
                self._keep(it)
            else:
                self._fail(it, str(e))
            return
        except asyncio.CancelledError:
            raise  # paused or removed: whoever cancelled has set its state
        except Exception as e:  # noqa: BLE001 - reported on the item
            log.exception("dc: download %s failed", it.tth)
            out = {"ok": False, "error": f"{type(e).__name__}: {e}", "failed": {}}
        finally:
            if it.task is me:  # not a newer attempt's (a resume while this one unwound)
                it.task = None
        it.failed = dict(out.get("failed") or {})
        it.done, it.live = max(it.done, live.done), None
        if out.get("ok"):
            it.state, it.error, it.done = "done", "", it.size
            it.finished_at = time.time()
            it.result = {k: out[k] for k in ("file_id", "path", "url", "sha256", "already")
                         if k in out}
            it.backoff.ok()
            self._keep(it)
            self._trim()
            self.pump()  # its slot goes on at once (to whoever's turn it is, when away)
            return
        error = str(out.get("error") or "the download failed")[:500]
        whys = set(it.failed.values())
        if (whys & RETRY or out.get("retry")) and it.tries < MAX_TRIES:
            it.error = error
            it.state, it.next_try = "waiting", self.clock() + it.backoff.fail()
            self._keep(it)  # its partial file stays for the next attempt
        else:
            self._fail(it, error)
            self._trim()
        self.pump()

    def cancel_all(self) -> None:
        for it in self.items.values():
            if it.task is not None:
                it.task.cancel()
