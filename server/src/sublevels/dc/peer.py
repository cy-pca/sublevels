"""A P8 connection as the downloader sees it (spec/nmdc/P8-client.md §2–§4, §8).

- :func:`connect`: the connecting side (we received ``$ConnectToMe``): TCP within 30 s, TLS when the
  request said ``S``, then the handshake.
- :class:`Listener`: the accepting side: one port for plain and TLS, told apart by the first byte
  (0x16 starts a TLS record, ``$`` a message), and :class:`Expected` connections matched by
  ``$MyNick``. Nothing is sent to a connection that matches nothing.
- :func:`handshake`: ``$MyNick``, ``$Lock``, ``$Supports``, ``$Direction`` and ``$Key`` in §3.2's
  order, with §3.7's errors. The result is a :class:`Peer`.
- :meth:`Peer.get`: one ``$ADCGET`` and its answer, with ``ZL1``; ``$MaxedOut`` and ``$Error`` map
  to :class:`MaxedOut`, :class:`NotAvailable` and :class:`Refused`.
"""

from __future__ import annotations

import asyncio
import errno
import logging
import socket
import ssl
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from .. import __version__
from ..nmdc.codec import code_page, key_matches, lock_to_key, make_lock
from ..nmdc.limits import client_group, plain_ip
from . import tls as T
from .wire import (ProtocolError, Snd, Stats, Stream, adcget, direction_number, direction_outcome,
                   lock_of, parse_adcsnd, parse_direction)

log = logging.getLogger("sublevels.dc")

CONNECT = 30.0  # TCP connect (§2.3)
HANDSHAKE = 30.0  # from the connection being up to both $Keys (§3.7)
ANSWER = 30.0  # a request's answer (§8)
EXPECTED = 60.0  # an expected inbound connection (§2.2)
PER_ADDRESS = 10  # inbound connections being handshaken from one address (§8)
SUPPORTS = b"$Supports MiniSlots XmlBZList ADCGet TTHL TTHF ZLIG|"
SECURE_REQUIRED = b"$Error Secure connection required!|"


class PeerError(Exception):
    """The connection failed or the peer broke P8; the connection is closed."""


class MaxedOut(PeerError):
    """No slot (§4.6): retry later. ``position`` is the queue place, when the peer gave one."""

    def __init__(self, position: int | None):
        super().__init__("no slot" + (f" (queue position {position})" if position else ""))
        self.position = position


class Refused(PeerError):
    """``$Error`` with any text but File Not Available, or ``$Failed``: fatal to the connection."""


class TooOld(PeerError):
    """The peer lacks ``ADCGet`` or ``TTHF`` (§3.5): dropped as a source."""


# Between sublevels clients the bytes go client to client over the relay (FILES §2.5, Q6; Joe,
# 2026-12-18: "Keep client to client"), which needs both apps, TX.WTF Range and a libcvc stream
# into storage (FU5), none built yet. So another account's DC proxy is never a download source.
ACCOUNT_SOURCE = "downloads from another sublevels account need both apps; not yet supported"
OWN_SOURCE = "that's your own share"


class AccountSource(PeerError):
    """The source is a sublevels account's DC proxy, not an NMDC user (``ACCOUNT_SOURCE``):
    dropped as a source, not tried again."""


class NotAvailable(Exception):
    """``$Error File Not Available`` (or ``… no more exists``): this item only; the connection
    stays usable."""


def not_available(text: str) -> bool:
    return text.lower() == "file not available" or text.endswith(" no more exists")


