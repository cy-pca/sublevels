"""Browsing a user's files (FU3a; docs/CLIENT_FILES.md, FU3): the caller's proxy gets the user's
whole file list, keeps it, and answers it one folder at a time.

- **Whose list.** An NMDC user's is fetched over P2P by the account's own proxy (``file
  files.xml.bz2 0 -1``, as any NMDC client gets one; full lists only). Another account's proxy's,
  and the account's own ("Browse my share"), are read from that proxy's ShareIndex: what it
  already serves NMDC users, with no network.
- **Kept per account**, never shared between accounts (who browsed whom stays the account's), at
  most LISTS_KEPT, each until LIST_IDLE seconds unused, in memory only. Every account's lists
  together hold at most ``dc_proxy_list_entries`` entries (start-only, 300,000): past it the
  least recently used go, whoever's; one list larger than the cap alone fails, "too large to
  browse on this hub", and evicts nothing.
- **Fetching.** One at a time per account (a newer one replaces one not yet connected), at most
  FETCHES a minute; LIST_BYTES compressed and filelist.parse's limits; WAIT to connect (the
  proxy's) and TRANSFER_WAIT to send. A failure is said in plain words and held FAILED_HOLD
  seconds, so asking again doesn't hammer the peer.
- **Its state** is pushed to the account's own ``sublevels.files.<key>.browse`` where the relay
  scopes reads (scope.py), else the client asks again.
- **Folders downloaded** (:func:`folder_items`) take their destinations from names in a remote
  list, which its user controls: each goes through the single-file download path's
  sanitising (storage.clean_name, clean_folder's length and depth), names that clean alike are
  told apart, never overwritten, and every destination lies under the folder asked for.
"""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from dataclasses import dataclass, field

from ..nmdc.limits import Window
from . import filelist as FL
from . import peer as P
from .storage import StorageError, clean_folder, clean_name

log = logging.getLogger("sublevels.dc")

LIST_BYTES = 64 << 20  # a list's compressed bytes at most
LISTS_KEPT = 2  # lists one account keeps
LIST_IDLE = 600.0  # seconds a list is kept unused
FAILED_HOLD = 30.0  # seconds a failure is answered again instead of fetching again
FETCHES = (10, 60.0)  # fetches an account may start a minute
TRANSFER_WAIT = 120.0  # seconds a list may take to arrive once connected
PAGE, PAGE_MAX = 500, 1000  # entries a folder page holds, by default and at most
FIND_MAX = 5000  # matches list_find looks through at most
FOLDER_FILES = 2000  # files one add_folder queues at most
TOO_LARGE = "too large to browse on this hub"


class Failed(Exception):
    """A list that can't be had: the text is for the user, WHY for the counters."""

    def __init__(self, text: str, why: str):
        super().__init__(text)
        self.why = why


@dataclass
class Kept:
    """One user's list, as one account holds it."""

    user: str  # the nick asked for ("" : the account's own share)
    state: str = "fetching"  # fetching, ready or failed
    bytes: int = 0  # received so far
    error: str = ""
    at: float = 0.0  # when it was asked for, then when it became ready or failed
    used: float = 0.0
    connected: bool = False  # its peer connected: a newer browse no longer replaces it
    root: FL.Directory | None = None
    entries: int = 0
    sums: dict = field(default_factory=dict)  # id(Directory) -> (files, bytes, dirs) below it
    task: asyncio.Task | None = None

    def view(self, now: float) -> dict:
        top = self.sums.get(id(self.root), (0, 0, 0)) if self.root is not None else (0, 0, 0)
        return {"user": self.user, "state": self.state, "bytes": self.bytes, "error": self.error,
                "age": round(now - self.at, 1) if self.state == "ready" else None,
                "all_files": top[0], "all_size": top[1]}

    def find(self, path) -> FL.Directory | None:
        """The folder at PATH (a list of names, or ``/``-separated), or None."""
        d = self.root
        for name in names_of(path):
            low = name.casefold()  # filelist keeps one of two names that differ in case only
            d = next((x for x in d.dirs if x.name.casefold() == low), None) if d else None
        return d


def names_of(path) -> list[str]:
    if isinstance(path, (list, tuple)):
        return [str(x) for x in path if str(x) != ""]
    return [x for x in str(path or "").split("/") if x]


