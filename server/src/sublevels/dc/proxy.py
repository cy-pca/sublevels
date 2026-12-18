"""The DC proxy (D20, P5 §6, FILES §2.3, P8 §9.1): a hub-side NMDC peer for each signed-in account.

To NMDC users a proxied account is an active user: ``$MyINFO`` with ``M:A``, its slots, its share
and the TLS bit (``Hub._participant_info``). The :class:`ProxyManager` is the hub's one object for
all of them:

- **Accounts only** (Q4): :meth:`ProxyManager.open` refuses guests, and everything while the
  operator's switch (``dc_proxy``) is off. A proxy is listed under its account's username, unless
  an NMDC user is online with that nick (who wins, as over any relay client). It is one TX.WTF
  user's: a principal of another user id never gets it, even with a name that folds to the same
  nick (TX.WTF's "Joe" and "joe"). It lives while its client calls the hub (:meth:`touch`; the
  app's ``whoami`` comes every 30 s) and is dropped ``IDLE`` seconds after the last call, unless a
  download into its TX.WTF storage is still to do (FU2, CLIENT_FILES Q1).
- **Away** (FU2): a proxy kept for its downloads without its client shares nothing (its roots
  come back with the client), has its account checked every ``CHECK_EVERY`` seconds (the TX.WTF
  user exists, is enabled and still has that username; the nick isn't banned here) and is dropped,
  its downloads failed, when the check fails. At most ``AWAY_MAX`` proxies are away at once, with
  ``AWAY_DOWNLOADS`` downloads among them.
- **Kept** (keep.py, FU2): each account's queue and settings (download folder, share roots) are in
  the hub's database, by TX.WTF user id. A proxy starting takes its queue back. At startup, and
  every ``RESTORE_EVERY`` seconds while there is room, the hub checks each account with a download
  still to do and starts its proxy, away, which waits ``RESTORE_GRACE`` before its first try.
- **One listener** for every proxy, plain and TLS on one port (``dc_proxy_listen``), routing each
  inbound connection by its ``$MyNick`` against the ``$ConnectToMe`` the hub sent for a proxy in the
  last 60 s. While one proxy waits on a nick, another's request to it waits (P5 §6.4).
- **Downloads** (:meth:`Proxy.download`): for each source the hub sends ``$ConnectToMe <source>
  <proxy address>[S]`` and the source connects in, active or passive (P8 §9.1: no outbound
  connects to download). ``S`` exactly when the source's ``$MyINFO`` flag has 0x10; under
  ``p2p_tls = require`` a source without it can't be used.
- **Signals to a proxy.** ``$ConnectToMe`` from an NMDC user: the proxy connects out, only to the
  address the hub rewrote to that user's (P5 §1), never to a private, loopback, link-local or
  metadata address. ``$RevConnectToMe``: the hub answers ``$ConnectToMe`` with the proxy's address.
  Either way the handshake decides who downloads (P8 §3.6); a proxy that ends up uploading has
  nothing shared yet (F2) and serves an empty list (serve.py).
- **Search** (P5 §6.3). :meth:`Proxy.search` sends the client's search as the proxy's active
  ``$Search <proxy address> …``, to passive users too. ``$SR`` comes by UDP to the proxy's port
  (the TCP listener's number; :meth:`ProxyManager.udp_sr`), each to every proxy whose search in the
  last 30 s it answers by TTH or terms, or through the hub (:meth:`ProxyManager.sr`), under the
  hub's per-responder limits, and is kept for the client to read.
- **Caps** per account (Q4, P8 §8): ``dc_proxy_downloads`` files at once, ``dc_proxy_connects``
  connection requests a minute (more wait), ``dc_proxy_rate`` bytes a second downloaded.
- **Analytics** (D14): ``bytes_relay.proxy`` (``bytes.relay{mode=proxy}``), transfers, refusals
  and handshake failures, in the hub's counters.
"""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import json
import logging
import secrets
import socket
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field

from ..identity import signed_in
from ..nmdc.limits import Rate, Window, plain_ip
from ..participants import Participant, nick_safe
from . import download as D
from . import peer as P
from . import search as S
from . import tls as T
from .serve import serve_empty
from .wire import Stats

log = logging.getLogger("sublevels.dc")

IDLE = 90.0  # a proxy whose client hasn't called for this long is dropped (or away)
AWAY_MAX = 32  # proxies working for their downloads without their clients, at most
AWAY_DOWNLOADS = 4  # their downloads at once, hub-wide
RESTORE_GRACE = 120.0  # a restored proxy's first try waits for the NMDC users to reconnect
CHECK_EVERY = 60.0  # an away proxy's account is checked again this often
RESTORE_EVERY = 300.0  # accounts with downloads to do and no proxy: started when there's room
REBUILD = 300.0  # a shared index is rebuilt at least this often (FILES §2.4)
REFRESH_EVERY = 60.0  # an account may ask for a rebuild at most this often (FU4a)
WAIT = 60.0  # for a source to connect in after $ConnectToMe (P8 §2.2's expected connection)
TLS_FLAG = 0x10
# A proxy's search results (FU2c): kept per search, for its SEARCHES_KEPT latest searches, each
# until RESULTS_FOR seconds after its last result; at most RESULT_ROWS files (TTHs) a search, and
# ROW_SOURCES users a file. In memory only.
SEARCHES_KEPT = 4
RESULT_ROWS = 1000
ROW_SOURCES = 50
RESULTS_FOR = 600.0
# Its latest search's results pushed to its own account's connections (FU2c part 2, scope.py), at
# sublevels.files.<key>.search: what changed, at most every PUSH_EVERY seconds, in batches of at
# most PUSH_ROWS rows, PUSH_BATCHES a search (then ``full``, and the client polls the rest).
PUSH_EVERY = 0.25
PUSH_ROWS = 100
PUSH_BATCHES = 200
METADATA = (ipaddress.ip_network("169.254.0.0/16"), ipaddress.ip_network("100.100.100.200/32"),
            ipaddress.ip_network("fd00:ec2::254/128"))


def _running() -> bool:
    """Whether there is a running loop to spawn on (not in a test's synchronous world)."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def outbound_ok(ip: str, allow_private: bool = False) -> bool:
    """Whether a proxy may connect to IP: a global unicast address, never a private, loopback,
    link-local, multicast, reserved or cloud metadata one (#92). ALLOW_PRIVATE (tests and interop
    runs on one host) lets private and loopback through, never metadata."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped is not None:
        a = a.ipv4_mapped  # ::ffff:169.254.169.254 is still the metadata address
    if any(a in n for n in METADATA if n.version == a.version):
        return False
    if allow_private and (a.is_private or a.is_loopback):
        return True
    return a.is_global and not a.is_multicast


@dataclass
class Bucket:
    """A byte-rate cap: ``rate`` bytes a second (0: none), with a second's burst."""

    rate: int
    clock: object = time.monotonic
    tokens: float = 0.0
    at: float = field(default_factory=time.monotonic)

    async def take(self, n: int) -> None:
        if self.rate <= 0:
            return
        now = self.clock()
        self.tokens = min(float(self.rate), self.tokens + (now - self.at) * self.rate) - n
        self.at = now
        if self.tokens < 0:
            await asyncio.sleep(-self.tokens / self.rate)


