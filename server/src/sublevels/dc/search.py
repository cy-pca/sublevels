"""A DC proxy's own searches (P4 §1, P8 §7.2, P5 §6.3): the active ``$Search`` it sends for its
client, the ``$SR`` results it reads back, and which of its searches a result answers."""

from __future__ import annotations

import re
from dataclasses import dataclass

TYPES = {"any": 1, "audio": 2, "compressed": 3, "document": 4, "executable": 5, "picture": 6,
         "video": 7, "folder": 8, "tth": 9}
_TTH = re.compile(r"[A-Z2-7]{39}")
ZERO_TTH = "A" * 39  # a directory's TTH: field (P8 §7.2)


def query(terms: str = "", *, type_: str | int = "any", size: int = 0, max_size: bool = False,
          tth: str = "") -> str:
    """P4 §1's five fields. TTH gives a type-9 search; otherwise TERMS (spaces between words),
    with ``$`` and ``|`` left out, and an optional size bound (a maximum when MAX_SIZE)."""
    if tth:
        tth = tth.strip().upper()
        if not _TTH.fullmatch(tth):
            raise ValueError("a TTH is 39 base32 characters")
        return f"F?T?0?9?TTH:{tth}"
    t = TYPES.get(type_, type_) if isinstance(type_, str) else type_
    if not isinstance(t, int) or not 1 <= t <= 8:
        raise ValueError(f"search type {type_!r}")
    words = [w for w in re.sub(r"[$|]", " ", terms).split() if w]
    if not words:
        raise ValueError("nothing to search for")
    limit = "T" if size > 0 else "F"
    return f"{limit}?{'T' if size > 0 and max_size else 'F'}?{max(0, int(size))}?{t}?" \
        + "$".join(words)


def terms_of(q: str) -> tuple[list[str], str]:
    """A query's (terms, TTH): the TTH for a type-9 query, else its words, lower case."""
    fields = q.split("?", 4)
    pattern = fields[4] if len(fields) == 5 else q
    if pattern.startswith("TTH:"):
        return [], pattern[4:]
    return [t.casefold() for t in pattern.split("$") if t], ""


def answers(r: Result, terms: list[str], tth: str) -> bool:
    """Whether R answers a search for TERMS (each in its path, case-insensitively) or TTH."""
    if tth:
        return r.tth == tth
    path = r.path.casefold()
    return bool(terms) and all(t in path for t in terms)


@dataclass(frozen=True)
class Result:
    """One ``$SR`` as a searcher reads it. ``path`` is ``/``-separated; ``size`` is None for a
    directory; ``free``/``total`` are the responder's slots."""

    nick: str
    path: str
    size: int | None
    tth: str
    free: int
    total: int
    hub: str

    @property
    def is_dir(self) -> bool:
        return self.size is None


def parse_sr(text: str) -> Result | None:
    """``$SR``'s argument (the hub has removed any target): a file has two 0x05 before the hub
    field, a directory one. A result with no ``TTH:`` is discarded (None), as is any malformed
    one; a directory's all-``A`` TTH is kept empty."""
    nick, sep, rest = text.partition(" ")
    if not sep or not nick:
        return None
    end = rest.rfind(" (")
    if end < 0 or not rest.endswith(")"):
        return None
    hub = rest[end + 2:-1]
    body = rest[:end]
    parts = body.split("\x05")
    if len(parts) == 3:  # file: path 0x05 size slots 0x05 TTH:
        path, mid, hubfield = parts
        size_s, sp, slots = mid.partition(" ")
        if not sp or not size_s.isdigit():
            return None
        size: int | None = int(size_s)
    elif len(parts) == 2:  # directory: path slots 0x05 TTH:
        head, hubfield = parts
        path, sp, slots = head.rpartition(" ")
        if not sp:
            return None
        size = None
    else:
        return None
    free, slash, total = slots.partition("/")
    if not slash or not free.isdigit() or not total.isdigit():
        return None
    if not hubfield.startswith("TTH:"):
        return None
    tth = hubfield[4:]
    if not _TTH.fullmatch(tth):
        return None
    if size is None and tth == ZERO_TTH:
        tth = ""
    path = path.replace("\\", "/").strip("/")
    if not path:
        return None
    return Result(nick, path, size, tth, int(free), int(total), hub)