def _prepare(root: FL.Directory) -> dict:
    """Every folder's subfolders and files sorted by name, in place, and each folder's files, bytes
    and folders below it: done once, in the parse's thread, so a page only slices (iteratively: a
    deep list is fine). Returns the sums, by id(Directory)."""
    out: dict = {}
    stack = [(root, False)]
    while stack:
        d, done = stack.pop()
        if not done:
            d.dirs.sort(key=lambda x: x.name.casefold())
            d.files.sort(key=lambda x: x.name.casefold())
            stack.append((d, True))
            stack.extend((x, False) for x in d.dirs)
            continue
        files, size, dirs = len(d.files), sum(f.size for f in d.files), len(d.dirs)
        for x in d.dirs:
            f, s, n = out[id(x)]
            files, size, dirs = files + f, size + s, dirs + n
        out[id(d)] = (files, size, dirs)
    return out


class Browser:
    """One account's lists (its proxy's)."""

    def __init__(self, proxy):
        self.p = proxy
        self.lists: OrderedDict[str, Kept] = OrderedDict()  # casefolded nick -> its list
        self.rate = Window(*FETCHES)
        self.pushed = False  # its state was written to the account's subtree
        self.finding = False  # a find_async is under way (one at a time)
        self.adding = False  # an add_folder's walk is under way (one at a time)

    @property
    def manager(self):
        return self.p.manager

    def _clock(self) -> float:
        return self.manager.clock()

    def entries(self) -> int:
        return sum(k.entries for k in self.lists.values() if k.state == "ready")

    def expire(self) -> None:
        now = self._clock()
        for key, k in list(self.lists.items()):
            if (k.state == "ready" and now - k.used > LIST_IDLE) or \
                    (k.state == "failed" and now - k.at > FAILED_HOLD):
                del self.lists[key]

    def get(self, user: str, refresh: bool = False) -> Kept | str:
        """USER's list ("" or the account's own nick: its own share), fetched if need be: its
        Kept (fetching, ready or failed), or why not, a line for the user."""
        self.expire()
        user = str(user or "").strip()
        own = user == "" or user.casefold() == self.p.key
        key = self.p.key if own else user.casefold()
        now = self._clock()
        k = self.lists.get(key)
        if k is not None and not (refresh and k.state == "ready"):
            k.used = now
            self.lists.move_to_end(key)
            return k
        busy = next((x for x in self.lists.values() if x.state == "fetching"), None)
        if busy is not None:
            if busy.connected:
                return f"still getting {busy.user or 'your share'}'s list: try again once it's in"
            self._drop(busy)  # not connected yet: this one goes first
        if not self.rate.allow(now):
            return (f"you've asked for {FETCHES[0]} lists in the last minute: wait a little, "
                    "then try again")
        if k is not None:
            self._drop(k)
        while len(self.lists) >= LISTS_KEPT:  # room: a held failure first, else the least used
            gone = next((x for x in self.lists.values() if x.state == "failed"), None)
            self._drop(gone or min(self.lists.values(), key=lambda x: x.used))
        k = Kept("" if own else user, at=now, used=now)
        self.lists[key] = k
        self._push(k)
        try:
            k.task = asyncio.get_running_loop().create_task(self._fetch(k, own))
        except RuntimeError:  # no loop (a test's world): fetch() is driven by hand
            k.task = None
        else:
            self.p.tasks.add(k.task)
            k.task.add_done_callback(self.p.tasks.discard)
        return k

    def _drop(self, k: Kept) -> None:
        for key, x in list(self.lists.items()):
            if x is k:
                del self.lists[key]
        if k.task is not None and not k.task.done():
            k.task.cancel()

    async def _fetch(self, k: Kept, own: bool) -> None:
        c = self.manager.hub.counters
        try:
            root, entries, sums = await self._load(k, own)
            if entries > self.manager.hub.config.dc_proxy_list_entries:
                raise Failed(TOO_LARGE, "too_large")
            self.manager.make_list_room(entries, self)
            k.root, k.entries, k.sums = root, entries, sums
            k.state, k.error = "ready", ""
            c.add("proxy_lists")
        except Failed as e:
            k.state, k.error = "failed", str(e)
            c.add(f"proxy_lists_failed.{e.why}")
            log.info("dc proxy: %s: %s's list: %s", self.p.nick, k.user or "own", e)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - said, and the proxy goes on
            k.state, k.error = "failed", "the list couldn't be read"
            c.add("proxy_lists_failed.error")
            log.exception("dc proxy: %s: %s's list failed: %s", self.p.nick, k.user, e)
        k.at = self._clock()
        self._push(k)

    async def _load(self, k: Kept, own: bool) -> tuple[FL.Directory, int, dict]:
        """The list's tree (sorted), its entry count and its sums (_prepare); Failed in plain
        words."""
        cap = self.manager.hub.config.dc_proxy_list_entries
        m = self.manager
        if own or m.get(k.user) is not None:  # a proxy's share: its index, no network
            q = self.p if own else m.get(k.user)
            if q.index is None or q.away or not q.index.entries:
                raise Failed("you share nothing yet" if own else f"{q.nick} shares nothing now",
                             "nothing")
            xml = q.index.listing(q.cid)
            return await self._parse(xml, False, cap)
        u = m.hub.users.get(m._nick_key(k.user))
        if u is None:
            raise Failed(f"{k.user} isn't online", "offline")
        if not (u.info is not None and u.info.share > 0):
            raise Failed(f"{u.nick} shares nothing", "nothing")
        try:
            peer = await m.connect_source(self.p, u.nick)
        except P.PeerError as e:
            raise Failed(f"couldn't reach {u.nick}: {e}", "connect") from None
        k.connected = True
        buf = bytearray()
        last = [0.0]

        async def sink(data: bytes):
            buf.extend(data)
            if len(buf) > LIST_BYTES:
                raise Failed(TOO_LARGE, "too_large")
            k.bytes = len(buf)
            await self.p._on_data(len(data))
            now = self._clock()
            if now - last[0] >= 1.0:
                last[0] = now
                self._push(k)

        try:
            await asyncio.wait_for(peer.get("file", "files.xml.bz2", 0, -1, sink,
                                            max_bytes=LIST_BYTES), TRANSFER_WAIT)
        except Failed:
            raise
        except TimeoutError:
            raise Failed(f"{u.nick}'s list didn't arrive within {TRANSFER_WAIT:.0f} s",
                         "timeout") from None
        except P.MaxedOut:
            raise Failed(f"{u.nick} has no free slot for its list", "maxedout") from None
        except P.NotAvailable:
            raise Failed(f"{u.nick} didn't send a list", "not_available") from None
        except P.PeerError as e:
            raise Failed(f"{u.nick}'s list: {e}", "peer") from None
        finally:
            await peer.close()
        return await self._parse(bytes(buf), True, cap)

    async def _parse(self, data: bytes, compressed: bool, cap: int):
        """The list parsed, sorted and summed (_prepare), all in a thread, off the hub's loop:
        (root, entries, sums)."""
        def work():
            listing = FL.parse(data, compressed=compressed, max_entries=cap + 1)
            return listing.root, listing.entries, _prepare(listing.root)
        try:
            return await asyncio.to_thread(work)
        except FL.ListError as e:
            if "entries" in str(e) or "bytes of XML" in str(e):  # filelist's own limits
                raise Failed(TOO_LARGE, "too_large") from None
            raise Failed(f"a malformed list ({e})", "malformed") from None

    def push_path(self) -> str:
        """Where its lists' state is pushed (``sublevels.files.<key>.browse``), or "" when the
        relay doesn't scope reads and nothing is pushed."""
        hub = self.manager.hub
        if not getattr(hub, "read_scoped", False) or hub.tree is None:
            return ""
        return f"{self.p.files_path}.browse"

    def _push(self, k: Kept) -> None:
        """Its state to the account's own subtree, where the relay scopes reads (scope.py)."""
        hub = self.manager.hub
        if not getattr(hub, "read_scoped", False) or hub.tree is None:
            return
        if self.manager.proxies.get(self.p.key) is not self.p:
            return
        self.pushed = True
        hub.tree.set_tree(f"{self.p.files_path}.browse",
                          {"user": k.user, "state": k.state, "bytes": str(k.bytes),
                           "error": k.error, "at": str(round(k.at, 3))})


