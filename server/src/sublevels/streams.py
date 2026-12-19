"""Byte streams through the relay (libcvc 4.0.17, transfix/libcvc#1796 and #1803): refused, every
one, until FU5 gives the hub streams of its own (docs/CLIENT_FILES.md FU5).

On 4.0.17 a participant can open a byte stream to another through the relay, and arisrvx asks the
program's ``@host.stream_admit`` whether it may. With no hook it admits every one, so any two
participants, guests included, could stream through the hub. The hub has nothing to stream yet, so
its hook refuses each one, saying why. ``@host.stream_closed`` only counts: the streams the relay
carried as they ended, and their bytes (``bytes.relay{mode=stream}``, P11). FU5b replaces
:func:`admit` with its offers' check (``files.offer``); the hook stays the place for it, rather than
arisrvx's ``--stream-max 0``.
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)

REASON = "streams are off on this hub"
REFUSAL = "streams_off"  # refusals{reason=streams_off}


class Streams:
    """The relay's stream hooks, counting into the hub's counters."""

    def __init__(self, counters):
        self.counters = counters

    def admit(self, principal, from_pid: str, to_pid: str, tag: str) -> dict:
        """Every stream is refused: the hub has none of its own yet."""
        self.counters.refuse(REFUSAL)
        log.debug("streams: refused one from %s to %s (%s)", from_pid, to_pid,
                  (principal or {}).get("id", "?"))
        return {"allow": False, "reason": REASON}

    def closed(self, stream_id: str, from_pid: str, to_pid: str, nbytes: int, code: str) -> None:
        """A stream has ended: counted, with the bytes the relay passed on, unless :meth:`admit`
        refused it (its close is ``refused``, counted there as a refusal already)."""
        if code != "refused":
            self.counters.add("relay_streams")
        if nbytes > 0:
            self.counters.add("bytes_relay.stream", nbytes)


def install(host, counters) -> Streams | None:
    """Register the hooks on ``host``, before it serves. None, said loudly, on a pycvc before
    4.0.17: its relay has no streams, but one that did would admit them all without the hook."""
    if not (hasattr(host, "stream_admit") and hasattr(host, "stream_closed")):
        log.warning("this host has no stream hooks (pycvc before 4.0.17): if its relay carries "
                    "byte streams, it admits them all")
        return None
    streams = Streams(counters)
    host.stream_admit(streams.admit)
    host.stream_closed(streams.closed)
    return streams
