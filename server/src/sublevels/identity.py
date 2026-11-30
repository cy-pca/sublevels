"""Who a native connection is (docs/IDENTITY.md §3, phase I2): the relay's ``@host.authenticate``.

Every connection the relay accepts is judged here before it is admitted, and gets a principal:

- **A TX.WTF session** (a bearer with a JWT's shape, ``a.b.c``) is asked of TX.WTF itself,
  ``GET <TX.WTF>/user/`` with the token as its bearer: the same check TX.WTF makes of its own
  clients, the session's row included, so a signed-out or expired session is refused. The answer
  (id, username, ``is_admin``, groups) becomes ``{"id": "txwtf:<id>", "account": <id>, "name":
  <username>, "roles": [...]}``. It is kept for 60 seconds by the token's hash, so a client that
  reconnects is not asked again within that time.
- **Roles** (§3.4): a TX.WTF site admin is ``admin``; ``SUBLEVELS_TXWTF_ROLES``
  (``group=role,…``, e.g. ``sublevels-ops=op,sublevels-admins=admin``) maps TX.WTF groups to
  ``op`` or ``admin``. The hub's room-call admin functions take ``admin`` (rpc.py).
- **The room token**, when the relay has one (``SUBLEVELS_ROOM_TOKEN_FILE``, which ``sublevels
  serve --room-token-file`` sets): a hook replaces the relay's own room-token check, so the hook
  makes it. A connection with it is a guest of the room.
- **No bearer:** a guest (``guest:<transport>:<peer>``, no roles) in an open room; refused when the
  room has a token. rcon still makes any connection an admin (ARISRV_IDENTITY §2.5).

TX.WTF is the hub's own: in this process (``--txwtf embedded``, at its listen address) or the URL
``--txwtf`` names (ID-D2: only the relay's own TX.WTF is trusted). Not yet: refusing a session on
a connection that isn't TLS (§5 needs libcvc's ``cred.secure``), and dropping a connection whose
session ends while it is connected (§3.2's re-check, with ``host.disconnect``).
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import time
from typing import Any, Awaitable, Callable

log = logging.getLogger("sublevels.identity")

_JWT = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
ROLES = ("op", "admin")
CACHE_S = 60.0


def parse_roles(text: str) -> dict[str, str]:
    """``group=role,…`` as {group: role}; roles are ``op`` or ``admin``."""
    out = {}
    for part in (text or "").split(","):
        part = part.strip()
        if not part:
            continue
        group, sep, role = part.partition("=")
        if not sep or role.strip() not in ROLES or not group.strip():
            raise ValueError(f"SUBLEVELS_TXWTF_ROLES: {part!r} is not group=op or group=admin")
        out[group.strip()] = role.strip()
    return out


def roles_of(user: dict, mapping: dict[str, str]) -> list[str]:
    roles = set()
    if user.get("is_admin"):
        roles.add("admin")
    for g in user.get("groups") or ():
        role = mapping.get(str(g.get("group_name", "")))
        if role:
            roles.add(role)
    if "admin" in roles:
        roles.add("op")  # an admin may do what an op may
    return sorted(roles)


class Authenticator:
    """The hook: ``await auth(cred)`` is a principal dict or None. ``fetch(url, token)`` asks
    TX.WTF and returns (status, json); by default it is an httpx request."""

    def __init__(self, txwtf_url: str = "", *, room_token: str = "",
                 roles: dict[str, str] | None = None,
                 fetch: Callable[[str, str], Awaitable[tuple[int, Any]]] | None = None,
                 clock=time.monotonic, cache_s: float = CACHE_S):
        self.txwtf_url = txwtf_url.rstrip("/")
        self.room_token = room_token
        self.roles = roles or {}
        self.fetch = fetch or _http_fetch
        self.clock = clock
        self.cache_s = cache_s
        self.cache: dict[str, tuple[float, dict]] = {}
        self.counts = {"session": 0, "refused": 0, "guest": 0, "room": 0, "cached": 0}
        # on_admit(principal, transport, peer) at every connection admitted (links.Links.admit):
        # its relay-connection row (D13), and a reused principal's link ended.
        self.on_admit = None

    @classmethod
    def from_env(cls, txwtf_url: str, env=None) -> "Authenticator":
        env = os.environ if env is None else env
        token = ""
        path = env.get("SUBLEVELS_ROOM_TOKEN_FILE", "")
        if path:
            with open(path, encoding="utf-8") as f:
                token = f.readline().strip()
        return cls(txwtf_url, room_token=token,
                   roles=parse_roles(env.get("SUBLEVELS_TXWTF_ROLES", "")))

    async def __call__(self, cred) -> dict | None:
        verdict = await self.judge(cred)
        if verdict is not None and self.on_admit is not None:
            try:
                self.on_admit(dict(verdict), getattr(cred, "transport", "") or "",
                              getattr(cred, "peer", "") or "")
            except Exception:  # the log's trouble never refuses a connection
                log.exception("identity: recording an admission failed")
        return verdict

    async def judge(self, cred) -> dict | None:
        bearer = getattr(cred, "bearer", "") or ""
        who = f"{getattr(cred, 'transport', '') or '?'}:{getattr(cred, 'peer', '') or '?'}"
        if self.room_token and bearer and hmac.compare_digest(bearer, self.room_token):
            self.counts["room"] += 1
            return {"id": f"guest:{who}", "name": "guest", "roles": []}
        if bearer and _JWT.fullmatch(bearer) and self.txwtf_url:
            return await self.session(bearer, who)
        if not bearer and not self.room_token:
            self.counts["guest"] += 1
            return {"id": f"guest:{who}", "name": "guest", "roles": []}
        self.counts["refused"] += 1
        log.info("identity: refused %s (%s)", who,
                 "no room token" if not bearer else "not a session or the room token")
        return None

    async def session(self, token: str, who: str) -> dict | None:
        key = hashlib.sha256(token.encode()).hexdigest()
        now = self.clock()
        hit = self.cache.get(key)
        if hit is not None and now - hit[0] < self.cache_s:
            self.counts["cached"] += 1
            return dict(hit[1])
        try:
            status, user = await self.fetch(self.txwtf_url + "/user/", token)
        except Exception as e:  # TX.WTF is down: no session can be checked, so none is admitted
            log.warning("identity: TX.WTF did not answer for %s: %s", who, e)
            self.counts["refused"] += 1
            return None
        if status != 200 or not isinstance(user, dict) or not user.get("enabled", True) \
                or user.get("id") is None:
            self.counts["refused"] += 1
            self.cache.pop(key, None)
            log.info("identity: TX.WTF refused the session of %s (HTTP %s)", who, status)
            return None
        principal = {"id": f"txwtf:{user['id']}", "account": str(user["id"]),
                     "name": str(user.get("username") or user["id"]),
                     "roles": roles_of(user, self.roles), "session": key[:16]}
        self.cache[key] = (now, principal)
        if len(self.cache) > 4096:  # an old entry is only a lookup saved
            for k in sorted(self.cache, key=lambda k: self.cache[k][0])[:1024]:
                del self.cache[k]
        self.counts["session"] += 1
        log.info("identity: %s is %s (%s)", who, principal["name"],
                 ", ".join(principal["roles"]) or "no roles")
        return dict(principal)

    def stats(self) -> dict:
        return {"txwtf": self.txwtf_url or None, "room_token": bool(self.room_token),
                "role_groups": dict(self.roles), **self.counts}


async def _http_fetch(url: str, token: str) -> tuple[int, Any]:
    import httpx

    async with httpx.AsyncClient(timeout=4.0) as client:
        r = await client.get(url, headers={"Authorization": f"Bearer {token}"})
        try:
            body = r.json()
        except ValueError:
            body = None
        return r.status_code, body


def local_url(url: str) -> str:
    """An embedded TX.WTF's URL as this process reaches it: a wildcard listen address is
    loopback."""
    return re.sub(r"^(https?://)(0\.0\.0\.0|\[::\])(:\d+)", r"\g<1>127.0.0.1\g<3>", url.rstrip("/"))
