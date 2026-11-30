"""Hublist mode (D16): its settings, its timers, and what the HTTP API calls.

Off by default. ``SUBLEVELS_HUBLIST=on`` turns it on; it keeps its entries in the hub's database
(``sublevels.db``, D17: ``SUBLEVELS_DB_URL``, or the data directory's), so it needs one.

- ``SUBLEVELS_HUBLIST_LISTEN``: the registration server (default 0.0.0.0:2501; ``off`` for none)
- ``SUBLEVELS_HUBLIST_NAME``, ``SUBLEVELS_HUBLIST_URL``: what the list calls itself, in the XML
  and in its pinger's ``$BotINFO``
- ``SUBLEVELS_HUBLIST_CHECK_KEY=0``: accept registrations whatever their ``$Key``
- ``SUBLEVELS_HUBLIST_PINGER_NICK``: the pinger's nick (default sublevels-pinger)
- ``SUBLEVELS_HUBLIST_MIRRORS``: other lists' XML URLs to merge, comma-separated (none by default)

The instance's own hub, when it has a public address, is an entry without a push (P10 §3: the
cluster's own hubs; until hubs are linked, D10, the cluster is this one): its plain ``dchub://``
address, and its ``nmdcs://`` one when it takes TLS, with the hub's own keyprint as ``KP``. Where
the pinger's geolocation has no country for them, they get ``SUBLEVELS_HUB_COUNTRY``. The listed hubs are also
published under ``sublevels.hublist`` for native clients, and the hub's ``+hublist`` reads them.
"""

from __future__ import annotations

import asyncio
import logging
import os
import random
import time
from dataclasses import dataclass

from . import mirror, pinger
from .listxml import Lists
from .register import RegistrationServer
from .store import STATES, Store, normalise

log = logging.getLogger("sublevels.hublist")

PING_EVERY = 1800.0
PING_JITTER = 300.0
BACKOFF = (3600.0, 7200.0, 14400.0)  # 1, 2, then 4 hours (P10 §2)
CONCURRENCY = 8
SCAN_EVERY = 15.0
MIRROR_EVERY = 3600.0
PUBLISHED = 200  # listed hubs in the published tree, most users first


@dataclass(frozen=True)
class HublistConfig:
    enabled: bool = False
    listen: str = "0.0.0.0:2501"
    name: str = "sublevels"
    url: str = ""
    check_key: bool = True
    pinger_nick: str = "sublevels-pinger"
    mirrors: tuple[str, ...] = ()

    @classmethod
    def from_env(cls, env=None, data_dir: str = "") -> "HublistConfig":
        env = os.environ if env is None else env

        def on(var, default):
            v = env.get(var)
            return default if v is None or v == "" else v.strip().lower() in ("1", "on", "true",
                                                                              "yes")
        if env.get("SUBLEVELS_HUBLIST_DB"):
            raise ValueError("SUBLEVELS_HUBLIST_DB is gone: the hub list is kept in the hub's "
                             "database (SUBLEVELS_DB_URL); `sublevels db import` brings an old "
                             "hublist.sqlite3 in")
        return cls(enabled=on("SUBLEVELS_HUBLIST", False),
                   listen=env.get("SUBLEVELS_HUBLIST_LISTEN") or cls.listen,
                   name=env.get("SUBLEVELS_HUBLIST_NAME") or cls.name,
                   url=env.get("SUBLEVELS_HUBLIST_URL", ""),
                   check_key=on("SUBLEVELS_HUBLIST_CHECK_KEY", True),
                   pinger_nick=env.get("SUBLEVELS_HUBLIST_PINGER_NICK") or cls.pinger_nick,
                   mirrors=tuple(u.strip() for u in env.get("SUBLEVELS_HUBLIST_MIRRORS", "")
                                 .split(",") if u.strip()))


