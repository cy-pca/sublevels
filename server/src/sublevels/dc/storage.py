"""Downloads into an account's TX.WTF storage (D20 F1; FILES §2.4-2.6, P8 §4.8 step 5, §8 "Disk").

:func:`fetch_into_txwtf` runs one download for a DC proxy:

1. **Room first.** The file must fit TX.WTF's size limit (its storage ``max_file_size``) and the
   account's storage limit (``User.storage_limit``, 2 GiB when unset, against the sizes of its
   files not deleted), and the hub's disk must hold the partial file. Otherwise nothing starts.
2. **A partial file** under the hub's state directory (``<data_dir>/dc/partial``), written at its
   offsets by the downloader, every block checked against the file's tree (P12). It is
   ``<user id>-<TTH>.part``, with the tree beside it (``.tthl``), and is kept between attempts and
   over a restart, so a download takes up where it was (FU2b). It goes when the download is
   stored, removed, failed for good or expired (:func:`discard_partial`); at startup the hub
   removes those no kept download owns (:func:`sweep_partials`).
   Before an attempt the account's storage is looked at first (:meth:`TxwtfStore.find`): a file
   stored by an attempt whose "done" was never written (a crash) isn't downloaded twice.
3. **Stored** once complete, as TX.WTF's own uploads are (:class:`TxwtfStore`): its storage
   backend, a ``UserFile`` owned by the account and private to it, the room checked again.
   Until TX.WTF has folders (cy-pca/txwtf#43) the file is tagged ``sublevels:downloads`` and its
   path (``/Downloads/<name>``) is in its metadata, with its TTH and where it came from.
4. The partial file is removed once the file is stored.

TX.WTF runs in the hub's process (the embedded one), so this writes through its own modules
(``txwtf.core.storage``, ``txwtf.core.model``, ``txwtf.core.blob_store``) on its database, as the
account (``get_session(engine, user_id=<its id>)``). TX.WTF reads a stored file whole (streaming
is cy-pca/txwtf#44), which its size limit bounds.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import mimetypes
import os
import re
import shutil

from . import tth as T

log = logging.getLogger("sublevels.dc")

DOWNLOADS_TAG = "sublevels:downloads"
PURPOSE = "sublevels-download"
DEFAULT_FOLDER = "/Downloads"
DEFAULT_STORAGE_LIMIT = 2 * 1024 * 1024 * 1024  # TX.WTF's own default (User.storage_limit unset)
DISK_MARGIN = 64 << 20  # free space kept on the hub's disk beyond a partial file
_reserved = [0]  # bytes the partial files under way may still take (one loop: no lock)
_BAD_NAME = re.compile(r"[/\\\x00-\x1f\x7f]")
FOLDER_DEPTH = 32  # a virtual folder's parts at most (and 512 characters)


class Corrupt(Exception):
    """The downloaded file doesn't hash to its TTH: never stored (#202 review, B1)."""


class StorageError(Exception):
    """The file can't go there; the text is for the user."""


class Later(StorageError):
    """It can't start now, for the hub's sake (its disk, its partial-file cap): tried again."""


class NoRoom(Later):
    """The account's storage is full for now: the download waits, its partial file kept, until
    the user frees some (a file that could never fit is a StorageError: it fails)."""


def clean_name(name: str) -> str:
    """A file name as stored: its last path component, no control characters or slashes, at most
    255 bytes of UTF-8."""
    name = re.split(r"[/\\]", str(name or ""))[-1].strip()
    name = _BAD_NAME.sub("_", name)
    if name in ("", ".", ".."):
        raise StorageError("no file name")
    while len(name.encode("utf-8")) > 255:
        name = name[:-1]
    return name


def clean_folder(folder: str) -> str:
    """A virtual folder: ``/``-separated, absolute, without empty, ``.`` or ``..`` parts, at most
    512 characters and FOLDER_DEPTH parts."""
    folder = str(folder or DEFAULT_FOLDER).strip()
    parts = [p for p in folder.split("/") if p]
    if any(p in (".", "..") or _BAD_NAME.search(p) for p in parts) or len(folder) > 512 \
            or len(parts) > FOLDER_DEPTH:
        raise StorageError(f"{folder!r} isn't a folder")
    return "/" + "/".join(parts)


