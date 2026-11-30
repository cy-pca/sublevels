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
import logging
import secrets
import time
from typing import Awaitable, Callable

from .nmdc.limits import Window

log = logging.getLogger("sublevels.links")

NONCE_TTL = 60.0  # seconds a nonce is good for
RECHECK = 60.0  # seconds between checks of a linked session with TX.WTF
IDLE = 120.0  # a connection not heard from for this long is taken as gone (the app beats every 30)
PER_ADDRESS = (10, 60.0)  # link attempts a minute from one address
PER_ACCOUNT = (10, 60.0)  # and for one account
MAX = 4096  # links, nonces and connections seen, each


class LinkError(ValueError):
    """Why a link was refused (said to the caller as it is: no secret in it)."""


class Links:
    def __init__(self, check_session: Callable[[str], Awaitable[dict | None]], *,
                 clock=time.monotonic, oplog=None):
        """``check_session(token)``: the account's principal for a TX.WTF session, or None
        (identity.Authenticator.session). ``oplog(action, actor, target, reason)``: the hub's
        operator log, for links of op and admin accounts."""
        self.check_session = check_session
        self.clock = clock
        self.oplog = oplog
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
        if not pid or pid.startswith("txwtf:"):
            raise LinkError("this connection is not a guest's")
        self.touch(pid)
        nonce = secrets.token_urlsafe(24)  # 192 bits
        self.nonces[nonce] = (pid, self.clock())
        if len(self.nonces) > MAX:
            self._sweep()
        return nonce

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
        return link is not None

    # -- the HTTP side -----------------------------------------------------------------------------

    async def link(self, nonce: str, token: str, address: str) -> dict:
        """Link the connection that asked for ``nonce`` to the TX.WTF session ``token``. Returns
        the account's principal; raises LinkError."""
        now = self.clock()
        w = self._by_address.setdefault(address or "?", Window(*PER_ADDRESS))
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
            raise LinkError("no TX.WTF session")
        principal = await self.check_session(token)
        if principal is None:
            raise LinkError("TX.WTF does not know this session")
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
                self.unlink(pid, "the TX.WTF session ended")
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
        for d in (self.nonces, self.seen, self._by_address, self._by_account):
            while len(d) > MAX:
                d.pop(next(iter(d)))

    def sweep(self) -> None:
        """Drop expired nonces, and the links of connections gone quiet (call it every minute)."""
        self._sweep()

    def _record(self, action: str, principal: dict, pid: str, why: str) -> None:
        roles = set(principal.get("roles") or ())
        if self.oplog is not None and roles & {"op", "admin"}:
            self.oplog(action, str(principal.get("name") or principal.get("id")), pid, why)

    def stats(self) -> dict:
        return {"links": len(self.links), "nonces": len(self.nonces), "seen": len(self.seen)}


def client_address(request) -> str:
    """The caller's address: the connection's, or behind a proxy on this host (the site's Apache),
    the first X-Forwarded-For hop."""
    peer = request.client.host if request.client else ""
    if peer in ("127.0.0.1", "::1") and request.headers.get("x-forwarded-for"):
        return request.headers["x-forwarded-for"].split(",")[0].strip()
    return peer


def install(app, service) -> None:
    """``POST /sublevels/link`` on ``app`` (the hub's HTTP API, or the embedded TX.WTF's app, the
    origin the app's sign-in credential is bound to)."""
    from fastapi import Body, HTTPException, Request

    @app.post("/sublevels/link")
    async def sublevels_link(request: Request, nonce: str = Body(..., embed=True)) -> dict:
        links = getattr(service, "links", None)
        if links is None:
            raise HTTPException(404, "this hub has no TX.WTF to link to")
        auth = request.headers.get("authorization") or ""
        token = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
        try:
            p = await links.link(nonce, token, client_address(request))
        except LinkError as e:
            raise HTTPException(403, str(e))
        return {"ok": True, "name": p.get("name"), "roles": list(p.get("roles") or ()),
                "link_secret": p["link_secret"]}  # to the linking app only (rpc.LINK_ARG)
