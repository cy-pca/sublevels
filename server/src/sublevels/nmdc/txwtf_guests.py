"""The hub's NMDC guests as TX.WTF guests (DM3b, docs/CLIENT_DMS.md §2), so their private messages
with TX.WTF accounts are those accounts' TX.WTF conversations too (txwtf_dms.py).

- **The service account.** The hub signs its guests in as an account holding TX.WTF's
  ``GuestLoginAsHub`` (``SUBLEVELS_TXWTF_HUB_ACCOUNT``, its password in
  ``SUBLEVELS_TXWTF_HUB_PASSWORD`` or a file named by ``SUBLEVELS_TXWTF_HUB_PASSWORD_FILE``; the
  site's admin creates it). It logs in when a guest first needs it (``POST /user/login``), its
  session in memory only, and again on a 401 or near its end.
- **A guest per NMDC session.** Each NMDC guest, once online, is signed in as a TX.WTF guest of
  its own: ``POST /guest/login/hub {client_id: "<its client id>.<16 random hex>"}``, made at its
  login, with the guest's own address in ``X-Forwarded-For``. Nothing carries across sessions: the
  hub's client id hashes the address alone, so a key on the address and nick would let a later
  user of the nick behind the same NAT, CGNAT or /64 inherit someone else's conversations. The
  guest's session (``Session.txwtf_guest``, memory only) is signed in again before it ends, with
  the same client id, and logged out when the NMDC session closes.
- **What it's for.** With it, the guest's ``$To:`` to a TX.WTF account goes into their TX.WTF
  conversation, the account's answers come to the guest's DC client, and refusals (a block,
  ``dms.guests``) are bot lines: DM3a's bridge, with the guest's session. A ``$To:`` between two
  NMDC guests stays NMDC's: neither has an app to read it in. The guest's row carries its TX.WTF
  account while the session holds, so the app's Message opens the TX.WTF conversation.
- **Never in the clear.** The service account's password goes over ``https://``, or plain
  ``http://`` to loopback only (an embedded TX.WTF): to any other ``http://`` TX.WTF it doesn't
  log in, and says so once.
- **A cap** (``SUBLEVELS_TXWTF_GUESTS_MAX``, default 200, read at start): each TX.WTF guest
  session is a session, an event socket and its looks on TX.WTF's per-address budgets. Past the
  cap a new guest stays NMDC's (logged once each time the cap is first reached), and a freed
  slot goes to the next guest who logs in.
- **Without it** (no service account, or TX.WTF refusing it), guests are as before.

Neither the password nor a token is ever logged.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import secrets
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from .txwtf_accounts import _epoch

log = logging.getLogger("sublevels.txwtf_guests")

TIMEOUT = 5.0
RENEW = 300.0  # seconds before a guest's session ends that it's signed in again
SERVICE_MARGIN = 60.0  # seconds before the service account's session ends that it logs in again
SERVICE_SECONDS = 86400  # the service account's session, asked for at each login
GUESTS_MAX = 200  # TX.WTF guest sessions at once (SUBLEVELS_TXWTF_GUESTS_MAX)


@dataclass
class GuestGrant:
    """An NMDC guest's TX.WTF guest session (truthy): its token, held here only."""

    token: str
    user_id: str
    username: str
    expires: float | None
    client_id: str

    def __repr__(self) -> str:  # never the token
        return f"GuestGrant(user_id={self.user_id!r}, username={self.username!r})"


