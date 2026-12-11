"""The NMDC listeners on the host's asyncio loop: plain TCP (411) and NMDCS, TLS from the first byte
(4111) (P1 §1, P7 §1).

Writes to a connection are gathered per event-loop turn and written as one buffer, so a fan-out of
a chat line or a search to thousands of users costs one ``transport.write`` per user per turn
(P4 §1). A reader whose unsent output passes ``output_queue_max`` is closed (P1 §6).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import ipaddress
import logging
import os
import re
import socket
import ssl
from dataclasses import dataclass, field

from .capture import Capture
from .hub import Hub, Session

log = logging.getLogger("sublevels.nmdc")


class NmdcConnection(asyncio.Protocol):
    def __init__(self, hub: Hub, protocol: str, tls: bool):
        self.hub = hub
        self.protocol = protocol
        self.tls = tls
        self.transport: asyncio.Transport | None = None
        self.session: Session | None = None
        self.buf = bytearray()
        self.out: list[bytes] = []
        self.pending = 0
        self.closing = False
        self.loop = asyncio.get_running_loop()
        self.capture = None  # a file, when the hub captures (HubConfig.capture_dir)

    # -- the hub's Conn ----------------------------------------------------------------------------

    def write(self, data: bytes) -> None:
        if self.closing or self.transport is None:
            return
        if self.capture is not None:
            self.capture.sent(data)
        if not self.out:
            self.loop.call_soon(self.flush)
        self.out.append(data)
        self.pending += len(data)
        limit = self.hub.limits.output_queue_max
        if self.pending + self.transport.get_write_buffer_size() > limit:
            self.out.clear()
            self.pending = 0
            self.hub.counters.refuse("slow_reader")
            if self.session is not None:
                self.hub.close(self.session, "slow reader")
            self.abort()

    def flush(self) -> None:
        if self.out and self.transport is not None and not self.transport.is_closing():
            self.transport.write(b"".join(self.out))
        self.out.clear()
        self.pending = 0

    def close(self) -> None:
        """Send what is queued, then close."""
        if self.closing:
            return
        self.closing = True
        if self.transport is not None:
            self.flush()
            self.transport.close()

    def abort(self) -> None:
        self.closing = True
        if self.transport is not None:
            self.transport.abort()

    # -- asyncio -----------------------------------------------------------------------------------

    def connection_made(self, transport) -> None:
        self.transport = transport
        peer = transport.get_extra_info("peername") or ("0.0.0.0", 0)
        cap = self.hub.config.capture_dir
        if cap:
            self.capture = Capture(cap, self.hub._ids + 1, self.protocol, peer)
        self.session = self.hub.connect(self, peer[0], peer[1], self.protocol, self.tls)

    def data_received(self, data: bytes) -> None:
        s = self.session
        if s is None or self.closing:
            return
        if not self.hub.received(s, len(data)):
            return
        buf = self.buf
        buf += data
        start = 0
        while not self.closing:
            end = buf.find(b"|", start)
            if end < 0:
                break
            if end + 1 - start > self.hub.max_message(s):
                self.hub.too_long(s)
                return
            msg = bytes(buf[start:end + 1])
            if self.capture is not None:
                self.capture.received(msg)
            self.hub.message(s, msg)
            start = end + 1
        if start:
            del buf[:start]
        if not self.closing and len(buf) > self.hub.max_message(s):
            self.hub.too_long(s)

    def connection_lost(self, exc) -> None:
        self.closing = True
        if self.capture is not None:
            reason = self.session.close_reason if self.session is not None else ""
            self.capture.close(str(reason or exc or "by the client"))
            self.capture = None
        if self.session is not None:
            self.hub.disconnect(self.session, f"connection lost ({exc})" if exc else
                                "closed by the client")
        self.out.clear()
        self.transport = None


def split_listen(address: str) -> tuple[str, int]:
    host, sep, port = address.rpartition(":")
    if not sep or not port.isdigit():
        raise ValueError(f"{address!r} is not ADDR:PORT")
    return host.strip("[]") or "0.0.0.0", int(port)


def any_family(host: str) -> str | None:
    """None when a listen address's host is the IPv6 wildcard (``[::]:PORT``, or ``[0::0]``),
    which means both families; else the host as given (``0.0.0.0``, the default, is IPv4 only)."""
    try:
        a = ipaddress.ip_address(host)
    except ValueError:
        return host
    return None if a.version == 6 and a.is_unspecified else host


def both_family_sockets(port: int) -> list[socket.socket]:
    """For ``[::]:PORT``: a socket bound for each family on one port, IPv6 (IPV6_V6ONLY) and IPv4,
    so an IPv4 peer is plain IPv4. asyncio alone sets IPV6_V6ONLY on ``::``, and with host None it
    binds each family to its own port when PORT is 0. Where the kernel has no IPv6, the IPv4
    socket alone. Raises OSError when the port can't be bound."""
    reuse = os.name != "nt"  # as asyncio's create_server
    for _ in range(20):
        try:
            v6 = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        except OSError:  # no IPv6 here
            v6 = None
        socks = []
        try:
            if v6 is not None:
                socks.append(v6)
                v6.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                if reuse:
                    v6.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                v6.bind(("::", port))
            v4 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            socks.append(v4)
            if reuse:
                v4.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            v4.bind(("0.0.0.0", v6.getsockname()[1] if v6 is not None else port))
            return socks
        except OSError:
            for s in socks:
                s.close()
            if port:
                raise
    raise OSError(f"no port free on both IPv4 and IPv6 for [::]:{port}")