class Hublist:
    def __init__(self, cfg: HublistConfig, *, db=None, geo=None, clock=time.time,
                 rand=random.random, pinger_fn=None, tree=None, own: str | list[str] = "",
                 fetch_fn=None, own_kp=None, own_country: str = "", own_listing=None):
        """``db``: the hub's database (``sublevels.db.Database``); without one, the entries last
        for the run."""
        self.cfg, self.geo, self.clock, self.rand = cfg, geo, clock, rand
        self.store = Store(db, clock=clock)
        if db is not None:  # at startup, before anything is served
            self.store.load(db.read_sync(lambda conn: Store.fetch(conn, clock())))
        self.lists = Lists(self.store, name=cfg.name, url=cfg.url, clock=clock)
        self.registrar = RegistrationServer(self.store, check_key=cfg.check_key,
                                            on_registered=lambda e: None)
        self.pinger_fn = pinger_fn or pinger.ping
        self.fetch_fn = fetch_fn or mirror.fetch
        self.tree = tree  # where the listed hubs are published (a Host), or None
        # This instance's hub's public addresses (dchub:// and nmdcs://), its keyprint (a callable:
        # it is known once the listener has the certificate, and changes at renewal) and country.
        self.own = [own] if isinstance(own, str) and own else list(own or [])
        self.own_kp = own_kp or (lambda: "")
        self.own_country = own_country
        # Its icon, logo and network (P10 §4: the instance's own hub takes them from its settings):
        # a callable, since an admin may change them while it runs.
        self.own_listing = own_listing or (lambda: {})
        self.mirror_results: dict[str, dict] = {}
        self.inflight: set[str] = set()
        self.sem = asyncio.Semaphore(CONCURRENCY)
        self.tasks: list[asyncio.Task] = []
        self.port = 0

    # -- pings -------------------------------------------------------------------------------------

    def next_after(self, ok: bool, fails: int) -> float:
        now = self.clock()
        if ok:
            return now + PING_EVERY + self.rand() * PING_JITTER
        return now + BACKOFF[min(fails, len(BACKOFF) - 1)]

    async def ping_one(self, entry: dict) -> dict | None:
        """Ping one entry now and record what it found."""
        address = entry["address"]
        if address in self.inflight:
            return None
        self.inflight.add(address)
        try:
            async with self.sem:
                try:
                    got = await self.pinger_fn(address, nick=self.cfg.pinger_nick,
                                               list_name=self.cfg.name, list_url=self.cfg.url)
                except (pinger.PingError, asyncio.TimeoutError, OSError) as e:
                    msg = str(e) or type(e).__name__
                    log.info("hublist: %s did not answer: %s", address, msg)
                    return self.store.record_ping(address, False, {},
                                                  self.next_after(False, entry["fails"] or 0),
                                                  msg)
                peer = got.pop("peer", "")
                if self.geo is not None and peer:
                    cc = self.geo(peer).country
                    if cc:
                        got["country"] = cc
                return self.store.record_ping(address, True, got, self.next_after(True, 0))
        finally:
            self.inflight.discard(address)

    async def run_pings(self) -> None:
        while True:
            for e in self.store.due(self.clock(), 4 * CONCURRENCY):
                if e["address"] not in self.inflight:
                    asyncio.get_running_loop().create_task(self.ping_one(e))
            await asyncio.sleep(SCAN_EVERY)

    # -- lifecycle ---------------------------------------------------------------------------------

    # -- mirrors and the instance's own hub ------------------------------------------------------

    async def mirror_once(self) -> dict:
        for url in self.cfg.mirrors:
            try:
                xml = await asyncio.to_thread(self.fetch_fn, url)
                got = mirror.merge(self.store, mirror.parse(xml), f"mirror:{url}")
                got["ok"] = True
                log.info("hublist: mirror %s: %d new, %d known", url, got["added"], got["known"])
            except mirror.MirrorError as e:
                got = {"ok": False, "error": str(e)}
                log.warning("hublist: mirror %s: %s", url, e)
            got["at"] = round(self.clock(), 3)
            self.mirror_results[url] = got
        return dict(self.mirror_results)

    async def run_mirrors(self) -> None:
        while True:
            await self.mirror_once()
            await asyncio.sleep(MIRROR_EVERY)

    def include_own(self) -> None:
        for own in self.own:
            try:
                address = normalise(own)
            except ValueError:
                log.warning("hublist: the hub's own address %r is not a hub address", own)
                continue
            if self.store.get(address) is None:
                self.store.register(address, "self", {"name": "", "users": 0, "share": 0})
                log.info("hublist: listing this instance's own hub, %s", address)
        self.refresh_own()

    def refresh_own(self) -> bool:
        """The own entries' ``KP`` (their ``nmdcs://`` one: the hub's keyprint now), country
        (``SUBLEVELS_HUB_COUNTRY`` where geolocation gave none), and icon, logo and network (the
        hub's settings). True when one changed."""
        changed = False
        kp = self.own_kp() or ""
        listing = {k: v or "" for k, v in self.own_listing().items() if k in ("icon", "logo",
                                                                            "network")}
        for own in self.own:
            try:
                address = normalise(own)
            except ValueError:
                continue
            e = self.store.get(address)
            if e is None:
                continue
            fields = {}
            if address.startswith("nmdcs://") and kp and e.get("kp") != kp:
                fields["kp"] = kp
            if self.own_country and not e.get("country"):
                fields["country"] = self.own_country
            fields.update({k: v for k, v in listing.items() if (e.get(k) or "") != v})
            if fields:
                self.store.register(address, e.get("source") or "self", fields)
                changed = True
        if changed:
            self.lists.built_at = -1e18  # the next request rebuilds
        return changed

    # -- for native clients and the hub's +hublist ------------------------------------------------

    def listed(self, text: str = "", limit: int = PUBLISHED) -> list[dict]:
        """Listed hubs, most users first, filtered by ``text`` in the name, description or
        address."""
        rows = self.store.all("listed")
        if text:
            t = text.casefold()
            rows = [r for r in rows if t in " ".join(str(r.get(k) or "") for k in
                                                     ("name", "description", "address")).casefold()]
        rows.sort(key=lambda r: -(r.get("users") or 0))
        return rows[:limit]

    def publish(self) -> None:
        if self.tree is None:
            return
        hubs = {}
        for i, r in enumerate(self.listed()):
            rel = self.store.reliability(r["address"])
            hubs[f"h{i}"] = {"name": r.get("name") or "", "address": r["address"],
                             "description": r.get("description") or "",
                             "users": int(r.get("users") or 0), "share": int(r.get("share") or 0),
                             "country": r.get("country") or "", "kp": r.get("kp") or "",
                             "network": r.get("network") or "", "logo": r.get("logo") or "",
                             "icon": r.get("icon") or "",
                             "reliability": round(rel, 1) if rel is not None else -1}
        from .. import NAMESPACE
        self.tree.set_tree(f"{NAMESPACE}.hublist", {"name": self.cfg.name, "url": self.cfg.url,
                                                     "count": len(hubs), "hubs": hubs})

    async def run_publish(self) -> None:
        while True:
            try:
                self.refresh_own()
                self.publish()
            except Exception:
                log.exception("hublist: publishing the list failed")
            await asyncio.sleep(self.lists.every)

    async def start(self) -> None:
        self.include_own()
        if self.cfg.listen != "off":
            host, _, port = self.cfg.listen.rpartition(":")
            self.port = await self.registrar.start(host.strip("[]") or "0.0.0.0", int(port))
            log.info("hublist: taking registrations on %s:%d", host or "0.0.0.0", self.port)
        loop = asyncio.get_running_loop()
        self.tasks.append(loop.create_task(self.run_pings()))
        self.tasks.append(loop.create_task(self.run_publish()))
        if self.cfg.mirrors:
            self.tasks.append(loop.create_task(self.run_mirrors()))
        log.info("hublist: %s, %d entries", self.cfg.name, len(self.store.all()))

    async def close(self) -> None:
        for t in self.tasks:
            t.cancel()
        for t in self.tasks:
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        await self.registrar.close()
        self.store.close()

    # -- what the API calls ------------------------------------------------------------------------

    def entries(self, state: str = "") -> list[dict]:
        rows = self.store.all(state or None)
        for r in rows:
            r["reliability"] = self.store.reliability(r["address"])
        return rows

    def set_state(self, address: str, state: str) -> dict | None:
        if state not in STATES:
            raise ValueError(f"state {state!r}: one of {', '.join(STATES)}")
        e = self.store.set_state(normalise(address), state)
        self.lists.built_at = -1e18  # the next request rebuilds
        return e

    def delete(self, address: str) -> bool:
        ok = self.store.delete(normalise(address))
        self.lists.built_at = -1e18
        return ok

    def stats(self) -> dict:
        by = {}
        for e in self.store.all():
            by[e["state"]] = by.get(e["state"], 0) + 1
        return {"name": self.cfg.name, "entries": by,
                "registrations": dict(self.registrar.counts), "port": self.port,
                "mirrors": dict(self.mirror_results), "own": self.own or None}
