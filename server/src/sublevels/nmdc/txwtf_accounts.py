"""TX.WTF's accounts for NMDC clients (I3: docs/IDENTITY.md §3 "Vanilla NMDC clients", ID-D3,
P2 §4, #109).

When the hub has a TX.WTF (embedded, or the one it is configured with), its accounts are TX.WTF's
and nobody else's: hub-local accounts are inactive (server.py warns, naming them). Every TX.WTF
username is a registered nick: ``$ValidateNick`` gets ``$GetPass``, over TLS only
(``password_requires_tls``), and ``$MyPass`` is an **NMDC app password** made in TX.WTF (txwtf T2),
never the account's own password. The check runs off the hub's loop (``check_async``); a wrong
one gets ``$BadPass`` and P2 §4's rate limit, as for hub-local accounts. Roles come from TX.WTF as
the relay's hook gives them (identity.roles_of: a site admin is ``admin``,
``SUBLEVELS_TXWTF_ROLES`` maps groups to ``op`` or ``admin``).

Each account's logins are checked again every ``RECHECK`` seconds: one whose app password was
revoked, or whose account was disabled or removed, is closed.

TX.WTF's side is :class:`AppPasswords`:

- **in process** (:func:`in_process`), with an embedded TX.WTF: ``check_app_password(username,
  password, scope="nmdc")`` and ``app_password_valid(app_password_id)``, imported from
  ``SUBLEVELS_TXWTF_APP_PASSWORDS`` (``module`` or ``module:check,valid``);
- **over HTTP** (:func:`over_http`), with a TX.WTF elsewhere: ``POST /user/app-passwords/check``
  and ``GET /user/app-passwords/<id>/valid``, with the service's bearer
  (``SUBLEVELS_TXWTF_SERVICE_TOKEN``).

The checks answer the account (``username``, ``enabled``, ``is_admin``, ``groups``,
``app_password_id``) or None. Until txwtf ships T2, no NMDC password is accepted, and the hub
says why once.
"""

from __future__ import annotations

import importlib
import logging
from typing import Any, Awaitable, Callable, Protocol

from ..identity import roles_of
from ..reserved import fold

log = logging.getLogger("sublevels.accounts")

RECHECK = 300.0  # seconds between re-checks of the logged-in accounts' app passwords
SCOPE = "nmdc"
DEFAULT_MODULE = "txwtf.core.app_passwords"


class AppPasswords(Protocol):
    async def check(self, username: str, password: str) -> dict | None: ...

    async def valid(self, app_password_id: str) -> bool: ...


class InProcess:
    """An embedded TX.WTF's own functions."""

    def __init__(self, check: Callable[..., Awaitable[Any]],
                 valid: Callable[[str], Awaitable[Any]] | None):
        self._check = check
        self._valid = valid

    async def check(self, username: str, password: str) -> dict | None:
        got = await self._check(username, password, scope=SCOPE)
        return got if isinstance(got, dict) else None

    async def valid(self, app_password_id: str) -> bool:
        if self._valid is None or not app_password_id:
            return True  # nothing to ask: the account's own state still counts (TxwtfAccounts)
        return bool(await self._valid(app_password_id))


def in_process(spec: str = "") -> InProcess | None:
    """The embedded TX.WTF's app-password functions, or None (no T2 yet: said once)."""
    spec = spec or DEFAULT_MODULE
    module, _, names = spec.partition(":")
    check_name, _, valid_name = (names or "check_app_password,app_password_valid").partition(",")
    try:
        mod = importlib.import_module(module)
        check = getattr(mod, check_name)
    except (ImportError, AttributeError) as e:
        log.warning("accounts: TX.WTF's NMDC app passwords aren't available (%s: %s): no NMDC "
                    "password is accepted until txwtf has them (T2)", spec, type(e).__name__)
        return None
    return InProcess(check, getattr(mod, valid_name, None) if valid_name else None)


class OverHttp:
    """A TX.WTF elsewhere, with the service's bearer."""

    def __init__(self, base_url: str, token: str, post=None, get=None):
        self.base = base_url.rstrip("/")
        self.token = token
        self._post = post or _http_post
        self._get = get or _http_get

    async def check(self, username: str, password: str) -> dict | None:
        status, body = await self._post(f"{self.base}/user/app-passwords/check", self.token,
                                        {"username": username, "password": password,
                                         "scope": SCOPE})
        return body if status == 200 and isinstance(body, dict) else None

    async def valid(self, app_password_id: str) -> bool:
        if not app_password_id:
            return True
        status, body = await self._get(
            f"{self.base}/user/app-passwords/{app_password_id}/valid", self.token)
        if status == 200 and isinstance(body, dict):
            return bool(body.get("valid"))
        # gone (404, 410): revoked; anything else (TX.WTF away, a bad service token) keeps the login
        return status not in (404, 410)


