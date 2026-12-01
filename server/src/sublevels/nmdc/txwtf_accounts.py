"""TX.WTF's accounts for NMDC clients (I3: docs/IDENTITY.md §3 "Vanilla NMDC clients", ID-D3,
P2 §4, #109).

When the hub has a TX.WTF (embedded, or the one it is configured with), its accounts are TX.WTF's
and nobody else's: hub-local accounts are inactive (server.py warns, naming them). Every TX.WTF
username is a registered nick: ``$ValidateNick`` gets ``$GetPass``, over TLS only
(``password_requires_tls``), and ``$MyPass`` is an **NMDC app password** made in TX.WTF (txwtf T2,
cy-pca/txwtf#25), never the account's own password. The check runs off the hub's loop
(``check_async``); a wrong one gets ``$BadPass`` and P2 §4's rate limit, as for hub-local
accounts. Roles are the relay hook's: a TX.WTF site admin (``is_admin``, where T2 gives it) is
``admin``, and groups map through ``SUBLEVELS_TXWTF_ROLES`` (``group=op|admin``).

TX.WTF's side (:class:`AppPasswords`):

- **in process**, with an embedded TX.WTF (:func:`in_process`): ``check_app_password(username,
  password, scope="nmdc")`` (an ``AppPasswordAccount`` or None), and revocations pushed to the hub
  as they happen (``add_revocation_listener``): a revoked app password closes its logins, a
  disabled account all of its logins;
- **over HTTP**, with a TX.WTF elsewhere (:func:`over_http`): ``POST /oauth/app-passwords/check``
  (form fields), authenticated as the hub's confidential OAuth client
  (``SUBLEVELS_TXWTF_CLIENT_ID`` and ``SUBLEVELS_TXWTF_CLIENT_SECRET_FILE``). TX.WTF has no route
  to ask whether an app password is still good, so an external hub learns of a revocation at the
  next login; an account TX.WTF removes is logged out by the re-check below.

Every ``RECHECK`` seconds the logged-in accounts are checked against TX.WTF's usernames (the
reserved list): one TX.WTF no longer has is logged out. Until TX.WTF has T2, no NMDC password is
accepted, and the hub says why once. A password is never logged, nor an app password's id with a
username.
"""

from __future__ import annotations

import base64
import importlib
import logging
from typing import Any, Awaitable, Callable, Protocol

from ..reserved import fold

log = logging.getLogger("sublevels.accounts")

RECHECK = 300.0  # seconds between re-checks of the logged-in accounts against TX.WTF's usernames
SCOPE = "nmdc"
DEFAULT = "txwtf.core.app_passwords:check_app_password"  # SUBLEVELS_TXWTF_APP_PASSWORDS's


def account_dict(got: Any) -> dict | None:
    """T2's ``AppPasswordAccount`` (or the HTTP route's JSON) as {username, groups, id}."""
    if got is None:
        return None
    if isinstance(got, dict):
        if got.get("active") is False:
            return None
        g = got
    else:
        g = {k: getattr(got, k, None) for k in ("username", "groups", "app_password_id",
                                                "user_id", "scope", "is_admin")}
    if not g.get("username"):
        return None
    return {"username": str(g["username"]), "groups": [str(x) for x in g.get("groups") or ()],
            "app_password_id": str(g.get("app_password_id") or ""),
            "user_id": str(g.get("user_id") or ""), "is_admin": bool(g.get("is_admin"))}


def roles_from_groups(groups, mapping: dict[str, str], is_admin: bool = False) -> list[str]:
    """The hub's roles: a TX.WTF site admin is ``admin`` (when T2 says ``is_admin``, as the relay
    hook does), and group names map through SUBLEVELS_TXWTF_ROLES (identity.py's)."""
    roles = {mapping[g] for g in groups if g in mapping}
    if is_admin:
        roles.add("admin")
    if "admin" in roles:
        roles.add("op")
    return sorted(roles)


class AppPasswords(Protocol):
    async def check(self, username: str, password: str) -> dict | None: ...


class InProcess:
    """An embedded TX.WTF's own functions (T2)."""

    def __init__(self, check: Callable[..., Awaitable[Any]], listen=None):
        self._check = check
        self.listen = listen  # add_revocation_listener, when there is one

    async def check(self, username: str, password: str) -> dict | None:
        return account_dict(await self._check(username, password, scope=SCOPE))


