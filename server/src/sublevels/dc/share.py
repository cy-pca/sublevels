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
import bz2
import logging
import re
import time
from dataclasses import dataclass, field
from xml.sax.saxutils import escape as _xml_escape

from .. import __version__
from . import tth as T

log = logging.getLogger("sublevels.dc")

MAX_WHOLE = 64 << 20  # a file read whole (not on the filesystem backend) is at most this big
RE1_MAX = 100_000  # a partial list with RE1 is cut off here (P8 §6.4)
# P8 §7.1's search types 2-7, by extension
TYPE_EXTENSIONS = {t: frozenset(v.split()) for t, v in {
    2: "mp3 mp2 m4a aac flac alac ape ogg oga opus wav wma aif aiff mid midi mod s3m xm it",
    3: "zip rar 7z tar gz tgz bz2 xz zst ace arj lha lzh cab",
    4: "txt nfo pdf doc docx odt rtf htm html xls xlsx ods ppt pptx odp epub chm md",
    5: "exe com msi bat cmd sh apk deb rpm dmg",
    6: "jpg jpeg png gif bmp tif tiff webp svg ico psd heic",
    7: "avi mkv mp4 m4v mov wmv flv webm mpg mpeg vob ogm ts m2ts 3gp"}.items()}
_BAD = re.compile(r"[/\\|\x00-\x1f\x7f]")


TAG_MAX = 128  # TX.WTF's UserFileTag.tag
NAME_MAX = 255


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
        if len(tag) > TAG_MAX:  # TX.WTF's own limit; nothing longer is kept (#200 review, S4)
            raise ValueError(f"a tag is at most {TAG_MAX} characters")
        name = clean(str(d.get("name") or tag.split(":")[-1] or tag))
        if not name:
            raise ValueError(f"share root {tag[:40]!r} has no usable name")
        if len(name) > NAME_MAX:
            raise ValueError(f"a share root's name is at most {NAME_MAX} characters")
        return Root(name, tag)


@dataclass(frozen=True)
class Entry:
    file_id: int
    path: str  # "/"-separated, starting with its root's name
    size: int
    tth: str  # base32
    storage_key: str
    # the tthl leaves, kept here only when the hub has no database (else in share_files)
    leaves: bytes | None = None
    # the SHA-256 the TTH was computed from: TX.WTF can replace a file's bytes in place under the
    # same storage key (StorageBackend.update), so the serve-time check compares it (FILES §2.4a)
    sha256: str = ""

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]