async def serve_any(factory, host: str, port: int, **kw) -> list[asyncio.base_events.Server]:
    """``loop.create_server(factory, host, port, **kw)``, with ``[::]`` as both families on one
    port (both_family_sockets): one server for each socket."""
    loop = asyncio.get_running_loop()
    if any_family(host) is not None:
        return [await loop.create_server(factory, host, port, **kw)]
    return [await loop.create_server(factory, sock=s, **kw) for s in both_family_sockets(port)]


_PEM_CERT = re.compile(r"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", re.S)


def keyprint_of(cert_path: str) -> str:
    """P7 §1 / [ADC-EXT] KEYP: ``SHA256/`` and the base32 (RFC 4648, unpadded) SHA-256 of the
    hub's certificate (the first in the chain file), as clients pin it with ``?kp=``."""
    with open(cert_path, encoding="ascii", errors="replace") as f:
        m = _PEM_CERT.search(f.read())
    if m is None:
        raise ValueError(f"{cert_path}: no PEM certificate")
    der = ssl.PEM_cert_to_DER_cert(m.group(0))
    return "SHA256/" + base64.b32encode(hashlib.sha256(der).digest()).decode().rstrip("=")


class TlsContext:
    """The NMDCS listener's TLS context: TLS 1.2 and 1.3 (P7 §1). It reloads the certificate when
    its file changes; new handshakes use the new one, and open connections are untouched."""

    def __init__(self, cert: str, key: str, on_reload=None):
        self.cert, self.key = cert, key
        self.on_reload = on_reload  # called with the new keyprint after every load
        self.keyprint = ""
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.minimum_version = ssl.TLSVersion.TLSv1_2
        self.stamp = None
        self.load()

    def _stamp(self):
        return tuple(os.stat(p).st_mtime_ns for p in (self.cert, self.key))

    def load(self) -> None:
        self.context.load_cert_chain(self.cert, self.key)
        self.stamp = self._stamp()
        self.keyprint = keyprint_of(self.cert)
        if self.on_reload is not None:
            self.on_reload(self.keyprint)

    def reload_if_changed(self) -> bool:
        try:
            stamp = self._stamp()
        except OSError:
            return False
        if stamp == self.stamp:
            return False
        try:
            self.load()
        except (OSError, ssl.SSLError) as e:
            log.warning("NMDCS: the new certificate could not be loaded (%s); keeping the old one",
                        e)
            self.stamp = stamp
            return False
        log.info("NMDCS: reloaded the certificate %s", self.cert)
        return True


@dataclass
class Listeners:
    servers: list = field(default_factory=list)
    tls: TlsContext | None = None
    watcher: asyncio.Task | None = None
    # The listeners on the native engine (engine.EngineListener): plain NMDC, and NMDCS when the
    # engine has TLS. The one that made the engine (plain python) is first, and closes last.
    engines: list = field(default_factory=list)

    @property
    def engine(self):
        return self.engines[0] if self.engines else None

    def addresses(self) -> list[tuple[str, str, int]]:
        """(protocol, host, port) of each listening socket."""
        out = [a for e in self.engines for a in e.addresses()]
        for proto, server in self.servers:
            for sock in server.sockets or []:
                name = sock.getsockname()
                out.append((proto, name[0], name[1]))
        return out

    async def close(self, hub: Hub | None = None) -> None:
        if self.watcher is not None:
            self.watcher.cancel()
        for _, server in self.servers:
            server.close()
        if hub is not None:
            for s in list(hub.sessions.values()):
                hub.close(s, "hub shutting down")
        for _, server in self.servers:
            await server.wait_closed()
        for e in reversed(self.engines):
            await e.close(hub)


async def _watch_cert(tls: TlsContext, every: float) -> None:
    while True:
        await asyncio.sleep(every)
        tls.reload_if_changed()


def pick_transport(cfg) -> str:
    """The plain-NMDC transport ``cfg.transport`` names: "auto" is the engine when this pycvc has
    it (libcvc 4.0.9+), else asyncio. Both capture (capture.py)."""
    if cfg.transport in ("asyncio", "engine"):
        return cfg.transport
    if cfg.transport != "auto":
        raise ValueError(f"SUBLEVELS_NMDC_TRANSPORT: {cfg.transport!r} is not auto, engine or "
                         "asyncio")
    from .engine import available

    return "engine" if available() else "asyncio"