def engine_for(db_url: str, busy_timeout: float = 30.0):
    """TX.WTF's database, as SiteSync opens it: on SQLite a plain engine that waits (TX.WTF's own
    sets WAL on every connection, which a second engine's would race)."""
    if not db_url.startswith("sqlite"):
        import txwtf.core.db as db
        return db.get_engine(db_url)
    from sqlalchemy.ext.asyncio import create_async_engine
    return create_async_engine(db_url, connect_args={"timeout": busy_timeout})


class TxwtfStore:
    """An account's TX.WTF storage, written in process."""

    def __init__(self, db_url: str = "", *, engine=None, backend=None):
        self.db_url = db_url
        self._engine, self._backend = engine, backend

    def backend(self):
        if self._backend is None:
            from txwtf.core.storage import get_storage_backend
            self._backend = get_storage_backend()
        return self._backend

    def _session(self, user_id: int):
        import txwtf.core.db as db
        if self._engine is None:
            self._engine = engine_for(self.db_url)
        return db.get_session(self._engine, user_id=user_id)

    async def close(self) -> None:
        if self._engine is not None and self.db_url:
            await self._engine.dispose()
            self._engine = None

    async def account(self, user_id: int) -> dict | None:
        """The TX.WTF user's ``{username, enabled}``, or None when there is none: what a proxy
        working without its client is checked against (#200 review, B2)."""
        from sqlmodel import select
        from txwtf.core.model import User

        async with self._session(user_id) as session:
            user = (await session.exec(select(User).where(User.id == user_id))).first()
        if user is None:
            return None
        return {"username": user.username, "enabled": bool(getattr(user, "enabled", True))}

    async def room(self, user_id: int, size: int, partials: int = 0) -> int:
        """The bytes the account has left after SIZE more, and PARTIALS its other unfinished
        downloads hold already on the hub's disk (FU2b; #202 review, B2); StorageError when it
        doesn't fit."""
        from sqlmodel import func, select
        from txwtf.core.model import User, UserFile

        max_size = int(self.backend().config.max_file_size)
        if size > max_size:  # never: it fails
            raise StorageError(f"{size:,} bytes is over the file size limit of {max_size:,}")
        async with self._session(user_id) as session:
            user = (await session.exec(select(User).where(User.id == user_id))).first()
            if user is None:
                raise StorageError("no account for this proxy")
            if not getattr(user, "enabled", True):
                raise StorageError("this account is disabled")
            limit = int(user.storage_limit or DEFAULT_STORAGE_LIMIT)
            used = int((await session.exec(
                select(func.coalesce(func.sum(UserFile.file_size), 0)).where(
                    UserFile.user_id == user_id, UserFile.deleted == False))).one()  # noqa: E712
                or 0)
        if size > limit:  # bigger than the whole storage: never, so it fails
            raise StorageError(f"this file is {size:,} bytes, more than your whole storage "
                               f"({limit:,})")
        left = limit - used - partials - size
        if left < 0:  # full for now: the user can free some, so it waits (its progress kept)
            held = (f", and your other unfinished downloads hold {partials:,} of them"
                    if partials else "")
            raise NoRoom(f"your storage has {max(0, limit - used):,} bytes left of "
                         f"{limit:,}{held}; this file is {size:,}: it waits until there's room")
        return left

    async def find(self, user_id: int, tth: str, name: str,
                   folder: str = DEFAULT_FOLDER) -> dict | None:
        """The account's download of TTH already stored as FOLDER/NAME (by an attempt whose "done"
        was never written, FU2b), as :meth:`put` gives it, or None."""
        from sqlmodel import select
        from txwtf.core import blob_store
        from txwtf.core.model import UserFile, UserFileTag

        name, folder = clean_name(name), clean_folder(folder)
        path = folder.rstrip("/") + "/" + name
        async with self._session(user_id) as session:
            rows = (await session.exec(
                select(UserFile).join(UserFileTag, UserFileTag.user_file_id == UserFile.id).where(
                    UserFile.user_id == user_id, UserFileTag.owner_user_id == user_id,
                    UserFileTag.tag == DOWNLOADS_TAG, UserFile.original_name == name,
                    UserFile.deleted == False))).all()  # noqa: E712
        for uf in rows:
            meta = blob_store.parse_metadata(uf.blob_metadata)
            # its bytes still the ones stored under that TTH: TX.WTF can replace a file's bytes
            # in place (FILES §2.4a), which changes its checksum (#202 review)
            if meta.get("tth") == tth and meta.get("path") == path and meta.get("sha256") \
                    and meta["sha256"] == (uf.checksum_sha256 or ""):
                return {"file_id": uf.id, "name": name, "path": path,
                        "size": int(uf.file_size or 0), "sha256": uf.checksum_sha256 or "",
                        "tth": tth, "url": uf.cached_url or ""}
        return None

    async def put(self, user_id: int, path: str, name: str, *, folder: str = DEFAULT_FOLDER,
                  tth: str = "", sources: list[str] | None = None) -> dict:
        """Store the local file PATH as NAME in the account's storage; returns its record."""
        from txwtf.core import blob_store
        from txwtf.core.model import UserFile
        from txwtf.core.storage import content_looks_like_markup

        name, folder = clean_name(name), clean_folder(folder)
        size = os.path.getsize(path)
        await self.room(user_id, size)
        with open(path, "rb") as f:
            data = f.read()
        if tth:  # the bytes stored are the file's, whatever wrote them (#202 review, B1)
            from . import download
            got = await asyncio.get_running_loop().run_in_executor(download.STORING, T.tth, data)
            if T.base32(got) != tth:
                raise Corrupt(f"the downloaded file doesn't match its TTH {tth}")
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
        if mime not in ("text/plain", "text/markdown") and content_looks_like_markup(data):
            mime = "text/plain"  # TX.WTF stores markup only as text (its upload rule)
        stored = await self.backend().store(file_data=data, filename=name, mime_type=mime,
                                            user_id=user_id)
        meta = {"path": (folder.rstrip("/") + "/" + name), "tth": tth, "source": "nmdc",
                "from": list(sources or [])[:8], "sha256": stored.checksum or ""}
        async with self._session(user_id) as session:
            uf = UserFile(user_id=user_id, original_name=name, mime_type=mime, file_size=size,
                          storage_backend=stored.backend_type, storage_key=stored.storage_key,
                          preview_storage_key=stored.preview_storage_key,
                          checksum_sha256=stored.checksum, cached_url=stored.public_url,
                          is_private=True, purpose=PURPOSE,
                          blob_metadata=blob_store.serialize_metadata(meta))
            session.add(uf)
            await session.commit()
            await session.refresh(uf)
            await blob_store.set_file_tags(session, user_file_id=uf.id, owner_user_id=user_id,
                                           tags=[DOWNLOADS_TAG])
        log.info("dc: stored %s (%d bytes) in TX.WTF for user %d as file %d", meta["path"],
                 size, user_id, uf.id)
        return {"file_id": uf.id, "name": name, "path": meta["path"], "size": size,
                "sha256": hashlib.sha256(data).hexdigest(), "tth": tth,
                "url": stored.public_url or ""}


