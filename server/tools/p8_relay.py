"""A logging relay between two NMDC clients, for P8's "To capture" (spec/nmdc/P8-client.md, "How to
capture"): client-to-client connections, decrypted, without reading any client's source.

The hub points every ``$ConnectToMe`` at the relay (``Hub.ctm_hook``, set by :func:`install`):
the receiver connects to the relay instead of the requester, and the relay connects on to the
address the request carried, with TLS on each side when the request said ``S``. Clients accept a
peer's untrusted certificate (P8 §2.4), so the relay ends TLS on both sides with its own and sees
the plaintext; that is the missing authentication of P8 §2.5, put to use. Each connection is
matched by the connecting side's ``$MyNick`` against the requests the hub passed on (60 s), as the
DC proxy's listener does (sublevels.dc.peer).

Each relayed connection is written to ``<out>/p8-relay-<n>-<connecting>-<accepting>.log``: one
line per message, seconds since the connection, ``C`` (from the connecting side) or ``A`` (from the
accepting side), the bytes as Python escapes them. File data is never written, only its length
(after ``$ADCSND``, and ``ZL1`` streams as they inflate). ``#`` lines give both TLS sessions
(version, cipher, keyprint) and how the connection ended.

With ``ask_cert`` the relay asks the connecting side for a certificate (P8 §2.4: does a client
present one when asked?). Python's TLS can only ask by verifying, and a client's self-signed
certificate can't be verified, so a client that presents one fails the handshake with
``CERTIFICATE_VERIFY_FAILED`` (logged as ``presented a certificate``) and one that presents none
goes through (``no certificate``). Either way the answer is in the log; the transfer is not.

    run_hub.py --p8-relay DIR [--p8-relay-ask-cert]   (the hub and the relay in one process)
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import os
import ssl
import sys
import time
import zlib

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from sublevels.dc import peer as P  # noqa: E402
from sublevels.dc import tls as T  # noqa: E402

log = logging.getLogger("sublevels.p8relay")
_seq = itertools.count(1)


class Relay:
    def __init__(self, out: str, cert: str, key: str, ask_cert: bool = False):
        self.out, self.cert, self.key, self.ask_cert = out, cert, key, ask_cert
        os.makedirs(out, exist_ok=True)
        self.expected = P.Expected()
        self.listener: P.Listener | None = None
        self.host, self.port = "127.0.0.1", 0
        self.relayed = 0
        self.client_ctx = T.client_context(cert, key)

    async def start(self, host: str = "127.0.0.1", port: int = 0) -> int:
        cfg = P.Config(nick="", cert=self.cert, key=self.key, p2p_tls="prefer")
        if self.ask_cert:
            ctx = T.server_context(self.cert, self.key)
            ctx.verify_mode = ssl.CERT_OPTIONAL  # asks; a presented self-signed one fails
            ctx.load_verify_locations(self.cert)  # some CA list to send; none of theirs is on it
            cfg._server_ctx = ctx
        self.listener = P.Listener(cfg, self.expected, self._matched, p2p_tls="prefer",
                                   check_address=False, on_error=self._failed)
        self.host = host
        self.port = await self.listener.start(host, port)
        return self.port

    async def close(self) -> None:
        if self.listener is not None:
            await self.listener.close()

    def expect(self, nick: str, ip: str, port: int, tls: bool) -> str:
        """The connection NICK will open for a request to IP:PORT: return the relay's address."""
        self.expected.take(nick)  # a newer request to the same nick replaces a pending one
        self.expected.add(nick, (ip, port, tls))
        return f"{self.host}:{self.port}"

    def _failed(self, ip: str, e: BaseException) -> None:
        """A connection that failed before its $MyNick: with ask_cert, its certificate's fate."""
        text = f"{type(e).__name__}: {e}"
        verdict = ""
        if self.ask_cert and "CERTIFICATE_VERIFY_FAILED" in text:
            verdict = "presented a certificate when asked (unverifiable, so refused here)"
        name = f"p8-relay-{next(_seq):04d}-failed-{ip}.log"
        with open(os.path.join(self.out, name), "w", encoding="ascii",
                  errors="backslashreplace") as f:
            f.write(f"# P8 relay: a connection from {ip} failed before its $MyNick, at "
                    f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}\n# {text}\n")
            if verdict:
                f.write(f"# client certificate: {verdict}\n")

    async def _matched(self, inb: P.Inbound) -> None:
        ip, port, tls = inb.expect.owner
        nick = inb.expect.nick
        a_reader = inb.stream.reader
        a_writer = inb.stream.writer
        name = f"p8-relay-{next(_seq):04d}-{_safe(nick)}-to-{ip}_{port}.log"
        f = open(os.path.join(self.out, name), "w", encoding="ascii", errors="backslashreplace")
        t0 = time.monotonic()

        def line(text: str) -> None:
            f.write(f"{time.monotonic() - t0:9.3f} {text}\n")
            f.flush()

        f.write(f"# P8 relay: {nick} (C, connecting side) to {ip}:{port} (A, accepting side), "
                f"at {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}\n"
                f"# C's TLS: {_tls(a_writer)}\n")
        if self.ask_cert and a_writer.get_extra_info("ssl_object") is not None:
            f.write("# client certificate: none presented when asked\n")
        f.flush()
        try:
            b_reader, b_writer = await asyncio.wait_for(asyncio.open_connection(
                ip, port, ssl=self.client_ctx if tls else None,
                server_hostname="" if tls else None), 30)
        except (OSError, TimeoutError, ssl.SSLError) as e:
            log.info("p8 relay: %s -> %s:%d failed: %s", nick, ip, port, e)
            f.write(f"# ended: connecting on to {ip}:{port} failed: {type(e).__name__}: {e}\n")
            f.close()
            a_writer.close()
            return
        self.relayed += 1
        f.write(f"# A's TLS: {_tls(b_writer)}\n")
        # the connecting side's $MyNick, which the listener read to match it
        first = f"$MyNick {nick}|".encode("utf-8", "replace")
        line(f"C {first!r}")
        b_writer.write(first)
        ends = []

        async def pump(src, dst, who: str):
            try:
                await _pump(src, dst, who, line)
                ends.append(f"{who} closed")
            except (OSError, ssl.SSLError, asyncio.IncompleteReadError) as e:
                ends.append(f"{who}: {type(e).__name__}: {e}")
            finally:
                try:
                    dst.close()
                except OSError:
                    pass

        try:
            await asyncio.gather(pump(a_reader, b_writer, "C"), pump(b_reader, a_writer, "A"))
        except asyncio.CancelledError:
            ends.append("the relay stopped")
            raise
        finally:
            f.write(f"# ended: {'; '.join(ends)}\n")
            f.close()


