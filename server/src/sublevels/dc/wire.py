"""P8's wire between two peers (spec/nmdc/P8-client.md §1, §3, §4.2): messages framed by ``|``
with raw or zlib data after ``$ADCSND``, the ADC parameter escaping, ``$ADCSND``'s parsing and
``$Direction``'s outcome. No I/O policy lives here beyond reading and writing a stream."""

from __future__ import annotations

import asyncio
import secrets
import time
import zlib
from collections import Counter
from dataclasses import dataclass, field

MAX_MESSAGE = 16 * 1024  # outside data (§8)
MALFORMED_PER_MINUTE = 20  # (§8, P1 §6)
NO_DATA = 60.0  # no data while data is due (§8)
CHUNK = 64 * 1024


class ProtocolError(Exception):
    """The peer broke P8: the connection is closed."""


# -- ADC parameters (§4.2) ------------------------------------------------------------------------


def adc_escape(text: str) -> str:
    """What the DC++ family writes on NMDC connections: ``\\ `` for a space and ``\\\\`` for a
    backslash (§4.2)."""
    return text.replace("\\", "\\\\").replace(" ", "\\ ")


def adc_unescape(text: str) -> str:
    """All four forms read: ``\\s``, ``\\n``, ``\\\\`` and ``\\ ``. A lone trailing backslash, or a
    backslash before anything else, is kept as it is."""
    out, i = [], 0
    while i < len(text):
        c = text[i]
        if c == "\\" and i + 1 < len(text):
            n = text[i + 1]
            mapped = {"s": " ", " ": " ", "n": "\n", "\\": "\\"}.get(n)
            if mapped is not None:
                out.append(mapped)
                i += 2
                continue
        out.append(c)
        i += 1
    return "".join(out)


def split_params(text: str) -> list[str]:
    """Space-separated parameters, a space escaped as ``\\ `` staying inside its parameter (still
    escaped; :func:`adc_unescape` each one)."""
    out, cur, i = [], [], 0
    while i < len(text):
        c = text[i]
        if c == "\\" and i + 1 < len(text):
            cur += [c, text[i + 1]]
            i += 2
            continue
        if c == " ":
            out.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    out.append("".join(cur))
    return out


@dataclass(frozen=True)
class Snd:
    """A parsed ``$ADCSND``."""

    type: str
    ident: str  # unescaped
    start: int
    count: int
    zl1: bool


def parse_adcsnd(args: str) -> Snd:
    p = split_params(args)
    if len(p) < 4:
        raise ProtocolError(f"$ADCSND with {len(p)} parameters")
    try:
        start, count = int(p[2]), int(p[3])
    except ValueError:
        raise ProtocolError("$ADCSND with a non-numeric start or count") from None
    if start < 0 or count < 0:
        raise ProtocolError("$ADCSND with a negative start or count")
    return Snd(p[0], adc_unescape(p[1]), start, count, "ZL1" in p[4:])


def adcget(type_: str, ident: str, start: int, count: int, flags: tuple[str, ...] = ()) -> bytes:
    """``$ADCGET <type> <identifier> <start> <bytes>[ <flag>…]|``, the identifier in UTF-8."""
    parts = [type_, adc_escape(ident), str(start), str(count), *flags]
    return b"$ADCGET " + " ".join(parts).encode("utf-8") + b"|"


# -- $Direction (§3.6) ----------------------------------------------------------------------------


def direction_number() -> int:
    """A fresh tie-break number, 1 to 32767."""
    return 1 + secrets.randbelow(32767)


def direction_outcome(ours: str, n_ours: int, theirs: str, n_theirs: int) -> str | None:
    """``"download"``, ``"upload"``, or None (close), from each side's ``$Direction``."""
    if ours == "Download" and theirs == "Upload":
        return "download"
    if ours == "Upload" and theirs == "Download":
        return "upload"
    if ours == "Download" and theirs == "Download" and n_ours != n_theirs:
        return "download" if n_ours > n_theirs else "upload"
    return None


def parse_direction(args: str) -> tuple[str, int]:
    p = args.split(" ")
    if len(p) != 2 or p[0] not in ("Upload", "Download") or not p[1].isdigit():
        raise ProtocolError(f"$Direction {args!r}")
    return p[0], int(p[1])


def lock_of(args: bytes) -> bytes:
    """The lock in a ``$Lock`` argument: before `` Pk=``, else up to its first space (§3.4)."""
    i = args.find(b" Pk=")
    return args[:i] if i >= 0 else args.split(b" ", 1)[0]


# -- the stream ------------------------------------------------------------------------------------


@dataclass
class Stats:
    """What a connection counts: bytes, refusals and failures (§9.1's analytics)."""

    counts: Counter = field(default_factory=Counter)

    def add(self, name: str, n: int = 1) -> None:
        self.counts[name] += n


