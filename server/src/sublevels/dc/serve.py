"""The uploader side a DC proxy has before sharing (F2): an empty share (P8 §4.9, §6).

When an NMDC user ends up downloading from a proxy (it asked for a connection, or won the
``$Direction`` tie-break), :func:`serve_empty` answers its requests as P8 requires of an uploader
with nothing shared: ``files.xml.bz2``, ``files.xml`` and ``list /`` get an empty list; any other
item gets ``$Error File Not Available`` (the connection goes on); legacy commands get ``$Error
<name> not supported`` and a close. The connection closes after 60 s idle (P8 §8).
"""

from __future__ import annotations

import bz2
import zlib
from xml.sax.saxutils import quoteattr

from .. import __version__
from .peer import Peer
from .wire import ProtocolError, adc_escape, adc_unescape, split_params

IDLE = 60.0
LEGACY = {b"Get", b"GetListLen", b"UGetBlock", b"UGetZBlock", b"GetZBlock"}


def empty_list(cid: str, base: str = "/") -> bytes:
    return ('<?xml version="1.0" encoding="utf-8" standalone="yes"?>\r\n'
            f'<FileListing Version="1" CID={quoteattr(cid)} Base={quoteattr(base)} '
            f'Generator="sublevels {__version__}">\r\n</FileListing>\r\n').encode()


async def serve_empty(peer: Peer, cid: str, *, idle: float = IDLE) -> int:
    """Answer requests until the peer closes, idles or breaks P8; returns the requests served."""
    s = peer.stream
    served = 0
    try:
        while True:
            try:
                cmd, args = await s.message(idle)
            except ProtocolError:
                return served
            if cmd in LEGACY:
                s.write(b"$Error " + cmd + b" not supported|")
                await s.drain()
                return served
            if cmd != b"ADCGET":
                s.malformed(cmd.decode("latin-1"))
                continue
            p = split_params(args.decode("utf-8", "replace"))
            if len(p) < 4 or not p[2].lstrip("-").isdigit() or not p[3].lstrip("-").isdigit() \
                    or int(p[2]) < 0 or int(p[3]) == 0 or int(p[3]) < -1 or not p[1]:
                s.write(b"$Error Invalid request|")
                await s.drain()
                return served
            type_, ident, start = p[0], adc_unescape(p[1]), int(p[2])
            data = None
            if type_ == "file" and ident == "files.xml.bz2":
                data = bz2.compress(empty_list(cid))
            elif type_ == "file" and ident == "files.xml":
                data = empty_list(cid)
            elif type_ == "list" and ident == "/":
                data = empty_list(cid)
            if data is None or start != 0:
                s.write(b"$Error File Not Available|")
                await s.drain()
                continue
            zl = "ZL1" in p[4:] and type_ != "file" or (ident == "files.xml" and "ZL1" in p[4:])
            head = f"$ADCSND {type_} {adc_escape(ident)} 0 {len(data)}{' ZL1' if zl else ''}|"
            s.write(head.encode("utf-8"))
            s.write_data(zlib.compress(data) if zl else data)
            await s.drain()
            served += 1
    finally:
        await peer.close()