async def _pump(src: asyncio.StreamReader, dst: asyncio.StreamWriter, who: str, line) -> None:
    """Copy SRC to DST message by message, logging each; after an $ADCSND, its data by length."""
    while True:
        try:
            msg = await src.readuntil(b"|")
        except asyncio.IncompleteReadError as e:
            if e.partial:
                line(f"{who} (unterminated, {len(e.partial)} bytes) {e.partial[:200]!r}")
                dst.write(e.partial)
            return
        except asyncio.LimitOverrunError:
            line(f"{who} (a message over the reader's limit)")
            return
        line(f"{who} {msg!r}")
        dst.write(msg)
        await dst.drain()
        if msg.startswith(b"$ADCSND "):
            parts = msg[8:-1].split(b" ")
            try:
                count = int(parts[3])
            except (IndexError, ValueError):
                continue
            zl1 = b"ZL1" in parts[4:]
            n = await (_copy_zlib(src, dst) if zl1 else _copy(src, dst, count))
            line(f"{who} [data: {count} bytes{f', ZL1, {n} on the wire' if zl1 else ''}]")


async def _copy(src, dst, count: int) -> int:
    left = count
    while left:
        data = await src.read(min(left, 1 << 16))
        if not data:
            raise asyncio.IncompleteReadError(b"", left)
        dst.write(data)
        await dst.drain()
        left -= len(data)
    return count


async def _copy_zlib(src, dst) -> int:
    """One zlib stream, copied as it arrives; whatever follows its end stays in SRC."""
    z = zlib.decompressobj()
    wire = 0
    while not z.eof:
        data = await src.read(1 << 16)
        if not data:
            raise asyncio.IncompleteReadError(b"", None)
        z.decompress(data, 1 << 20)
        while z.unconsumed_tail and not z.eof:
            z.decompress(z.unconsumed_tail, 1 << 20)
        rest = z.unused_data
        used = data[:len(data) - len(rest)] if rest else data
        dst.write(used)
        await dst.drain()
        wire += len(used)
        if rest:
            src._buffer[:0] = rest  # back for the next message (StreamReader keeps a bytearray)
    return wire


def _tls(writer) -> str:
    obj = writer.get_extra_info("ssl_object")
    if obj is None:
        return "plain"
    kp = T.keyprint(obj.getpeercert(binary_form=True)) or "no certificate"
    return f"{obj.version()} {(obj.cipher() or ('?',))[0]}, peer {kp}"


def _safe(nick: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in nick)[:32]


def install(hub, relay: Relay) -> None:
    """Point the hub's $ConnectToMe between NMDC users at RELAY (Hub.ctm_hook)."""
    def hook(sender, remote, ip, port, suffix):
        if suffix not in ("", "S"):
            return None  # NAT traversal's N and R are passed on as they are
        return relay.expect(remote.nick, ip, port, suffix == "S") + suffix
    hub.ctm_hook = hook