def in_process(spec: str = "") -> InProcess | None:
    """The embedded TX.WTF's app passwords: ``module:function`` (SUBLEVELS_TXWTF_APP_PASSWORDS,
    default txwtf.core.app_passwords:check_app_password; the revocation listener is the module's
    add_revocation_listener), or None (no T2 yet: said once)."""
    spec = spec or DEFAULT
    module, _, name = spec.partition(":")
    try:
        mod = importlib.import_module(module)
        check = getattr(mod, name or "check_app_password")
    except (ImportError, AttributeError) as e:
        log.warning("accounts: TX.WTF's NMDC app passwords aren't available (%s: %s): no NMDC "
                    "password is accepted until txwtf has them (T2)", spec, type(e).__name__)
        return None
    return InProcess(check, getattr(mod, "add_revocation_listener", None))


class OverHttp:
    """A TX.WTF elsewhere, asked as the hub's confidential OAuth client."""

    def __init__(self, base_url: str, client_id: str, client_secret: str, post=None):
        self.base = base_url.rstrip("/")
        self.auth = "Basic " + base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
        self._post = post or _http_post_form

    async def check(self, username: str, password: str) -> dict | None:
        status, body = await self._post(f"{self.base}/oauth/app-passwords/check", self.auth,
                                        {"username": username, "password": password,
                                         "scope": SCOPE})
        if status == 401 and isinstance(body, dict) and body.get("error") == "unauthorized_client":
            log.warning("accounts: TX.WTF refused the hub's OAuth client (%s): it must be a "
                        "confidential client", self.base)
        return account_dict(body) if status == 200 and isinstance(body, dict) else None


def over_http(base_url: str, client_id: str, client_secret: str) -> OverHttp | None:
    if not (client_id and client_secret):
        log.warning("accounts: no OAuth client for %s (SUBLEVELS_TXWTF_CLIENT_ID and "
                    "SUBLEVELS_TXWTF_CLIENT_SECRET_FILE): no NMDC password is accepted", base_url)
        return None
    return OverHttp(base_url, client_id, client_secret)


async def _http_post_form(url: str, auth: str, form: dict) -> tuple[int, Any]:
    import httpx

    async with httpx.AsyncClient(timeout=5.0) as client:
        r = await client.post(url, data=form, headers={"Authorization": auth})
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, None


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
        self._remove = None  # the revocation listener's remover (embedded)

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
        user = account_dict(user)  # any adapter's answer, in one shape
        if not user or fold(user["username"]) != fold(nick):
            return False
        self.logged[fold(nick)] = {"username": user["username"],
                                   "roles": roles_from_groups(user["groups"], self.mapping,
                                                              user["is_admin"]),
                                   "grant": user["app_password_id"]}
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

    # -- logging out: revocations (embedded), and accounts TX.WTF no longer has ----------------

    def _log_out(self, username: str, why: str, grants: set[str] | None = None) -> list[str]:
        """Close ``username``'s NMDC logins (only those on ``grants``, when given)."""
        hub = self.hub
        if hub is None:
            return []
        closed = []
        for u in list(hub.users.values()):
            if not u.account or fold(u.account) != fold(username) or u.state == "closed":
                continue
            entry = self.logged.get(fold(u.account))
            if grants is not None and (entry is None or entry["grant"] not in grants):
                continue
            hub.bot_say(u, f"Logged out: {why}.")
            hub.oplog("txwtf_logout", "hub", u.nick, why)
            hub.close(u, why)
            self.logged.pop(fold(u.account), None)
            closed.append(u.nick)
        return closed

    def revoked(self, rev) -> list[str]:
        """T2's revocation listener (embedded): an ``AppPasswordRevocation``'s app passwords close
        their logins; a disabled account closes all of its logins."""
        username = str(getattr(rev, "username", "") or "")
        if getattr(rev, "reason", "") == "account_disabled":
            return self._log_out(username, "its TX.WTF account was disabled")
        grants = {str(i) for i in getattr(rev, "app_password_ids", ()) or ()}
        return self._log_out(username, "its NMDC app password was revoked", grants)

    async def recheck_now(self) -> list[str]:
        """Log out the accounts TX.WTF no longer has (gone from its usernames). The nicks closed."""
        hub = self.hub
        if hub is None:
            return []
        closed = []
        for u in list(hub.users.values()):
            if u.account and u.state != "closed" and not self.is_registered(u.account):
                closed += self._log_out(u.account, "its TX.WTF account is gone")
        return closed

    def start(self, call_later, loop=None) -> None:
        import asyncio

        self._loop = loop or asyncio.get_event_loop()
        listen = getattr(self.passwords, "listen", None)
        if listen is not None and self._remove is None:  # embedded: revocations as they happen
            self._remove = listen(self.revoked)

        def again():
            self._loop.create_task(self.recheck_now())
            self.timer = call_later(self.recheck, again)
        self.timer = call_later(self.recheck, again)

    def stop(self) -> None:
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
        if self._remove is not None:
            try:
                self._remove()
            except Exception:  # noqa: BLE001 - TX.WTF's; nothing to keep
                pass
            self._remove = None