@dataclass
class Config:
    """A P8 peer's side of a connection: who it is on the hub, and its policy."""

    nick: str
    cert: str = ""
    key: str = ""
    p2p_tls: str = "require"  # "require" or "prefer" (§2.4)
    encoding: str = "utf-8"  # the hub's code page (P1 §2), for $MyNick
    hub_ref: str = ""  # "<host>:<port>", appended to Pk= on the connecting side (§3.4)
    zl1_files: bool = False  # ask for ZL1 on file data too (§4.5)
    capture_dir: str = ""  # P8 captures (§9.1, capture.py), when set

    def __post_init__(self):
        self.cp = code_page(self.encoding)
        self._client_ctx = self._server_ctx = None

    def client_ctx(self) -> ssl.SSLContext:
        if self._client_ctx is None:
            self._client_ctx = T.client_context(self.cert, self.key)
        return self._client_ctx

    def server_ctx(self) -> ssl.SSLContext:
        if self._server_ctx is None:
            self._server_ctx = T.server_context(self.cert, self.key)
        return self._server_ctx


@dataclass
class Peer:
    """A connection after its handshake."""

    stream: Stream
    nick: str
    role: str  # "download" or "upload"
    supports: frozenset[str] = frozenset()
    tls: bool = False
    keyprint: str = ""
    key_ok: bool = True
    config: Config | None = None
    busy: bool = field(default=False, repr=False)

    def has(self, feature: str) -> bool:
        return feature in self.supports

    async def close(self) -> None:
        await self.stream.close()

    async def get(self, type_: str, ident: str, start: int, count: int, sink, *,
                  zl1: bool = False, flags: tuple[str, ...] = (),
                  max_bytes: int | None = None) -> Snd:
        """One request (§4.1–4.6). SINK gets the data as it arrives. ``zl1`` asks for compression
        when the peer listed ``ZLIG``. Returns the ``$ADCSND``; raises NotAvailable (the
        connection goes on), MaxedOut/Refused/PeerError (closed)."""
        if self.busy:
            raise RuntimeError("one request at a time")
        self.busy = True
        try:
            return await self._get(type_, ident, start, count, sink, zl1, flags, max_bytes)
        except (ProtocolError, OSError, ssl.SSLError) as e:
            await self.close()
            raise PeerError(str(e) or type(e).__name__) from None
        except PeerError:
            await self.close()
            raise
        finally:
            self.busy = False

    async def _get(self, type_, ident, start, count, sink, zl1, flags, max_bytes) -> Snd:
        s = self.stream
        fl = tuple(flags) + (("ZL1",) if zl1 and self.has("ZLIG") else ())
        s.write(adcget(type_, ident, start, count, fl))
        await s.drain()
        while True:
            cmd, args = await s.message(ANSWER)
            if cmd == b"ADCSND":
                snd = parse_adcsnd(args.decode("utf-8", "replace"))
                break
            if cmd == b"MaxedOut":
                s.stats.add("maxedout")
                a = args.strip()
                raise MaxedOut(int(a) if a.isdigit() else None)
            if cmd == b"Error":
                text = args.decode("utf-8", "replace")
                if not_available(text):
                    s.stats.add("not_available")
                    raise NotAvailable(text)
                s.stats.add("error")
                raise Refused(text)
            if cmd == b"Failed":
                s.stats.add("error")
                raise Refused(args.decode("utf-8", "replace"))
            s.malformed(cmd.decode("latin-1"))  # anything else: counted and ignored
        if snd.type != type_:
            raise ProtocolError(f"$ADCSND type {snd.type}, asked for {type_}")
        if snd.ident != ident:
            raise ProtocolError(f"$ADCSND for {snd.ident!r}, asked for {ident!r}")
        if snd.start != start or (count != -1 and snd.count != count):
            raise ProtocolError(f"$ADCSND {snd.start} {snd.count}, asked for {start} {count}")
        if max_bytes is not None and snd.count > max_bytes:
            raise ProtocolError(f"{snd.count} bytes is over the limit of {max_bytes}")
        if snd.zl1:
            await s.zdata(snd.count, sink)
        else:
            await s.data(snd.count, sink)
        s.stats.add("requests")
        return snd

    async def fetch(self, type_: str, ident: str, *, zl1: bool = False,
                    flags: tuple[str, ...] = (), max_bytes: int = 256 << 20) -> bytes:
        """A whole item of unknown size (``0 -1``) into memory, at most MAX_BYTES."""
        buf = bytearray()

        def sink(data: bytes):
            buf.extend(data)
            if len(buf) > max_bytes:
                raise ProtocolError(f"over {max_bytes} bytes")

        await self.get(type_, ident, 0, -1, sink, zl1=zl1, flags=flags, max_bytes=max_bytes)
        return bytes(buf)