class HubGuests:
    """NMDC guests as TX.WTF guests for ``hub`` (nmdc.Hub), through ``accounts``'s TX.WTF (its
    base URL and transport) and the service account ``username``/``password``."""

    def __init__(self, hub, accounts, username: str, password: str, *, clock=time.time,
                 rand=secrets.token_hex, max_guests: int = GUESTS_MAX):
        self.hub = hub
        self.max_guests = max_guests
        self.held: set[int] = set()  # sessions (by id) holding a guest session, or signing in
        self.full = False  # the cap is reached (said once each time it's first reached)
        self.accounts = accounts
        self.username = username
        self._password = password
        self.clock = clock
        self.rand = rand
        self._token = ""  # the service account's session: memory only
        self._expires = 0.0
        self._lock = asyncio.Lock()
        self.timers: dict[int, object] = {}  # session id -> its guest session's renewal
        self.tasks: set[asyncio.Task] = set()
        self.warned = ""  # the last trouble logged, so it's logged once

    # -- the hub's calls ---------------------------------------------------------------------------

    def online(self, s) -> None:
        """NMDC guest ``s`` is online: sign it in as a TX.WTF guest of its own."""
        if getattr(s, "grant", None) is not None or getattr(s, "txwtf_guest", None) is not None \
                or s.id in self.held:
            return
        if len(self.held) >= self.max_guests:
            if not self.full:
                self.full = True
                log.warning("txwtf guests: %d TX.WTF guest sessions, the cap "
                            "(SUBLEVELS_TXWTF_GUESTS_MAX): new NMDC guests stay NMDC's until one "
                            "leaves", self.max_guests)
            return
        self.held.add(s.id)
        if self._spawn(self._sign_in(s, f"{s.identity}.{self.rand(8)}")) is None:
            self._release(s)

    def closed(self, s) -> None:
        """``s`` left: its guest session ends."""
        t = self.timers.pop(s.id, None)
        if t is not None:
            t.cancel()
        self._release(s)
        g = getattr(s, "txwtf_guest", None)
        s.txwtf_guest = None
        if g is not None:
            self._spawn(self._logout(g, getattr(s, "ip", "")))

    def _release(self, s) -> None:
        """``s``'s slot under the cap is free: the next guest who logs in takes it."""
        self.held.discard(s.id)
        if len(self.held) < self.max_guests:
            self.full = False

    def renew(self, s) -> None:
        """``s``'s guest session was refused (a 401): signed in again, with the same client id."""
        g = getattr(s, "txwtf_guest", None)
        if g is not None and self._current(s):
            self._spawn(self._sign_in(s, g.client_id))

    # -- signing in --------------------------------------------------------------------------------

    def _current(self, s) -> bool:
        return self.hub.users.get(getattr(s, "key", None)) is s

    async def _sign_in(self, s, client_id: str) -> None:
        g = await self._guest_login(s, client_id)
        if g is None:
            if getattr(s, "txwtf_guest", None) is None:
                self._release(s)  # no guest session: its slot is free
            return
        if not self._current(s):  # it left meanwhile
            self._release(s)
            await self._logout(g, getattr(s, "ip", ""))
            return
        first = getattr(s, "txwtf_guest", None) is None
        s.txwtf_guest = g
        self._schedule(s, g)
        if first:
            log.info("txwtf guests: %s is a TX.WTF guest (%s) for this session", s.nick,
                     g.username)
            self.hub._dirty()  # its row carries the guest's account now
        if self.hub.txwtf_dms is not None:
            self.hub.txwtf_dms.opened(s)  # its first look and its event socket (another, renewed)

    def _schedule(self, s, g: GuestGrant) -> None:
        old = self.timers.pop(s.id, None)
        if old is not None:
            old.cancel()
        if g.expires is None:
            return
        delay = max(30.0, g.expires - self.clock() - RENEW)
        self.timers[s.id] = self.hub.call_later(delay, lambda: self.renew(s))

    async def _guest_login(self, s, client_id: str) -> GuestGrant | None:
        """``POST /guest/login/hub`` for ``client_id``, as the service account; a 401 logs it in
        again once."""
        for attempt in (1, 2):
            token = await self._service()
            if not token:
                return None
            h = {"Authorization": f"Bearer {token}"}
            ip = getattr(s, "ip", "")
            if ip:
                h["X-Forwarded-For"] = ip
            try:
                async with self._client() as c:
                    r = await c.post(f"{self.accounts.base}/guest/login/hub", headers=h,
                                     json={"client_id": client_id})
            except Exception as e:  # noqa: BLE001 - TX.WTF away: the guest stays as before
                self._warn(f"TX.WTF didn't answer a guest sign-in ({type(e).__name__})")
                return None
            if r.status_code == 401 and attempt == 1:
                self._token = ""  # its session ended: log in again, once
                continue
            if r.status_code != 200:
                self._warn(f"TX.WTF refused a guest sign-in ({r.status_code}): "
                           "guests stay NMDC's")
                return None
            d = _json(r)
            user = d.get("user") if isinstance(d.get("user"), dict) else {}
            if not d.get("token") or user.get("id") is None:
                return None
            self.warned = ""
            return GuestGrant(token=str(d["token"]), user_id=str(user["id"]),
                              username=str(user.get("username") or ""),
                              expires=_epoch(d.get("expires")), client_id=client_id)
        return None

    async def _service(self) -> str:
        """The service account's session token, logging in when there's none or it's near its
        end; "" when it can't."""
        async with self._lock:
            if self._token and self.clock() < self._expires - SERVICE_MARGIN:
                return self._token
            if not safe_for_password(self.accounts.base):
                self._warn("the service account needs https:// for a TX.WTF not on this host: "
                           "guests stay NMDC's")
                return ""
            try:
                async with self._client() as c:
                    r = await c.post(f"{self.accounts.base}/user/login", json={
                        "username": self.username, "password": self._password,
                        "expire_delta": SERVICE_SECONDS})
            except Exception as e:  # noqa: BLE001 - TX.WTF away
                self._warn(f"the service account {self.username} couldn't log in "
                           f"({type(e).__name__})")
                return ""
            d = _json(r)
            if r.status_code != 200 or not d.get("token"):
                self._warn(f"the service account {self.username} couldn't log in "
                           f"({r.status_code}): guests stay NMDC's")
                return ""
            self._token = str(d["token"])
            self._expires = _epoch(d.get("expires")) or (self.clock() + SERVICE_SECONDS)
            return self._token

    async def _logout(self, g: GuestGrant, ip: str) -> None:
        h = {"Authorization": f"Bearer {g.token}"}
        if ip:
            h["X-Forwarded-For"] = ip
        try:
            async with self._client() as c:
                await c.post(f"{self.accounts.base}/user/logout", headers=h)
        except Exception as e:  # noqa: BLE001 - it ends by itself at its expiry
            log.info("txwtf guests: a guest's logout failed: %s", type(e).__name__)

    # -- helpers -----------------------------------------------------------------------------------

    def _warn(self, what: str) -> None:
        if what != self.warned:
            self.warned = what
            log.warning("txwtf guests: %s", what)

    def _client(self):
        import httpx
        return httpx.AsyncClient(timeout=TIMEOUT, transport=self.accounts.transport)

    def _spawn(self, coro):
        try:
            t = asyncio.get_running_loop().create_task(coro)
        except RuntimeError:
            coro.close()
            return None
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)
        return t


