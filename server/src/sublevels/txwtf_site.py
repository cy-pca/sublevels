"""The embedded TX.WTF's name, description and logos are the hub's (docs/SERVER_SETUP.md §5b; Joe,
2026-12-05): for a sublevels hub the two are one service, so they always match.

The hub is the source of truth. :class:`SiteSync` sets TX.WTF's ``site_title`` (the hub's name),
``site_description`` (the hub's description, else its topic, as hub lists get it), ``site_logo``
(``hub_logo_url``) and ``site_logo_small`` (``hub_icon_url``):

- whenever one of those changes at run time (``!topic``, a setting from the admin console or
  ``sublevels client``, a rename): the hub's values are compared every ``check`` seconds, in memory;
- and every ``every`` seconds (5 minutes) it reads the four back from TX.WTF and puts right any
  that differ, logging ``txwtf: site_title was "…", set to the hub's`` once per change, so an edit
  made in TX.WTF's own admin page is undone.

It writes in process, through TX.WTF's own settings functions (``txwtf.core.set_site_*``) as its
system principal (``get_session(engine, user_id=SYSTEM_USER_ID)``, as ``txwtf``'s command line
does), on TX.WTF's database (``TXWTF_API_DB_URL``). TX.WTF gets no sublevels code (ID-D3). An empty
logo URL puts back TX.WTF's own default image. Failures (TX.WTF not installed, its database down)
are logged and retried on the next pass; they never stop the hub. Embedded only: a TX.WTF
elsewhere isn't the hub's to change.

**A logo on another site is copied to the hub's own origin** (:meth:`SiteSync.logo`). The browser
page may reach only the hub's origin (its ``app.policy``), so nicotina's sign-in can't show a logo
kept elsewhere, such as the hub's on its WordPress site; and the media relay wants a signed-in
user, which the sign-in form has not got. So when ``hub_logo_url`` or ``hub_icon_url`` is an
http(s) URL on another host than the hub's site (``hub.txwtf_host``), the hub fetches it once, and
again when the URL changes: through the media relay's checks, with no credential
(:meth:`media.MediaRelay.fetch_whole`), at most :data:`LOGO_MAX` bytes, and only a PNG, JPEG, GIF,
WebP or ICO picture by its first bytes. It stores the copy as TX.WTF's own uploads are stored (its
storage backend, a ``UserFile`` owned by its system user, public, purpose :data:`PURPOSE`, with the
setting and the URL in its metadata) and makes it TX.WTF's uploaded logo file
(``site_logo_file_id``, ``site_logo_small_file_id``), which TX.WTF prefers. ``/social/site-info``
then gives its ``logo_file_url`` (``/uploads/...``), which TX.WTF serves to anyone. ``site_logo``
stays the URL. A copy found in TX.WTF at start is used again, not fetched again. When the fetch
fails, the last good copy stays, the failure is logged once, and the next pass tries again. A
copy replaced is soft-deleted, as TX.WTF deletes a file. A logo on the hub's own host, a relative
one, or none needs no copy: its file setting is cleared, so the URL (or TX.WTF's default) shows,
and an uploaded file set in TX.WTF's admin page is cleared the same way.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from urllib.parse import urlsplit

log = logging.getLogger("sublevels")

# TX.WTF setting -> the setter and getter names in txwtf.core
SETTINGS = ("site_title", "site_description", "site_logo", "site_logo_small")
FILE_IDS = {"site_logo": "site_logo_file_id", "site_logo_small": "site_logo_small_file_id"}

# A logo on another site, copied into TX.WTF (see the module)
LOGO_MAX = 1 << 20  # bytes
LOGO_TYPES = {"png": ("image/png", "png"), "jpeg": ("image/jpeg", "jpg"),
              "gif": ("image/gif", "gif"), "webp": ("image/webp", "webp"),
              "ico": ("image/x-icon", "ico")}  # kind -> (the type stored, the file's extension)
LOGO_SECONDS = 60.0  # the most one fetch may take, redirects and all
PURPOSE = "sublevels-site-logo"
WHAT = {"site_logo": "logo", "site_logo_small": "icon"}


class LogoError(Exception):
    """Why a logo on another site couldn't be fetched, for the log."""


def logo_kind(head: bytes) -> str | None:
    """What a logo's first bytes say it is: one of LOGO_TYPES, or None."""
    from .media import sniff

    kind = sniff(head)
    if kind in LOGO_TYPES:
        return kind
    if head[:4] == b"\x00\x00\x01\x00":  # an ICO (a CUR is 00 00 02 00)
        return "ico"
    return None


