"""TX.WTF's accounts for NMDC clients (P2 §4, ID-D3, spec #112; Joe, 2026-12-01: TX.WTF stays
unaware of the hub, with no hub features in it and no circular dependency).

When the hub has a TX.WTF (embedded, or the one it is configured with), its accounts are TX.WTF's
and nobody else's: hub-local accounts are inactive (server.py warns, naming them). The hub only
calls TX.WTF's own HTTP API, over loopback when it is embedded, and imports nothing from it:

- **A registered nick is a TX.WTF username** (P2 §3): from the cached list (#94), or, without one,
  ``GET /.well-known/webfinger?resource=acct:<nick>@<domain>`` (200: an account; 404: not).
- **``$GetPass``** over TLS only, always (P2 §4; Joe, 2026-12-11: "TX.WTF accounts stay TLS"): the
  password is the account's website password too. A plain login gets a bot line and ``$ForceMove``
  to the hub's nmdcs:// address (hub.py); ``password_requires_tls`` and ``plain_password_warning``
  are for the hub's own accounts only.
- **The account's own spelling.** TX.WTF matches a username exactly and the hub folds nicks, so the
  login is sent as the list spells the account (``ReservedNames.spelling``: ``TFX`` is ``tfx``).
- **On ``$MyPass``,** off the hub's loop: ``POST /user/login`` ``{username, password,
  expire_delta}`` with ``X-Forwarded-For: <the client's address>``, so TX.WTF's per-address limit
  counts the user. A session token is in; any error is ``$BadPass`` (one generic line); TX.WTF asking
  for email two-factor gets :func:`two_factor_line` first.
- **The token** is that connection's alone, in memory (the session's ``grant``): never on disk, in
  the database, a log or a capture. Roles come from ``GET /user/`` with it (identity.roles_of: a
  site admin is ``admin``, groups map through ``SUBLEVELS_TXWTF_ROLES``). The same ``GET /user/``
  every ``RECHECK`` seconds: a 401 (revoked, expired, account disabled) closes the login with
  :func:`ended_line`'s line, and so does the session's end (``expires``; no renewal without the
  password).
  ``POST /user/logout`` when the connection closes.
- **The password** passes through to TX.WTF only, never stored, logged or captured.
- **The lines name the site by its host** (``host``: identity.provider_host; Joe, 2026-12-12),
  never as "TX.WTF": the account is the one at that host. With no host known, they name none.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlsplit

from ..identity import roles_of
from ..reserved import fold

log = logging.getLogger("sublevels.accounts")

RECHECK = 300.0  # seconds between re-checks of each login's session (GET /user/)
SESSION_SECONDS = 43200  # txwtf_session_seconds' default: 12 hours
LOOKUP_TTL = 60.0  # seconds a webfinger answer is kept
TIMEOUT = 5.0


def two_factor_line(host: str = "") -> str:
    """The bot's line before ``$BadPass`` for an account that signs in with an emailed code, which
    no DC client can answer: where to turn it off is the account's site, ``host``."""
    return ("This account uses email two-factor sign-in, which DC clients can't answer. Use the "
            f"sublevels app, or turn it off{f' at {host}' if host else ''}.")


def ended_line(host: str = "") -> str:
    """The bot's line when a login's session at ``host`` ends (revoked, expired, or the account
    disabled) and the hub closes it."""
    if host:
        return f"Your session on {host} ended. Reconnect to sign in again."
    return "Your sign-in ended. Reconnect to sign in again."


@dataclass
class Grant:
    """A login's TX.WTF session (truthy): its token, held here only."""
    token: str = field(repr=False)
    username: str
    roles: list[str]
    expires: float | None = None  # epoch seconds, from the login's answer
    user_id: str = ""  # the account's TX.WTF id, from GET /user/: its user row's ``account`` (DM1)


class Denied:
    """A refused login (falsy), with a bot line to say first, if any."""

    def __init__(self, message: str = ""):
        self.message = message

    def __bool__(self) -> bool:
        return False


def _epoch(value: Any) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