class Stream:
    """One client connection's reader and writer: messages up to ``|``, then data on demand."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, *,
                 max_message: int = MAX_MESSAGE, no_data: float = NO_DATA,
                 malformed_per_minute: int = MALFORMED_PER_MINUTE, clock=time.monotonic,
                 stats: Stats | None = None, capture=None):
        self.reader, self.writer = reader, writer
        self.capture = capture  # capture.P8Capture, when the hub captures (P8 §9.1)
        self.max_message, self.no_data = max_message, no_data
        self.malformed_per_minute, self.clock = malformed_per_minute, clock
        self.stats = stats if stats is not None else Stats()
        self._malformed: list[float] = []
        self.received = 0  # data bytes, as they came off the wire
        self.closed = False

    @property
    def peer_address(self) -> tuple[str, int] | None:
        a = self.writer.get_extra_info("peername")
        return (a[0], a[1]) if a else None

    def write(self, *messages: bytes) -> None:
        if self.capture is not None:
            for m in messages:
                self.capture.sent(m)
        self.writer.write(b"".join(messages))

    def write_data(self, data: bytes) -> None:
        """File data after an ``$ADCSND``: captured by its length only."""
        if self.capture is not None:
            self.capture.data_out(len(data))
        self.writer.write(data)

    async def drain(self) -> None:
        await self.writer.drain()

    async def message(self, timeout: float) -> tuple[bytes, bytes]:
        """The next message as (command without ``$``, argument bytes); ``(b"", b"")`` never
        happens: an empty message or one not starting with ``$`` is a ProtocolError."""
        try:
            raw = await asyncio.wait_for(self.reader.readuntil(b"|"), timeout)
        except asyncio.LimitOverrunError:
            raise ProtocolError(f"a message over {self.max_message} bytes") from None
        except asyncio.IncompleteReadError as e:
            raise ProtocolError("closed by the peer" if not e.partial else
                                "closed in the middle of a message") from None
        except TimeoutError:
            raise ProtocolError(f"nothing for {timeout:.0f} s") from None
        msg = raw[:-1]
        if self.capture is not None:
            self.capture.received(raw)
        if len(msg) > self.max_message:
            raise ProtocolError(f"a message over {self.max_message} bytes")
        if len(msg) < 2 or not msg.startswith(b"$"):
            raise ProtocolError(f"not a command: {msg[:40]!r}")
        cmd, _, args = msg[1:].partition(b" ")
        return cmd, args

    def malformed(self, what: str) -> None:
        """Count one malformed or unknown message; past the limit per minute, close (P1 §6)."""
        now = self.clock()
        self._malformed = [t for t in self._malformed if t > now - 60] + [now]
        self.stats.add("malformed")
        if len(self._malformed) > self.malformed_per_minute:
            raise ProtocolError(f"over {self.malformed_per_minute} malformed messages a minute "
                                f"(the last: {what})")

    async def _chunk(self, n: int) -> bytes:
        try:
            data = await asyncio.wait_for(self.reader.read(n), self.no_data)
        except TimeoutError:
            raise ProtocolError(f"no data for {self.no_data:.0f} s") from None
        if not data:
            raise ProtocolError("closed in the middle of data")
        self.received += len(data)
        return data

    async def data(self, count: int, sink) -> None:
        """Exactly COUNT raw bytes, handed to SINK in pieces as they arrive."""
        if self.capture is not None:
            self.capture.data_in(count, False)
        left = count
        while left:
            data = await self._chunk(min(left, CHUNK))
            left -= len(data)
            await _call(sink, data)

    async def zdata(self, count: int, sink) -> None:
        """One zlib stream (RFC 1950) that inflates to exactly COUNT bytes, handed to SINK as it
        inflates. Fewer or more bytes, or anything after the stream's end, is a ProtocolError
        (§4.5): the uploader sends nothing more until the next request."""
        if self.capture is not None:
            self.capture.data_in(count, True)
        z = zlib.decompressobj()
        out = 0
        while not z.eof:
            buf = await self._chunk(CHUNK)
            while buf and not z.eof:
                try:
                    piece = z.decompress(buf, CHUNK)  # bounded: a small input can inflate a lot
                except zlib.error as e:
                    raise ProtocolError(f"ZL1 data: {e}") from None
                out += len(piece)
                if out > count:
                    raise ProtocolError(f"ZL1 data inflates past {count} bytes")
                if piece:
                    await _call(sink, piece)
                buf = z.unconsumed_tail
            if z.unused_data:
                raise ProtocolError("bytes after the end of the ZL1 stream")
        if out != count:
            raise ProtocolError(f"ZL1 data inflates to {out} bytes, not {count}")

    async def close(self, reason: str = "") -> None:
        if self.closed:
            return
        self.closed = True
        if self.capture is not None:
            self.capture.close(reason)
        try:
            self.writer.close()
            await asyncio.wait_for(self.writer.wait_closed(), 5)
        except (OSError, TimeoutError, asyncio.CancelledError, Exception):  # noqa: BLE001
            pass


async def _call(sink, data: bytes) -> None:
    r = sink(data)
    if asyncio.iscoroutine(r):
        await r