def copied_from_elsewhere(url: str, host: str) -> bool:
    """Whether a logo at URL is copied into TX.WTF: an http(s) URL on another host than HOST, the
    hub's site ("": unknown, so every one). A relative URL, or one on the hub's own host, is on
    the page's origin already."""
    try:
        u = urlsplit(url)
        name = (u.hostname or "").rstrip(".").lower()
    except ValueError:
        return False
    if u.scheme.lower() not in ("http", "https") or not name:
        return False
    return name != host.strip().rstrip(".").lower()


def wanted(hub) -> dict[str, str]:
    """What TX.WTF should show, from the hub: its name alone (no ` - topic`), the description hub
    lists get (``description``, else the topic), and the logo and icon URLs ("" for TX.WTF's own)."""
    c = hub.config
    return {"site_title": c.name, "site_description": hub.listed_description(),
            "site_logo": c.hub_logo_url, "site_logo_small": c.hub_icon_url}


class SiteSync:
    """Keeps an embedded TX.WTF's site settings equal to the hub's (see the module)."""

    def __init__(self, hub, db_url: str, *, check: float = 2.0, every: float = 300.0,
                 first: float = 5.0, ready_url: str = "", busy_timeout: float = 30.0,
                 clock=time.monotonic, core=None, db=None, media=None, storage=None):
        self.hub, self.db_url = hub, db_url
        self.check, self.every, self.first, self.clock = check, every, first, clock
        # TX.WTF's loopback base: nothing is written until it answers GET /site/title, so the
        # first write never meets TX.WTF's own startup on its database ("" when there's none)
        self.ready_url, self.ready = ready_url.rstrip("/"), not ready_url
        self.busy_timeout = busy_timeout
        self._core, self._db = core, db  # txwtf.core and txwtf.core.db (tests: stand-ins)
        self._engine = None
        # what fetches a logo (the hub's media relay, media.MediaRelay; one of its own when none
        # is given) and where its copy goes (TX.WTF's storage backend, once TX.WTF has started)
        self._media, self._own_media, self._storage = media, None, storage
        self.pushed: dict[str, str] | None = None  # the hub's values last written
        self.next_pass = 0.0  # when to read TX.WTF back (0: at the next step)
        self.failing = ""  # the last error logged, so a failure is logged once until it clears
        self.file_ids: dict[str, int | None] = {}  # each logo's file id as last set or found
        self.copy_failing: dict[str, str] = {}  # each logo's fetch failure last logged

    # -- TX.WTF ------------------------------------------------------------------------------------

    def _modules(self):
        if self._core is None:
            import txwtf.core as core
            import txwtf.core.db as db

            self._core, self._db = core, db
        return self._core, self._db

    def _session(self):
        core, db = self._modules()
        if self._engine is None:
            self._engine = self._make_engine(db)
        return db.get_session(self._engine, user_id=db.SYSTEM_USER_ID)

    def _make_engine(self, db):
        """TX.WTF's engine, except on SQLite: there TX.WTF's own sets `journal_mode=WAL` on every
        new connection before its busy timeout, and a second process-local engine doing that while
        TX.WTF's serves a request can fail the request with "database is locked". This one only
        waits (a 30 s busy timeout at connect); TX.WTF's has made the file WAL already."""
        if not self.db_url.startswith("sqlite"):
            return db.get_engine(self.db_url)
        from sqlalchemy.ext.asyncio import create_async_engine

        return create_async_engine(self.db_url, connect_args={"timeout": self.busy_timeout})

    def _default(self, name: str) -> str:
        """TX.WTF's own value for NAME when it has none set (its getter's default)."""
        core, _ = self._modules()
        d = inspect.signature(getattr(core, f"get_{name}")).parameters["default"].default
        return "" if d is inspect.Parameter.empty or d is None else str(d)

    async def read(self) -> dict[str, str]:
        core, _ = self._modules()
        async with self._session() as session:
            return {n: str(await getattr(core, f"get_{n}")(session) or "") for n in SETTINGS}

    async def write(self, values: dict[str, str]) -> None:
        """Set each of VALUES ("" for a logo: TX.WTF's own default). A logo's uploaded file is
        :meth:`logo`'s."""
        core, _ = self._modules()
        async with self._session() as session:
            for name, value in values.items():
                if name in FILE_IDS and not value:
                    value = self._default(name)
                await getattr(core, f"set_{name}")(session, value, do_commit=False)
            await session.commit()

    # -- a logo on another site, copied (see the module) -----------------------------------------

    def _relay(self):
        if self._media is None:
            from . import media

            async def no_sessions(token):  # a fetch of the hub's own takes none
                return None

            self._media = self._own_media = media.MediaRelay(
                lambda: media.MediaSettings.of(self.hub.config), no_sessions)
        return self._media

    def _backend(self):
        if self._storage is None:
            from txwtf.core.storage import get_storage_backend

            self._storage = get_storage_backend()  # TX.WTF's, set up as its app started
        return self._storage

    async def _copies(self, name: str) -> list:
        """This hub's live copies for the logo NAME in TX.WTF, oldest first: (UserFile, its
        metadata)."""
        from sqlmodel import select
        from txwtf.core import blob_store
        from txwtf.core.model import UserFile

        _, db = self._modules()
        async with self._session() as session:
            rows = (await session.exec(select(UserFile).where(
                UserFile.user_id == db.SYSTEM_USER_ID, UserFile.purpose == PURPOSE,
                UserFile.deleted == False).order_by(UserFile.id))).all()  # noqa: E712
        out = []
        for uf in rows:
            meta = blob_store.parse_metadata(uf.blob_metadata)
            if meta.get("setting") == name:
                out.append((uf, meta))
        return out

    async def _fetch(self, url: str) -> tuple[str, bytes]:
        """The logo at URL, as the hub fetches it: (its kind, its bytes); LogoError why not."""
        from .media import MediaError, Refused

        try:
            return await asyncio.wait_for(
                self._relay().fetch_whole(url, LOGO_MAX, logo_kind), LOGO_SECONDS)
        except (MediaError, Refused) as e:
            raise LogoError(str(e)) from None
        except asyncio.TimeoutError:
            raise LogoError(f"it took more than {LOGO_SECONDS:.0f} s") from None
        except Exception as e:  # noqa: BLE001 - whatever it is, the last copy stays
            raise LogoError(f"{type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}") \
                from None

    async def _store(self, name: str, url: str, kind: str, data: bytes) -> int:
        """Store DATA in TX.WTF as the copy of the logo NAME from URL; returns its file id."""
        from txwtf.core import blob_store
        from txwtf.core.model import UserFile

        _, db = self._modules()
        mime, ext = LOGO_TYPES[kind]
        filename = f"{WHAT[name]}.{ext}"
        stored = await self._backend().store(file_data=data, filename=filename, mime_type=mime,
                                             user_id=db.SYSTEM_USER_ID)
        host = urlsplit(url).hostname or url
        async with self._session() as session:
            uf = UserFile(user_id=db.SYSTEM_USER_ID, original_name=filename, mime_type=mime,
                          file_size=len(data), storage_backend=stored.backend_type,
                          storage_key=stored.storage_key,
                          preview_storage_key=stored.preview_storage_key,
                          checksum_sha256=stored.checksum, cached_url=stored.public_url,
                          description=f"The hub's {WHAT[name]}, copied from {host}",
                          alt_text=f"{self.hub.config.name} {WHAT[name]}"[:512],
                          is_private=False, is_global=False, purpose=PURPOSE,
                          blob_metadata=blob_store.serialize_metadata(
                              {"setting": name, "source": url, "sha256": stored.checksum}))
            session.add(uf)
            await session.commit()
            await session.refresh(uf)
            return uf.id

    async def logo(self, name: str, url: str, full: bool) -> bool:
        """Make TX.WTF's uploaded file for the logo NAME (``site_logo``, ``site_logo_small``) the
        hub's copy of URL when URL is on another site, else none. FULL: a pass, which puts right
        a file set in TX.WTF meanwhile, and retries a fetch that failed. Returns whether the file
        setting was written. A failed fetch is logged once, and keeps the last good copy."""
        core, _ = self._modules()
        setting = FILE_IDS[name]
        async with self._session() as session:
            have = await getattr(core, f"get_{setting}")(session)
        copies = await self._copies(name)
        mine = {uf.id for uf, _ in copies}
        want = None
        if copied_from_elsewhere(url, getattr(self.hub, "txwtf_host", "") or ""):
            match = [uf.id for uf, meta in copies if meta.get("source") == url
                     and meta.get("sha256") and meta["sha256"] == (uf.checksum_sha256 or "")]
            if match:
                want = match[-1]
            else:
                try:
                    kind, data = await self._fetch(url)
                except LogoError as e:
                    host = urlsplit(url).hostname or url
                    why = f"{host}: {e}"
                    # the last good copy stays: the one TX.WTF shows, else the newest
                    want = have if have in mine else (max(mine) if mine else None)
                    if why != self.copy_failing.get(name):
                        log.warning("txwtf: could not copy the hub's %s from %s; %s, and it is "
                                    "tried again every %.0f s", WHAT[name], why,
                                    "the last copy stays" if want is not None
                                    else "TX.WTF shows it from that site", self.every)
                        self.copy_failing[name] = why
                else:
                    want = await self._store(name, url, kind, data)
                    mine.add(want)
                    log.info("txwtf: the hub's %s copied from %s (%d bytes, %s), as file %d",
                             WHAT[name], urlsplit(url).hostname, len(data), kind.upper(), want)
                    self.copy_failing.pop(name, None)
        else:
            self.copy_failing.pop(name, None)
        wrote = have != want
        if wrote:
            if full and name in self.file_ids and have != self.file_ids[name]:
                log.info('txwtf: %s was "%s", set to the hub\'s', setting, have)
            async with self._session() as session:
                await getattr(core, f"set_{setting}")(session, want)
        self.file_ids[name] = want
        old = mine - {want}
        if old:  # copies replaced: soft-deleted, as TX.WTF deletes a file
            from sqlmodel import select
            from txwtf.core.model import UserFile

            async with self._session() as session:
                for uf in (await session.exec(select(UserFile).where(
                        UserFile.id.in_(sorted(old))))).all():
                    uf.deleted = True
                    session.add(uf)
                await session.commit()
        return wrote

    def _shown(self, name: str, value: str) -> str:
        """VALUE as TX.WTF shows it ("" for a logo is its own default)."""
        return self._default(name) if name in FILE_IDS and not value else value

    # -- the passes --------------------------------------------------------------------------------

    async def wait_ready(self) -> bool:
        """Whether TX.WTF has finished starting: it answers GET /site/title (checked until it does)."""
        if self.ready:
            return True
        import httpx

        try:
            async with httpx.AsyncClient(timeout=5) as c:
                r = await c.get(self.ready_url + "/site/title")
            self.ready = r.status_code == 200
        except httpx.HTTPError:
            self.ready = False
        return self.ready

    async def step(self) -> list[str]:
        """One check: write what changed on the hub's side; on a pass, also read TX.WTF back and put
        right what differs, and copy a logo whose fetch failed. Returns the settings written, a
        logo's file setting (``site_logo_file_id``) last. Nothing is written before TX.WTF is up."""
        if not await self.wait_ready():
            return []
        want = wanted(self.hub)
        full = self.clock() >= self.next_pass
        if want == self.pushed and not full:
            return []
        try:
            if full:
                have = await self.read()
                diff = {n: v for n, v in want.items() if have[n] != self._shown(n, v)}
                for n in diff:
                    if self.pushed is not None and self.pushed.get(n) == want[n]:
                        log.info('txwtf: %s was "%s", set to the hub\'s', n, have[n])
            else:
                diff = {n: v for n, v in want.items() if self.pushed is None or self.pushed[n] != v}
            if diff:
                await self.write(diff)
            files = [FILE_IDS[n] for n in FILE_IDS
                     if (full or n in diff) and await self.logo(n, want[n], full)]
        except Exception as e:  # noqa: BLE001 - logged, retried on the next pass
            # its first line only: a database error goes on with the statement and its parameters,
            # which differ from one attempt to the next
            text = f"{type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}"
            if text != self.failing:
                log.warning("txwtf: could not set its name, description and logos to the hub's "
                            "(%s); retried every %.0f s", text, self.every)
                self.failing = text
            self.next_pass = self.clock() + self.every
            return []
        if self.failing:
            log.info("txwtf: its name, description and logos are the hub's again")
            self.failing = ""
        self.pushed = want
        if full:
            self.next_pass = self.clock() + self.every
        return sorted(diff) + files

    def start(self, call_later, loop) -> None:
        """Run :meth:`step` every ``check`` seconds on LOOP, the first after ``first`` seconds, once
        TX.WTF (served on the same loop) has started and taken its first requests."""
        def tick():
            loop.create_task(self._tick())

        self._schedule = (call_later, tick)
        call_later(self.first, tick)

    async def _tick(self) -> None:
        try:
            await self.step()
        finally:
            call_later, tick = self._schedule
            call_later(self.check, tick)

    async def close(self) -> None:
        if self._own_media is not None:
            await self._own_media.aclose()
            self._media = self._own_media = None
        if self._engine is not None:
            await self._engine.dispose()
            self._engine = None