class SharedFiles:
    """The reading side of an account's TX.WTF storage, for sharing (D20 F2; share.py)."""

    def __init__(self, store: TxwtfStore):
        self.store = store

    async def tagged(self, user_id: int, tags: list[str]) -> list[dict]:
        """The account's files carrying any of TAGS: not deleted, not end-to-end encrypted (an
        encrypted root is the client's to index, FILES §2.6). Each as a dict of the fields the
        share index needs, with the tags it matched."""
        from sqlmodel import select
        from txwtf.core.model import UserFile, UserFileTag

        if not tags:
            return []
        async with self.store._session(user_id) as session:
            rows = (await session.exec(
                select(UserFile, UserFileTag.tag).join(
                    UserFileTag, UserFileTag.user_file_id == UserFile.id).where(
                    UserFile.user_id == user_id, UserFileTag.owner_user_id == user_id,
                    UserFileTag.tag.in_(tags), UserFile.deleted == False,  # noqa: E712
                    UserFile.is_encrypted == False))).all()  # noqa: E712
        out: dict[int, dict] = {}
        for uf, tag in rows:
            d = out.setdefault(uf.id, {
                "file_id": uf.id, "name": uf.original_name or "", "size": int(uf.file_size or 0),
                "sha256": uf.checksum_sha256 or "", "storage_key": uf.storage_key,
                "metadata": uf.blob_metadata, "tags": []})
            d["tags"].append(tag)
        return list(out.values())

    async def tag_counts(self, user_id: int, limit: int = 500) -> list[dict]:
        """The account's own file tags (FU4a, the Share tab's picker): ``[{tag, files, size}]``,
        the most files first, at most LIMIT, counted as :meth:`tagged` counts (not deleted, not
        end-to-end encrypted). USER_ID is the caller's own, from its principal (files.py)."""
        from sqlalchemy import func
        from sqlmodel import select
        from txwtf.core.model import UserFile, UserFileTag

        n = func.count(UserFile.id)
        async with self.store._session(user_id) as session:
            rows = (await session.exec(
                select(UserFileTag.tag, n, func.coalesce(func.sum(UserFile.file_size), 0))
                .join(UserFile, UserFileTag.user_file_id == UserFile.id)
                .where(UserFile.user_id == user_id, UserFileTag.owner_user_id == user_id,
                       UserFile.deleted == False, UserFile.is_encrypted == False)  # noqa: E712
                .group_by(UserFileTag.tag).order_by(n.desc(), UserFileTag.tag)
                .limit(max(1, int(limit))))).all()
        return [{"tag": t, "files": int(c), "size": int(z or 0)} for t, c, z in rows]

    async def still_shared(self, user_id: int, file_id: int, tags: list[str],
                           sha256: str = "") -> bool:
        """The serve-time check (FILES §2.4): the file is still the account's own, not deleted,
        not encrypted, still carries one of TAGS, and (given SHA256) still has the bytes it was
        indexed from: TX.WTF can replace a file's bytes in place under the same storage key."""
        from sqlmodel import select
        from txwtf.core.model import UserFile, UserFileTag

        async with self.store._session(user_id) as session:
            uf = (await session.exec(select(UserFile).where(UserFile.id == file_id))).first()
            if uf is None or uf.user_id != user_id or uf.deleted or uf.is_encrypted:
                return False
            if sha256 and (uf.checksum_sha256 or "") != sha256:
                return False  # changed since it was hashed: its TTH is stale until the rebuild
            tag = (await session.exec(select(UserFileTag.tag).where(
                UserFileTag.user_file_id == file_id, UserFileTag.owner_user_id == user_id,
                UserFileTag.tag.in_(tags)))).first()
        return tag is not None

    def local_path(self, storage_key: str) -> str | None:
        """The file's path when the backend is TX.WTF's filesystem one (read in place, at offsets,
        until TX.WTF streams, cy-pca/txwtf#44); None for any other backend."""
        b = self.store.backend()
        base = getattr(b.config, "fs_base_path", None)
        if type(b).__name__ != "FilesystemStorageBackend" or not base:
            return None
        root = os.path.realpath(base)
        path = os.path.realpath(os.path.join(root, storage_key))
        return path if path.startswith(root + os.sep) else None

    async def read_all(self, storage_key: str) -> bytes:
        return await self.store.backend().retrieve(storage_key)


