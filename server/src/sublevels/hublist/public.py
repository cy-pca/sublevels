"""Public hubs for the client (LAYOUT §9, STATE.md "Hub lists and favorites"): the hub lists this
hub is configured with, fetched by the hub and served by name.

A browser can't fetch another site's hub list (CORS), so the hub does, but **only the lists it is
configured with** (``public_lists``: ``name=url`` entries, set at deploy time or by an admin) and,
in hublist mode, its own. A client names a list; it never sends a URL, so it can't make the hub
fetch anything else (no SSRF). Each list is fetched at most every ``EVERY`` seconds and cached,
with the same limits as a mirror's (hublist/mirror.py: 8 MiB down, 32 MiB of XML, no DTD).

``sublevels.public_lists`` and ``sublevels.public_hubs`` (room-call) and ``GET /hublists`` and
``GET /hublists/<name>.json`` serve them, as rows a table binds: every field text.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Callable
from urllib.parse import urlsplit

from . import mirror

log = logging.getLogger("sublevels.hublist")

EVERY = 900.0  # seconds a fetched list is kept
MAX_ROWS = 2000  # the most rows served for one list
_NAME = re.compile(r"[A-Za-z0-9_.-]{1,32}")


def parse_sources(entries) -> dict[str, str]:
    """``name=url`` entries as {name: url}: names of letters, digits, ``_ . -``; http(s) URLs.
    Raises ValueError for anything else."""
    out: dict[str, str] = {}
    for e in entries or ():
        name, sep, url = str(e).strip().partition("=")
        name, url = name.strip(), url.strip()
        if not sep or not _NAME.fullmatch(name):
            raise ValueError(f"public list {e!r}: name=url, the name of letters, digits, _ . -")
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError(f"public list {name!r}: an http(s) URL, not {url!r}")
        out[name] = url
    return out


def _size(n) -> str:
    n = float(n or 0)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if n < 1024 or unit == "PiB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return ""


def row(h: dict, source: str, here: set[str]) -> dict:
    """A list's hub as the client's table shows it (STATE ``hublists.hubs``), every field text.
    ``link`` is what a DC client opens (``nmdcs://`` with ``?kp=`` when the keyprint is known);
    ``here`` is "this hub" for this hub, the one entry the app can connect to over its relay
    (and is connected to)."""
    address = h.get("address") or ""
    kp = h.get("kp") or ""
    tls = address.startswith("nmdcs://")
    rel = h.get("reliability")
    return {"name": h.get("name") or "", "description": h.get("description") or "",
            "users": str(int(h.get("users") or 0)), "address": address,
            "country": h.get("country") or "", "shared": _size(h.get("share")),
            "minshare": _size(h.get("min_share")), "minslots": str(int(h.get("min_slots") or 0)),
            "maxhubs": str(int(h.get("max_hubs") or 0)),
            "maxusers": str(int(h.get("max_users") or 0)),
            "reliability": rel if isinstance(rel, str) else (f"{rel:.1f}%" if rel else ""),
            "rating": str(h.get("rating") or ""), "tls": "TLS" if tls else "", "kp": kp,
            "link": f"{address}?kp={kp}" if tls and kp else address,
            "here": "this hub" if address in here else "", "source": source}


class PublicLists:
    def __init__(self, sources: Callable[[], dict[str, str]], *, own=None,
                 here: Callable[[], set[str]] = lambda: set(), fetch_fn=None,
                 clock=time.time, every: float = EVERY):
        """``sources()``: the configured lists ({name: url}, parse_sources); ``own``: (name,
        rows()) of this instance's own hublist, in hublist mode; ``here()``: this hub's own listed
        addresses."""
        self.sources = sources
        self.own = own
        self.here = here
        self.fetch_fn = fetch_fn or mirror.fetch
        self.clock = clock
        self.every = every
        self.cache: dict[str, dict] = {}  # name -> {url, fetched, state, error, hubs}
        self.locks: dict[str, asyncio.Lock] = {}

    def names(self) -> dict[str, str]:
        out = dict(self.sources())
        if self.own is not None:
            out.setdefault(self.own[0], "(this server's own list)")
        return out

    def listing(self) -> list[dict]:
        """The configured lists (STATE ``hublists.sources``)."""
        rows = []
        for name, url in self.names().items():
            c = self.cache.get(name, {})
            rows.append({"name": name, "url": url, "state": c.get("state", "not fetched"),
                         "fetched": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(c["fetched"]))
                         if c.get("fetched") else "", "count": str(len(c.get("hubs", ()))),
                         "error": c.get("error", "")})
        return rows

    async def hubs(self, name: str, text: str = "") -> dict:
        """The hubs of the list ``name`` (one of :meth:`names`; KeyError otherwise), fetched when
        not cached or older than ``every``, filtered by ``text`` in the name, description or
        address."""
        sources = self.names()
        if name not in sources:
            raise KeyError(f"no list {name!r} is configured on this hub")
        here = self.here()
        if self.own is not None and name == self.own[0]:
            hubs = [row(h, name, here) for h in self.own[1]()]
            entry = {"url": sources[name], "fetched": self.clock(), "state": "ok", "error": "",
                     "hubs": hubs}
        else:
            entry = await self._fetched(name, sources[name], here)
        rows = entry["hubs"]
        if text:
            t = text.casefold()
            rows = [r for r in rows if t in f"{r['name']} {r['description']} {r['address']}"
                    .casefold()]
        return {"name": name, "url": entry["url"], "state": entry["state"],
                "error": entry["error"], "count": str(len(rows)), "hubs": rows[:MAX_ROWS]}

    async def _fetched(self, name: str, url: str, here: set[str]) -> dict:
        lock = self.locks.setdefault(name, asyncio.Lock())
        async with lock:
            c = self.cache.get(name)
            if c is not None and c["url"] == url and self.clock() - c["fetched"] < self.every:
                return c
            try:
                xml = await asyncio.to_thread(self.fetch_fn, url)
                got = mirror.parse(xml)
                c = {"url": url, "fetched": self.clock(), "state": "ok", "error": "",
                     "hubs": sorted((row(h, name, here) for h in got),
                                    key=lambda r: -int(r["users"]))}
                log.info("public list %s: %d hubs from %s", name, len(got), url)
            except mirror.MirrorError as e:
                old = self.cache.get(name)
                c = {"url": url, "fetched": self.clock(), "state": "error", "error": str(e),
                     "hubs": old["hubs"] if old is not None and old["url"] == url else []}
                log.warning("public list %s: %s", name, e)
            self.cache[name] = c
            return c