# -- answering a list -------------------------------------------------------------------------------

def page(k: Kept, d: FL.Directory, offset: int, limit: int) -> dict:
    """Folder D's subfolders, then its files, each by name (sorted once, by _prepare), from
    OFFSET, at most LIMIT: a slice, whatever the folder's size."""
    dirs, files = d.dirs, d.files
    total = len(dirs) + len(files)
    offset, limit = max(0, int(offset)), max(1, min(PAGE_MAX, int(limit or PAGE)))
    out_dirs, out_files = [], []
    for i in range(offset, min(total, offset + limit)):
        if i < len(dirs):
            x = dirs[i]
            f, s, n = k.sums.get(id(x), (0, 0, 0))
            out_dirs.append({"name": x.name, "size": s, "files": f, "dirs": n})
        else:
            x = files[i - len(dirs)]
            out_files.append({"name": x.name, "size": x.size, "tth": x.tth})
    return {"dirs": out_dirs, "files": out_files, "total": total,
            "more": offset + limit < total}


async def find_async(b: "Browser", k: Kept, query: str, offset: int, limit: int) -> dict | str:
    """find() in a thread, off the hub's loop (a list of 300,000 entries is read whole), one at a
    time an account: its answer, or why not, a line for the user."""
    if b.finding:
        return "still finding in a list: try again in a moment"
    b.finding = True
    try:
        return await asyncio.to_thread(find, k, query, offset, limit)
    finally:
        b.finding = False