class Found:
    """One search's results (FU2c): a row per file (TTH) with every user who has it, each stamped
    with the change (``seq``) that last touched it, so a client asks for what changed since its
    cursor (:meth:`since`). Also the results as they came (``raw``, directories too), bounded."""

    def __init__(self, sid: int, at: float):
        self.id, self.at, self.last = sid, at, at
        self.rows: dict[str, dict] = {}
        self.stamp: dict[str, int] = {}  # tth -> the seq of its last change
        self.seq = 0
        self.raw: list[S.Result] = []
        self.dropped = 0  # results past the caps

    def take(self, r: S.Result, now: float) -> bool:
        if len(self.raw) < RESULT_ROWS * 2:
            self.raw.append(r)
        if r.is_dir or not r.tth:
            return False
        row = self.rows.get(r.tth)
        if row is None:
            if len(self.rows) >= RESULT_ROWS:
                self.dropped += 1
                return False
            row = self.rows[r.tth] = {"tth": r.tth, "name": r.path.rsplit("/", 1)[-1],
                                      "path": r.path, "size": r.size, "sources": [], "free": 0}
        if any(x["nick"] == r.nick for x in row["sources"]):
            return False
        if len(row["sources"]) >= ROW_SOURCES:
            self.dropped += 1
            return False
        row["sources"].append({"nick": r.nick, "free": r.free, "total": r.total})
        row["free"] += r.free
        self.seq += 1
        self.stamp[r.tth] = self.seq
        self.last = now
        return True

    def since(self, since: int, limit: int) -> tuple[list[dict], int, bool]:
        """The rows changed after SINCE, the oldest change first, at most LIMIT: (rows, the cursor
        to ask with next, whether more are waiting)."""
        changed = sorted((s, t) for t, s in self.stamp.items() if s > since)
        page = changed[:limit]
        rows = [{**self.rows[t], "sources": [dict(x) for x in self.rows[t]["sources"]]}
                for _, t in page]
        more = len(changed) > limit
        return rows, (page[-1][0] if more else self.seq), more