# -- the handshake (§3) ---------------------------------------------------------------------------


async def handshake(stream: Stream, config: Config, *, side: str, want_download: bool,
                    peer_nick: str | None = None, is_online: Callable[[str], bool] | None = None,
                    number: int | None = None, timeout: float = HANDSHAKE) -> Peer:
    """§3.2 on an open connection. SIDE is ``"connecting"`` (we speak first, and learn who asked
    from the peer's ``$MyNick``, checked with IS_ONLINE) or ``"accepting"`` (the listener already
    matched PEER_NICK). Closes and raises PeerError on any of §3.7's failures."""
    try:
        return await asyncio.wait_for(
            _handshake(stream, config, side, want_download, peer_nick, is_online, number), timeout)
    except TimeoutError:
        await stream.close()
        stream.stats.add("handshake_failed:timeout")
        raise PeerError(f"handshake not done within {timeout:.0f} s") from None
    except (ProtocolError, OSError, ssl.SSLError) as e:
        await stream.close()
        stream.stats.add("handshake_failed:protocol")
        raise PeerError(str(e) or type(e).__name__) from None
    except PeerError:
        await stream.close()
        raise


async def _handshake(stream, config, side, want_download, peer_nick, is_online, number) -> Peer:
    s, cp = stream, config.cp
    lock = make_lock()
    pk = b"Pk=sublevels-" + __version__.encode()
    if side == "connecting" and config.hub_ref:
        pk += b"Ref=" + config.hub_ref.encode("ascii", "replace")
    hello = b"$MyNick " + cp.encode(config.nick) + b"|$Lock " + lock + b" " + pk + b"|"
    ours = "Download" if want_download else "Upload"
    n_ours = number if number is not None else direction_number()
    s.write(hello)
    await s.drain()

    nick = peer_nick
    their_lock = None
    supports: frozenset[str] | None = None
    theirs = None
    key_ok = None
    sent_key = False
    while not (sent_key and key_ok is not None):
        cmd, args = await s.message(HANDSHAKE)
        if nick is None:
            if cmd != b"MyNick":
                raise ProtocolError("the first message isn't $MyNick")
            nick = cp.decode(args)
            if not nick or (is_online is not None and not is_online(nick)):
                s.stats.add("handshake_failed:not_online")
                raise PeerError(f"{nick!r} isn't online")
            if nick == config.nick:
                s.stats.add("handshake_failed:own_nick")
                raise PeerError("a connection from our own nick")
            continue
        if cmd == b"MyNick":
            continue  # a second one is ignored
        if cmd == b"Lock":
            if their_lock is not None:
                continue
            their_lock = lock_of(args)
            if len(their_lock) < 2:
                raise ProtocolError("an empty $Lock")
            out = []
            if their_lock.startswith(b"EXTENDEDPROTOCOL"):
                out.append(SUPPORTS)
            out.append(f"$Direction {ours} {n_ours}|".encode())
            out.append(b"$Key " + lock_to_key(their_lock) + b"|")
            s.write(*out)
            await s.drain()
            sent_key = True
            continue
        if cmd == b"Supports":
            supports = frozenset(f for f in args.decode("latin-1").split(" ") if f)
            continue
        if cmd == b"Direction":
            if theirs is None:
                theirs = parse_direction(args.decode("latin-1"))
            continue
        if cmd == b"Key":
            if key_ok is None:
                key_ok = key_matches(lock, args)
                if not key_ok:
                    s.stats.add("bad_key")
                    log.info("dc: %s sent a $Key that doesn't answer our lock", nick)
            continue
        if cmd in (b"ADCGET", b"ADCSND", b"Get", b"Send", b"MaxedOut", b"Error"):
            raise ProtocolError(f"${cmd.decode('latin-1')} before the handshake is done")
        s.malformed(cmd.decode("latin-1"))

    if theirs is None:
        raise ProtocolError("no $Direction")
    role = direction_outcome(ours, n_ours, *theirs)
    if role is None:
        s.stats.add("handshake_failed:direction")
        raise PeerError(f"$Direction {ours} {n_ours} against {theirs[0]} {theirs[1]}: nobody "
                        "downloads")
    sup = supports or frozenset()
    if role == "download" and not {"ADCGet", "TTHF"} <= sup:
        s.stats.add("handshake_failed:too_old")
        raise TooOld(f"{nick} lacks ADCGet or TTHF")
    ssl_obj = s.writer.get_extra_info("ssl_object")
    kp = T.keyprint(ssl_obj.getpeercert(binary_form=True)) if ssl_obj is not None else ""
    peer = Peer(s, nick, role, sup, tls=ssl_obj is not None, keyprint=kp, key_ok=bool(key_ok),
                config=config)
    if s.capture is not None:
        s.capture.note(f"handshake done with {nick}: this side {role}s; it supports "
                       f"{' '.join(sorted(sup))}{'' if peer.key_ok else '; wrong $Key'}")
    log.info("dc: %s %s, %s%s", "downloading from" if role == "download" else "uploading to",
             nick, f"TLS {kp}" if peer.tls else "plain", "" if peer.key_ok else ", wrong $Key")
    return peer