def over_http(base_url: str, token: str) -> OverHttp | None:
    if not token:
        log.warning("accounts: no SUBLEVELS_TXWTF_SERVICE_TOKEN for %s: no NMDC password is "
                    "accepted", base_url)
        return None
    return OverHttp(base_url, token)


async def _http_post(url: str, token: str, body: dict) -> tuple[int, Any]:
    import httpx

    async with httpx.AsyncClient(timeout=5.0) as client:
        r = await client.post(url, json=body, headers={"Authorization": f"Bearer {token}"})
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, None


async def _http_get(url: str, token: str) -> tuple[int, Any]:
    from ..identity import _http_fetch

    return await _http_fetch(url, token)


class TxwtfAccounts:
    """The hub's ``Accounts`` (hub.py) from TX.WTF. ``names``: the reserved TX.WTF usernames
    (reserved.ReservedNames), which are the registered nicks; ``passwords``: the app-password
    checks, or None (none is accepted); ``roles``: SUBLEVELS_TXWTF_ROLES's group mapping."""

    source = "txwtf"

    def __init__(self, names, passwords: AppPasswords | None, roles: dict[str, str] | None = None,
                 recheck: float = RECHECK):
        self.names = names
        self.passwords = passwords
        self.mapping = roles or {}
        self.recheck = recheck
        self.logged: dict[str, dict] = {}  # folded nick -> {username, roles, grant}
        self.on_change = None
        self.timer = None
        self.hub = None  # for the re-check's closes (server.py sets it)

    def is_registered(self, nick: str) -> bool:
        return self.names is not None and self.names.holds(nick)

    def check(self, nick: str, password: str) -> bool:
        return False  # always asked of TX.WTF, off the loop (check_async)

    async def check_async(self, nick: str, password: str) -> bool:
        if self.passwords is None or not self.is_registered(nick):
            return False
        try:
            user = await self.passwords.check(nick, password)
        except Exception as e:  # noqa: BLE001 - TX.WTF away: refused, never let in
            log.warning("accounts: asking TX.WTF about %s failed: %s", nick, type(e).__name__)
            return False
        if not user or user.get("enabled") is False or fold(str(user.get("username") or "")) \
                != fold(nick):
            return False
        self.logged[fold(nick)] = {"username": str(user["username"]),
                                   "roles": roles_of(user, self.mapping),
                                   "grant": str(user.get("app_password_id") or "")}
        if len(self.logged) > 4096:
            self.logged.pop(next(iter(self.logged)))
        return True

    def role(self, nick: str) -> str:
        roles = self.logged.get(fold(nick), {}).get("roles") or ()
        return "admin" if "admin" in roles else "op" if "op" in roles else "user"

    def is_operator(self, nick: str) -> bool:
        return self.role(nick) in ("op", "admin")

    def location_exempt(self, nick: str) -> bool:
        return False

    # -- the re-check: revoked app passwords, disabled or removed accounts -----------------------

    async def recheck_now(self) -> list[str]:
        """Close the NMDC logins of accounts whose app password was revoked, or that TX.WTF no
        longer has (removed or disabled: gone from the reserved names). The nicks closed."""
        hub = self.hub
        if hub is None:
            return []
        closed = []
        for u in list(hub.users.values()):
            if not u.account:
                continue
            entry = self.logged.get(fold(u.account))
            why = ""
            if entry is None or not self.is_registered(u.account):
                why = "its TX.WTF account is gone"
            elif self.passwords is not None:
                try:
                    if not await self.passwords.valid(entry["grant"]):
                        why = "its NMDC app password was revoked"
                except Exception as e:  # noqa: BLE001 - TX.WTF away: keep the login
                    log.info("accounts: re-checking %s failed: %s", u.account, type(e).__name__)
            if why and u.state != "closed":
                hub.bot_say(u, f"Logged out: {why}.")
                hub.oplog("txwtf_logout", "hub", u.nick, why)
                hub.close(u, why)
                self.logged.pop(fold(u.account), None)
                closed.append(u.nick)
        return closed

    def start(self, call_later, loop=None) -> None:
        import asyncio

        self._loop = loop or asyncio.get_event_loop()

        def again():
            self._loop.create_task(self.recheck_now())
            self.timer = call_later(self.recheck, again)
        self.timer = call_later(self.recheck, again)

    def stop(self) -> None:
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
