"""P8 captures (P8 §9.1): a DC proxy's client connections, decrypted, in the hub's capture directory
(``HubConfig.capture_dir``, off by default), in the NMDC captures' format (nmdc/capture.py): one
line per message, seconds since the connection, ``<`` from the peer or ``>`` to it, the bytes as
Python escapes them. File data is never written, only its length (``[data: N bytes]``, ``ZL1``
when compressed). ``#`` lines say who the peer is, the TLS version, cipher and keyprint, and why the
connection closed. One file per connection: ``p8-<n>-<side>.log``.
"""

from __future__ import annotations

import itertools
import os
import time

_seq = itertools.count(1)


class P8Capture:
    def __init__(self, directory: str, side: str, peer: tuple[str, int] | None):
        os.makedirs(directory, exist_ok=True)
        self.t0 = time.monotonic()
        name = f"p8-{os.getpid()}-{next(_seq):05d}-{side}.log"
        self.file = open(os.path.join(directory, name), "w", encoding="ascii",
                         errors="backslashreplace")
        where = f"{peer[0]}:{peer[1]}" if peer else "?"
        self.note(f"P8 {side} with {where} at {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}")

    def _t(self) -> str:
        return f"{time.monotonic() - self.t0:9.3f}"

    def note(self, text: str) -> None:
        if self.file is not None:
            self.file.write(f"# {text}\n")
            self.file.flush()

    def sent(self, data: bytes) -> None:
        """What this side wrote: messages (one line each), or data (its length)."""
        if self.file is None:
            return
        if not data.startswith(b"$"):
            self.file.write(f"{self._t()} > [data: {len(data)} bytes]\n")
        else:
            for m in data.split(b"|")[:-1] if data.endswith(b"|") else data.split(b"|"):
                self.file.write(f"{self._t()} > {(m + b'|')!r}\n")
        self.file.flush()

    def received(self, msg: bytes) -> None:
        if self.file is not None:
            self.file.write(f"{self._t()} < {msg!r}\n")
            self.file.flush()

    def data_out(self, count: int) -> None:
        if self.file is not None:
            self.file.write(f"{self._t()} > [data: {count} bytes]\n")
            self.file.flush()

    def data_in(self, count: int, zl1: bool) -> None:
        if self.file is not None:
            self.file.write(f"{self._t()} < [data: {count} bytes{', ZL1' if zl1 else ''}]\n")
            self.file.flush()

    def close(self, reason: str = "") -> None:
        if self.file is not None:
            self.note(f"closed{': ' + reason if reason else ''}")
            self.file.close()
            self.file = None


def tls_note(writer) -> str:
    """The TLS version, cipher and the peer certificate's keyprint, or "plain"."""
    from .tls import keyprint
    obj = writer.get_extra_info("ssl_object")
    if obj is None:
        return "plain"
    cipher = (obj.cipher() or ("?",))[0]
    return f"{obj.version()} {cipher} peer {keyprint(obj.getpeercert(binary_form=True)) or 'no cert'}"
