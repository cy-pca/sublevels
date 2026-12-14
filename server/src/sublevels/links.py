"""Signing in after joining as a guest (an interim, until libcvc can re-authenticate a joined relay
connection once a credential holds a token; the spec writer's conditions of 2026-11-30, spec #72).

The app joins the relay as a guest (no bearer). When its user signs in to TX.WTF (nicotina's
sign-in, the token held by the host, never by the document), the app links its guest connection to
that account:

1. ``sublevels.link_begin`` (room-call, from the guest connection): a nonce, 192 bits from
   ``secrets``, bound to that connection's principal, used once, good for 60 s.
2. ``POST /sublevels/link {"nonce": ...}`` with the TX.WTF session as its bearer, which the host
   adds (``auth: <credential>``) on the TX.WTF origin, where the hub serves this route beside
   TX.WTF's own (or on its own HTTP API). The hub checks the session with TX.WTF and links the
   connection to the account. A nonce that is unknown, used, expired, or whose connection has
   gone is refused, and the route is rate-limited per address and per account.

From then on the hub treats that connection as the account: :meth:`Links.acting` is what every
staff and admin function asks (rpc.py), and it fails closed. A link ends on sign-out
(``sublevels.unlink``), when TX.WTF no longer knows the session (checked again at least every
``RECHECK`` seconds, on the next call that needs it), and when the connection goes.

**A principal used again** (the spec writer's review, 2026-11-30): behind the site's proxy a
guest's principal is ``guest:ws:127.0.0.1:<ephemeral port>``, and a port comes back. So:

- a principal the relay admits again (the authenticate hook, :meth:`Links.forget`), or one heard
  from after more than ``IDLE`` seconds of quiet, loses any link it held; and
- the link answers the linking request with a secret (192 bits), which only that app holds. It
  sends it with every call (a last argument ``{"__link": secret}``, rpc.py), and a linked
  principal's call without it, or with a wrong one, acts as the guest.

**The connection's going.** pycvc 4.0.11 tells the program nothing when a relay connection
closes, and a guest's principal is its connection's (``guest:<transport>:<peer>``: a new
connection is a new principal, so a link can't pass to another connection). The app calls
``sublevels.whoami`` every 30 s, and every call refreshes the connection's ``seen``; a connection
not seen for ``IDLE`` seconds is taken as gone, and its link and nonces with it.
"""

import hmac
import ipaddress
import logging
import os
import secrets
import time
from typing import Awaitable, Callable

from .identity import signed_in
from .nmdc.limits import Window, client_group

log = logging.getLogger("sublevels.links")

NONCE_TTL = 60.0  # seconds a nonce is good for
RECHECK = 60.0  # seconds between checks of a linked session with TX.WTF
IDLE = 120.0  # a connection not heard from for this long is taken as gone (the app beats every 30)
PER_ADDRESS = (10, 60.0)  # link attempts a minute from one address
PER_ACCOUNT = (10, 60.0)  # and for one account
MAX = 4096  # links, nonces and connections seen, each


class LinkError(ValueError):
    """Why a link was refused (said to the caller as it is: no secret in it)."""


def parse_peer(peer: str) -> tuple[str, int | None]:
    """A relay connection's peer (``ipv4:1.2.3.4:5678``, ``ipv6:[::1]:5678``, ``1.2.3.4:5678``) as
    (address, port)."""
    p = peer.split(":", 1)[1] if peer.startswith(("ipv4:", "ipv6:")) else peer
    host, sep, port = p.rpartition(":")
    if not sep:
        return p, None
    return host.strip("[]"), int(port) if port.isdigit() else None


def _loopback(address: str) -> bool:
    try:
        a = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped is not None:
        a = a.ipv4_mapped  # a dual-stack socket's IPv4 peer, ::ffff:127.0.0.1
    return a.is_loopback