@dataclass
class ShareIndex:
    entries: list[Entry] = field(default_factory=list)
    skipped: dict[str, int] = field(default_factory=dict)  # why -> how many left out
    hashed: int = 0  # files hashed this time (not from the cache)
    root_skipped: dict[str, dict[str, int]] = field(default_factory=dict)  # root -> why -> n

    def __post_init__(self):
        self.by_tth = {e.tth: e for e in self.entries}
        self.by_path = {e.path.casefold(): e for e in self.entries}
        self._xml: dict[str, bytes] = {}
        # the directory tree: "a/b" (casefolded) -> ([subdirectory names], [entries]); "" is the top
        self.dirs: dict[str, tuple[list[str], list[Entry]]] = {"": ([], [])}
        for e in self.entries:
            parts = e.path.split("/")
            for i in range(len(parts) - 1):
                parent = "/".join(parts[:i]).casefold()
                key = "/".join(parts[:i + 1]).casefold()
                if key not in self.dirs:
                    self.dirs[key] = ([], [])
                    self.dirs[parent][0].append(parts[i])
            self.dirs["/".join(parts[:-1]).casefold()][1].append(e)

    def drop(self, e: Entry) -> None:
        """Take E out (it is no longer shared: the serve-time check found so); lists rebuild."""
        if self.by_tth.get(e.tth) is e:
            del self.by_tth[e.tth]
        self.by_path.pop(e.path.casefold(), None)
        if e in self.entries:
            self.entries.remove(e)
        d = self.dirs.get("/".join(e.path.split("/")[:-1]).casefold())
        if d is not None and e in d[1]:
            d[1].remove(e)
        self._xml.clear()

    # -- file lists (P8 §6.1, §6.2, §6.4) ---------------------------------------------------------

    def _write(self, out: list[str], key: str, depth: int, recursive: bool, budget: list[int]):
        subs, files = self.dirs.get(key, ([], []))
        pad = "\t" * depth
        for e in files:
            out.append(f'{pad}<File Name={_attr(e.name)} Size="{e.size}" TTH="{e.tth}"/>\r\n')
            budget[0] -= 1
        for name in subs:
            sub = f"{key}/{name.casefold()}" if key else name.casefold()
            has = bool(self.dirs[sub][0] or self.dirs[sub][1])
            budget[0] -= 1
            if not recursive or not has:
                out.append(f'{pad}<Directory Name={_attr(name)}'
                           f'{" Incomplete=\"1\"" if has else ""}/>\r\n')
            elif budget[0] <= 0:
                out.append(f'{pad}<Directory Name={_attr(name)} Incomplete="1"/>\r\n')
            else:
                out.append(f"{pad}<Directory Name={_attr(name)}>\r\n")
                self._write(out, sub, depth + 1, recursive, budget)
                out.append(f"{pad}</Directory>\r\n")

    def listing(self, cid: str, base: str = "/", recursive: bool = True) -> bytes | None:
        """The XML list of BASE (``/`` for all, else ``/dir/…/``), or None when BASE isn't a
        directory of the share. ``/`` with RECURSIVE is the full list (files.xml)."""
        key = "/".join(p for p in base.strip("/").split("/") if p).casefold()
        if key not in self.dirs:
            return None
        cache = f"{key}\x00{recursive}\x00{cid}"
        if cache in self._xml:
            return self._xml[cache]
        out = ['<?xml version="1.0" encoding="utf-8" standalone="yes"?>\r\n',
               f'<FileListing Version="1" CID={_attr(cid)} Base={_attr(base)} '
               f'Generator="sublevels {__version__}">\r\n']
        self._write(out, key, 1, recursive, [RE1_MAX if key or not recursive else 1 << 62])
        out.append("</FileListing>\r\n")
        data = "".join(out).encode("utf-8")
        self._xml[cache] = data
        return data

    # -- answering searches (P8 §7.1) -------------------------------------------------------------

    def search(self, query: str, limit: int) -> list[tuple[str, int | None, str]]:
        """P4 §1's QUERY against the share: up to LIMIT (path, size or None for a directory,
        TTH or "") results. A term matches when it falls within one name of the path (the file's,
        or a directory's above it), case-insensitively; every term must match. Directories match
        by their own path; a minimum size leaves them out. Types 2-7 keep files by extension, 8
        directories only, 9 the file whose TTH is the pattern."""
        fields = query.split("?", 4)
        if len(fields) != 5:
            return []
        sizelimit, ismax, size_s, type_s, pattern = fields
        try:
            size, type_ = int(size_s), int(type_s)
        except ValueError:
            return []
        if type_ == 9:
            e = self.by_tth.get(pattern[4:].upper()) if pattern.startswith("TTH:") else None
            return [(e.path, e.size, e.tth)] if e is not None else []
        terms = [t.casefold() for t in pattern.split("$") if t]
        if not terms:
            return []
        exts = TYPE_EXTENSIONS.get(type_)

        def names_match(parts: list[str]) -> bool:
            low = [p.casefold() for p in parts]
            return all(any(t in n for n in low) for t in terms)

        def size_ok(n: int) -> bool:
            if sizelimit != "T":
                return True
            return n <= size if ismax == "T" else n >= size

        out: list[tuple[str, int | None, str]] = []
        if type_ in (1, 8) and not (sizelimit == "T" and ismax == "F"):
            for key, (subs, files) in self.dirs.items():
                if not key:
                    continue
                path = self._dir_path(key)
                if names_match(path.split("/")):
                    out.append((path, None, ""))
                    if len(out) >= limit:
                        return out
        if type_ == 8:
            return out
        for e in self.entries:
            if exts is not None and e.name.rsplit(".", 1)[-1].casefold() not in exts:
                continue
            if size_ok(e.size) and names_match(e.path.split("/")):
                out.append((e.path, e.size, e.tth))
                if len(out) >= limit:
                    break
        return out

    def _dir_path(self, key: str) -> str:
        """A directory's path as shared (its names' own case), from its casefolded key."""
        parts, cur = [], ""
        for low in key.split("/"):
            name = next(n for n in self.dirs[cur][0] if n.casefold() == low)
            parts.append(name)
            cur = f"{cur}/{low}" if cur else low
        return "/".join(parts)

    def files_xml_bz2(self, cid: str) -> bytes:
        k = f"bz2\x00{cid}"
        if k not in self._xml:
            self._xml[k] = bz2.compress(self.listing(cid))
        return self._xml[k]

    @property
    def size(self) -> int:
        return sum(e.size for e in self.entries)

    def skip(self, why: str, root: str = "") -> None:
        self.skipped[why] = self.skipped.get(why, 0) + 1
        if root:
            r = self.root_skipped.setdefault(root, {})
            r[why] = r.get(why, 0) + 1

    def per_root(self, roots) -> dict[str, dict]:
        """Each of ROOTS' (share.Root) files, bytes and files left out, by its name (FU4a): an
        entry's first path component is its root's name, which is unique, case aside."""
        out = {r.name: {"files": 0, "size": 0, "skipped": dict(self.root_skipped.get(r.name, {}))}
               for r in roots}
        by = {r.name.casefold(): r.name for r in roots}
        for e in self.entries:
            name = by.get(e.path.split("/", 1)[0].casefold())
            if name is not None:
                out[name]["files"] += 1
                out[name]["size"] += e.size
        return out