def txwtf_user(principal: dict) -> int | None:
    """The TX.WTF user id of a ``txwtf:`` principal; None for any other (a hub account has no TX.WTF
    storage)."""
    pid = str((principal or {}).get("id") or "")
    if not pid.startswith("txwtf:"):
        return None
    try:
        return int(principal.get("account") or pid[len("txwtf:"):])
    except (TypeError, ValueError):
        return None


PARTIAL = re.compile(r"^(\d+)-([A-Z2-7]{39})\.part(\.tthl)?$")


def partial_path(partial_dir: str, user_id: int, tth: str) -> str:
    """Where USER_ID's download of TTH is written, attempt after attempt (FU2b)."""
    return os.path.join(partial_dir, f"{int(user_id)}-{T.base32(T.from_base32(tth))}.part")


def discard_partial(partial_dir: str, user_id: int, tth: str) -> None:
    """The partial file and its tree, when the download won't be tried again."""
    if not partial_dir:
        return
    part = partial_path(partial_dir, user_id, tth)
    for p in (part, part + ".tthl"):
        try:
            os.unlink(p)
        except (FileNotFoundError, NotADirectoryError):
            pass


def sweep_partials(partial_dir: str, keep: set[tuple[int, str]]) -> int:
    """At startup: remove the partial files no kept download owns (KEEP: (user id, TTH) of
    each one still to do or paused), and any of an older name (FU2a's random ones). Returns how
    many files went."""
    try:
        names = os.listdir(partial_dir)
    except OSError:
        return 0
    n = 0
    for f in names:
        m = PARTIAL.match(f)
        if m and (int(m.group(1)), m.group(2)) in keep:
            continue
        if not (m or f.endswith(".part")):
            continue  # not ours
        try:
            os.unlink(os.path.join(partial_dir, f))
            n += 1
        except OSError:
            pass
    if n:
        log.info("dc: %d partial files no download owns removed", n)
    return n


def _allocated(path: str) -> int:
    """The bytes a (sparse) partial file holds on disk already."""
    try:
        return os.stat(path).st_blocks * 512
    except (OSError, AttributeError):
        return 0