def _capture(config: Config, side: str, writer):
    if not config.capture_dir:
        return None
    from .capture import P8Capture, tls_note
    cap = P8Capture(config.capture_dir, side, writer.get_extra_info("peername"))
    cap.note(tls_note(writer))
    return cap


def _stream(reader, writer, stats: Stats | None, config: Config | None = None,
            side: str = "connecting") -> Stream:
    cap = _capture(config, side, writer) if config is not None else None
    return Stream(reader, writer, stats=stats, capture=cap)


async def connect(host: str, port: int, secure: bool, config: Config, *, want_download: bool,
                  is_online: Callable[[str], bool] | None = None, number: int | None = None,
                  stats: Stats | None = None, timeout: float = CONNECT) -> Peer:
    """The connecting side (§2.3): to HOST:PORT, with TLS when SECURE. A plain request under
    ``p2p_tls = require`` is refused here, before connecting; a failed TLS handshake is never
    retried in clear."""
    if not secure and config.p2p_tls == "require":
        raise PeerError("a plain connection, and p2p_tls is require")
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(
            host, port, ssl=config.client_ctx() if secure else None,
            server_hostname="" if secure else None,
            ssl_handshake_timeout=T.HANDSHAKE if secure else None,
            limit=2 * 16 * 1024), timeout + (T.HANDSHAKE if secure else 0))
    except (OSError, TimeoutError, ssl.SSLError) as e:
        raise PeerError(f"connecting to {host}:{port}: {e or type(e).__name__}") from None
    s = _stream(reader, writer, stats, config, "connecting")
    return await handshake(s, config, side="connecting", want_download=want_download,
                           is_online=is_online, number=number)


# -- the accepting side (§2.2, §2.4) --------------------------------------------------------------


@dataclass
class Expect:
    """An expected inbound connection: from NICK, for OWNER (whatever the caller routes by)."""

    nick: str
    owner: object
    deadline: float
    address: str | None = None  # the hub's address for NICK, when known