def _attr(v: str) -> str:
    return '"' + _xml_escape(v, {'"': "&quot;", "'": "&apos;"}) + '"'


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
    """F's tree, hashed on the SHARING pool (download.py, FU4a): bounded, and apart from the
    default executor's other work."""
    from . import download as D

    loop = asyncio.get_running_loop()
    path = files.local_path(f["storage_key"])
    if path is not None:
        return await loop.run_in_executor(D.SHARING, T.hash_file, path)
    if f["size"] > MAX_WHOLE:
        raise ValueError(f"over {MAX_WHOLE} bytes on a backend read whole")
    data = await files.read_all(f["storage_key"])

    def go():
        t = T.Tree(block_for(len(data)))
        t.update(data)
        t.done()
        return t
    return await loop.run_in_executor(D.SHARING, go)


async def _cached(db, user_id: int) -> dict[int, tuple[str, int, str, bool]]:
    """file id -> (sha256, size, tth, whether its leaves are stored) from the hub's database."""
    if db is None:
        return {}
    import sqlalchemy as sa

    from ..db.models import ShareFile
    t = ShareFile.__table__

    async def go(conn):
        rows = (await conn.execute(sa.select(
            t.c.file_id, t.c.sha256, t.c.size, t.c.tth, t.c.leaves.isnot(None).label("has"))
            .where(t.c.user_id == user_id))).mappings().all()
        return {r["file_id"]: (r["sha256"], r["size"], r["tth"], bool(r["has"])) for r in rows}
    return await db.read(go)


async def stored_leaves(db, user_id: int, e: Entry) -> bytes | None:
    """E's tthl leaves as indexed: from the entry (no database) or share_files, for its TTH."""
    if e.leaves is not None or db is None:
        return e.leaves
    import sqlalchemy as sa

    from ..db.models import ShareFile
    t = ShareFile.__table__

    async def go(conn):
        return (await conn.execute(sa.select(t.c.leaves).where(
            t.c.user_id == user_id, t.c.file_id == e.file_id, t.c.tth == e.tth))).scalar()
    return await db.read(go)


