"""Reading a peer's file list (spec/nmdc/P8-client.md §6.1, §6.3, §6.4).

:func:`parse` reads ``files.xml.bz2`` (or ``files.xml``, or a partial list) as a stream: bzip2 is
inflated and the XML parsed piece by piece, stopping at 256 MiB of XML or 1,000,000 entries. It is
lax about what it doesn't know (attributes, elements, a BOM), skips a ``File`` without ``Name``,
``Size`` or a 39-character ``TTH``, refuses a list with ``.`` or ``..`` as a name, and keeps the
first of two names that differ only in case. A DTD or entity declaration fails the list.
"""

from __future__ import annotations

import bz2
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from dataclasses import dataclass, field

MAX_XML = 256 << 20
MAX_ENTRIES = 1_000_000
_TTH = re.compile(r"[A-Z2-7]{39}")


class ListError(ValueError):
    """The list is refused (too large, malformed, or a forbidden name)."""


@dataclass
class File:
    name: str
    size: int
    tth: str


@dataclass
class Directory:
    name: str
    incomplete: bool = False
    dirs: list[Directory] = field(default_factory=list)
    files: list[File] = field(default_factory=list)

    def walk(self, prefix: str = ""):
        """(path, File) for every file below, the path ``/``-separated from this directory."""
        for f in self.files:
            yield prefix + f.name, f
        for d in self.dirs:
            yield from d.walk(prefix + d.name + "/")


@dataclass
class Listing:
    base: str
    generator: str
    root: Directory
    entries: int

    def files(self):
        return self.root.walk()


def _chunks_bz2(chunks: Iterable[bytes], max_xml: int):
    """Inflated XML, at most 1 MiB at a time; a further bzip2 stream after the first is read too
    (multistream, §6.2)."""
    d = bz2.BZ2Decompressor()
    out = 0
    for buf in chunks:
        while True:
            if d.eof:
                buf = d.unused_data + buf
                if not buf:
                    break
                d = bz2.BZ2Decompressor()
            piece = d.decompress(buf, max_length=1 << 20)
            buf = b""
            out += len(piece)
            if out > max_xml:
                raise ListError(f"over {max_xml} bytes of XML")
            if piece:
                yield piece
            if not d.eof and d.needs_input:
                break
    if not d.eof:
        raise ListError("the bzip2 stream ends early")


def _chunks_plain(chunks: Iterable[bytes], max_xml: int):
    out = 0
    for c in chunks:
        out += len(c)
        if out > max_xml:
            raise ListError(f"over {max_xml} bytes of XML")
        yield c


def parse(data: bytes | Iterable[bytes], *, compressed: bool = True, max_xml: int = MAX_XML,
          max_entries: int = MAX_ENTRIES) -> Listing:
    """A list from DATA (bytes, or an iterable of byte chunks)."""
    chunks = [data] if isinstance(data, (bytes, bytearray)) else data
    xml_chunks = (_chunks_bz2 if compressed else _chunks_plain)(chunks, max_xml)
    parser = ET.XMLPullParser(events=("start", "end"))
    root = Directory("")
    stack: list[Directory | None] = []
    base, generator, entries = "/", "", 0
    tail = b""
    first = True
    try:
        for piece in xml_chunks:
            if first and piece:
                piece = piece.removeprefix(b"\xef\xbb\xbf")
                first = False
            look = tail + piece
            if b"<!DOCTYPE" in look or b"<!ENTITY" in look:
                raise ListError("a DTD or entity declaration in a file list")
            tail = look[-16:]
            parser.feed(piece)
            for ev, el in parser.read_events():
                if ev == "start":
                    if el.tag == "FileListing" and not stack:
                        base = el.get("Base", "/")
                        generator = el.get("Generator", "")
                        stack.append(root)
                        continue
                    parent = stack[-1] if stack else None
                    if el.tag == "Directory":
                        name = el.get("Name")
                        d = None
                        if parent is not None and name:
                            _check_name(name)
                            if not _dup(parent, name):
                                d = Directory(name, el.get("Incomplete") == "1")
                                parent.dirs.append(d)
                                entries += 1
                        stack.append(d)
                    elif el.tag == "File":
                        if parent is not None:
                            f = _file(el)
                            if f is not None and not _dup(parent, f.name):
                                parent.files.append(f)
                                entries += 1
                        stack.append(None)
                    else:
                        stack.append(None)  # unknown elements are ignored, with what they hold
                    if entries > max_entries:
                        raise ListError(f"over {max_entries} entries")
                else:
                    if stack:
                        stack.pop()
                    el.clear()
        parser.close()
    except ET.ParseError as e:
        raise ListError(f"not XML: {e}") from None
    except (OSError, EOFError) as e:  # bz2's errors
        raise ListError(f"not bzip2: {e}") from None
    return Listing(base, generator, root, entries)


def _check_name(name: str) -> None:
    if name in (".", ".."):
        raise ListError(f"a list with {name!r} as a name")


def _dup(parent: Directory, name: str) -> bool:
    low = name.casefold()
    return any(x.name.casefold() == low for x in parent.dirs) or \
        any(x.name.casefold() == low for x in parent.files)


def _file(el) -> File | None:
    name, size, tth = el.get("Name"), el.get("Size"), el.get("TTH")
    if not name or size is None or tth is None or not size.isdigit() or not _TTH.fullmatch(tth):
        return None
    _check_name(name)
    return File(name, int(size), tth)
