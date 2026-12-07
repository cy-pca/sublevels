"""A stand-in NMDC uploader for the sublevels.dc tests, written from spec/nmdc/P8-client.md as a
client is described there (the DC++ family's constant lock, ``Pk=``, a trailing space after
``$Supports``, ``$Direction Upload``), with knobs for the failures P8 lists. It shares no code with
sublevels.dc except P1's ``$Key`` function and the librhash TTH."""

from __future__ import annotations

import asyncio
import bz2
import ssl
import zlib
from dataclasses import dataclass, field

from sublevels.dc import tth as T
from sublevels.nmdc.codec import lock_to_key

LOCK = b"EXTENDEDPROTOCOLABCABCABCABCABCABC"


@dataclass
class Uploader:
    nick: str = "uploader"
    pk: str = "DCPLUSPLUS0.868"  # what follows Pk= (ncdc: "ncdc-1.23.1,Ref=host:port")
    files: dict[str, bytes] = field(default_factory=dict)  # TTH base32 -> content
    block: int = 64 * 1024  # the tthl level served
    supports: str = "MiniSlots XmlBZList ADCGet TTHL TTHF ZLIG "
    direction: str = "Upload"
    number: int = 100
    maxed_out: str | None = None  # "", "3": $MaxedOut [position] to every request
    corrupt: set[int] = field(default_factory=set)  # file offsets whose byte is flipped
    tthl: bool = True  # False: $Error File Not Available to tthl
    compress: bool = True  # honour ZL1
    error: str | None = None  # $Error <text> to every file request
    bad_key: bool = False
    filelist: bytes = b""  # the XML of files.xml.bz2
    trailing: bytes = b""  # written after every ZL1 stream
    require_client_cert: bool = False
    requests: list[str] = field(default_factory=list)
    got_key: bytes = b""
    their_supports: str = ""

    def add(self, data: bytes) -> str:
        r = T.base32(T.tth(data))
        self.files[r] = data
        return r

    # -- TLS ----------------------------------------------------------------------------------------

    def server_ctx(self, cert: str, key: str) -> ssl.SSLContext:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        if self.require_client_cert:  # AirDC++: any certificate, but one is required
            ctx.verify_mode = ssl.CERT_REQUIRED
            ctx.load_verify_locations(cert)  # the tests' certificates are all this one
        return ctx

    # -- the protocol -------------------------------------------------------------------------------

    async def run(self, reader, writer, *, connecting: bool, expect_nick: str | None = None):
        """One connection, as either side, until the downloader closes it."""
        buf = b""

        async def msg():
            nonlocal buf
            while b"|" not in buf:
                d = await reader.read(65536)
                if not d:
                    raise EOFError
                buf += d
            m, _, buf = buf.partition(b"|")
            return m

        hello = b"$MyNick " + self.nick.encode() + b"|$Lock " + LOCK + b" Pk=" + self.pk.encode() + b"|"
        try:
            if connecting:
                writer.write(hello)
                m = await msg()
                assert m.startswith(b"$MyNick "), m
            else:
                m = await msg()
                assert m.startswith(b"$MyNick "), m
                if expect_nick is not None:
                    assert m[8:].decode() == expect_nick
                writer.write(hello)
            m = await msg()
            assert m.startswith(b"$Lock "), m
            their_lock = m[6:].split(b" Pk=")[0]
            key = b"BADKEY" if self.bad_key else lock_to_key(their_lock)
            writer.write(b"$Supports " + self.supports.encode() + b"|$Direction "
                         + f"{self.direction} {self.number}".encode() + b"|$Key " + key + b"|")
            while True:
                m = await msg()
                if m.startswith(b"$Supports "):
                    self.their_supports = m[10:].decode()
                elif m.startswith(b"$Key "):
                    self.got_key = m[5:]
                    break
            while True:
                m = await msg()
                if not m.startswith(b"$ADCGET "):
                    continue
                await self._answer(m[8:].decode(), writer)
                await writer.drain()
                if self.maxed_out is not None:
                    break
        except (EOFError, ConnectionError, ssl.SSLError):
            pass
        finally:
            writer.close()

    async def _answer(self, req: str, writer) -> None:
        self.requests.append(req)
        if self.maxed_out is not None:
            writer.write(b"$MaxedOut" + (b" " + self.maxed_out.encode() if self.maxed_out else b"")
                         + b"|")
            return
        p = req.split(" ")
        typ, ident, start, count, flags = p[0], p[1], int(p[2]), int(p[3]), p[4:]
        if typ == "file" and ident == "files.xml.bz2":
            data = bz2.compress(self.filelist)
        elif typ == "list":
            data = self.filelist
        elif ident.startswith("TTH/") and ident[4:] in self.files:
            content = self.files[ident[4:]]
            if typ == "tthl":
                if not self.tthl:
                    writer.write(b"$Error File Not Available|")
                    return
                t = T.Tree(self.block)
                t.update(content)
                t.done()
                data = b"".join(t.leaves)
            elif typ == "file":
                if self.error is not None:
                    writer.write(b"$Error " + self.error.encode() + b"|")
                    return
                if count == -1:
                    count = len(content) - start
                if start + count > len(content):
                    writer.write(b"$Error File Not Available|")
                    return
                data = bytearray(content[start:start + count])
                for off in self.corrupt:
                    if start <= off < start + count:
                        data[off - start] ^= 0xFF
                data = bytes(data)
            else:
                writer.write(b"$Error File Not Available|")
                return
        else:
            writer.write(b"$Error File Not Available|")
            return
        zl = "ZL1" in flags and self.compress
        writer.write(f"$ADCSND {typ} {ident} {start} {len(data)}{' ZL1' if zl else ''}|".encode())
        writer.write(zlib.compress(data) + self.trailing if zl else data)


class Server:
    """The listening fake: ``async with`` it, or ``close()``; both abort open connections, so a
    failing test never waits on one (3.12's ``wait_closed`` would)."""

    def __init__(self, up: Uploader, ctx):
        self.up, self.ctx = up, ctx
        self.writers: set = set()
        self.server = None

    async def start(self) -> int:
        async def handle(r, w):
            self.writers.add(w)
            try:
                await self.up.run(r, w, connecting=False)
            finally:
                self.writers.discard(w)

        self.server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=self.ctx)
        return self.server.sockets[0].getsockname()[1]

    def close(self) -> None:
        self.server.close()
        for w in list(self.writers):
            w.transport.abort()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.close()


async def serve(up: Uploader, *, cert: str | None = None, key: str | None = None):
    """Listen as the accepting side; returns (server, port)."""
    srv = Server(up, up.server_ctx(cert, key) if cert else None)
    return srv, await srv.start()


async def connect_to(up: Uploader, port: int, *, tls: bool, cert: str | None = None,
                     key: str | None = None):
    """Connect as the connecting side (the peer received our $ConnectToMe)."""
    ctx = None
    if tls:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        if cert:
            ctx.load_cert_chain(cert, key)
    r, w = await asyncio.open_connection("127.0.0.1", port, ssl=ctx,
                                         server_hostname="" if tls else None)
    await up.run(r, w, connecting=True)