def _remember(db, user_id: int, f: dict, tth: str, leaves: bytes, clock) -> None:
    if db is None:
        return
    from ..db.models import ShareFile
    t = ShareFile.__table__
    row = {"user_id": user_id, "file_id": f["file_id"], "sha256": f["sha256"],
           "size": f["size"], "tth": tth, "leaves": leaves, "hashed_at": clock()}

    async def put(conn):
        await conn.execute(t.delete().where(t.c.user_id == user_id,
                                            t.c.file_id == f["file_id"]))
        await conn.execute(t.insert(), [row])
    db.op(put)


async def build(files, user_id: int, roots: list[Root], *, db=None, clock=time.time,
                progress=None, now=time.monotonic) -> ShareIndex:
    """The share index of USER_ID's files under ROOTS (FILES, a ``storage.SharedFiles``), its
    TTHs from the cache in DB, or hashed now (and cached). PROGRESS (FU4a), when given, is told
    ``{total, done, hashed, root, current}`` as it goes: at the start, at most once a second of
    NOW, and at the end. ``current`` is the file's path in the share: the account's own, for its
    own view only (never logged)."""
    idx = ShareIndex()
    got = await files.tagged(user_id, [r.tag for r in roots])
    state = {"total": sum(1 for r in roots for f in got if r.tag in f["tags"]), "done": 0,
             "hashed": 0, "root": "", "current": ""}
    told = [-1e18]

    def tell(force: bool = False) -> None:
        if progress is None:
            return
        t = now()
        if force or t - told[0] >= 1.0:
            told[0] = t
            progress(dict(state))
    tell(True)
    cache = await _cached(db, user_id)
    fresh: dict[int, tuple[str, bytes]] = {}  # file id -> (tth, leaves) hashed in this build
    entries: list[Entry] = []
    taken: dict[str, set[str]] = {}  # directory (casefolded) -> names in it (casefolded)
    for root in roots:
        state["root"] = root.name
        for f in sorted((f for f in got if root.tag in f["tags"]), key=lambda f: f["file_id"]):
            state["done"] += 1
            state["hashed"] = idx.hashed
            comps = place(root, f["name"], f["metadata"])
            if comps is None:
                idx.skip("name", root.name)
                tell()
                continue
            state["current"] = "/".join(comps)
            tell()
            c = cache.get(f["file_id"])
            leaves = None
            if f["file_id"] in fresh:  # tagged into another root too: hashed once a build
                tth, leaves = fresh[f["file_id"]]
            elif c is not None and c[0] == f["sha256"] and c[1] == f["size"] and f["sha256"] \
                    and c[3]:
                tth = c[2]
            else:
                try:
                    tree = await _hash(files, f)
                except Exception as e:  # noqa: BLE001 - left out, and logged
                    log.info("dc share: file %d of user %d not hashed: %s", f["file_id"],
                             user_id, e)
                    idx.skip("unreadable", root.name)
                    continue
                tth = T.base32(tree.root)
                leaves = b"".join(tree.leaves)
                idx.hashed += 1
                fresh[f["file_id"]] = (tth, leaves)
                _remember(db, user_id, f, tth, leaves, clock)
            parent = "/".join(comps[:-1]).casefold()
            names = taken.setdefault(parent, set())
            leaf = _unique(comps[-1], names)
            names.add(leaf.casefold())
            entries.append(Entry(f["file_id"], "/".join(comps[:-1] + [leaf]), f["size"], tth,
                                 f["storage_key"], leaves if db is None else None,
                                 f["sha256"]))
    state.update(hashed=idx.hashed, root="", current="")
    tell(True)
    return ShareIndex(entries, idx.skipped, idx.hashed, idx.root_skipped)