class Links:
    """The guest link, and the relay connections' rows in the connection log (D13, IDENTITY.md
    §3.8): a row is opened when the authenticate hook admits a connection (:meth:`admit`), takes
    the account when the connection links (and loses it at sign-out), and is written when it
    closes: when the same principal and peer are admitted again, or after ``IDLE`` seconds with no
    call (``quiet``), until libcvc has a close hook (transfix/libcvc#1653)."""

    def __init__(self, check_session: Callable[[str], Awaitable[dict | None]], *,
                 clock=time.monotonic, oplog=None, relay_log=None, name_of=None, wall=time.time):
        """``check_session(token)``: the account's principal for a TX.WTF session, or None
        (identity.Authenticator.session). ``oplog(action, actor, target, reason)``: the hub's
        operator log, for links of op and admin accounts. ``relay_log(row)``: a closed relay
        connection's row (Hub.log_relay); ``name_of(pid)``: the name a guest chats under."""
        self.check_session = check_session
        self.clock = clock
        self.wall = wall
        self.oplog = oplog
        self.relay_log = relay_log
        self.name_of = name_of or (lambda pid: "")
        self.on_change: Callable[[str], None] | None = None  # (pid): a link began or ended (scope.py)
        self.rows: dict[tuple[str, str], dict] = {}  # (principal id, transport:peer) -> open row
        self.nonces: dict[str, tuple[str, float]] = {}  # nonce -> (guest principal id, made at)
        self.links: dict[str, dict] = {}  # guest principal id -> {principal, token, checked}
        self.seen: dict[str, float] = {}  # principal id -> when it last called
        self._by_address: dict[str, Window] = {}
        self._by_account: dict[str, Window] = {}

    # -- the guest connection's side (room-call) ---------------------------------------------------

    def touch(self, pid: str) -> None:
        """A call from ``pid``: it is still connected."""
        if pid:
            self.seen[pid] = self.clock()
            if len(self.seen) > MAX:
                self._sweep()

    def begin(self, pid: str) -> str:
        """A nonce for the guest connection ``pid`` to link with."""
        if not pid or pid.startswith(("txwtf:", "account:")):
            raise LinkError("this connection is not a guest's")
        self.touch(pid)
        nonce = secrets.token_urlsafe(24)  # 192 bits
        self.nonces[nonce] = (pid, self.clock())
        if len(self.nonces) > MAX:
            self._sweep()
        return nonce

    def admit(self, principal: dict, transport: str, peer: str) -> None:
        """The relay admitted a connection (the authenticate hook): its row is opened, and a guest
        principal used again loses any link it held. The same principal and peer admitted again
        close the old row first."""
        pid = str(principal.get("id") or "")
        who = f"{transport}:{peer}"
        old = self.rows.pop((pid, who), None)
        if old is not None:  # closed as it was, its account still on it
            self._close(old, "admitted again")
        if not pid.startswith("txwtf:"):
            self.forget(pid)
        address, port = parse_peer(peer)
        signed_in = pid.startswith("txwtf:")
        self.rows[(pid, who)] = {
            "pid": pid, "opened_at": round(self.wall(), 3), "online_at": round(self.wall(), 3),
            "address": address, "port": port, "protocol": "relay", "client": transport or "relay",
            "account": str(principal.get("name") or "") if signed_in else None,
            "nick": str(principal.get("name") or "") if signed_in else None}
        if len(self.rows) > MAX:
            self._close(self.rows.pop(next(iter(self.rows))), "too many open")
        self.touch(pid)

    def _close(self, row: dict, reason: str) -> None:
        row = dict(row, closed_at=round(self.wall(), 3), close_reason=reason)
        if not row.get("nick"):
            row["nick"] = self.name_of(row["pid"]) or None
        if self.relay_log is not None:
            try:
                self.relay_log(row)
            except Exception:
                log.exception("links: writing a relay connection's row failed")

    def _rows_of(self, pid: str) -> list[dict]:
        return [r for (p, _), r in self.rows.items() if p == pid]

    def open_rows(self) -> list[dict]:
        """The relay connections open now, for the live views."""
        return [dict(r) for r in self.rows.values()]

    def forget(self, pid: str) -> None:
        """The relay admitted ``pid`` again: a new connection, which inherits nothing."""
        self.unlink(pid, "admitted again")
        self.seen.pop(pid, None)
        for n in [n for n, (p, _) in self.nonces.items() if p == pid]:
            del self.nonces[n]

    def unlink(self, pid: str, why: str = "signed out") -> bool:
        link = self.links.pop(pid, None)
        if link is not None:
            log.info("links: %s is no longer %s (%s)", pid, link["principal"].get("name"), why)
            self._record("unlink", link["principal"], pid, why)
            for r in self._rows_of(pid):  # signing out clears the account on the open row
                r["account"] = None
            self._changed(pid)
        return link is not None

    # -- the HTTP side -----------------------------------------------------------------------------

    async def link(self, nonce: str, token: str, address: str) -> dict:
        """Link the connection that asked for ``nonce`` to the TX.WTF session ``token``. Returns
        the account's principal; raises LinkError."""
        now = self.clock()
        w = self._by_address.setdefault(client_group(address) or "?", Window(*PER_ADDRESS))
        if not w.allow(now):
            raise LinkError("too many link attempts from this address: wait a minute")
        got = self.nonces.pop(str(nonce or ""), None)  # used once, right or wrong
        if got is None:
            raise LinkError("unknown or used link code")
        pid, made = got
        if now - made > NONCE_TTL:
            raise LinkError("the link code expired: ask for a new one")
        if now - self.seen.get(pid, -1e18) > IDLE:
            raise LinkError("the connection that asked for this code has gone")
        if not token:
            raise LinkError("no signed-in session")
        principal = await self.check_session(token)
        if principal is None:
            raise LinkError("this session is unknown here: sign in again")
        acct = str(principal.get("id"))
        a = self._by_account.setdefault(acct, Window(*PER_ACCOUNT))
        if not a.allow(now):
            raise LinkError("too many link attempts for this account: wait a minute")
        secret = secrets.token_urlsafe(24)
        self.links[pid] = {"principal": dict(principal), "token": token, "checked": now,
                           "secret": secret}
        if len(self.links) > MAX:
            self._sweep()
        log.info("links: %s is now %s (%s)", pid, principal.get("name"),
                 ", ".join(principal.get("roles") or ()) or "no roles")
        self._record("link", principal, pid, "")
        # The open row takes the account (an account's only, as admit stamps it: a TX.WTF guest,
        # DM3c, stays a guest's row, keyed by its client id, not an "account:" person in the
        # people log), and the real address.
        for r in self._rows_of(pid):
            if signed_in(acct):
                r["account"] = str(principal.get("name") or "")
            if address and _loopback(r.get("address") or "") and not _loopback(address):
                r["address"], r["port"] = address, None
        self._changed(pid)
        return {**principal, "link_secret": secret}

    # -- what the hub's functions ask --------------------------------------------------------------

    async def acting(self, principal: dict | None, secret: str | None = None) -> dict:
        """Who a call's connection is: its own principal, or the account it is linked to, when the
        call carries the link's ``secret``, its session checked again at least every RECHECK
        seconds. Fails closed: anything unsure is the connection's own (a guest's) principal."""
        p = dict(principal or {})
        pid = str(p.get("id") or "")
        now = self.clock()
        if pid in self.links and now - self.seen.get(pid, -1e18) > IDLE:
            self.unlink(pid, "quiet too long: another connection, perhaps")  # before touch()
        self.touch(pid)
        link = self.links.get(pid)
        if link is None:
            return p
        if not secret or not hmac.compare_digest(str(secret), link["secret"]):
            return p  # not the linking app's call
        if now - link["checked"] >= RECHECK:
            try:
                fresh = await self.check_session(link["token"])
            except Exception:  # TX.WTF can't say: not trusted
                fresh = None
            if fresh is None or str(fresh.get("id")) != str(link["principal"].get("id")):
                self.unlink(pid, "the session ended")
                return p
            link.update(principal=dict(fresh), checked=now)
        return {**link["principal"], "via": pid}

    # -- housekeeping ------------------------------------------------------------------------------

    def _sweep(self) -> None:
        now = self.clock()
        for n, (_, made) in list(self.nonces.items()):
            if now - made > NONCE_TTL:
                del self.nonces[n]
        for pid, t in list(self.seen.items()):
            if now - t > IDLE:
                del self.seen[pid]
                self.unlink(pid, "the connection went")
                for key in [k for k in self.rows if k[0] == pid]:
                    self._close(self.rows.pop(key), "quiet")
        for d in (self.nonces, self.seen, self._by_address, self._by_account):
            while len(d) > MAX:
                d.pop(next(iter(d)))

    def sweep(self) -> None:
        """Drop expired nonces, and the links of connections gone quiet (call it every minute)."""
        self._sweep()

    def _changed(self, pid: str) -> None:
        """What PID's connection reads follows its link (its account's Files results, scope.py)."""
        if self.on_change is not None:
            try:
                self.on_change(pid)
            except Exception:  # noqa: BLE001 - the link stands or ends as it did
                log.exception("links: telling of %s's link failed", pid)

    def _record(self, action: str, principal: dict, pid: str, why: str) -> None:
        roles = set(principal.get("roles") or ())
        if self.oplog is not None and roles & {"op", "admin"}:
            self.oplog(action, str(principal.get("name") or principal.get("id")), pid, why)

    def stats(self) -> dict:
        return {"links": len(self.links), "nonces": len(self.nonces), "seen": len(self.seen),
                "relay_connections": len(self.rows)}


