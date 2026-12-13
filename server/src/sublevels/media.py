"""The media relay: pictures and videos from other sites for the browser page, through the hub's own
origin (libcvc's docs/roadmap/ARIADNE_SHELL_SH18b.md §8.1, §8.2 and §8.4).

In arigl-web a picture is fetched by the page and uploaded as a texture, and a video plays in a
``<video>`` element whose frames are read back. The browser allows neither for another origin
unless its server sends CORS headers, and most do not. A signed-in user's link goes through here:

1. ``POST /media/ticket`` with ``{"url": "<the link>"}`` and ``Authorization: Bearer <TX.WTF
   session>``. The session is checked as the relay's authenticate hook checks it (identity.py,
   IDENTITY.md §3), the URL as below, and the answer is ``{"src": "/media/fetch/<ticket>",
   "expires": <unix>}``. A ticket is the account, the URL and its expiry, signed (HMAC-SHA256)
   under this process's key: the hub keeps no table, and after a restart the page asks again.
2. ``GET /media/fetch/<ticket>``, with no header (a ``<video>`` can send none): the hub fetches
   the URL and streams the reply back, ``Range`` passed through, so a video can seek. The image
   cache and the ``<video>`` element read it as any same-origin URL.

**Not an open proxy** (§8.2). Each number is a hub setting (``media_relay_*``, nmdc/config.py),
read again at every request, so an admin's change applies at once:

- Signed-in TX.WTF users only: a guest gets 401. One ticket is one URL for one account for ten
  minutes; nothing else fetches, and no query parameter takes a URL.
- Per account: 10 tickets a minute, 2 fetches at once, 1 GiB an hour. Over one, 429 with
  ``Retry-After``. A token TX.WTF refuses counts against its address (10 a minute), so a stream
  of made-up tokens can't make the hub ask TX.WTF without end.
- What the first bytes say, not the server's ``Content-Type``: PNG, JPEG, GIF, WebP, MP4 or WebM;
  anything else 415. A picture stops at 16 MiB and a video at 256 MiB: 413 when the reply says
  its size, else the transfer is cut off there and ends with an error.
- ``http`` and ``https`` only, ports 80 and 443 only, no credentials in the URL. The host is
  resolved once per connection, and every address must be global: no loopback, private (RFC 1918,
  fc00::/7), link-local, multicast, reserved, documentation or shared (100.64/10) address, none
  that embeds an IPv4 one (mapped, NAT64, 6to4, Teredo), none of the hub's own, and none of
  ``media_relay_deny``. A name with any such address is refused. The connection goes to the
  address that was checked (``_Checked``: no second lookup, so DNS rebinding gains nothing), and
  TLS still verifies the certificate against the name. At most 3 redirects, each checked the same
  way.
- The request carries no cookie and no credential, only the relay's own ``User-Agent``,
  ``Accept-Encoding: identity`` and the page's ``Range`` (and ``If-Range``). The reply carries the
  sniffed type, ``X-Content-Type-Options: nosniff``, ``Content-Security-Policy: sandbox;
  default-src 'none'``, ``Cache-Control: private, max-age=3600``, and from upstream only
  ``Content-Length``, ``Content-Range``, ``ETag`` and ``Last-Modified``.
- The log keeps the account, the host, the bytes and the outcome; the path and query only as a
  hash.

The answers: 400 a link the relay can't take (not http or https, a credential in it, too long);
401 no session, or one TX.WTF refuses; 403 a refused destination (a port or address above); 404
the relay is off, or the hub has no TX.WTF; 410 a ticket that expired or that this process did not
sign (a restart): ask for a new one; 413, 415, 429 as above; 502 and 504 the site's trouble.

Behind Apache, ``/media/`` goes to the hub's HTTP API (docs/SERVER_SETUP.md §8).
"""

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import math
import os
import re
import socket
import time
from collections import deque
from dataclasses import dataclass
from typing import AsyncIterator, Awaitable, Callable, Iterable
from urllib.parse import quote, urljoin, urlsplit

from . import __version__

try:
    from starlette.responses import Response
except ImportError:  # the routes need FastAPI; the checks (nmdc/config.py's) don't
    Response = object  # type: ignore[assignment,misc]

log = logging.getLogger("sublevels.media")