def _json(r) -> dict:
    try:
        d = r.json()
    except ValueError:
        return {}
    return d if isinstance(d, dict) else {}


def safe_for_password(base: str) -> bool:
    """Whether a password may go to TX.WTF at ``base``: over https://, or plain http:// to
    loopback only (an embedded TX.WTF)."""
    u = urlsplit(base)
    if u.scheme == "https":
        return True
    if u.scheme != "http":
        return False
    host = (u.hostname or "").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def guests_max(env) -> int:
    """``SUBLEVELS_TXWTF_GUESTS_MAX`` (read at start): TX.WTF guest sessions at once; GUESTS_MAX
    when unset or not a number."""
    raw = env.get("SUBLEVELS_TXWTF_GUESTS_MAX", "").strip()
    if not raw:
        return GUESTS_MAX
    try:
        return max(0, int(raw))
    except ValueError:
        log.warning("txwtf guests: SUBLEVELS_TXWTF_GUESTS_MAX=%r isn't a number: %d", raw,
                    GUESTS_MAX)
        return GUESTS_MAX


def service_password(env) -> str:
    """The service account's password: ``SUBLEVELS_TXWTF_HUB_PASSWORD``, else the first line of
    the file ``SUBLEVELS_TXWTF_HUB_PASSWORD_FILE`` names (a systemd credential, say); "" for
    none."""
    pw = env.get("SUBLEVELS_TXWTF_HUB_PASSWORD", "")
    path = env.get("SUBLEVELS_TXWTF_HUB_PASSWORD_FILE", "")
    if not pw and path:
        try:
            with open(path, encoding="utf-8") as f:
                pw = f.readline().rstrip("\r\n")
        except OSError as e:
            log.warning("txwtf guests: the service account's password file can't be read (%s)",
                        type(e).__name__)
    return pw