def partial_bytes(partial_dir: str, user_id: int | None = None, but: str = "",
                  full: dict[str, int] | None = None) -> int:
    """The bytes the partial files hold on disk: USER_ID's (every account's when None), but the
    one of TTH BUT. FULL (TTH -> size): downloads under way, counted at their whole size, as
    they will be (#202 re-review: three at once each saw the others at nothing)."""
    full = {k: v for k, v in (full or {}).items() if k != but}
    try:
        names = os.listdir(partial_dir)
    except OSError:
        names = []
    n = 0
    for f in names:
        m = PARTIAL.match(f)
        if m and (user_id is None or int(m.group(1)) == user_id) and m.group(2) != but:
            if m.group(2) in full and not m.group(3):
                continue  # counted whole below
            n += _allocated(os.path.join(partial_dir, f))
    return n + sum(full.values())


async def fetch_into_txwtf(proxy, store: TxwtfStore, user_id: int, *, tth: str, size: int,
                           name: str, sources: list[str], partial_dir: str,
                           folder: str = DEFAULT_FOLDER, progress=None, live=None) -> dict:
    """One file by TTH from NMDC SOURCES, through PROXY, into the account's TX.WTF storage,
    taking up what an earlier attempt left in its partial file (FU2b). Returns ``{"ok": True,
    file_id, name, path, size, sha256, tth, url}`` (``already`` when an earlier attempt had stored
    it) or ``{"ok": False, "error": …, "failed": {nick: why}}``, the partial file kept for the
    next attempt; StorageError when it can't start (no room). LIVE (download.Live) is kept up to
    date, its stage ``storing`` while the file goes into TX.WTF."""
    from .download import Live

    root = T.from_base32(tth)
    tth = T.base32(root)
    name, folder = clean_name(name), clean_folder(folder)
    if size < 0:
        raise StorageError("a negative size")
    live = live if live is not None else Live()
    found = await store.find(user_id, tth, name, folder)
    if found is not None:  # stored by an attempt whose "done" was never written (a crash)
        discard_partial(partial_dir, user_id, tth)
        live.done = size
        return {"ok": True, **found, "failed": {}, "already": True}
    # the account's other unfinished downloads count against its storage too: what they hold on
    # the hub's disk is on its way there (#202 review, B2)
    running = {it.tth: it.size for it in getattr(getattr(proxy, "queue", None), "items", {}).values()
               if getattr(it, "state", "") == "running"}
    await store.room(user_id, size, partial_bytes(partial_dir, user_id, but=tth, full=running))
    os.makedirs(partial_dir, mode=0o700, exist_ok=True)
    part = partial_path(partial_dir, user_id, tth)
    # the downloads under way have the room they were given, written or not (#200 review, S3);
    # what a kept partial file holds already is on the disk, so isn't asked for again (one of
    # another size is started again: download._File)
    try:
        kept = _allocated(part) if os.path.getsize(part) == size else 0
    except OSError:
        kept = 0
    need = max(0, size - kept)
    if shutil.disk_usage(partial_dir).free - _reserved[0] < need + DISK_MARGIN:
        raise Later("the hub has no disk space for this file now")
    cfg = getattr(getattr(getattr(proxy, "manager", None), "hub", None), "config", None)
    cap = int(getattr(cfg, "dc_proxy_partials_max", 0) or 0)
    if cap and partial_bytes(partial_dir) + _reserved[0] + need > cap:  # every account's
        raise Later("the hub holds as many unfinished downloads as it takes now")
    _reserved[0] += need
    try:
        out = await proxy.download(root, size, part, sources, progress=progress, live=live)
        if not out.complete:
            from .peer import ACCOUNT_SOURCE
            # every source another sublevels account's (a download queued before the hub refused
            # them): say so, as files.queue add does
            whose = set(out.failed.values())
            error = ACCOUNT_SOURCE if whose == {"account"} else "no source delivered the file"
            return {"ok": False, "error": error, "failed": out.failed}
        live.stage = "storing"
        try:
            info = await store.put(user_id, part, name, folder=folder, tth=tth, sources=sources)
        except Corrupt as e:  # never stored; the next attempt starts again
            log.warning("dc: user %d's download of %s: %s", user_id, tth, e)
            discard_partial(partial_dir, user_id, tth)
            return {"ok": False, "error": str(e), "failed": out.failed, "retry": True}
        discard_partial(partial_dir, user_id, tth)
        return {"ok": True, **info, "failed": out.failed}
    finally:
        _reserved[0] -= need
