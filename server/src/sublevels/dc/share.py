"""An account's share index (D20 F2; docs/FILES.md §2.4, §2.6; P8 §6.2, P12): which of its TX.WTF
files it shares, where each sits in its share, and each one's Tiger Tree Hash.

- **Share roots** are TX.WTF tags until TX.WTF has folders (cy-pca/txwtf#43): a root is ``{kind:
  txwtf, tag, name}``, and every file carrying the tag is in it. A file sits at its metadata path
  (``blob_metadata.path``, as downloads have) when that path is under the root's name, else at
  ``<root name>/<file name>``. Server-readable files only: an end-to-end encrypted root is the
  client's to index (FILES §2.6).
- **Names** follow P8 §6.2: one path component each, no ``/``, ``\\``, ``|`` or control
  characters, not ``.``/``..``, no hidden names (a leading ``.``); names that differ only in case
  get `` (2)``, `` (3)`` …
- **TTH** is computed by the hub from the stored bytes, off the event loop: the filesystem backend
  is read in place, any other read whole (TX.WTF has no streaming yet, cy-pca/txwtf#44), up to
  ``MAX_WHOLE``. It is cached in the hub's database (``share_files``), keyed by account and file
  with the SHA-256 it was computed from, so a file is hashed again only when its content changes.
  A file that can't be read or hashed is left out (P8 §6.2: no unhashed files).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field

from . import tth as T

log = logging.getLogger("sublevels.dc")

MAX_WHOLE = 64 << 20  # a file read whole (not on the filesystem backend) is at most this big
_BAD = re.compile(r"[/\\|\x00-\x1f\x7f]")


@dataclass(frozen=True)
class Root:
    name: str  # its name in the share (the file list's top-level directory)
    tag: str  # the TX.WTF tag whose files are in it

    @staticmethod
    def parse(d: dict) -> "Root":
        """``{kind: txwtf, tag, name?}``; ValueError for anything else."""
        if not isinstance(d, dict) or d.get("kind", "txwtf") != "txwtf" or not d.get("tag"):
            raise ValueError("a share root is {kind: txwtf, tag, name}")
        tag = str(d["tag"]).strip().lower()
        name = clean(str(d.get("name") or tag.split(":")[-1] or tag))
        if not name:
            raise ValueError(f"share root {tag!r} has no usable name")
        return Root(name, tag)


@dataclass(frozen=True)
class Entry:
    file_id: int
    path: str  # "/"-separated, starting with its root's name
    size: int
    tth: str  # base32
    storage_key: str

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]


@dataclass
class ShareIndex:
    entries: list[Entry] = field(default_factory=list)
    skipped: dict[str, int] = field(default_factory=dict)  # why -> how many left out
    hashed: int = 0  # files hashed this time (not from the cache)

    def __post_init__(self):
        self.by_tth = {e.tth: e for e in self.entries}
        self.by_path = {e.path.casefold(): e for e in self.entries}

    @property
    def size(self) -> int:
        return sum(e.size for e in self.entries)

    def skip(self, why: str) -> None:
        self.skipped[why] = self.skipped.get(why, 0) + 1


def clean(name: str) -> str:
    """NAME as one share path component (P8 §6.2), or "" when it can't be shared."""
    name = name.strip()
    if not name or name in (".", "..") or name.startswith(".") or _BAD.search(name):
        return ""
    return name


def _unique(name: str, taken: set[str]) -> str:
    if name.casefold() not in taken:
        return name
    stem, dot, ext = name.rpartition(".")
    if not dot or not stem:
        stem, ext = name, ""
    n = 2
    while True:
        cand = f"{stem} ({n}){'.' + ext if ext else ''}"
        if cand.casefold() not in taken:
            return cand
        n += 1


def place(root: Root, name: str, metadata) -> list[str] | None:
    """The file's path components under ROOT, or None when it can't be shared."""
    meta_path = ""
    if metadata:
        try:
            import json
            m = metadata if isinstance(metadata, dict) else json.loads(metadata)
            meta_path = str(m.get("path") or "")
        except (TypeError, ValueError):
            meta_path = ""
    parts = [p for p in meta_path.split("/") if p]
    if len(parts) >= 2 and parts[0].casefold() == root.name.casefold():
        comps = [root.name] + [clean(p) for p in parts[1:]]
    else:
        comps = [root.name, clean(name)]
    return comps if all(comps) else None


async def _hash(files, f: dict, block_for=T.block_size_for) -> T.Tree:
    path = files.local_path(f["storage_key"])
    if path is not None:
        return await asyncio.to_thread(T.hash_file, path)
    if f["size"] > MAX_WHOLE:
        raise ValueError(f"over {MAX_WHOLE} bytes on a backend read whole")
    data = await files.read_all(f["storage_key"])

    def go():
        t = T.Tree(block_for(len(data)))
        t.update(data)
        t.done()
        return t
    return await asyncio.to_thread(go)


async def _cached(db, user_id: int) -> dict[int, tuple[str, int, str]]:
    """file id -> (sha256, size, tth) from the hub's database."""
    if db is None:
        return {}
    from ..db.models import ShareFile
    t = ShareFile.__table__

    async def go(conn):
        rows = (await conn.execute(t.select().where(t.c.user_id == user_id))).mappings().all()
        return {r["file_id"]: (r["sha256"], r["size"], r["tth"]) for r in rows}
    return await db.read(go)


def _remember(db, user_id: int, f: dict, tth: str, clock) -> None:
    if db is None:
        return
    from ..db.models import ShareFile
    t = ShareFile.__table__
    row = {"user_id": user_id, "file_id": f["file_id"], "sha256": f["sha256"],
           "size": f["size"], "tth": tth, "hashed_at": clock()}

    async def put(conn):
        await conn.execute(t.delete().where(t.c.user_id == user_id,
                                            t.c.file_id == f["file_id"]))
        await conn.execute(t.insert(), [row])
    db.op(put)


async def build(files, user_id: int, roots: list[Root], *, db=None,
                clock=time.time) -> ShareIndex:
    """The share index of USER_ID's files under ROOTS (FILES, a ``storage.SharedFiles``), its
    TTHs from the cache in DB, or hashed now (and cached)."""
    idx = ShareIndex()
    got = await files.tagged(user_id, [r.tag for r in roots])
    cache = await _cached(db, user_id)
    entries: list[Entry] = []
    taken: dict[str, set[str]] = {}  # directory (casefolded) -> names in it (casefolded)
    for root in roots:
        for f in sorted((f for f in got if root.tag in f["tags"]), key=lambda f: f["file_id"]):
            comps = place(root, f["name"], f["metadata"])
            if comps is None:
                idx.skip("name")
                continue
            c = cache.get(f["file_id"])
            if c is not None and c[0] == f["sha256"] and c[1] == f["size"] and f["sha256"]:
                tth = c[2]
            else:
                try:
                    tree = await _hash(files, f)
                except Exception as e:  # noqa: BLE001 - left out, and logged
                    log.info("dc share: file %d of user %d not hashed: %s", f["file_id"],
                             user_id, e)
                    idx.skip("unreadable")
                    continue
                tth = T.base32(tree.root)
                idx.hashed += 1
                _remember(db, user_id, f, tth, clock)
            parent = "/".join(comps[:-1]).casefold()
            names = taken.setdefault(parent, set())
            leaf = _unique(comps[-1], names)
            names.add(leaf.casefold())
            entries.append(Entry(f["file_id"], "/".join(comps[:-1] + [leaf]), f["size"], tth,
                                 f["storage_key"]))
    return ShareIndex(entries, idx.skipped, idx.hashed)