class Proxy:
    """One account's DC proxy."""

    def __init__(self, manager: ProxyManager, account: str, pid: str, version: str = ""):
        self.manager, self.account, self.pid, self.version = manager, account, pid, version
        self.nick = nick_safe(account)
        self.user_id: int | None = None  # its TX.WTF user, for downloads into its storage
        self.away = False  # kept for its downloads without its client (FU2): shares nothing
        self.hold_until = 0.0  # restored: no download starts before this (the queue's clock)
        self.checked_at = manager.clock()  # its account last checked (away)
        self.served = 0  # when it last got a hub-wide away slot (ProxyManager.pump_away's turn)
        # its share (F2): roots (TX.WTF tags), the index built from them, and its upload slots
        self.roots: list = []
        self.index = None  # share.ShareIndex, once built
        self.share_gen = 0  # bumped when it stops sharing: the Shares handed out before go dead
        self.built_at = 0.0
        self.building: asyncio.Task | None = None
        from .upload import Slots
        self.up_slots = Slots(manager.hub.config.dc_proxy_slots, clock=manager.clock)
        self.reader = None  # upload.Reader, made with the first share
        hub = manager.hub
        self.last_seen = manager.clock()
        self.cid = base64.b32encode(secrets.token_bytes(24)).decode().rstrip("=")  # P8 §6.2
        self.wants: dict[str, asyncio.Future] = {}  # source nick -> its connection, once in
        self.connects = Window(hub.config.dc_proxy_connects, 60.0)
        self.downloading = asyncio.Semaphore(max(1, hub.config.dc_proxy_downloads))
        self.bucket = Bucket(hub.config.dc_proxy_rate)
        lim = hub.limits
        self.search_rate = Rate(lim.search_count, lim.search_window, lim.search_burst,
                                now=manager.clock())
        self.last_search = -1e9
        self.search_id = 0
        self.searches: deque[tuple[int, float, list[str], str]] = deque(maxlen=16)
        self.sr_sent: dict[tuple[int, str], int] = {}  # (search, responder) -> results kept
        self.found: OrderedDict[int, Found] = OrderedDict()  # search id -> its results (FU2c)
        # the search whose results are pushed (FU2c part 2): its id, cursor and batches so far,
        # whether it's full, and whether a push is scheduled
        self.pushed, self.push_seq, self.push_n = 0, 0, 0
        self.push_full = self.push_due = False
        self.tasks: set[asyncio.Task] = set()
        self.stats = Stats()
        from .browse import Browser
        self.browser = Browser(self)  # the users' lists it has got (FU3a)
        # FU4a: its share build's progress while it runs, its uploads, and when it last refreshed
        from .upload import Uploads
        self.uploads = Uploads(clock=manager.clock, on_change=self._uploads_changed)
        self.share_state: dict | None = None
        self.refreshed_at = -1e18
        self._up_pushed_at = -1e18
        self.files_pushed = False  # something of FU4a's written to the account's subtree
        from .queue import Queue
        self.queue = Queue(self, clock=manager.clock)
        self.config = P.Config(nick=self.nick, cert=manager.cert, key=manager.key,
                               p2p_tls=hub.config.p2p_tls, encoding=hub.config.codepage,
                               hub_ref=hub.listed_address() or "",
                               capture_dir=hub.config.capture_dir)

    @property
    def key(self) -> str:
        return self.nick.casefold()

    def participant(self) -> Participant:
        return Participant(self.nick, f"proxy:{self.account}", "sublevels", self.version,
                           proxy=True, slots=self.manager.hub.config.dc_proxy_slots,
                           share=self.index.size if self.index is not None else 0,
                           tls=self.manager.tls,
                           account="" if self.user_id is None else str(self.user_id))

    # -- sharing (F2) ------------------------------------------------------------------------------

    def set_roots(self, roots: list) -> None:
        """Share the files under ROOTS (share.Root; the user's explicit choice, FILES §2.4):
        the index is rebuilt now, and again every ``REBUILD`` seconds."""
        if self.manager.store is None or self.user_id is None:
            raise ValueError("sharing needs an account with storage on this hub")
        self.roots = list(roots)
        self.rebuild()

    def unshare(self) -> None:
        """Share nothing (its client went away, FU2; Joe, 2026-12-11: "no sharing while
        offline"): the roots stay kept with the account. Connections already open are refused
        from their next request on, the file list too (upload.Share.alive)."""
        if self.building is not None and not self.building.done():
            self.building.cancel()
        self.roots, self.index, self.built_at = [], None, 0.0
        self.share_gen += 1

    def rebuild(self) -> None:
        if self.building is not None and not self.building.done():
            return
        self.building = self.spawn(self._rebuild())

    async def _rebuild(self) -> None:
        from .share import ShareIndex, build
        try:
            idx = (await build(SharedFilesFor(self.manager), self.user_id, self.roots,
                               db=self.manager.hub.db, progress=self._share_progress,
                               now=self.manager.clock) if self.roots else ShareIndex())
        except Exception as e:  # noqa: BLE001 - the last index stays; tried again next time
            log.warning("dc share: %s's index not rebuilt: %s", self.nick, e)
            return
        finally:
            self.built_at = self.manager.clock()
            self.share_state = None
            self._push_share()
        self.index = idx
        log.info("dc share: %s shares %d files, %d bytes%s", self.nick, len(idx.entries),
                 idx.size, f" (left out: {idx.skipped})" if idx.skipped else "")
        self.manager.refresh()

    async def recheck(self, entry) -> bool:
        if self.manager.store is None or self.user_id is None:
            return False
        return await SharedFilesFor(self.manager).still_shared(
            self.user_id, entry.file_id, [r.tag for r in self.roots], entry.sha256)

    def upload_share(self):
        """What a peer downloading from this proxy is served (upload.Share), or None."""
        if self.index is None or self.manager.store is None:
            return None
        from .upload import Reader, Share
        if self.reader is None:
            self.reader = Reader(SharedFilesFor(self.manager))
        gen = self.share_gen
        return Share(self.index, recheck=self.recheck, reader=self.reader, slots=self.up_slots,
                     cid=self.cid, leaves=self._leaves, on_sent=self._on_sent,
                     alive=lambda: self.share_gen == gen, uploads=self.uploads)

    async def _leaves(self, entry):
        from .share import stored_leaves
        return await stored_leaves(self.manager.hub.db, self.user_id, entry)

    async def _on_sent(self, n: int) -> None:
        self.manager.hub.counters.add("bytes_relay.proxy_up", n)

    def spawn(self, coro) -> asyncio.Task:
        t = asyncio.get_running_loop().create_task(coro)
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)
        return t

    # -- downloads ---------------------------------------------------------------------------------

    async def download(self, root: bytes, size: int, path: str, sources: list[str],
                       *, max_sources: int = D.MAX_SOURCES, progress=None,
                       live: D.Live | None = None) -> D.Outcome:
        """One file by TTH into PATH, from the NMDC users SOURCES (nicks), at most
        ``dc_proxy_downloads`` at once for this account (more wait their turn). PROGRESS, when
        given, is called with each piece's length; LIVE is kept up to date (FU2b)."""

        async def on_data(n: int) -> None:
            if progress is not None:
                progress(n)
            await self._on_data(n)

        async with self.downloading:
            srcs = [Source(self, n) for n in dict.fromkeys(sources)]
            out = await D.download(root, size, path, srcs, max_sources=max_sources,
                                   on_data=on_data, live=live)
        c = self.manager.hub.counters
        c.add("proxy_transfers" if out.complete else "proxy_transfers_failed")
        for why in out.failed.values():
            c.add(f"proxy_source_failed.{why}")
        return out

    async def fetch(self, tth: str, size: int, name: str, sources: list[str],
                    folder: str = "/Downloads", progress=None, live=None) -> dict:
        """One file by TTH into the account's TX.WTF storage (storage.py): a dict with ``ok``.
        Raises StorageError when it can't start (no TX.WTF here, not a TX.WTF account, no room)."""
        from .storage import StorageError, fetch_into_txwtf
        m = self.manager
        if m.store is None:
            raise StorageError("this hub has no storage to download into")
        if self.user_id is None:
            raise StorageError("only accounts with storage on this hub can download")
        return await fetch_into_txwtf(self, m.store, self.user_id, tth=tth, size=size, name=name,
                                      sources=sources, partial_dir=m.partial_dir, folder=folder,
                                      progress=progress, live=live)

    async def _on_data(self, n: int) -> None:
        self.manager.hub.counters.add("bytes_relay.proxy", n)
        await self.bucket.take(n)

    # -- search ------------------------------------------------------------------------------------

    def search(self, terms: str = "", *, type_: str | int = "any", size: int = 0,
               max_size: bool = False, tth: str = "") -> int:
        """Send the client's search as the proxy's active ``$Search <proxy address> …`` (P4 §1,
        P5 §6.3): results come by UDP to the proxy's port, or through the hub. Returns its id,
        which its results carry. Raises ValueError for a bad query or too many searches."""
        q = S.query(terms, type_=type_, size=size, max_size=max_size, tth=tth)
        now = self.manager.clock()
        if not self.search_rate.allow(now):
            raise ValueError("searching too often")
        # ids from the hub's own counter, which starts at a random point each run: a client's
        # cursor for a search of an earlier proxy or run never names this one (FU2c)
        self.search_id = self.manager.next_search_id()
        self.last_search = now
        terms, want = S.terms_of(q)
        self.searches.append((self.search_id, now, terms, want))
        self.found[self.search_id] = Found(self.search_id, now)
        while len(self.found) > SEARCHES_KEPT:
            self.found.popitem(last=False)
        self.sr_sent = {k: v for k, v in self.sr_sent.items()
                        if any(k[0] == s[0] for s in self.searches)}
        self._push_start(self.search_id)
        self.manager.hub.proxy_search(self, q)
        return self.search_id

    def take(self, r: S.Result) -> int:
        """Keep R for each of this proxy's searches in the last 30 s that it answers, at most
        ``sr_per_target`` from one responder each (P4 §2's limits); returns how many kept it."""
        lim = self.manager.hub.limits
        now = self.manager.clock()
        kept = 0
        for sid, t, terms, tth in self.searches:
            if now - t > lim.sr_window or not S.answers(r, terms, tth):
                continue
            k = (sid, r.nick.casefold())
            if self.sr_sent.get(k, 0) >= lim.sr_per_target:
                continue
            f = self.found.get(sid)
            if f is None:
                continue
            self.sr_sent[k] = self.sr_sent.get(k, 0) + 1
            if f.take(r, now) and sid == self.pushed and not self.push_full:
                self._push_soon()
            kept += 1
        return kept

    def results_for(self, search_id: int) -> Found | None:
        """Search SEARCH_ID's results, while they are kept (FU2c): its SEARCHES_KEPT latest, each
        until RESULTS_FOR seconds after its last result. Only this proxy's own searches."""
        now = self.manager.clock()
        for sid in [k for k, f in self.found.items() if now - f.last > RESULTS_FOR]:
            del self.found[sid]
        return self.found.get(int(search_id or 0))

    def results_since(self, after: int = 0) -> list[S.Result]:
        """The results of this proxy's searches after AFTER, as they came (directories too)."""
        return [r for sid, f in self.found.items() if sid > after for r in f.raw]

    def results_of(self, search_id: int) -> list[S.Result]:
        f = self.found.get(int(search_id or 0))
        return list(f.raw) if f is not None else []

    # -- the pushed results (FU2c part 2) ----------------------------------------------------------

    @property
    def files_path(self) -> str:
        """Its account's subtree, which only that account's connections read (scope.py)."""
        from ..scope import files_path

        return files_path(f"txwtf:{self.user_id}" if self.user_id is not None else self.pid)

    def push_path(self) -> str:
        """Where its latest search's results are pushed, or "" when the relay doesn't scope reads
        (no authenticate hook: every connection would read them), and the client polls."""
        hub = self.manager.hub
        if not getattr(hub, "read_scoped", False) or hub.tree is None:
            return ""
        return f"{self.files_path}.search"

    def _push_start(self, sid: int) -> None:
        """Search SID is the one pushed now: its subtree replaces the last search's (the rows
        come in numbered batches, ``batch.<n>``, as they change), and once its window is over it
        is ``done``."""
        base = self.push_path()
        if not base:
            return
        self.pushed, self.push_seq, self.push_n, self.push_full = sid, 0, 0, False
        self.manager.hub.tree.set_tree(base, {"id": str(sid), "n": "0", "done": "", "full": ""})
        lim = self.manager.hub.limits
        self.manager.hub.call_later(lim.sr_window + PUSH_EVERY, lambda: self._push_done(sid))

    def _push_soon(self) -> None:
        if not self.push_due:
            self.push_due = True
            self.manager.hub.call_later(PUSH_EVERY, self._push_now)

    def _push_now(self) -> None:
        """Write what changed since the last batch: each batch a JSON ``{seq, rows}``, the rows
        whole (upserts by TTH), ``seq`` the cursor after them (sublevels.files.results's), and
        ``n`` the batches so far, written after them."""
        self.push_due = False
        f = self.found.get(self.pushed)
        base = self.push_path()
        if f is None or not base or self.manager.proxies.get(self.key) is not self:
            return
        tree = self.manager.hub.tree
        for _ in range(4):
            if f.seq <= self.push_seq:
                return
            if self.push_n >= PUSH_BATCHES:  # the client asks for the rest
                self.push_full = True
                tree.set_tree(f"{base}.full", "1")
                return
            rows, cursor, more = f.since(self.push_seq, PUSH_ROWS)
            self.push_n += 1
            tree.set_tree(f"{base}.batch.{self.push_n}",
                          json.dumps({"seq": cursor, "rows": rows}, separators=(",", ":")))
            tree.set_tree(f"{base}.n", str(self.push_n))
            self.push_seq = cursor
        if f.seq > self.push_seq:
            self._push_soon()

    def _push_done(self, sid: int) -> None:
        if sid != self.pushed or not self.push_path():
            return
        self._push_now()
        if sid == self.pushed and self.manager.proxies.get(self.key) is self:
            self.manager.hub.tree.set_tree(f"{self.push_path()}.done", "1")

    # -- FU4a: its share's state and its uploads, in its account's subtree ------------------------

    def share_push(self) -> str:
        """Where its share's state is pushed (``<key>.share``), or "" where the relay doesn't
        scope reads."""
        hub = self.manager.hub
        if not getattr(hub, "read_scoped", False) or hub.tree is None:
            return ""
        return f"{self.files_path}.share"

    def uploads_push(self) -> str:
        return f"{self.files_path}.uploads" if self.share_push() else ""

    def _share_progress(self, state: dict) -> None:
        """share.build's progress (at most once a second): kept for files.share and pushed to the
        account's own subtree alone. Its paths are the account's: never logged."""
        self.share_state = state
        self._push_share()

    def _push_share(self) -> None:
        path = self.share_push()
        if not path or self.manager.proxies.get(self.key) is not self:
            return
        st = self.share_state
        idx = self.index
        tree = {"state": "indexing" if st is not None else "ready",
                "at": str(round(self.manager.clock(), 3))}
        if st is not None:
            tree.update(total=str(st["total"]), done=str(st["done"]),
                        hashed=str(st["hashed"]), root=st["root"], current=st["current"])
        else:
            tree.update(files=str(len(idx.entries) if idx else 0), size=str(idx.size if idx else 0))
        self.files_pushed = True
        self.manager.hub.tree.set_tree(path, tree)

    def _uploads_changed(self, final: bool) -> None:
        """Its uploads moved: pushed at most once a second, and at once when one begins or ends."""
        path = self.uploads_push()
        if not path or self.manager.proxies.get(self.key) is not self:
            return
        now = self.manager.clock()
        if not final and now - self._up_pushed_at < 1.0:
            return
        self._up_pushed_at = now
        self.files_pushed = True
        self.manager.hub.tree.set_tree(path, {"at": str(round(now, 3)),
                                              "json": json.dumps(self.uploads.view(self.up_slots),
                                                                 separators=(",", ":"))})

    def refresh_share(self) -> str:
        """Its share built again now (FU4a): "" when started, else why not, in a line. One build
        at a time (a refresh during one is refused, not queued), and at most one a minute."""
        if self.building is not None and not self.building.done():
            return "your share is being built now: it'll be ready shortly"
        now = self.manager.clock()
        if now - self.refreshed_at < REFRESH_EVERY:
            return "you refreshed your share less than a minute ago: wait a little"
        if not self.roots:
            return "you share nothing yet"
        self.refreshed_at = now
        self.rebuild()
        return ""

    def push_clear(self) -> None:
        """Gone: its account's connections read no results or lists of it any more."""
        if (self.pushed or self.browser.pushed or self.files_pushed) and self.push_path():
            self.manager.hub.tree.set_tree(self.files_path, {})
        self.pushed = 0
        self.browser.pushed = False
        self.files_pushed = False


