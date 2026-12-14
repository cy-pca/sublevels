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
- **A hub account** (P2 §4: the hub's own accounts are the source when it has no TX.WTF): a bearer
  ``slacct~<base64url(name:password), unpadded>`` (:data:`ACCOUNT_BEARER`: a relay credential is a
  bearer token's characters only), checked against them off the hub's loop (argon2id), becomes
  ``{"id": "account:<name>", "name": <name>, "roles": [...]}`` with the account's role. Only over
  TLS: a relay serving TLS (``sublevels serve --relay-tls``), or a loopback peer (the hub's own
  host, or its TLS proxy). At most ``LOCAL_TRIES`` wrong ones per address in ``LOCAL_WINDOW``
  seconds. The sublevels app's sign-in and ``sublevels client`` use it.

TX.WTF is the hub's own: in this process (``--txwtf embedded``, at its listen address) or the URL
``--txwtf`` names (ID-D2: only the relay's own TX.WTF is trusted). Not yet: refusing a session on
a connection that isn't TLS (§5 needs libcvc's ``cred.secure``), and dropping a connection whose
session ends while it is connected (§3.2's re-check, with ``host.disconnect``).
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging
import os
import re
import time
from typing import Any, Awaitable, Callable

log = logging.getLogger("sublevels.identity")

_JWT = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
ROLES = ("op", "admin")
CACHE_S = 60.0
LOCAL_TRIES, LOCAL_WINDOW = 5, 600.0  # a hub account's wrong passwords, per address (P2 §4)
ACCOUNT_BEARER = "slacct~"  # a hub account's relay credential: this, then base64url(name:password)


def account_bearer(name: str, password: str) -> str:
    """A hub account's relay credential (no TX.WTF)."""
    import base64

    return ACCOUNT_BEARER + base64.urlsafe_b64encode(f"{name}:{password}".encode()) \
        .decode().rstrip("=")


def signed_in(pid: str) -> bool:
    """A principal that is an account: TX.WTF's (``txwtf:``) or the hub's own (``account:``)."""
    return pid.startswith(("txwtf:", "account:"))


# A TX.WTF guest's principal (DM3c, docs/CLIENT_DMS.md): a guest of the hub's in every way (its
# own nick, under the hub's guest rules; no roles; no files), with its TX.WTF user id for its DMs
# (its row's account). Only TX.WTF's GET /user/ for its token says it is one.
TXWTF_GUEST = "txguest:"


def txwtf_id(principal: dict) -> int | None:
    """The TX.WTF user id a principal's DMs are: an account's (``txwtf:``) or a TX.WTF guest's
    (``txguest:``); None for any other."""
    pid = str((principal or {}).get("id") or "")
    for prefix in ("txwtf:", TXWTF_GUEST):
        if pid.startswith(prefix):
            try:
                return int(principal.get("account") or pid[len(prefix):])
            except (TypeError, ValueError):
                return None
    return None


def peer_address(peer: str) -> str:
    """A peer's address alone: ``ADDR:PORT``, ``[v6]:PORT``, or gRPC's ``ipv4:ADDR:PORT`` and
    ``ipv6:[v6]:PORT``."""
    for prefix in ("ipv4:", "ipv6:"):
        if peer.startswith(prefix):
            peer = peer[len(prefix):]
    return peer.rsplit(":", 1)[0].strip("[]") if ":" in peer else peer


def _loopback(peer: str) -> bool:
    """Whether ``peer`` is the hub's own host."""
    try:
        a = ipaddress.ip_address(peer_address(peer))
    except ValueError:
        return False
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped is not None:
        a = a.ipv4_mapped
    return a.is_loopback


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
                 clock=time.monotonic, cache_s: float = CACHE_S, accounts=None,
                 relay_tls: bool = False):
        self.txwtf_url = txwtf_url.rstrip("/")
        self.room_token = room_token
        self.roles = roles or {}
        self.fetch = fetch or _http_fetch
        self.clock = clock
        self.cache_s = cache_s
        self.cache: dict[str, tuple[float, dict]] = {}
        self.counts = {"session": 0, "refused": 0, "guest": 0, "room": 0, "cached": 0,
                       "account": 0}
        # The hub's own accounts (no TX.WTF), and whether the relay serves TLS (P2 §4).
        self.accounts = accounts
        self.relay_tls = relay_tls
        self._wrong: dict[str, Any] = {}  # address -> its wrong passwords' window
        self._wrong_seen: dict[str, set[str]] = {}  # address -> those already counted (HMACs)
        self._seen_key = os.urandom(32)  # this process's: a wrong credential is kept as an HMAC only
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
        if bearer.startswith(ACCOUNT_BEARER) and self.accounts is not None:
            return await self.account(bearer[len(ACCOUNT_BEARER):], who,
                                      getattr(cred, "peer", "") or "")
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
        if user.get("is_guest"):  # a TX.WTF guest: the hub's guest, its DMs TX.WTF's (DM3c)
            principal = {"id": f"{TXWTF_GUEST}{user['id']}", "account": str(user["id"]),
                         "name": str(user.get("username") or user["id"]), "roles": [],
                         "session": key[:16], "guest": True}
        else:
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

    async def account(self, encoded: str, who: str, peer: str) -> dict | None:
        """A hub account's name and password (P2 §4), over TLS only, checked off the loop."""
        import base64
        import binascii

        from .nmdc.limits import Window, client_group

        if not (self.relay_tls or _loopback(peer)):
            self.counts["refused"] += 1
            log.warning("identity: refused %s: a hub account's password over a relay without TLS "
                        "(sublevels serve --relay-tls)", who)
            return None
        address = client_group(peer_address(peer))  # an IPv6 peer's /64 is one address here
        now = self.clock()
        w = self._wrong.get(address)
        if w is not None and not w.room(now):
            self.counts["refused"] += 1
            log.info("identity: refused %s: too many wrong passwords", who)
            return None
        try:
            raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
            name, sep, password = raw.decode().partition(":")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            name, sep, password = "", "", ""
        ok = bool(sep and name and password) and await self.accounts.check_async(
            name, password, address=address)
        if not ok:
            if len(self._wrong) > 4096:
                self._wrong.clear()
                self._wrong_seen.clear()
            # A client retries a refused join with the same credential: count each wrong one once.
            seen = self._wrong_seen.setdefault(address, set())
            h = hmac.new(self._seen_key, encoded.encode(), hashlib.sha256).hexdigest()
            w = self._wrong.setdefault(address, Window(LOCAL_TRIES, LOCAL_WINDOW))
            if h not in seen:
                seen.add(h)
                w.hit(now)
            self.counts["refused"] += 1
            log.info("identity: refused %s: a wrong hub account or password", who)
            return None
        role = self.accounts.role(name)
        a = self.accounts.accounts.get(name.casefold(), {})
        nick = str(a.get("nick") or name)
        roles = {"admin": ["admin", "op"], "op": ["op"]}.get(role, [])
        self.counts["account"] += 1
        log.info("identity: %s is %s, a hub account (%s)", who, nick, ", ".join(roles) or "user")
        return {"id": f"account:{nick}", "account": nick, "name": nick, "roles": roles}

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


def url_host(url: str) -> str:
    """A URL's host as a person reads it, nicotina's way (its site.ari's site-host): lower case,
    with its port unless the scheme's own (``https://Tx.Example:443/x`` is ``tx.example``,
    ``http://127.0.0.1:8086`` is ``127.0.0.1:8086``); "" for none."""
    from urllib.parse import urlsplit

    try:
        p = urlsplit(url if "://" in url else f"//{url}")
    except ValueError:
        return ""
    host = p.netloc.rpartition("@")[2].lower()
    for scheme, port in (("https", ":443"), ("http", ":80")):
        if p.scheme == scheme and host.endswith(port):
            host = host[: -len(port)]
    return host


def provider_host(mode: str, url: str, env=None, public_address: str = "") -> str:
    """The host the hub's TX.WTF goes by, for the lines that name the site its users sign in to
    (Joe, 2026-12-12: "it should show which hostname we are logged in under and not show
    everything as 'TX.WTF'"): ``TXWTF_LOCAL_DOMAIN`` when set (the public name SERVER_SETUP §5
    gives an embedded one); else a separate one's URL host; else, embedded, the host of the
    hub's public address, since it is served at the hub's own host. "" when none is known (TX.WTF
    off, or embedded with neither): a line then names no host."""
    env = os.environ if env is None else env
    named = (env.get("TXWTF_LOCAL_DOMAIN") or "").strip().lower()
    if named:
        return named
    if mode == "external":
        return url_host(url)
    if mode == "embedded" and public_address:
        host = url_host(public_address)  # without its port: the NMDC port isn't the web's
        return host.partition("]")[0] + "]" if host.startswith("[") else host.partition(":")[0]
    return ""