def config_problem(cfg) -> str:
    """Why the listeners can't start as ``cfg`` says ("" when they can), found before anything is
    bound, so ``sublevels check`` says it too, not only a crash-looping ``serve``."""
    if cfg.detect_tls and cfg.nmdc_listen != "off":
        if pick_transport(cfg) != "engine":
            why = ("SUBLEVELS_NMDC_TRANSPORT=asyncio" if cfg.transport == "asyncio"
                   else "this pycvc has no connection engine (libcvc 4.0.9+)")
            return ("SUBLEVELS_DETECT_TLS needs plain NMDC on the native engine with TLS "
                    f"(libcvc 4.0.10+), and it is on asyncio: {why}")
        if not (cfg.tls_cert and cfg.tls_key):
            return "SUBLEVELS_DETECT_TLS needs SUBLEVELS_TLS_CERT and SUBLEVELS_TLS_KEY"
    return ""


async def start_listeners(hub: Hub, *, cert_check_every: float = 30.0, net=None) -> Listeners:
    """Listen as ``hub.config`` says: ``nmdc_listen`` (plain) and ``nmdcs_listen`` (TLS, with
    ``tls_cert`` and ``tls_key``); either may be "off". NMDCS without a certificate is skipped with
    a warning. With ``transport`` "engine" (or "auto", resolved by ``pick_transport``), plain NMDC
    is on the native engine (``net``, else one made for this loop), and so is NMDCS when the
    engine has TLS (libcvc N3, 4.0.10); otherwise NMDCS is on the loop's own sockets here."""
    hub.config = hub.config.with_(transport=pick_transport(hub.config))
    cfg = hub.config
    loop = asyncio.get_running_loop()
    out = Listeners()
    on_engine = cfg.transport == "engine"
    if on_engine:
        from .engine import available, make_engine

        if not available():
            raise RuntimeError("SUBLEVELS_NMDC_TRANSPORT=engine, but this pycvc has no connection "
                               "engine (libcvc N2, transfix/libcvc#1434)")
        own = ours = net is None
        if own:
            net = make_engine(cfg.net_threads)
    if cfg.detect_tls and cfg.nmdc_listen != "off":
        from .engine import tls_available

        problem = config_problem(cfg)
        if problem:
            raise RuntimeError(problem)
        if not tls_available(net):
            raise RuntimeError("SUBLEVELS_DETECT_TLS needs the native engine with TLS (libcvc "
                               "4.0.10+), and this engine has none")
    if cfg.nmdc_listen != "off" and on_engine:
        from .engine import start_engine_listener

        detect = dict(tls=(cfg.tls_cert, cfg.tls_key), detect_tls_ms=cfg.detect_tls_ms,
                      watch_ms=int(cert_check_every * 1000)) if cfg.detect_tls else {}
        out.engines.append(start_engine_listener(hub, net, own=own, ours=ours, **detect))
        own = False
    elif cfg.nmdc_listen != "off":
        h, p = split_listen(cfg.nmdc_listen)
        for server in await serve_any(lambda: NmdcConnection(hub, "nmdc", False), h, p,
                                      backlog=cfg.listen_backlog):
            out.servers.append(("nmdc", server))
    if cfg.nmdcs_listen != "off":
        from .engine import tls_available

        if not (cfg.tls_cert and cfg.tls_key):
            log.warning("NMDCS: no certificate configured (SUBLEVELS_TLS_CERT, SUBLEVELS_TLS_KEY): "
                        "not listening on %s", cfg.nmdcs_listen)
        elif on_engine and tls_available(net):
            from .engine import start_engine_listener

            out.engines.append(start_engine_listener(
                hub, net, own=own, protocol="nmdcs", listen=cfg.nmdcs_listen,
                tls=(cfg.tls_cert, cfg.tls_key), watch_ms=int(cert_check_every * 1000),
                ours=ours))
            own = False
        else:
            if on_engine:
                log.info("NMDCS: this engine has no TLS (libcvc before 4.0.10, or no libssl): "
                         "NMDCS stays on the loop's own sockets")
            out.tls = TlsContext(cfg.tls_cert, cfg.tls_key, on_reload=hub.set_keyprint)
            h, p = split_listen(cfg.nmdcs_listen)
            for server in await serve_any(lambda: NmdcConnection(hub, "nmdcs", True), h, p,
                                          ssl=out.tls.context, backlog=cfg.listen_backlog):
                out.servers.append(("nmdcs", server))
            out.watcher = loop.create_task(_watch_cert(out.tls, cert_check_every))
    if on_engine and own:  # the engine is ours, but no listener took it: stop it
        await asyncio.to_thread(net.stop)
        net.detach_loop()
    for proto, host, port in out.addresses():
        log.info("NMDC: listening for %s on %s:%d", proto, host, port)
    return out
