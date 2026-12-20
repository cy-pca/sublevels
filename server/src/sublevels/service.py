"""The service layer: one object the HTTP routes, the room-call exports and (from M1) the NMDC
sessions all call, so a hub user is the same record however they connected.

M0 holds no hub state yet. The service knows its version and when it started, answers a ping, and
publishes a small status subtree under ``sublevels.server``.
"""

from __future__ import annotations

import ipaddress
import time
from datetime import datetime, timezone
from typing import Any, Callable, Protocol

from . import NAMESPACE, __version__


class Tree(Protocol):
    """What the service needs of a state tree: ``pycvc.ariadne.Host`` has it."""

    def set_tree(self, key: str, value: Any) -> None: ...


def _loopback_url(url: str) -> bool:
    from urllib.parse import urlsplit

    try:
        host = urlsplit(url if "://" in url else f"//{url}").hostname or ""
    except ValueError:
        return False
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


class Service:
    """The sublevels service. ``tree`` is where it publishes (a ``pycvc.ariadne.Host``, or None to
    publish nothing); ``clock`` is ``time.time`` unless a test fixes it."""

    def __init__(self, tree: Tree | None = None, *, clock: Callable[[], float] = time.time):
        self.tree = tree
        self.clock = clock
        self.version = __version__
        self.started = clock()
        self.status = "starting"
        self.hub = None  # the NMDC hub (sublevels.nmdc.Hub), once the server makes it
        self.hublists = None  # its hub-list registrations (sublevels.nmdc.hublists.Publisher)
        self.hublist = None  # hublist mode (sublevels.hublist.service.Hublist), when it is on
        self.public_lists = None  # hublist.public.PublicLists: the client's Public hubs
        self.admin_token = ""  # the admin API's bearer token; "" turns the admin API off
        self.identity = None  # identity.Authenticator, when the relay's connections are judged
        self.links = None  # links.Links: guest connections linked to accounts, with identity
        # media.MediaRelay: other sites' pictures and videos for the browser page (/media/)
        self.media = None
        self.streams = None  # streams.Streams: the relay's byte streams, refused until FU5
        from .guest_settings import GuestSettings

        self.guest_settings = GuestSettings()  # given the hub's database when it has one
        self.txwtf = {"mode": "off", "url": ""}  # where TX.WTF is (sublevels.txwtf)
        self.calls = None  # txwtf_calls.CallsPlan: whether the relay is TX.WTF's call relay

    @property
    def server_path(self) -> str:
        return f"{NAMESPACE}.server"

    def uptime(self) -> float:
        return max(0.0, self.clock() - self.started)

    def server_info(self) -> dict:
        """What ``sublevels.server`` holds: the version, the start time and the status, and where
        TX.WTF is, unless that is this host's own loopback address (an embedded TX.WTF's listener,
        of no use to a client)."""
        txwtf = dict(self.txwtf)
        if _loopback_url(txwtf.get("url") or ""):
            txwtf["url"] = ""
        return {
            "version": self.version,
            "started": _iso(self.started),
            "status": self.status,
            "txwtf": txwtf,
        }

    def health(self) -> dict:
        """The answer to ``GET /healthz``."""
        return {"status": "ok", "version": self.version, "uptime": round(self.uptime(), 3),
                "txwtf": self.txwtf["mode"],
                "calls": "on" if self.calls is not None and self.calls.on else "off"}

    def public_stats(self) -> dict:
        """What anyone may read: the live user count (D14), and the NMDCS address and keyprint."""
        if self.hub is None:
            return {"users": 0}
        out = {"users": len(self.hub.users)}
        if self.hub.keyprint:  # P7 §1: published beside the address, for clients to pin
            out["nmdcs"] = {"address": self.hub.nmdcs_url(), "keyprint": self.hub.keyprint}
        return out

    def discovery(self) -> dict:
        """``GET /.well-known/sublevels``: what a client that found this hub by its ``$Lock``
        (``Pk=sublevels``) needs for the hub's own features (docs/CLIENT_MULTIHUB.md §3): the
        version, the hub's NMDC addresses, its relay's public URLs and room, and its TX.WTF site.
        ``relay`` is null without public relay URLs, and ``txwtf`` without a TX.WTF clients can
        reach; a client then takes the hub for a plain NMDC hub. All of it is public."""
        hub = self.hub
        out: dict = {"sublevels": self.version, "hub": None, "relay": None, "txwtf": None}
        if hub is None:
            return out
        plain = hub.listed_address()
        out["hub"] = {"name": hub.config.name,
                      "nmdc": f"dchub://{plain}" if plain else None,
                      "nmdcs": hub.nmdcs_url() or None,
                      "keyprint": hub.keyprint or None}
        urls = list(hub.config.relay_public)
        if not urls and self.calls is not None and self.calls.on and self.calls.url:
            urls = [self.calls.url]  # the relay's public WebSocket URL (txwtf_calls.py)
        if urls:
            out["relay"] = {"urls": urls, "room": hub.config.room}
        txwtf = self.txwtf
        if txwtf.get("mode") == "external" and txwtf.get("url") and not _loopback_url(txwtf["url"]):
            out["txwtf"] = txwtf["url"].rstrip("/")
        elif txwtf.get("mode") in ("embedded", "external") and getattr(hub, "txwtf_host", ""):
            out["txwtf"] = "https://" + hub.txwtf_host
        return out

    def public_live(self) -> dict:
        """P11 §6.6's public snapshots: the totals, the share distribution and by country, with
        txwtf's /stats/public names where they mean the same (Hub.public_live)."""
        if self.hub is None:
            return {}
        return self.hub.public_live()

    def admin_stats(self) -> dict:
        """The D14 counters and live values, for operators."""
        return {"version": self.version, "uptime": round(self.uptime(), 3),
                "hub": self.hub.stats() if self.hub is not None else None,
                "media": self.media.stats() if self.media is not None else None}

    def admin_hublists(self) -> dict:
        """The hub-list targets, each push's result, and the pingers' visits (P9, D15)."""
        if self.hublists is None:
            return {"enabled": False, "off": "no hub", "targets": [], "pinger_visits": []}
        return self.hublists.status()

    async def register_hublists(self) -> dict:
        """Push to every push target now: an operator's command."""
        if self.hublists is None or not self.hublists.enabled:
            return {"registered": [], **self.admin_hublists()}
        return {"registered": await self.hublists.register_now(), **self.hublists.status()}

    async def analytics(self, metric: str = "", resolution: str = "10s",
                        since: float | None = None, until: float | None = None) -> dict:
        """D14 for operators: one metric's points (every run's, from the database), or (no
        metric) the metrics there are."""
        if self.hub is None:
            return {"metrics": []}
        a = self.hub.analytics
        if not metric:
            return {"metrics": a.metrics(), "resolutions": ["10s", "1m", "1h"]}
        return await a.query(metric, resolution, since, until)

    def analytics_live(self, metric: str = "", resolution: str = "10s",
                       since: float | None = None, until: float | None = None) -> dict:
        """The same from this run's memory: for room-calls, which run on the hub's loop and so
        never wait for the database."""
        if self.hub is None:
            return {"metrics": []}
        a = self.hub.analytics
        if not metric:
            return {"metrics": a.metrics(), "resolutions": ["10s", "1m", "1h"]}
        return a.query_live(metric, resolution, since, until)

    async def admin_console(self, *, connections_offset: int = 0, connections_limit: int = 50,
                            metrics: dict[str, str] | None = None) -> dict:
        """The admin console's subtree, admin.<h> in spec/client/STATE.md's shape, in one reply:
        rows as lists of dicts with text fields, times as UTC ISO 8601, D14's series as the comma
        text a chart: reads. The client writes it with one state-set-tree (a document's programs
        have a step budget; this keeps the mapping here, in Python)."""
        from .nmdc.console import LIVE_CHARTS, console_tree

        return await console_tree(self, connections_offset=connections_offset,
                                  connections_limit=connections_limit,
                                  metrics=LIVE_CHARTS if metrics is None else metrics)

    def operator_call(self, principal: dict, action: str, *args) -> dict:
        """A native operator's room-call (P6 §6): the caller is an op or an admin (the export
        checks it), and acts under its principal's name and with its role, so P6's rules for an
        op hold (no permanent ban, no lifting another's)."""
        from .nmdc.operators import OpError

        if self.hub is None:
            return {"ok": False, "error": "no hub"}
        actor = str(principal.get("name") or principal.get("id") or "native operator")
        role = "admin" if "admin" in (principal.get("roles") or ()) else "op"
        ops = self.hub.ops
        try:
            if action == "kick":
                return ops.kick(actor, role, str(args[0]), str(args[1]))
            if action == "redirect":
                return ops.redirect(actor, role, str(args[0]), str(args[1]), str(args[2]))
            if action == "ban":
                return ops.ban(actor, role, str(args[0]), str(args[1]), str(args[2]))
            if action == "unban":
                return ops.unban(actor, role, str(args[0]))
            if action == "bans":
                return {"ok": True, "bans": ops.bans(str(args[0]))}
            if action == "info":
                return {"ok": True, **ops.info(str(args[0]))}
            if action == "analytics":
                since = float(args[2]) if len(args) > 2 and args[2] not in ("", None) else None
                return {"ok": True, **self.analytics_live(str(args[0]), str(args[1] or "10s"),
                                                          since)}
        except (OpError, ValueError) as e:
            return {"ok": False, "error": str(e)}
        return {"ok": False, "error": f"no action {action!r}"}

    def ping(self, who: str = "") -> dict:
        """The answer to the ``sublevels.ping`` room-call: the server's version, and the caller's
        principal id as the relay gave it."""
        return {"pong": True, "version": self.version, "who": who}

    def publish(self) -> None:
        """Write ``sublevels.server`` to the tree, replacing what was there."""
        if self.tree is not None:
            self.tree.set_tree(self.server_path, self.server_info())

    def start(self) -> None:
        self.status = "up"
        self.publish()

    def stop(self) -> None:
        self.status = "stopping"
        self.publish()