class Source:
    """A download source: an NMDC user, asked through the hub to connect in."""

    def __init__(self, proxy: Proxy, nick: str):
        self.proxy, self.nick = proxy, nick

    async def open(self) -> P.Peer:
        return await self.proxy.manager.connect_source(self.proxy, self.nick)


class ProxyManager:
    """Every account's DC proxy, and their one listener (see the module)."""

    def __init__(self, hub, *, cert: str, key: str, clock=time.monotonic):
        self.hub, self.cert, self.key, self.clock = hub, cert, key, clock
        self.proxies: dict[str, Proxy] = {}  # nick key -> proxy
        self.by_pid: dict[str, Proxy] = {}
        self.expected = P.Expected(clock=clock)
        self.stats = Stats()
        self.listener: P.Listener | None = None
        self.address = ""  # ip:port, as $ConnectToMe gives it: the IPv4 one when there is one
        self.address6 = ""  # [ip]:port, given to users on IPv6, when the listener takes IPv6
        self.port = 0
        self.tls = bool(cert)
        self._sweeper: asyncio.Task | None = None
        self._udp = None  # $SR by UDP over IPv4
        self._udp6 = None  # and over IPv6
        self.store = None  # storage.TxwtfStore: the embedded TX.WTF's, when there is one
        self.partial_dir = ""  # where partial downloads are written (the state directory)
        from .keep import Kept
        self.kept = Kept(getattr(hub, "db", None))  # each account's queue and settings (FU2)
        # (user id, TTH) -> the attempt at it under way: one at a time, across pauses, removes and
        # proxies (queue.py; #202 review, B1)
        self.attempts: dict[tuple, asyncio.Task] = {}
        self._search_ids = secrets.randbelow(1 << 30)  # FU2c: never the same ids across runs
        D.configure_hashing(int(getattr(hub.config, "dc_proxy_hash_threads", 0) or 0))
        self.away_max, self.away_downloads = AWAY_MAX, AWAY_DOWNLOADS
        self._restored_at = -1e9
        self._turn = 0  # pump_away's counter: who was served least recently
        self._tending: asyncio.Task | None = None
        self._swept = False

    # -- running -----------------------------------------------------------------------------------

    async def start(self) -> None:
        c = self.hub.config
        if c.dc_proxy_listen == "off":
            log.info("dc proxy: no listener (dc_proxy_listen off)")
            return
        from ..nmdc.listener import split_listen
        host, port = split_listen(c.dc_proxy_listen)
        cfg = P.Config(nick="", cert=self.cert, key=self.key, p2p_tls=c.p2p_tls,
                       encoding=c.codepage, capture_dir=c.capture_dir)
        self.listener = P.Listener(cfg, self.expected, self._inbound, p2p_tls=c.p2p_tls,
                                   check_address=c.dc_proxy_check_address, stats=self.stats)
        self.port = await self.listener.start(host, port)
        families = self.listener.families
        v4, v6 = self._public_addresses(families)
        self.address, self.address6 = v4 or v6, v6
        # $SR for the proxies' searches, by UDP on the same port number (P5 §6.3), one socket for
        # each family the listener takes, so a result reaches an IPv6 searcher too
        if 4 in families:
            self._udp = await self._udp_endpoint(socket.AF_INET,
                                                 host if ":" not in host else "0.0.0.0")
        if 6 in families:
            self._udp6 = await self._udp_endpoint(socket.AF_INET6, host if ":" in host else "::")
        self._sweeper = asyncio.get_running_loop().create_task(self._sweep_loop())
        # what the hub keeps, read now; the restore runs beside the service, never before it
        # (#200 re-review, S-2)
        if await self.kept.load():
            self._sweep_partials()
        self._spawn_tend()
        if not self.address:
            log.warning("dc proxy: no public address (dc_proxy_address, or public_address's "
                        "host): NMDC users can't be asked to connect, so no proxies")
        else:
            log.info("dc proxy: listening on %s:%d, given to NMDC users as %s (%s)", host,
                     self.port, " and ".join(a for a in (v4, v6) if a),
                     "TLS required" if c.p2p_tls == "require" else "TLS preferred")

    async def _udp_endpoint(self, family: int, host: str):
        """A UDP endpoint for FAMILY on HOST and the listener's port, or None (logged)."""
        sock = socket.socket(family, socket.SOCK_DGRAM)
        try:
            if family == socket.AF_INET6:  # the IPv4 socket has the port number on IPv4
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            sock.bind((host, self.port))
            sock.setblocking(False)
            transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
                lambda: _Udp(self), sock=sock)
            return transport
        except OSError as e:
            sock.close()
            log.warning("dc proxy: no UDP on %s port %d (%s): search results come through the "
                        "hub only", host, self.port, e)
            return None

    def _public_addresses(self, families=frozenset({4})) -> tuple[str, str]:
        """The ip:port NMDC users are told to connect to, for IPv4 and for IPv6 ("" for none).
        ``dc_proxy_address`` is one address or a comma-separated pair (``a.b.c.d:412,
        [v6]:412``); an address there without a port (``a.b.c.d``, a bare ``2001:db8::5``) takes
        the listener's. Without it, public_address's host, resolved for each family in FAMILIES
        (the ones the listener takes)."""
        c = self.hub.config
        v4 = v6 = ""
        if c.dc_proxy_address:
            for part in (p.strip() for p in c.dc_proxy_address.split(",")):
                try:  # a bare address: no port, and an IPv6 one with no brackets
                    bare = ipaddress.ip_address(part)
                except ValueError:
                    bare = None
                if bare is not None and bare.version == 6:
                    v6 = v6 or f"[{bare}]:{self.port}"
                elif bare is not None:
                    v4 = v4 or f"{bare}:{self.port}"
                elif part.startswith("["):
                    v6 = v6 or part
                elif part:
                    v4 = v4 or part
            return v4, v6
        pub = c.public_address.strip()
        if not pub:
            return "", ""
        host = pub.split("://", 1)[-1].rsplit(":", 1)[0].strip("[]") if ":" in pub.split(
            "://", 1)[-1] else pub.split("://", 1)[-1]
        try:
            ips = [str(ipaddress.ip_address(host))]
        except ValueError:
            ips = []
            for family, n in ((socket.AF_INET, 4), (socket.AF_INET6, 6)):
                if n not in families:
                    continue
                try:
                    ips.append(socket.getaddrinfo(host, None, family)[0][4][0])
                except OSError:
                    pass
        for ip in ips:
            if ":" in ip:
                v6 = v6 or f"[{ip}]:{self.port}"
            else:
                v4 = v4 or f"{ip}:{self.port}"
        return v4, v6

    def address_for(self, ip: str) -> str:
        """The proxy address to give the NMDC user at IP: the IPv6 one to a user on IPv6 when
        there is one, else the IPv4 one."""
        if ":" in ip and self.address6:
            return self.address6
        return self.address

    @property
    def on(self) -> bool:
        return bool(self.hub.config.dc_proxy and self.listener is not None and self.address)

    async def close(self) -> None:
        if self._sweeper is not None:
            self._sweeper.cancel()
        for udp in (self._udp, self._udp6):
            if udp is not None:
                udp.close()
        for p in list(self.proxies.values()):
            self.drop(p, "the hub is stopping", refresh=False)
        if self.listener is not None:
            await self.listener.close()
        if self.store is not None:
            await self.store.close()

    async def _sweep_loop(self, every: float = 10.0) -> None:
        while True:
            await asyncio.sleep(every)
            try:
                self.sweep()
                self._spawn_tend()
            except Exception:  # noqa: BLE001 - logged; the next sweep tries again
                log.exception("dc proxy: sweep failed")

    def _sweep_partials(self) -> None:
        """Once what the hub keeps is read: the partial files no kept download owns go (FU2b),
        once a run."""
        if self._swept or not self.partial_dir or not self.kept.ok:
            return
        from .storage import sweep_partials
        sweep_partials(self.partial_dir, self.kept.partials())
        self._swept = True

    def next_search_id(self) -> int:
        """A search id, hub-wide and from a random start each run (FU2c)."""
        self._search_ids += 1
        return self._search_ids

    def _spawn_tend(self) -> None:
        """:meth:`tend` as a task, one at a time: a slow TX.WTF never holds up the sweep."""
        if self._tending is not None and not self._tending.done():
            return
        try:
            self._tending = asyncio.get_running_loop().create_task(self.tend())
        except RuntimeError:  # no loop (a test's world): the next sweep does it
            pass

    async def tend(self) -> None:
        """The kept side: read it again after a failed read (then each open proxy takes its rows
        back), and every ``RESTORE_EVERY`` start the proxies of accounts with downloads to do,
        while there's room."""
        try:
            if not self.kept.ok:
                if not await self.kept.load():
                    return
                self._sweep_partials()
                for p in list(self.proxies.values()):  # opened during the outage (S-3)
                    self._take_kept(p, client=False)
                    if not p.away:
                        self._load_history(p)
                self._restored_at = -1e9
            if self.clock() - self._restored_at >= RESTORE_EVERY:
                self._restored_at = self.clock()
                self._expire_kept()
                await self.restore()
        except Exception:  # noqa: BLE001 - logged; the next sweep tries again
            log.exception("dc proxy: tending the kept queues failed")

    def settings_changed(self) -> None:
        """An operator changed a dc_proxy setting: the caps for new requests and downloads, the
        slots NMDC users see, and the switch (off drops every proxy; on brings back those with
        downloads still to do)."""
        c = self.hub.config
        for p in self.proxies.values():
            p.bucket.rate = c.dc_proxy_rate
            p.up_slots.slots = c.dc_proxy_slots
            p.connects.count = c.dc_proxy_connects
            p.downloading = asyncio.Semaphore(max(1, c.dc_proxy_downloads))
        self.sweep()
        if self.on:  # switched back on: the downloads still to do go on
            self._restored_at = -1e9
            self._spawn_tend()
        self.refresh()

    # -- proxies -----------------------------------------------------------------------------------

    def open(self, principal: dict) -> tuple[Proxy | None, str]:
        """The caller's proxy, made on first use: (proxy, "") or (None, why not). A proxy is one
        account's: a principal of another TX.WTF user never gets it (#200 review, B1)."""
        from .storage import txwtf_user

        pid = str((principal or {}).get("id") or "")
        if not signed_in(pid):
            return None, "only signed-in accounts have a DC proxy: sign in first"
        if not self.on:
            return None, "this hub's DC proxy is off"
        uid = txwtf_user(principal)
        p = self.by_pid.get(pid)
        if p is None:
            account = str(principal.get("name") or "")
            if not account:
                return None, "no account name"
            k = nick_safe(account).casefold()
            p = self.proxies.get(k)
            if p is not None and not self._same_account(p, pid, uid):
                return None, (f"another account's proxy is listed as {p.nick} on this hub now: "
                              "try again once it is gone")
            if p is None:
                p = Proxy(self, account, pid)
                p.user_id = uid  # before refresh: its row's account (DM1)
                self.proxies[p.key] = p
                log.info("dc proxy: %s's proxy started", p.nick)
                self.hub.counters.add("proxies_started")
                self._take_kept(p, client=True)
                self.refresh()
            self.by_pid[pid] = p
        if self.hub.users.get(self._nick_key(p.nick)) is not None:
            p.last_seen = self.clock()  # its client is here, but its share isn't taken back
            return None, (f"{p.nick} is online over NMDC: NMDC users reach that connection, "
                          "not this proxy")
        self._client_here(p)
        return p, ""

    @staticmethod
    def _same_account(p: Proxy, pid: str, uid: int | None) -> bool:
        """Whether principal PID (TX.WTF user UID, or None) is P's account."""
        if uid is not None or p.user_id is not None:
            return uid == p.user_id
        return pid == p.pid  # a hub account (no TX.WTF): by its principal

    def _client_here(self, p: Proxy) -> None:
        """P's client called: it isn't away any more, and its share comes back (FU2)."""
        p.last_seen = self.clock()
        if p.away:
            p.away, p.hold_until = False, 0.0
            log.info("dc proxy: %s's client is back", p.nick)
            self._share_kept(p)
            self._load_history(p)

    def away_running(self) -> int:
        """Downloads running for proxies without their clients, hub-wide (``AWAY_DOWNLOADS``)."""
        return sum(p.queue.running() for p in self.proxies.values() if p.away)

    def pump_away(self) -> int:
        """Hand out the hub-wide slots of proxies without their clients (``AWAY_DOWNLOADS``), one
        at a time, each to the away proxy served least recently that has a download due, within
        its own ``dc_proxy_downloads`` (#200 re-review, S-1); returns how many started."""
        now = self.clock()
        limit = max(1, self.hub.config.dc_proxy_downloads)
        away = [p for p in self.proxies.values() if p.away]
        for p in away:
            p.queue.expire()  # the age first, whether or not a slot is free
        started = 0
        while self.away_running() < self.away_downloads:
            for p in sorted(away, key=lambda p: p.served):
                if now < p.hold_until or p.queue.running() >= limit:
                    continue
                it = p.queue.due(now)
                if it is not None:
                    self._turn += 1
                    p.served = self._turn
                    p.queue.start(it)
                    started += 1
                    break
            else:
                break  # nobody has a download due
        return started

    def _away_count(self) -> int:
        return sum(1 for p in self.proxies.values() if p.away)

    async def restore(self) -> int:
        """The proxy of each account with a download still to do (CLIENT_FILES Q1), at startup,
        when the switch is turned back on and every ``RESTORE_EVERY`` while there is room: each
        account checked first (:meth:`account_problem`), started away, its first try after
        ``RESTORE_GRACE``. An account that fails the check has its downloads failed, paused ones
        too, and their partial files go; one whose downloads are all paused gets no proxy but is
        checked too (#202 review, B2). Returns how many started. Its client, when it comes, takes
        the same proxy."""
        if not self.on or self.store is None or not self.kept.ok:
            return 0
        for uid, username in self.kept.paused_only().items():
            if any(p.user_id == uid for p in self.proxies.values()):
                continue  # its proxy checks it
            try:
                why = await self.account_problem(uid, username)
            except Exception as e:  # noqa: BLE001 - TX.WTF can't be asked now: a later round
                log.info("dc proxy: TX.WTF can't be asked about user %s (%s): the restore "
                         "waits for the next round", uid, e)
                return 0
            if why:
                self._fail_kept(uid, username, why)
        n = 0
        for uid, username in self.kept.pending().items():
            if self._away_count() >= self.away_max:
                break
            nick = nick_safe(username) if username else ""
            if not nick or any(p.user_id == uid for p in self.proxies.values()):
                continue
            if nick.casefold() in self.proxies or self.hub.users.get(self._nick_key(nick)):
                continue  # its nick is taken now (another proxy, an NMDC user): a later round
            try:
                why = await self.account_problem(uid, username)
            except Exception as e:  # noqa: BLE001 - TX.WTF can't be asked now: a later round
                log.info("dc proxy: TX.WTF can't be asked about user %s (%s): the restore "
                         "waits for the next round", uid, e)
                break  # not each account in turn while it doesn't answer (S-2)
            if why:
                self._fail_kept(uid, username, why)
                continue
            if not self.on or nick.casefold() in self.proxies:
                continue  # changed while TX.WTF was asked
            p = Proxy(self, username, f"txwtf:{uid}")
            p.user_id, p.away = uid, True
            p.hold_until = p.checked_at = self.clock()
            p.hold_until += RESTORE_GRACE
            self.proxies[p.key] = p
            self.by_pid[p.pid] = p
            self._take_kept(p, client=False)
            log.info("dc proxy: %s's proxy started again for its downloads", p.nick)
            n += 1
        if n:
            self.hub.counters.add("proxies_restored", n)
            self.refresh()
        return n

    def _expire_kept(self) -> None:
        """The kept downloads past their age, of accounts with no proxy (a paused-only one gets
        none): they fail, and their partial files go (#202 re-review, S-1)."""
        from .storage import discard_partial
        live = {p.user_id for p in self.proxies.values() if p.user_id is not None}
        gone = self.kept.expire(live)
        for uid, tth in gone:
            discard_partial(self.partial_dir, uid, tth)
        if gone:
            log.info("dc proxy: %d kept downloads expired", len(gone))

    def _fail_kept(self, uid: int, username: str, why: str) -> None:
        """Fail the kept downloads of an account with no proxy, paused ones too; their partial
        files go."""
        from .storage import discard_partial
        tths = self.kept.fail_pending(uid, why)
        for tth in tths:
            discard_partial(self.partial_dir, uid, tth)
        log.info("dc proxy: %s's %d downloads failed: %s", username, len(tths), why)

    async def account_problem(self, user_id: int, username: str) -> str:
        """Why the proxy of TX.WTF user USER_ID, listed as USERNAME, may not work without its
        client, or "" (#200 review, B2): the user is gone, disabled or renamed, or the nick is
        banned here. TX.WTF's errors are raised (asked again later)."""
        if self.store is None:
            return "this hub has no storage"
        acct = await self.store.account(user_id)
        if acct is None:
            return "its account is gone"
        if not acct["enabled"]:
            return "its account is disabled"
        if acct["username"] != username:
            return "its account was renamed: queue it again"
        if self.hub.bans.at_nick(nick_safe(username), True) is not None:
            return "its nick is banned on this hub"
        return ""

    def _check_away(self, p: Proxy) -> None:
        """Check an away proxy's account again; on a failure, fail its downloads and drop it."""
        p.checked_at = self.clock()

        async def go():
            try:
                why = await self.account_problem(p.user_id, p.account)
            except Exception as e:  # noqa: BLE001 - asked again next time
                log.info("dc proxy: %s not checked (%s)", p.nick, e)
                return
            if why and self.proxies.get(p.key) is p and p.away:
                n = p.queue.fail_all(why)
                log.info("dc proxy: %s's %d downloads failed: %s", p.nick, n, why)
                self.drop(p, why)
        if _running():
            p.spawn(go())

    def _take_kept(self, p: Proxy, client: bool) -> None:
        """What the hub keeps of P's account: its queue (which starts at once, or after the grace
        of a restored proxy) and, while its client is here, its share and its history."""
        if p.user_id is None:
            return
        rows = self.kept.queues.get(p.user_id, [])
        if rows:
            p.queue.restore(rows)
        p.queue.next_id = max(p.queue.next_id, self.kept.next_ids.get(p.user_id, 1))
        if client:
            self._share_kept(p)
            self._load_history(p)
        try:
            p.queue.pump()
        except RuntimeError:  # no running loop (a test's world): the sweep pumps it
            pass

    def _share_kept(self, p: Proxy) -> None:
        """The account's kept share roots, shared again (its client is here: FU2, #200 S1)."""
        roots = (self.kept.settings.get(p.user_id) or {}).get("share_roots") or []
        if not roots or p.roots or self.store is None or p.user_id is None:
            return
        from .share import Root
        try:
            p.set_roots([Root.parse(r) for r in roots])
        except (ValueError, RuntimeError) as e:  # RuntimeError: no loop to index on (a test)
            log.info("dc proxy: %s's kept share roots not taken (%s)", p.nick, e)

    def _load_history(self, p: Proxy) -> None:
        """The account's finished and failed downloads, read for its client (keep.py)."""
        if p.user_id is None or self.kept.db is None:
            return

        async def go():
            new = await self.kept.load_history(p.user_id)
            if new and self.proxies.get(p.key) is p:
                p.queue.restore(new)
        if _running():
            p.spawn(go())

    def touch(self, principal: dict) -> None:
        p = self.by_pid.get(str((principal or {}).get("id") or ""))
        if p is not None:
            self._client_here(p)

    def sweep(self) -> None:
        """Drop proxies idle past IDLE with nothing to do, and all of them while the switch is
        off; an idle one with downloads to do goes away (FU2), as far as ``AWAY_MAX`` allows."""
        now = self.clock()
        for p in list(self.proxies.values()):
            if not self.on:
                self.drop(p, "the DC proxy was switched off")
                continue
            p.browser.expire()  # lists unused past LIST_IDLE, failures past their hold (FU3a)
            idle = now - p.last_seen > IDLE
            if idle and not p.queue.busy():
                self.drop(p, "its client is gone")
                continue
            if idle and not p.away:
                if self._away_count() >= self.away_max:
                    self.drop(p, "its client is gone, and too many proxies work without theirs: "
                                 "its downloads go on once there is room (checked every "
                                 f"{RESTORE_EVERY / 60:.0f} minutes) or its client is back")
                    continue
                p.away, p.checked_at = True, now
                log.info("dc proxy: %s works on without its client (its downloads)", p.nick)
                if p.roots or p.index is not None:
                    p.unshare()
                    self.refresh()
            if p.away and now - p.checked_at >= CHECK_EVERY:
                self._check_away(p)
            p.queue.pump()  # downloads whose retry (or grace) is due
            if p.roots and now - p.built_at > REBUILD:
                p.rebuild()  # files added or removed in TX.WTF meanwhile

    def drop(self, p: Proxy, why: str, refresh: bool = True) -> None:
        if self.proxies.get(p.key) is not p:
            return
        del self.proxies[p.key]
        for pid in [k for k, v in self.by_pid.items() if v is p]:
            del self.by_pid[pid]
        self.expected.drop(p)
        for fut in p.wants.values():
            if not fut.done():
                fut.set_exception(P.PeerError("the proxy is gone"))
        p.queue.cancel_all()
        for t in list(p.tasks):
            t.cancel()
        p.unshare()  # its open upload connections serve nothing more
        p.push_clear()
        if p.user_id is not None:
            self.kept.evict(p.user_id)
        log.info("dc proxy: %s's proxy stopped (%s)", p.nick, why)
        if refresh:
            self.refresh()

    def make_list_room(self, entries: int, browser) -> None:
        """Room for a list of ENTRIES among every account's (dc_proxy_list_entries together): the
        least recently used lists go, whoever's, until it fits (FU3a)."""
        cap = self.hub.config.dc_proxy_list_entries
        total = sum(p.browser.entries() for p in self.proxies.values())
        while total + entries > cap:
            kept = [(k.used, b, key, k) for b in (p.browser for p in self.proxies.values())
                    for key, k in b.lists.items() if k.state == "ready"]
            if not kept:
                return
            _, b, key, k = min(kept, key=lambda x: x[0])
            del b.lists[key]
            total -= k.entries

    def refresh(self) -> None:
        self.hub.refresh_participants()

    def participants(self) -> list[Participant]:
        return [p.participant() for p in self.proxies.values()] if self.on else []

    def get(self, nick: str) -> Proxy | None:
        return self.proxies.get(nick.casefold())

    @staticmethod
    def _nick_key(nick: str) -> str:
        from ..nmdc.hub import nick_key
        return nick_key(nick)

    # -- connecting to a source --------------------------------------------------------------------

    async def _room(self, p: Proxy, deadline: float) -> None:
        """Wait for room in the account's connection requests a minute (P8 §8: queued)."""
        while not p.connects.allow(self.clock()):
            if self.clock() >= deadline:
                raise P.PeerError("too many connection requests a minute")
            await asyncio.sleep(1.0)

    def account_source(self, p: Proxy, nick: str) -> str | None:
        """Why NICK can't be one of P's download sources because it is a sublevels account's DC
        proxy, not an NMDC user (peer.ACCOUNT_SOURCE; P's own: peer.OWN_SOURCE), or None. An NMDC
        user online under the nick is that user, as in the lists."""
        if self.hub.users.get(self._nick_key(nick)) is not None:
            return None
        q = self.get(nick)
        if q is None:
            return None
        return P.OWN_SOURCE if q is p else P.ACCOUNT_SOURCE

    async def connect_source(self, p: Proxy, nick: str) -> P.Peer:
        """Ask the NMDC user NICK, through the hub, to connect in to P; the handshaken
        connection, once it does (P8 §2.1-2.2). A sublevels account's proxy is no source
        (P.AccountSource, :meth:`account_source`)."""
        u = self.hub.users.get(self._nick_key(nick))
        if u is None:
            why = self.account_source(p, nick)
            if why is not None:
                raise P.AccountSource(why)
            raise P.PeerError(f"{nick} isn't online")
        nick = u.nick
        flag = u.info.flag if u.info is not None else 0
        secure = bool(flag & TLS_FLAG)
        if not secure and self.hub.config.p2p_tls == "require":
            p.stats.add("source_no_tls")
            raise P.PeerError(f"{nick} has no TLS, and this hub's proxy requires it")
        deadline = self.clock() + WAIT
        await self._room(p, deadline)
        check = self.hub.config.dc_proxy_check_address
        while not self.expected.add(nick, p, address=u.ip if check else None):
            if self.clock() >= deadline:  # another proxy waits on this nick (P5 §6.4)
                raise P.PeerError(f"another proxy is waiting for {nick}")
            await asyncio.sleep(0.5)
        fut = asyncio.get_running_loop().create_future()
        p.wants[nick] = fut
        try:
            self.hub.counters.add("proxy_ctm")
            self.hub.send(u, f"$ConnectToMe {nick} {self.address_for(u.ip)}"
                             f"{'S' if secure else ''}|")
            return await asyncio.wait_for(fut, WAIT)
        except TimeoutError:
            p.stats.add("source_timeout")
            raise P.PeerError(f"connecting: {nick} didn't connect within {WAIT:.0f} s") from None
        finally:
            if p.wants.get(nick) is fut:
                del p.wants[nick]
            e = self.expected.pending(nick)
            if e is not None and e.owner is p:
                self.expected.take(nick)

    async def _inbound(self, inb: P.Inbound) -> None:
        """A connection the listener matched to a proxy's request."""
        p: Proxy = inb.expect.owner
        if self.proxies.get(p.key) is not p:
            await inb.stream.close()
            return
        fut = p.wants.get(inb.expect.nick)
        await self._handshaken(p, inb.expect.nick, fut, P.handshake(
            inb.stream, p.config, side="accepting", want_download=fut is not None,
            peer_nick=inb.expect.nick))

    async def _handshaken(self, p: Proxy, nick: str, fut, handshake) -> None:
        try:
            peer = await handshake
        except P.PeerError as e:
            self.hub.counters.add("proxy_handshake_failed")
            if fut is not None and not fut.done():
                fut.set_exception(e)
            return
        if peer.role == "download" and fut is not None and not fut.done():
            fut.set_result(peer)
            return
        # the peer downloads from us: the share, or an empty one before the user picks roots
        self.hub.counters.add("proxy_uploads")
        share = p.upload_share()
        if share is None:
            await serve_empty(peer, p.cid)
            return
        from .upload import serve
        await serve(peer, share)

    # -- signals from NMDC users (the hub calls these) ---------------------------------------------

    def ctm(self, s, p: Proxy, ip: str, port: int, secure: bool) -> None:
        """``$ConnectToMe <proxy> <ip>:<port>[S]`` from the NMDC user S, its address already the
        one the hub sees for S: connect out, only to a public address."""
        c = self.hub.config
        if not outbound_ok(ip, c.dc_proxy_allow_private):
            self.hub.counters.drop("proxy_ctm_address")
            return
        if not secure and c.p2p_tls == "require":
            self.hub.counters.drop("proxy_ctm_plain")
            return
        if not p.connects.allow(self.clock()):
            self.hub.counters.drop("proxy_ctm_rate")
            return
        fut = p.wants.get(s.nick)
        self.hub.counters.add("proxy_ctm_in")
        p.spawn(self._handshaken(p, s.nick, fut, P.connect(
            ip, port, secure, p.config, want_download=fut is not None,
            is_online=lambda n, k=self._nick_key(s.nick): self._nick_key(n) == k)))

    def rctm(self, s, p: Proxy) -> None:
        """``$RevConnectToMe <s> <proxy>`` from the passive NMDC user S: the hub answers with the
        proxy's address, and S connects in (P5 §6.2)."""
        c = self.hub.config
        secure = bool(((s.info.flag if s.info is not None else 0) & TLS_FLAG))
        if not secure and c.p2p_tls == "require":
            self.hub.counters.drop("proxy_rctm_plain")
            return
        if not p.connects.allow(self.clock()):
            self.hub.counters.drop("proxy_rctm_rate")
            return
        if not self.expected.add(s.nick, p, address=s.ip if c.dc_proxy_check_address else None):
            self.hub.counters.drop("proxy_rctm_busy")
            return
        self.hub.counters.add("proxy_rctm_in")
        self.hub.send(s, f"$ConnectToMe {s.nick} {self.address_for(s.ip)}"
                         f"{'S' if secure else ''}|")

    def sr(self, p: Proxy, s, text: str) -> bool:
        """A search result for P from the NMDC user S through the hub (the target removed).
        False when it is dropped (unreadable, late, unasked for, or over the limit)."""
        r = S.parse_sr(text)
        if r is None or r.nick != s.nick:
            self.hub.counters.drop("proxy_sr_bad")
            return False
        if not p.take(r):
            self.hub.counters.drop("sr_late")
            return False
        self.hub.counters.add("sr")
        return True

    def search_in(self, query: str, *, reply_to=None, address: tuple[str, int] | None = None,
                  searcher_proxy=None) -> int:
        """Answer a search from each proxy's share (P8 §7, F2): to REPLY_TO (an NMDC session, a
        passive search: through the hub, at most 5 each) or by UDP to ADDRESS (an active one,
        the searcher's address as the hub sees it: at most 10 each, one $SR a datagram). A proxy
        never answers its own search (SEARCHER_PROXY). Returns the results sent."""
        hub = self.hub
        hub_addr = hub.listed_address() or ""
        sent = 0
        for p in self.proxies.values():
            if p is searcher_proxy or p.index is None or not p.index.entries:
                continue
            if hub.users.get(self._nick_key(p.nick)) is not None:
                # an NMDC user holds the nick, so the proxy isn't listed: a result under that nick
                # would send the searcher's $ConnectToMe to that user, whatever the answer's path
                continue
            limit = 5 if reply_to is not None else 10
            free, total = p.up_slots.free, p.up_slots.slots
            for path, size, tth in p.index.search(query, limit):
                shown = path.replace("/", "\\")
                if size is None:
                    body = f"{shown} {free}/{total}\x05TTH:{S.ZERO_TTH}"
                else:
                    body = f"{shown}\x05{size} {free}/{total}\x05TTH:{tth}"
                sr = f"$SR {p.nick} {body} ({hub_addr})|"
                if searcher_proxy is not None:  # one proxy to another: kept at once, no UDP
                    r = S.parse_sr(sr[4:-1])
                    if r is not None and searcher_proxy.take(r):
                        sent += 1
                    continue
                if address is not None:
                    udp = self._udp6 if ":" in address[0] else self._udp
                    if udp is None:
                        break
                    udp.sendto(hub._enc(sr), address)
                else:
                    hub.send(reply_to, sr)
                sent += 1
        if sent:
            hub.counters.add("proxy_sr_out", sent)
        return sent

    def udp_sr(self, data: bytes, addr) -> int:
        """``$SR`` datagrams to the proxy port (P5 §6.3): each result goes to every proxy whose
        search in the last 30 s it answers. The responder must be online; with the address check
        on, the datagram must come from its hub address. Returns the results kept."""
        kept = 0
        for raw in data.split(b"|")[:8]:
            if not raw.startswith(b"$SR "):
                continue
            r = S.parse_sr(self.hub.codepage.decode(raw[4:]))
            if r is None:
                self.hub.counters.drop("proxy_sr_bad")
                continue
            u = self.hub.users.get(self._nick_key(r.nick))
            if u is None:
                self.hub.counters.drop("proxy_sr_offline")
                continue
            if self.hub.config.dc_proxy_check_address and addr and plain_ip(addr[0]) != u.ip:
                self.hub.counters.drop("proxy_sr_address")
                continue
            n = sum(p.take(r) for p in self.proxies.values())
            if not n:
                self.hub.counters.drop("proxy_sr_unasked")
            kept += n
        if kept:
            self.hub.counters.add("sr_udp", kept)
        return kept


class _Udp(asyncio.DatagramProtocol):
    def __init__(self, manager: ProxyManager):
        self.manager = manager

    def datagram_received(self, data: bytes, addr) -> None:
        try:
            self.manager.udp_sr(data[:16384], addr)
        except Exception:  # noqa: BLE001 - one bad datagram never stops the endpoint
            log.exception("dc proxy: a UDP $SR failed")


def SharedFilesFor(manager):  # noqa: N802 - a factory, named for what it makes
    """The reading side of the manager's TX.WTF storage (storage.SharedFiles)."""
    from .storage import SharedFiles
    if getattr(manager, "_shared_files", None) is None or manager._shared_files.store is not \
            manager.store:
        manager._shared_files = SharedFiles(manager.store)
    return manager._shared_files


def cert_for(hub, state_dir: str) -> tuple[str, str]:
    """The certificate a proxy presents (P8 §2.4): the hub's NMDCS one when it has one, else a
    self-signed one made once in STATE_DIR."""
    c = hub.config
    if c.tls_cert and c.tls_key:
        return c.tls_cert, c.tls_key
    return T.ensure_cert(state_dir, "dc-proxy")