def client_address(request, hops: int | None = None) -> str:
    """The caller's address: the connection's, or behind proxies on this host (the site's Apache)
    the X-Forwarded-For entry the last trusted proxy appended. A proxy appends the peer it saw, so
    with ``hops`` trusted proxies (SUBLEVELS_PROXY_HOPS, default 1) that is the ``hops``-th entry
    from the end; anything before it is the client's own to write, and never trusted."""
    peer = request.client.host if request.client else ""
    forwarded = request.headers.get("x-forwarded-for")
    if not forwarded or not _loopback(peer):
        return peer
    if hops is None:
        hops = int(os.environ.get("SUBLEVELS_PROXY_HOPS") or 1)
    entries = [e.strip() for e in forwarded.split(",") if e.strip()]
    if hops < 1 or len(entries) < hops:
        return peer
    return entries[-hops]


def install(app, service) -> None:
    """``POST /sublevels/link`` on ``app`` (the hub's HTTP API, or the embedded TX.WTF's app, the
    origin the app's sign-in credential is bound to)."""
    from fastapi import Body, HTTPException, Request

    @app.post("/sublevels/link")
    async def sublevels_link(request: Request, nonce: str = Body(..., embed=True)) -> dict:
        links = getattr(service, "links", None)
        if links is None:
            raise HTTPException(404, "this hub has no website to link to")
        auth = request.headers.get("authorization") or ""
        token = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
        try:
            p = await links.link(nonce, token, client_address(request))
        except LinkError as e:
            raise HTTPException(403, str(e))
        return {"ok": True, "name": p.get("name"), "roles": list(p.get("roles") or ()),
                "link_secret": p["link_secret"]}  # to the linking app only (rpc.LINK_ARG)