class TxwtfAccounts:
    """The hub's ``Accounts`` (hub.py) from TX.WTF, over HTTP at ``base_url``. ``names``: the
    reserved TX.WTF usernames (reserved.ReservedNames); ``roles``: SUBLEVELS_TXWTF_ROLES's
    mapping; ``host``: the host its lines name the site by ("" for none); ``transport``: an
    httpx transport (tests)."""

    source = "txwtf"

    def __init__(self, base_url: str, names=None, roles: dict[str, str] | None = None, *,
                 domain: str = "", host: str = "", session_seconds: int = SESSION_SECONDS,
                 transport=None, clock=time.time, recheck: float = RECHECK):
        self.base = base_url.rstrip("/")
        self.names = names
        self.mapping = roles or {}
        self.domain = domain or (urlsplit(self.base).hostname or "")
        self.host = host
        self.session_seconds = int(session_seconds)
        self.transport = transport
        self.clock = clock
        self.recheck = recheck
        self.lookups: dict[str, tuple[bool, float]] = {}  # folded nick -> (an account?, when)
        self.roles_now: dict[str, list[str]] = {}  # folded nick -> its live login's roles
        self.hub = None  # for the re-checks' closes (server.py sets it)
        self.on_change = None
        self.timer = None
        self._loop = None

    def _client(self):
        import httpx

        return httpx.AsyncClient(timeout=TIMEOUT, transport=self.transport)

    # -- registered nicks ------------------------------------------------------------------------

    def _listed(self) -> bool:
        return self.names is not None and getattr(self.names, "known", False)

    def is_registered(self, nick: str) -> bool:
        if self._listed():
            return self.names.holds(nick)
        hit = self.lookups.get(fold(nick))
        return bool(hit and hit[0])

    def needs_lookup(self, nick: str) -> bool:
        """No list (#94) and no fresh webfinger answer for ``nick``: ask (:meth:`lookup`) first."""
        if self._listed():
            return False
        hit = self.lookups.get(fold(nick))
        return hit is None or self.clock() - hit[1] > LOOKUP_TTL

    async def lookup(self, nick: str) -> bool:
        """``GET /.well-known/webfinger``: whether ``nick`` is a TX.WTF account. An error is "no"
        (as #94 lets logins through with no list), kept briefly."""
        resource = quote(f"acct:{nick}@{self.domain}", safe=":@")
        try:
            async with self._client() as c:
                r = await c.get(f"{self.base}/.well-known/webfinger?resource={resource}")
            yes = r.status_code == 200
        except Exception as e:  # noqa: BLE001 - TX.WTF away
            log.info("accounts: webfinger for a nick failed: %s", type(e).__name__)
            yes = False
        if len(self.lookups) > 4096:
            self.lookups.pop(next(iter(self.lookups)))
        self.lookups[fold(nick)] = (yes, self.clock())
        return yes

    # -- the login ---------------------------------------------------------------------------------

    def check(self, nick: str, password: str) -> bool:
        return False  # always asked of TX.WTF, off the loop (check_async)

    async def check_async(self, nick: str, password: str, address: str = "") -> Grant | Denied:
        headers = {"X-Forwarded-For": address} if address else {}
        # TX.WTF matches a username exactly and the hub folds nicks: a client's TFX is tfx's login
        username = self.names.spelling(nick) if self._listed() else nick
        try:
            async with self._client() as c:
                r = await c.post(f"{self.base}/user/login", headers=headers, json={
                    "username": username, "password": password,
                    "expire_delta": self.session_seconds})
                body = _json(r)
                if r.status_code == 200 and body.get("two_factor_required"):
                    return Denied(two_factor_line(self.host))
                token = str(body.get("token") or "") if r.status_code == 200 else ""
                if not token:
                    return Denied()
                me = await c.get(f"{self.base}/user/", headers=_bearer(token))
                user = _json(me)
        except Exception as e:  # noqa: BLE001 - TX.WTF away: refused, never let in
            log.warning("accounts: TX.WTF's login failed: %s", type(e).__name__)
            return Denied()
        if me.status_code != 200 or fold(str(user.get("username") or "")) != fold(nick):
            await self.logout(token)
            return Denied()
        grant = Grant(token, str(user["username"]), roles_of(user, self.mapping),
                      _epoch(body.get("expires")), str(user.get("id") or ""))
        self.roles_now[fold(nick)] = grant.roles
        return grant

    def role(self, nick: str) -> str:
        roles = self.roles_now.get(fold(nick)) or ()
        return "admin" if "admin" in roles else "op" if "op" in roles else "user"

    def is_operator(self, nick: str) -> bool:
        return self.role(nick) in ("op", "admin")

    def location_exempt(self, nick: str) -> bool:
        return False

    async def logout(self, token: str) -> None:
        """``POST /user/logout``: the connection closed (or the login was refused after it)."""
        try:
            async with self._client() as c:
                await c.post(f"{self.base}/user/logout", headers=_bearer(token))
        except Exception as e:  # noqa: BLE001 - it ends by itself at its expiry
            log.info("accounts: TX.WTF's logout failed: %s", type(e).__name__)

    def closed(self, s) -> None:
        """The hub closed ``s``: its TX.WTF session ends too."""
        grant = getattr(s, "grant", None)
        if not isinstance(grant, Grant):
            return
        s.grant = None
        if self.roles_now.get(fold(s.account or "")) is grant.roles:
            self.roles_now.pop(fold(s.account), None)
        try:
            asyncio.get_running_loop().create_task(self.logout(grant.token))
        except RuntimeError:
            pass

    # -- the re-check: GET /user/ every RECHECK seconds; the session's end ------------------------

    async def recheck_now(self) -> list[str]:
        """Each TX.WTF login's session asked again: a 401 (revoked, expired, account disabled)
        closes it with :func:`ended_line`; a changed site admin or group changes its role. The
        nicks closed."""
        hub = self.hub
        if hub is None:
            return []
        closed = []
        for u in list(hub.users.values()):
            grant = getattr(u, "grant", None)
            if not isinstance(grant, Grant) or u.state == "closed":
                continue
            try:
                async with self._client() as c:
                    r = await c.get(f"{self.base}/user/",
                                    headers=_bearer(grant.token, getattr(u, "ip", "")))
            except Exception as e:  # noqa: BLE001 - TX.WTF away: keep the login
                log.info("accounts: re-checking a session failed: %s", type(e).__name__)
                continue
            if r.status_code == 401:
                self.end(u)
                closed.append(u.nick)
            elif r.status_code == 200:
                roles = roles_of(_json(r), self.mapping)
                if roles != grant.roles:
                    grant.roles = roles
                    self.roles_now[fold(u.account)] = roles
                    hub.refresh_roles()
        return closed

    async def still_valid(self, grant, address: str = "") -> bool | None:
        """Whether ``grant``'s session still holds, asked as the re-check asks (``GET /user/``):
        False on a 401, None when TX.WTF doesn't answer (txwtf_dms, after a 401 of its own)."""
        try:
            async with self._client() as c:
                r = await c.get(f"{self.base}/user/", headers=_bearer(grant.token, address))
        except Exception as e:  # noqa: BLE001 - TX.WTF away: not known
            log.info("accounts: re-checking a session failed: %s", type(e).__name__)
            return None
        if r.status_code == 401:
            return False
        return True if r.status_code == 200 else None

    def end(self, u) -> None:
        """``u``'s TX.WTF session ended: the bot says so, and the login closes."""
        hub = self.hub
        if hub is None or u.state == "closed":
            return
        hub.bot_say(u, ended_line(self.host))
        hub.oplog("txwtf_session_ended", "hub", u.nick, "")
        hub.close(u, "TX.WTF session ended")

    def start(self, call_later, loop=None) -> None:
        self._loop = loop or asyncio.get_event_loop()

        def again():
            self._loop.create_task(self.recheck_now())
            self.timer = call_later(self.recheck, again)
        self.timer = call_later(self.recheck, again)

    def stop(self) -> None:
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None


def _bearer(token: str, address: str = "") -> dict:
    """The session's header, with the login's own address in ``X-Forwarded-For`` as its login
    sent it: TX.WTF trusts that from loopback and private addresses, so each login is charged to
    its own address rather than every login to the hub's (CLIENT_DMS's known limit, #208)."""
    h = {"Authorization": f"Bearer {token}"}
    if address:
        h["X-Forwarded-For"] = address
    return h


def _json(r) -> dict:
    try:
        body = r.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}