class Expected:
    """Expected connections by nick, 60 s each; a second request to the same nick restarts its
    time (§2.2)."""

    def __init__(self, lifetime: float = EXPECTED, clock=time.monotonic):
        self.lifetime, self.clock = lifetime, clock
        self.by_nick: dict[str, Expect] = {}

    def _expire(self) -> None:
        now = self.clock()
        for k in [k for k, e in self.by_nick.items() if e.deadline <= now]:
            del self.by_nick[k]

    def pending(self, nick: str) -> Expect | None:
        self._expire()
        return self.by_nick.get(nick)

    def add(self, nick: str, owner: object, address: str | None = None) -> bool:
        """Record (or refresh) an expected connection from NICK for OWNER. False when another
        owner already has one pending from that nick (§9.1: it waits)."""
        self._expire()
        e = self.by_nick.get(nick)
        if e is not None and e.owner is not owner:
            return False
        self.by_nick[nick] = Expect(nick, owner, self.clock() + self.lifetime, address)
        return True

    def take(self, nick: str) -> Expect | None:
        self._expire()
        return self.by_nick.pop(nick, None)

    def drop(self, owner: object) -> None:
        for k in [k for k, e in self.by_nick.items() if e.owner is owner]:
            del self.by_nick[k]


@dataclass
class Inbound:
    """A matched inbound connection, before its handshake: the caller runs :func:`handshake`."""

    stream: Stream
    expect: Expect
    tls: bool