def find(k: Kept, query: str, offset: int, limit: int) -> dict:
    """The list's files whose path holds every term of QUERY, case-insensitively, with their
    folder's names (``path``): for finding and for going there, never a destination as it is. At
    most FIND_MAX matches (``capped``). It reads the tree only: find_async runs it in a thread."""
    terms = [t for t in str(query or "").casefold().split() if t]
    if not terms:
        return {"files": [], "total": 0, "more": False}
    hits = []
    stack = [(k.root, [])]
    while stack and len(hits) < FIND_MAX:
        d, path = stack.pop()
        for f in d.files:
            text = "/".join(path + [f.name]).casefold()
            if all(t in text for t in terms):
                hits.append({"path": path, "name": f.name, "size": f.size, "tth": f.tth})
                if len(hits) >= FIND_MAX:
                    break
        stack.extend((x, path + [x.name]) for x in reversed(d.dirs))
    offset, limit = max(0, int(offset)), max(1, min(PAGE_MAX, int(limit or PAGE)))
    return {"files": hits[offset:offset + limit], "total": len(hits),
            "more": offset + limit < len(hits), "capped": len(hits) >= FIND_MAX}


# -- downloading a folder ---------------------------------------------------------------------------

def clean_part(name: str) -> str:
    """One path component from a remote list, as the single-file download path cleans a name
    (storage.clean_name: no ``/``, ``\\``, NUL or control characters, at most 255 bytes); one that
    cleans to nothing, ``.`` or ``..`` is ``_``."""
    try:
        return clean_name(name)
    except StorageError:
        return "_"


def _unique(name: str, used: set, is_file: bool) -> str:
    """NAME, or NAME (2), (3)… (before a file's extension) when another name in the same folder
    cleaned to it: told apart, never overwritten."""
    if name.casefold() not in used:
        used.add(name.casefold())
        return name
    stem, dot, ext = name.rpartition(".") if is_file and "." in name.strip(".") else (name, "", "")
    n = 2
    while True:
        cand = f"{stem} ({n}).{ext}" if dot else f"{name} ({n})"
        while len(cand.encode("utf-8")) > 255:  # clean_name's limit, the suffix kept
            stem, name = stem[:-1], name[:-1]
            cand = f"{stem} ({n}).{ext}" if dot else f"{name} ({n})"
        if cand.casefold() not in used:
            used.add(cand.casefold())
            return cand
        n += 1


def folder_items(d: FL.Directory, top: str, base: str, limit: int = FOLDER_FILES,
                 known: frozenset = frozenset()):
    """(folder, file, name) for the files under D, the folder their destination: BASE
    (clean_folder's), then TOP and the folders below D, each component cleaned and told apart.
    At most LIMIT, those whose TTH is in KNOWN (queued already) skipped and counted; it stops
    there. Returns (items, already, deep: left out as too deep or too long, seen: files gone
    through). Every destination lies under BASE. It reads the tree only (a ready list is never
    changed), so it runs in a thread (files.add_folder)."""
    base = clean_folder(base)
    out, deep, already, seen = [], 0, 0, 0
    stack = [(d, [clean_part(top)])]
    while stack and len(out) < limit:
        cur, parts = stack.pop()
        folder = base.rstrip("/") + "/" + "/".join(parts)
        try:
            folder = clean_folder(folder)  # 512 characters, FOLDER_DEPTH parts
        except StorageError:
            n = _sums_count(cur)
            deep, seen = deep + n, seen + n
            continue
        used: set = set()
        subs = [(x, parts + [_unique(clean_part(x.name), used, False)]) for x in cur.dirs]
        for f in cur.files:
            name = _unique(clean_part(f.name), used, True)  # told apart, queued or not
            if len(out) >= limit:
                break
            seen += 1
            if f.tth in known:
                already += 1
            else:
                out.append((folder, f, name))
        stack.extend(reversed(subs))
    return out, already, deep, seen


def _sums_count(d: FL.Directory) -> int:
    n, stack = 0, [d]
    while stack:
        x = stack.pop()
        n += len(x.files)
        stack.extend(x.dirs)
    return n