# What the relay passes, and the type it says for each.
IMAGES = {"png": "image/png", "jpeg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}
VIDEOS = {"mp4": "video/mp4", "webm": "video/webm"}
TYPES = tuple(IMAGES) + tuple(VIDEOS)
SNIFF = 512  # bytes read before deciding what a reply is
MAX_URL = 2048  # characters in a link
MAX_BODY = 8192  # bytes in a ticket request's body
BAD_SIGNINS = (10, 60.0)  # tokens TX.WTF refuses, per address, in a minute
CONNECT_S, READ_S, DNS_S = 10.0, 30.0, 10.0
MAX_ADDRESSES = 4  # of a name's addresses, tried in turn
OWN_S = 300.0  # seconds the hub's own addresses are kept before they are looked up again
MAX_KEYS = 4096  # accounts, addresses and sniffed tickets kept, each
USER_AGENT = f"sublevels-media-relay/{__version__}"
SECURITY_HEADERS = (
    (b"x-content-type-options", b"nosniff"),
    (b"content-security-policy", b"sandbox; default-src 'none'"),
    (b"cache-control", b"private, max-age=3600"),
)
PASSED = (b"content-length", b"content-range", b"etag", b"last-modified")  # from upstream
REDIRECTS = (301, 302, 303, 307, 308)


# -- settings --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class MediaSettings:
    """The relay's switch and limits, as the hub's settings hold them (``media_relay_*``)."""

    on: bool = True
    ticket_seconds: int = 600
    tickets_per_minute: int = 10
    concurrent: int = 2
    bytes_per_hour: int = 1 << 30
    image_max: int = 16 << 20
    video_max: int = 256 << 20
    types: tuple[str, ...] = TYPES
    ports: tuple[int, ...] = (80, 443)
    redirects: int = 3
    deny: tuple[str, ...] = ()

    @classmethod
    def of(cls, config) -> "MediaSettings":
        """From the hub's settings (nmdc.HubConfig)."""
        return cls(on=config.media_relay, ticket_seconds=config.media_relay_ticket_seconds,
                   tickets_per_minute=config.media_relay_tickets,
                   concurrent=config.media_relay_concurrent,
                   bytes_per_hour=config.media_relay_hourly_bytes,
                   image_max=config.media_relay_image_max,
                   video_max=config.media_relay_video_max, types=config.media_relay_types,
                   ports=config.media_relay_ports, redirects=config.media_relay_redirects,
                   deny=config.media_relay_deny)

    def as_dict(self) -> dict:
        return {"on": self.on, "ticket_seconds": self.ticket_seconds,
                "tickets_per_minute": self.tickets_per_minute, "concurrent": self.concurrent,
                "bytes_per_hour": self.bytes_per_hour, "image_max": self.image_max,
                "video_max": self.video_max, "types": list(self.types),
                "ports": list(self.ports), "redirects": self.redirects, "deny": list(self.deny)}


def _items(value) -> list[str]:
    items = value if isinstance(value, (list, tuple)) else str(value).split(",")
    return [str(x).strip() for x in items if str(x).strip()]


def check_types(value) -> tuple[str, ...]:
    """``media_relay_types``: some of png, jpeg, gif, webp, mp4 and webm."""
    out = tuple(dict.fromkeys(t.lower() for t in _items(value)))
    bad = [t for t in out if t not in TYPES]
    if bad:
        raise ValueError(f"media_relay_types: {', '.join(bad)}: the relay passes only "
                         f"{', '.join(TYPES)}")
    return out


def check_ports(value) -> tuple[int, ...]:
    """``media_relay_ports``: the ports the relay connects to, 1-65535."""
    out = []
    for p in _items(value):
        if not p.isdigit() or not 0 < int(p) < 65536:
            raise ValueError(f"media_relay_ports: {p!r} is not a port")
        out.append(int(p))
    return tuple(dict.fromkeys(out))


def check_networks(value) -> tuple[str, ...]:
    """``media_relay_deny``: networks (CIDR) refused besides the ones always refused."""
    out = []
    for n in _items(value):
        try:
            out.append(str(ipaddress.ip_network(n, strict=False)))
        except ValueError:
            raise ValueError(f"media_relay_deny: {n!r} is not an address or a network") from None
    return tuple(out)


# -- what a reply is -------------------------------------------------------------------------------

_MP4_BRANDS = {b"isom", b"iso2", b"iso3", b"iso4", b"iso5", b"iso6", b"iso8", b"iso9", b"mp41",
               b"mp42", b"avc1", b"dash", b"M4V ", b"mmp4", b"MSNV"}
# ISO media files that are pictures (HEIF, AVIF) or QuickTime, not MP4 video.
_NOT_MP4 = {b"avif", b"avis", b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1",
            b"msf1", b"qt  "}


def _ebml_vint(b: bytes, i: int, keep_marker: bool = False) -> tuple[int, int] | None:
    """An EBML variable-length integer at ``b[i]``: (value, the index after it)."""
    if i >= len(b) or b[i] == 0:
        return None
    n = 8 - b[i].bit_length()  # the bytes after the first
    if i + n >= len(b):
        return None
    value = b[i] if keep_marker else b[i] & (0xFF >> (n + 1))
    for k in range(1, n + 1):
        value = (value << 8) | b[i + k]
    return value, i + n + 1


def _webm(b: bytes) -> bool:
    """An EBML header whose DocType is ``webm`` (Matroska's is ``matroska``)."""
    if b[:4] != b"\x1a\x45\xdf\xa3":
        return False
    got = _ebml_vint(b, 4)
    if got is None:
        return False
    size, i = got
    end = min(len(b), i + size)
    while i < end:
        eid = _ebml_vint(b, i, keep_marker=True)
        if eid is None:
            return False
        sz = _ebml_vint(b, eid[1])
        if sz is None:
            return False
        if eid[0] == 0x4282:  # DocType
            return b[sz[1]:sz[1] + sz[0]] == b"webm"
        i = sz[1] + sz[0]
    return False


def _mp4(b: bytes) -> bool:
    """An ISO media file (``ftyp`` first) of an MP4 brand, and not a picture's or QuickTime's."""
    if len(b) < 16 or b[4:8] != b"ftyp":
        return False
    size = int.from_bytes(b[:4], "big")
    if size < 16:
        return False
    major = b[8:12]
    if major in _NOT_MP4:
        return False
    brands = [major] + [b[i:i + 4] for i in range(16, min(size, len(b)) - 3, 4)]
    return any(x in _MP4_BRANDS for x in brands)


def sniff(b: bytes) -> str | None:
    """What the first bytes of a reply say it is: one of TYPES, or None."""
    if b.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if b.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if b[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "webp"
    if _mp4(b):
        return "mp4"
    if _webm(b):
        return "webm"
    return None


def mime(kind: str) -> str:
    return IMAGES.get(kind) or VIDEOS[kind]


# -- where it may go -------------------------------------------------------------------------------

class Refused(Exception):
    """A link the relay won't fetch: ``status`` (400 or 403) and why, said to the user as it is."""

    def __init__(self, status: int, why: str):
        super().__init__(why)
        self.status = status


@dataclass(frozen=True)
class Target:
    """A link as the relay fetches it."""

    url: str
    scheme: str
    host: str  # ASCII (IDNA); an IPv6 address without brackets
    port: int
    target: str  # path and query

    @property
    def path_hash(self) -> str:
        """The path and query as the log keeps them."""
        return hashlib.sha256(self.target.encode()).hexdigest()[:12]


_URL_BAD = re.compile(r"[\s\x00-\x1f\x7f]")


def check_url(url: str, s: MediaSettings) -> Target:
    """``url`` as a Target, or Refused: http or https, a port of ``s.ports``, no credential."""
    if not isinstance(url, str) or not url:
        raise Refused(400, "no link")
    if len(url) > MAX_URL:
        raise Refused(400, f"the link is longer than {MAX_URL} characters")
    if _URL_BAD.search(url):
        raise Refused(400, "the link holds a space or a control character")
    try:
        u = urlsplit(url)
        port = u.port
    except ValueError as e:
        raise Refused(400, f"not a link: {e}") from None
    scheme = u.scheme.lower()
    if scheme not in ("http", "https"):
        raise Refused(400, "only http and https links")
    if u.username is not None or u.password is not None or "@" in u.netloc:
        raise Refused(400, "the relay never sends a credential: no user or password in the link")
    host = u.hostname or ""
    if not host:
        raise Refused(400, "the link has no host")
    if port is None:
        port = 443 if scheme == "https" else 80
    if port not in s.ports:
        raise Refused(403, f"the relay connects to port {' or '.join(map(str, s.ports))} only, "
                           f"not {port}")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        try:
            host = host.rstrip(".").encode("idna").decode("ascii").lower()
        except UnicodeError:
            raise Refused(400, f"{u.hostname!r} is not a host name") from None
        if not host:
            raise Refused(400, "the link has no host")
    # Anything outside ASCII percent-encoded, what was encoded already kept as it is.
    target = quote((u.path or "/") + (f"?{u.query}" if u.query else ""),
                   safe="!$%&'()*+,/:;=?@[]~")
    return Target(url=url, scheme=scheme, host=host, port=port, target=target)


_ALWAYS_REFUSED = [ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12",
    "192.0.0.0/24", "192.0.2.0/24", "192.88.99.0/24", "192.168.0.0/16", "198.18.0.0/15",
    "198.51.100.0/24", "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4",
    "::/127", "::ffff:0:0/96", "64:ff9b::/96", "64:ff9b:1::/48", "100::/64", "2001::/23",
    "2001:db8::/32", "2002::/16", "fc00::/7", "fe80::/10", "fec0::/10", "ff00::/8")]


def address_refused(address: str, own: Iterable = (), deny: Iterable[str] = ()) -> str | None:
    """Why the relay won't connect to ``address``, or None when it may: it must be a global
    unicast address, not the hub's own (``own``) nor in ``deny``."""
    try:
        a = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return f"{address!r} is not an address"
    if a.is_loopback:
        return "a loopback address"
    if a.is_link_local:
        return "a link-local address"
    if a.is_multicast:
        return "a multicast address"
    for n in _ALWAYS_REFUSED:
        if a.version == n.version and a in n:
            return "a private or reserved address"
    if not a.is_global:
        return "a private or reserved address"
    if a in set(own):
        return "the hub's own address"
    for n in deny:
        net = ipaddress.ip_network(n, strict=False)
        if a.version == net.version and a in net:
            return "an address the operator refuses"
    return None


async def _resolve(host: str, port: int) -> list[str]:
    """``host``'s addresses, in the order the system gives them."""
    loop = asyncio.get_running_loop()
    infos = await asyncio.wait_for(
        loop.getaddrinfo(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP), DNS_S)
    return list(dict.fromkeys(i[4][0] for i in infos))


# -- tickets ---------------------------------------------------------------------------------------

def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode("ascii").rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class BadTicket(Exception):
    """A ticket that expired, or that this process didn't sign."""


class Tickets:
    """Tickets: the account, the URL and the expiry, signed under ``key`` (this process's, unless
    given). Nothing is kept."""

    def __init__(self, key: bytes | None = None):
        self.key = key or os.urandom(32)

    def _mac(self, body: str) -> bytes:
        return hmac.new(self.key, b"sublevels-media-ticket-v1\0" + body.encode("ascii"),
                        hashlib.sha256).digest()

    def issue(self, account: str, url: str, expires: int) -> str:
        body = _b64(json.dumps([account, url, int(expires)], separators=(",", ":")).encode())
        return f"{body}.{_b64(self._mac(body))}"

    def open(self, ticket: str, now: float) -> tuple[str, str, int]:
        """(account, url, expires), or BadTicket."""
        body, sep, mac = str(ticket).rpartition(".")
        if not sep or not body:
            raise BadTicket("not a ticket of this hub")
        try:
            ok = hmac.compare_digest(_unb64(mac), self._mac(body))
        except (ValueError, UnicodeError):
            ok = False
        if not ok:
            raise BadTicket("not a ticket of this hub (it may be from before a restart): ask for "
                            "a new one")
        try:
            account, url, expires = json.loads(_unb64(body))
        except (ValueError, TypeError):
            raise BadTicket("not a ticket of this hub") from None
        if now >= expires:
            raise BadTicket("the ticket expired: ask for a new one")
        return str(account), str(url), int(expires)


# -- per account -----------------------------------------------------------------------------------

class _Account:
    __slots__ = ("tickets", "active", "spent", "seen")

    def __init__(self):
        self.tickets: deque[float] = deque()  # when each ticket of the last minute was issued
        self.active = 0  # fetches now
        self.spent: deque[list] = deque()  # [minute, bytes] of the last hour
        self.seen = 0.0

    def ticket_wait(self, now: float, per_minute: int) -> float:
        """Seconds until another ticket may be issued (0: now)."""
        while self.tickets and self.tickets[0] <= now - 60.0:
            self.tickets.popleft()
        if len(self.tickets) < per_minute:
            return 0.0
        return max(1.0, self.tickets[len(self.tickets) - per_minute] + 60.0 - now)

    def bytes_used(self, now: float) -> int:
        while self.spent and self.spent[0][0] <= now - 3600.0:
            self.spent.popleft()
        return sum(b for _, b in self.spent)

    def bytes_wait(self, now: float, per_hour: int) -> float:
        """Seconds until the hour's bytes are under ``per_hour`` again (0: they are)."""
        used = self.bytes_used(now)
        if used < per_hour:
            return 0.0
        for minute, b in self.spent:
            used -= b
            if used < per_hour:
                return max(1.0, minute + 3600.0 - now)
        return 3600.0

    def spend(self, now: float, n: int) -> None:
        minute = now - now % 60.0
        if self.spent and self.spent[-1][0] == minute:
            self.spent[-1][1] += n
        else:
            self.spent.append([minute, n])


class MediaError(Exception):
    """An answer other than the media: ``status``, a reason, and headers (``Retry-After``)."""

    def __init__(self, status: int, why: str, headers: dict | None = None):
        super().__init__(why)
        self.status = status
        self.headers = headers or {}


class _Cut(Exception):
    """A transfer stopped part way: over its size, or the account's bytes for the hour."""


def _retry(seconds: float) -> dict:
    return {"Retry-After": str(max(1, math.ceil(seconds)))}


_RANGE = re.compile(r"bytes=(\d*)-(\d*)")
_CONTENT_RANGE = re.compile(r"bytes (\d+)-(\d+)/(\d+|\*)")


def _one_range(value: str | None) -> str | None:
    """The page's ``Range`` when it is one range of bytes; anything else is dropped."""
    if not value:
        return None
    m = _RANGE.fullmatch(value.strip())
    if m is None or not (m.group(1) or m.group(2)):
        return None
    if m.group(1) and m.group(2) and int(m.group(2)) < int(m.group(1)):
        return None
    return value.strip()


def _header(resp, name: bytes) -> str | None:
    for k, v in resp.headers:
        if k.lower() == name:
            return v.decode("latin-1")
    return None


class _Checked:
    """httpcore's network backend for the relay: a name is resolved once, every address checked,
    and the connection made to a checked address. TLS (httpcore's) still names the host, for SNI
    and the certificate."""

    def __init__(self, relay: "MediaRelay"):
        import httpcore

        self.relay = relay
        self.inner = relay.connector or httpcore.AnyIOBackend()
        self.ConnectError = httpcore.ConnectError
        self.ConnectTimeout = httpcore.ConnectTimeout

    async def connect_tcp(self, host: str, port: int, timeout: float | None = None,
                          local_address: str | None = None, socket_options=None):
        addresses = await self.relay.addresses(host, port)
        error: Exception | None = None
        for a in addresses[:MAX_ADDRESSES]:
            try:
                stream = await self.inner.connect_tcp(a, port, timeout=timeout,
                                                      local_address=local_address,
                                                      socket_options=socket_options)
            except (self.ConnectError, self.ConnectTimeout) as e:
                error = e
                continue
            self.relay.connected.append((host, a, port))
            if len(self.relay.connected) > 64:
                del self.relay.connected[:32]
            return stream
        raise error or self.ConnectError(f"no address for {host}")

    async def connect_unix_socket(self, path: str, timeout=None, socket_options=None):
        raise Refused(403, "the relay connects over TCP only")

    async def sleep(self, seconds: float) -> None:
        await self.inner.sleep(seconds)


class MediaRelay:
    """The relay. ``settings()`` is the hub's current MediaSettings; ``check_session(token)`` the
    account's principal for a TX.WTF session, or None (identity.Authenticator.session), and it
    raises LookupError when the hub has no TX.WTF; ``own_names()`` the names whose addresses are
    the hub's own. For tests: ``resolve(host, port)`` (the system's lookup), ``connector`` (an
    httpcore network backend that opens a TCP connection to a checked address), ``ssl_context``,
    ``clock`` (wall time), ``key`` (the tickets') and ``read_s``: how long the relay waits for the
    site's next bytes. A fetch whose site stalls before its first bytes holds its slot that long
    even when the page has gone: nothing is sent to the page yet, so nothing hears it go."""

    def __init__(self, settings: Callable[[], MediaSettings],
                 check_session: Callable[[str], Awaitable[dict | None]], *,
                 own_names: Callable[[], Iterable[str]] = lambda: (),
                 resolve: Callable[[str, int], Awaitable[list[str]]] | None = None,
                 connector=None, ssl_context=None, clock: Callable[[], float] = time.time,
                 key: bytes | None = None, read_s: float = READ_S):
        self.settings = settings
        self.check_session = check_session
        self.own_names = own_names
        self.resolve = resolve or _resolve
        self.connector = connector
        self.ssl_context = ssl_context
        self.clock = clock
        self.read_s = read_s
        self.tickets = Tickets(key)
        self.accounts: dict[str, _Account] = {}
        self.bad_signins: dict[str, deque[float]] = {}
        self.kinds: dict[str, str] = {}  # a ticket's hash -> what its file is (sniffed)
        self.connected: list[tuple[str, str, int]] = []  # (host, address, port), the latest
        self._own: tuple[float, frozenset] = (-1e18, frozenset())
        self._pool = None
        self.counts = {"tickets": 0, "fetches": 0, "bytes": 0, "cut": 0, "refused": 0}

    # -- where it goes -----------------------------------------------------------------------------

    async def own(self) -> frozenset:
        """The hub's own addresses: its names' (``own_names``), looked up every OWN_S seconds."""
        now = time.monotonic()
        if now - self._own[0] < OWN_S:
            return self._own[1]
        found = set()
        for name in dict.fromkeys(n for n in self.own_names() if n):
            try:
                found.update(ipaddress.ip_address(a.split("%", 1)[0])
                             for a in await self.resolve(name, 443))
            except (OSError, ValueError, asyncio.TimeoutError):
                continue
        self._own = (now, frozenset(found))
        return self._own[1]

    async def addresses(self, host: str, port: int) -> list[str]:
        """``host``'s addresses, each checked; Refused when it has none, or any is refused."""
        try:
            found = await self.resolve(host, port)
        except (OSError, asyncio.TimeoutError, UnicodeError) as e:
            raise MediaError(502, f"{host} doesn't resolve ({e.__class__.__name__})") from None
        if not found:
            raise MediaError(502, f"{host} doesn't resolve")
        own = await self.own()
        deny = self.settings().deny
        for a in found:
            why = address_refused(a, own, deny)
            if why is not None:
                raise Refused(403, f"{host} is {why}")
        return found

    # -- tickets -----------------------------------------------------------------------------------

    def _acct(self, account: str) -> _Account:
        a = self.accounts.get(account)
        if a is None:
            if len(self.accounts) >= MAX_KEYS:
                for k in [k for k, v in self.accounts.items() if v.active == 0][:MAX_KEYS // 4]:
                    del self.accounts[k]
            a = self.accounts[account] = _Account()
        return a

    def _bad_signin(self, address: str, count: bool) -> float:
        """Seconds until ``address`` may try another token (0: now); ``count`` records one."""
        now = time.monotonic()
        q = self.bad_signins.get(address)
        if q is None:
            if not count:
                return 0.0
            if len(self.bad_signins) >= MAX_KEYS:
                self.bad_signins.clear()
            q = self.bad_signins[address] = deque()
        while q and q[0] <= now - BAD_SIGNINS[1]:
            q.popleft()
        if count:
            q.append(now)
        if len(q) >= BAD_SIGNINS[0]:
            return max(1.0, q[0] + BAD_SIGNINS[1] - now)
        return 0.0

    async def ticket(self, authorization: str, url, address: str = "") -> dict:
        """``POST /media/ticket``: ``{"src", "expires"}`` for a signed-in account's ``url``, or
        MediaError."""
        s = self.settings()
        if not s.on:
            raise MediaError(404, "the media relay is off")
        scheme, _, token = (authorization or "").partition(" ")
        token = token.strip() if scheme.lower() == "bearer" else ""
        if not token:
            self.counts["refused"] += 1
            raise MediaError(401, "sign in to show pictures from other sites",
                             {"WWW-Authenticate": "Bearer"})
        wait = self._bad_signin(address, False)
        if wait:
            self.counts["refused"] += 1
            raise MediaError(429, "too many refused sign-ins from this address", _retry(wait))
        try:
            principal = await self.check_session(token)
        except LookupError as e:
            raise MediaError(404, str(e) or "this hub has no website to sign in with") from None
        pid = str((principal or {}).get("id") or "")
        if not pid.startswith("txwtf:"):
            self._bad_signin(address, True)
            self.counts["refused"] += 1
            raise MediaError(401, "this session is unknown here: sign in again",
                             {"WWW-Authenticate": "Bearer"})
        now = self.clock()
        acct = self._acct(pid)
        acct.seen = now
        wait = acct.ticket_wait(now, s.tickets_per_minute)
        if wait:
            self.counts["refused"] += 1
            log.info("media: %s refused a ticket: %d a minute", pid, s.tickets_per_minute)
            raise MediaError(429, f"more than {s.tickets_per_minute} links a minute",
                             _retry(wait))
        acct.tickets.append(now)  # counted before the link is checked, so probing costs too
        try:
            t = check_url(url, s)
            await self.addresses(t.host, t.port)
        except Refused as e:
            self.counts["refused"] += 1
            log.info("media: %s refused a ticket for %s: %s", pid, _host_of(url), e)
            raise MediaError(e.status, str(e)) from None
        expires = int(now) + s.ticket_seconds
        self.counts["tickets"] += 1
        return {"src": f"/media/fetch/{self.tickets.issue(pid, t.url, expires)}",
                "expires": expires}

    # -- fetches -----------------------------------------------------------------------------------

    def _connection_pool(self):
        if self._pool is None:
            import httpcore

            self._pool = httpcore.AsyncConnectionPool(
                ssl_context=self.ssl_context, max_connections=64, max_keepalive_connections=16,
                keepalive_expiry=30.0, http1=True, http2=False, retries=0,
                network_backend=_Checked(self))
        return self._pool

    async def _get(self, t: Target, headers: list[tuple[bytes, bytes]]):
        import httpcore

        host = f"[{t.host}]" if ":" in t.host else t.host
        if t.port != (443 if t.scheme == "https" else 80):
            host += f":{t.port}"
        req = httpcore.Request(
            "GET", httpcore.URL(scheme=t.scheme.encode(), host=t.host.encode("ascii"),
                                port=t.port, target=t.target.encode("ascii")),
            headers=[(b"Host", host.encode("ascii")), (b"User-Agent", USER_AGENT.encode()),
                     (b"Accept", b"image/*, video/*"), (b"Accept-Encoding", b"identity")]
            + headers,
            extensions={"timeout": {"connect": CONNECT_S, "read": self.read_s, "write": READ_S,
                                    "pool": CONNECT_S}})
        try:
            return await self._connection_pool().handle_async_request(req)
        except httpcore.TimeoutException:
            raise MediaError(504, f"{t.host} didn't answer in time") from None
        except (httpcore.NetworkError, httpcore.ProtocolError) as e:
            raise MediaError(502, f"couldn't fetch from {t.host} ({e.__class__.__name__})") \
                from None

    async def _open(self, t: Target, headers: list[tuple[bytes, bytes]], s: MediaSettings):
        """GET ``t``, following at most ``s.redirects`` redirects, each checked as the link was:
        (the response, the target that answered)."""
        for hop in range(s.redirects + 1):
            resp = await self._get(t, headers)
            if resp.status not in REDIRECTS:
                return resp, t
            location = _header(resp, b"location")
            await resp.aclose()
            if not location:
                raise MediaError(502, f"{t.host} redirected nowhere")
            if hop == s.redirects:
                raise MediaError(502, f"more than {s.redirects} redirects")
            try:
                t = check_url(urljoin(t.url, location), s)
            except Refused as e:
                raise Refused(e.status, f"a redirect: {e}") from None
        raise AssertionError("unreachable")

    @staticmethod
    async def _head(chunks: AsyncIterator[bytes], host: str) -> bytes:
        """The reply's first SNIFF bytes (fewer when it is shorter); the site's trouble while
        they come is MediaError."""
        import httpcore

        head = b""
        try:
            while len(head) < SNIFF:
                try:
                    head += await chunks.__anext__()
                except StopAsyncIteration:
                    break
        except httpcore.TimeoutException:
            raise MediaError(504, f"{host} didn't send in time") from None
        except (httpcore.NetworkError, httpcore.ProtocolError) as e:
            why = f"couldn't fetch from {host} ({e.__class__.__name__})"
            raise MediaError(502, why) from None
        return head

    async def _kind_from_start(self, t: Target, s: MediaSettings) -> str | None:
        """What the file is, from its first bytes, for a range that doesn't start with them."""
        resp, t = await self._open(t, [(b"Range", f"bytes=0-{SNIFF - 1}".encode())], s)
        try:
            if resp.status not in (200, 206):
                return None
            return sniff(await self._head(resp.aiter_stream(), t.host))
        finally:
            await resp.aclose()

    async def fetch(self, ticket: str, range_header: str | None = None,
                    if_range: str | None = None) -> "Relayed":
        """``GET /media/fetch/<ticket>``: the response that streams the media, or MediaError."""
        s = self.settings()
        if not s.on:
            raise MediaError(404, "the media relay is off")
        now = self.clock()
        try:
            account, url, _ = self.tickets.open(ticket, now)
        except BadTicket as e:
            raise MediaError(410, str(e)) from None
        try:
            t = check_url(url, s)  # again: the settings may have changed since
        except Refused as e:
            raise MediaError(e.status, str(e)) from None
        acct = self._acct(account)
        acct.seen = now
        if acct.active >= s.concurrent:
            self.counts["refused"] += 1
            raise MediaError(429, f"more than {s.concurrent} pictures or videos at once",
                             _retry(1))
        wait = acct.bytes_wait(now, s.bytes_per_hour)
        if wait:
            self.counts["refused"] += 1
            log.info("media: %s refused %s: the hour's bytes are used", account, t.host)
            raise MediaError(429, "this account's pictures and videos for the hour are used",
                             _retry(wait))
        acct.active += 1
        self.counts["fetches"] += 1
        rec = {"account": account, "host": t.host, "path": t.path_hash, "bytes": 0}
        resp = None
        try:
            headers = []
            rng = _one_range(range_header)
            if rng:
                headers.append((b"Range", rng.encode("ascii")))
                if if_range:
                    headers.append((b"If-Range", if_range.encode("latin-1", "replace")))
            resp, t = await self._open(t, headers, s)
            rec["host"] = t.host
            if resp.status == 416:  # the range is past the end: said as upstream said it
                out = [(b"content-range", (_header(resp, b"content-range") or "").encode())]
                await resp.aclose()
                resp = None
                self._done(acct, rec, "416")
                return Relayed(416, list(SECURITY_HEADERS) + out)
            if resp.status not in (200, 206):
                raise MediaError(502, f"{t.host} answered HTTP {resp.status}")
            start, total = 0, None
            if resp.status == 206:
                m = _CONTENT_RANGE.fullmatch((_header(resp, b"content-range") or "").strip())
                if m is None:
                    raise MediaError(502, f"{t.host} answered a range with no Content-Range")
                start = int(m.group(1))
                total = int(m.group(3)) if m.group(3) != "*" else None
            elif (_header(resp, b"content-length") or "").strip().isdigit():
                total = int(_header(resp, b"content-length"))
            chunks = resp.aiter_stream()
            head = b""
            key = hashlib.sha256(ticket.encode()).hexdigest()
            if start == 0:
                head = await self._head(chunks, t.host)
                kind = sniff(head)
            else:  # a seek: the type is the file's first bytes', sniffed before or now
                kind = self.kinds.get(key) or await self._kind_from_start(t, s)
            if kind is None or kind not in s.types:
                allowed = ", ".join(x.upper() for x in s.types)
                raise MediaError(415, f"not a picture or video the relay passes ({allowed})")
            if key not in self.kinds:
                if len(self.kinds) >= MAX_KEYS:
                    self.kinds.clear()
                self.kinds[key] = kind
            cap = s.image_max if kind in IMAGES else s.video_max
            if (total is not None and total > cap) or start >= cap:
                raise MediaError(413, f"larger than {cap / (1 << 20):g} MiB, the most for "
                                      f"{'a picture' if kind in IMAGES else 'a video'}")
            out = list(SECURITY_HEADERS) + [(b"content-type", mime(kind).encode())]
            out += [(k.lower(), v) for k, v in resp.headers if k.lower() in PASSED]
            body = self._body(head, chunks, start, cap, acct, s, rec)
            answer = Relayed(resp.status, out, body, self._closer(resp, acct, rec))
            resp = None  # the answer closes it
            return answer
        except Refused as e:
            self._done(acct, rec, f"refused: {e}")
            raise MediaError(e.status, str(e)) from None
        except MediaError as e:
            self._done(acct, rec, f"{e.status}: {e}")
            raise
        except BaseException:
            self._done(acct, rec, "failed")
            raise
        finally:
            if resp is not None:
                await resp.aclose()

    async def fetch_whole(self, url: str, cap: int,
                          kind_of: Callable[[bytes], str | None] = sniff) -> tuple[str, bytes]:
        """The hub's own fetch of a picture (its logo and icon, copied into TX.WTF by
        txwtf_site.SiteSync): the link checked as a ticket's is (``check_url``, every address,
        each redirect, so the same ports, refused addresses and redirects), with the relay's own
        headers and no credential. It is for no account, so it takes no ticket and counts against
        no account's limits, and it runs whether or not the relay is on. The whole reply, at most
        CAP bytes: (what ``kind_of`` says its first bytes are, the bytes). Raises Refused, or
        MediaError: 413 past CAP, 415 when ``kind_of`` says None, 502 and 504 the site's trouble."""
        import httpcore

        s = self.settings()
        resp, t = await self._open(check_url(url, s), [], s)
        try:
            if resp.status != 200:
                raise MediaError(502, f"{t.host} answered HTTP {resp.status}")
            length = (_header(resp, b"content-length") or "").strip()
            if length.isdigit() and int(length) > cap:
                raise MediaError(413, f"{int(length):,} bytes, more than {cap:,}")
            chunks = resp.aiter_stream()
            data = await self._head(chunks, t.host)
            kind = kind_of(data)
            if kind is None:
                raise MediaError(415, "not a picture of a kind it takes")
            while len(data) <= cap:
                try:
                    data += await chunks.__anext__()
                except StopAsyncIteration:
                    return kind, data
                except httpcore.TimeoutException:
                    raise MediaError(504, f"{t.host} didn't send in time") from None
                except (httpcore.NetworkError, httpcore.ProtocolError) as e:
                    raise MediaError(502, f"couldn't fetch from {t.host} "
                                          f"({e.__class__.__name__})") from None
            raise MediaError(413, f"more than {cap:,} bytes")
        finally:
            await resp.aclose()

    async def _body(self, head: bytes, chunks: AsyncIterator[bytes], start: int, cap: int,
                    acct: _Account, s: MediaSettings, rec: dict) -> AsyncIterator[bytes]:
        """The reply's bytes from ``start``: cut off (_Cut) past ``cap``, past the account's
        bytes for the hour, or when the site's reply fails."""
        import httpcore

        at = start
        first = True
        while True:
            if first and head:
                chunk = head
            else:
                try:
                    chunk = await chunks.__anext__()
                except StopAsyncIteration:
                    return
                except (httpcore.TimeoutException, httpcore.NetworkError,
                        httpcore.ProtocolError) as e:
                    raise _Cut(f"the site's reply failed ({e.__class__.__name__})") from None
            first = False
            if not chunk:
                continue
            if at + len(chunk) > cap:
                raise _Cut(f"past {cap / (1 << 20):g} MiB")
            now = self.clock()
            if acct.bytes_used(now) + len(chunk) > s.bytes_per_hour:
                raise _Cut("the account's bytes for the hour are used")
            at += len(chunk)
            acct.spend(now, len(chunk))
            rec["bytes"] += len(chunk)
            self.counts["bytes"] += len(chunk)
            yield chunk

    def _closer(self, resp, acct: _Account, rec: dict) -> Callable[[str], Awaitable[None]]:
        async def close(outcome: str) -> None:
            try:
                await resp.aclose()
            finally:
                self._done(acct, rec, outcome)
        return close

    def _done(self, acct: _Account, rec: dict, outcome: str) -> None:
        """A fetch ended: its slot given back, and its line in the log (once)."""
        if rec.get("done"):
            return
        rec["done"] = True
        acct.active = max(0, acct.active - 1)
        if outcome.startswith("cut"):
            self.counts["cut"] += 1
        elif outcome not in ("ok", "416", "client gone"):
            self.counts["refused"] += 1
        log.info("media: %s %s %d bytes, %s (path #%s)", rec["account"], rec["host"],
                 rec["bytes"], outcome, rec["path"])

    def stats(self) -> dict:
        return {**self.settings().as_dict(), **self.counts,
                "active": sum(a.active for a in self.accounts.values()),
                "accounts": len(self.accounts)}

    async def aclose(self) -> None:
        if self._pool is not None:
            await self._pool.aclose()
            self._pool = None


def _host_of(url) -> str:
    try:
        return urlsplit(str(url)).hostname or "?"
    except ValueError:
        return "?"


class Relayed(Response):
    """The relay's reply, an ASGI response of its own: the upstream body streamed; a transfer cut
    off part way ends with the connection closed (no last chunk, or short of its
    ``Content-Length``), so the page sees an error, not a short picture; the upstream read stops
    when the page goes; and the fetch's slot is given back however it ends."""

    def __init__(self, status: int, headers: list[tuple[bytes, bytes]],
                 body: AsyncIterator[bytes] | None = None,
                 close: Callable[[str], Awaitable[None]] | None = None):
        # No Response.__init__: it would add a Content-Length for a body of its own.
        self.status_code = status
        self.raw_headers = headers
        self.body_iterator = body
        self.close = close
        self.background = None

    async def _send_all(self, send) -> str:
        await send({"type": "http.response.start", "status": self.status_code,
                    "headers": self.raw_headers})
        if self.body_iterator is not None:
            try:
                async for chunk in self.body_iterator:
                    await send({"type": "http.response.body", "body": chunk, "more_body": True})
            except _Cut as e:
                return f"cut: {e}"  # no last chunk: the server closes the connection
        await send({"type": "http.response.body", "body": b"", "more_body": False})
        return "ok"

    @staticmethod
    async def _page_gone(receive) -> None:
        while (await receive())["type"] != "http.disconnect":
            pass

    async def __call__(self, scope, receive, send) -> None:
        outcome = "client gone"
        sending = asyncio.ensure_future(self._send_all(send))
        watching = asyncio.ensure_future(self._page_gone(receive))
        try:
            await asyncio.wait({sending, watching}, return_when=asyncio.FIRST_COMPLETED)
            if sending.done():
                try:
                    outcome = sending.result()
                except OSError:
                    pass  # the page went while it was sent to
                except Exception as e:
                    outcome = f"failed: {e.__class__.__name__}"
                    raise
        finally:
            for task in (sending, watching):
                task.cancel()
            await asyncio.gather(sending, watching, return_exceptions=True)
            if self.body_iterator is not None and hasattr(self.body_iterator, "aclose"):
                await self.body_iterator.aclose()
            if self.close is not None:
                await self.close(outcome)


def for_service(service) -> MediaRelay:
    """The hub's relay: its settings the hub's (read at each request), its sessions TX.WTF's
    through the relay's authenticate hook (``service.identity``), and its own addresses those of
    the hub's public names and of this host's name."""

    async def session(token: str) -> dict | None:
        ident = service.identity
        if ident is None or not getattr(ident, "txwtf_url", ""):
            raise LookupError("this hub has no website to sign in with")
        return await ident.session(token, "the media relay")

    def own_names() -> list[str]:
        c = service.hub.config
        names = [socket.gethostname()]
        for value in (c.public_address, c.dc_proxy_address, c.nmdcs_address):
            if value:
                try:
                    host = urlsplit(value if "://" in value else f"//{value}").hostname
                except ValueError:
                    continue
                if host:
                    names.append(host)
        return names

    return MediaRelay(lambda: MediaSettings.of(service.hub.config), session, own_names=own_names)


def install(app, service) -> None:
    """``POST /media/ticket`` and ``GET /media/fetch/<ticket>`` on the hub's HTTP API. They answer
    404 while ``service.media`` is None."""
    from fastapi import HTTPException, Request

    from .links import client_address

    def relay() -> MediaRelay:
        m = getattr(service, "media", None)
        if m is None:
            raise HTTPException(404, "this hub has no media relay")
        return m

    def refuse(e: MediaError, extra=()) -> HTTPException:
        headers = dict(e.headers)
        headers.update({k.decode(): v.decode() for k, v in extra})
        return HTTPException(e.status, str(e), headers=headers or None)

    @app.post("/media/ticket")
    async def media_ticket(request: Request) -> dict:
        m = relay()
        auth = request.headers.get("authorization") or ""
        url = None
        if auth.lower().startswith("bearer "):  # a guest's body is never read
            raw = b""
            async for chunk in request.stream():
                raw += chunk
                if len(raw) > MAX_BODY:
                    raise HTTPException(413, f"a ticket request is at most {MAX_BODY} bytes")
            try:
                url = json.loads(raw or b"null").get("url")
            except (ValueError, AttributeError):
                raise HTTPException(400, 'the body is {"url": "<the link>"}') from None
        try:
            return await m.ticket(auth, url, client_address(request))
        except MediaError as e:
            raise refuse(e) from None

    @app.get("/media/fetch/{ticket}")
    async def media_fetch(ticket: str, request: Request):
        m = relay()
        try:
            return await m.fetch(ticket, request.headers.get("range"),
                                 request.headers.get("if-range"))
        except MediaError as e:
            raise refuse(e, SECURITY_HEADERS) from None
