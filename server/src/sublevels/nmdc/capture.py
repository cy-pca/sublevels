"""Interop captures (HubConfig.capture_dir): each connection's messages, both ways, in
``<capture_dir>/<id>-<protocol>.log``, one line per message: seconds since connect, the direction
(``<`` from the client, ``>`` to it), and the bytes as Python escapes them, so \\x05 and the code
page's high bytes stay visible. A ``#`` line opens and closes the file. A ``$MyPass``'s password is
never written.

Both transports capture: the asyncio listener all a connection is sent; the native engine what is
sent to that connection alone (its group broadcasts, such as others' $MyINFO and main chat, go out
on the engine without passing here), which is all of a login's exchange.
"""

from __future__ import annotations

import os
import time


class Capture:
    def __init__(self, directory: str, sid: int, protocol: str, peer: tuple[str, int]):
        os.makedirs(directory, exist_ok=True)
        self.t0 = time.monotonic()
        self.file = open(os.path.join(directory, f"{sid:05d}-{protocol}.log"), "w",
                         encoding="ascii", errors="backslashreplace")
        self.file.write(f"# {protocol} from {peer[0]}:{peer[1]} at "
                        f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}\n")

    def sent(self, data: bytes) -> None:
        """What the hub sent: one line per message."""
        t = time.monotonic() - self.t0
        for m in data.split(b"|")[:-1] if data.endswith(b"|") else data.split(b"|"):
            self.file.write(f"{t:9.3f} > {(m + b'|')!r}\n")
        self.file.flush()

    def received(self, msg: bytes) -> None:
        """One message from the client, with its ``|``. A ``$MyPass`` is written without its
        password (#109): no password is in any capture or log."""
        if msg.startswith(b"$MyPass "):
            msg = b"$MyPass <redacted>|"
        self.file.write(f"{time.monotonic() - self.t0:9.3f} < {msg!r}\n")

    def close(self, reason: str) -> None:
        if self.file is not None:
            self.file.write(f"# closed: {reason}\n")
            self.file.close()
            self.file = None