class Listener:
    """One port for plain and TLS (§2.4). Each matched connection goes to ON_MATCH(Inbound)."""

    def __init__(self, config_tls: Config, expected: Expected,
                 on_match: Callable[[Inbound], Awaitable[None]], *, p2p_tls: str = "require",
                 check_address: bool = True, per_address: int = PER_ADDRESS,
                 stats: Stats | None = None, first_wait: float = HANDSHAKE,
                 on_error: Callable[[str, BaseException], None] | None = None):
        self.config, self.expected, self.on_match = config_tls, expected, on_match
        self.on_error = on_error  # (address, error) for a connection that failed before a match
        self.p2p_tls, self.check_address = p2p_tls, check_address
        self.per_address, self.first_wait = per_address, first_wait
        self.stats = stats if stats is not None else Stats()
        self.cp = config_tls.cp
        self.handshaking: dict[str, int] = {}
        self.server: asyncio.base_events.Server | None = None
        self._sock: socket.socket | None = None
        self._task: asyncio.Task | None = None
        self._conns: set[asyncio.Task] = set()

    async def start(self, host: str, port: int) -> int:
        """Listen on HOST:PORT (0 picks one); returns the port. ``::`` (or ``0::0``) is one socket
        for both families where the host allows it (an IPv4 peer is then seen as
        ``::ffff:a.b.c.d``, and taken as ``a.b.c.d``), or IPv4 alone on a kernel without IPv6;
        another IPv6 address is IPv6 only; an IPv4 one IPv4 only."""
        from ..nmdc.listener import any_family

        if any_family(host) is None:
            try:
                sock = socket.create_server(("::", port), family=socket.AF_INET6,
                                            dualstack_ipv6=socket.has_dualstack_ipv6(),
                                            reuse_port=False)
            except OSError as e:
                if e.errno not in (errno.EAFNOSUPPORT, errno.EADDRNOTAVAIL):
                    raise
                log.warning("dc: no IPv6 on this host (%s): listening on IPv4 only", e)
                sock = socket.create_server(("0.0.0.0", port), reuse_port=False)
        elif ":" in host:
            sock = socket.create_server((host, port), family=socket.AF_INET6, reuse_port=False)
        else:
            sock = socket.create_server((host, port), reuse_port=False)
        sock.setblocking(False)
        self._sock = sock
        self._task = asyncio.get_running_loop().create_task(self._accept_loop())
        return sock.getsockname()[1]

    @property
    def families(self) -> set[int]:
        """The address families the listener takes: {4}, {6}, or {4, 6} for a dual-stack ``::``."""
        if self._sock is None:
            return set()
        if self._sock.family != socket.AF_INET6:
            return {4}
        try:
            v6only = self._sock.getsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY)
        except OSError:
            v6only = 1
        return {6} if v6only else {4, 6}

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
        if self._sock is not None:
            self._sock.close()
        for t in list(self._conns):
            t.cancel()
        await asyncio.gather(*self._conns, return_exceptions=True)

    async def _accept_loop(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            conn, addr = await loop.sock_accept(self._sock)
            ip = plain_ip(addr[0])
            key = client_group(ip)  # §8's per-address cap: an IPv6 peer's /64 is one address
            if self.handshaking.get(key, 0) >= self.per_address:
                self.stats.add("inbound_refused:per_address")
                conn.close()
                continue
            self.handshaking[key] = self.handshaking.get(key, 0) + 1
            t = loop.create_task(self._serve(conn, ip, key))
            self._conns.add(t)
            t.add_done_callback(self._conns.discard)

    async def _first_byte(self, conn: socket.socket) -> bytes:
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        loop.add_reader(conn.fileno(), lambda: fut.done() or fut.set_result(None))
        try:
            await asyncio.wait_for(fut, self.first_wait)
        finally:
            loop.remove_reader(conn.fileno())
        return conn.recv(1, socket.MSG_PEEK)

    async def _serve(self, conn: socket.socket, ip: str, key: str | None = None) -> None:
        loop = asyncio.get_running_loop()
        released = False
        key = ip if key is None else key

        def release():
            nonlocal released
            if not released:
                released = True
                self.handshaking[key] -= 1
                if not self.handshaking[key]:
                    del self.handshaking[key]

        stream = None
        try:
            conn.setblocking(False)
            first = await self._first_byte(conn)
            if first == b"\x16":
                secure = True
            elif first == b"$":
                secure = False
            else:
                self.stats.add("inbound_refused:not_p8")
                conn.close()
                return
            reader = asyncio.StreamReader(limit=2 * 16 * 1024)
            proto = asyncio.StreamReaderProtocol(reader)
            transport, _ = await loop.connect_accepted_socket(
                lambda: proto, conn, ssl=self.config.server_ctx() if secure else None,
                ssl_handshake_timeout=T.HANDSHAKE if secure else None)
            writer = asyncio.StreamWriter(transport, proto, reader, loop)
            stream = Stream(reader, writer, stats=self.stats,
                            capture=_capture(self.config, "accepting", writer))
            cmd, args = await stream.message(self.first_wait)
            if cmd != b"MyNick":
                self.stats.add("inbound_refused:first_not_mynick")
                await stream.close()
                return
            nick = self.cp.decode(args)
            e = self.expected.take(nick)
            if e is None:  # §2.2: closed, nothing sent
                self.stats.add("inbound_refused:unexpected")
                await stream.close()
                return
            if e.address and e.address != ip:
                self.stats.add("inbound_address_mismatch")
                log.info("dc: %s connected from %s, but the hub has %s", nick, ip, e.address)
                if self.check_address:
                    await stream.close()
                    return
            if not secure and self.p2p_tls == "require":
                self.stats.add("inbound_refused:plain")
                stream.write(SECURE_REQUIRED)
                await stream.drain()
                await stream.close()
                return
            release()
            try:
                await self.on_match(Inbound(stream, e, secure))
            except Exception as err:  # noqa: BLE001 - the owner's failure ends this connection only
                log.info("dc: inbound from %s (%s): %s", nick, ip, err)
                await stream.close()
        except (OSError, TimeoutError, ssl.SSLError, ProtocolError) as e:
            self.stats.add("inbound_failed")
            log.debug("dc: inbound from %s failed: %s", ip, e)
            if self.on_error is not None:
                self.on_error(ip, e)
            if stream is not None:
                await stream.close()
            else:
                conn.close()
        finally:
            release()
