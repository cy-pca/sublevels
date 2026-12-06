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
does), on TX.WTF's database (``TXWTF_API_DB_URL``). TX.WTF gets no sublevels code (ID-D3). A logo
set from a URL clears TX.WTF's uploaded logo file (``site_logo_file_id``,
``site_logo_small_file_id``), which TX.WTF would otherwise prefer; an empty URL puts back TX.WTF's
own default image. Failures (TX.WTF not installed, its database down) are logged and retried on the
next pass; they never stop the hub. Embedded only: a TX.WTF elsewhere isn't the hub's to change.
"""

from __future__ import annotations

import inspect
import logging
import time

log = logging.getLogger("sublevels")

# TX.WTF setting -> the setter and getter names in txwtf.core
SETTINGS = ("site_title", "site_description", "site_logo", "site_logo_small")
FILE_IDS = {"site_logo": "site_logo_file_id", "site_logo_small": "site_logo_small_file_id"}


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
                 clock=time.monotonic, core=None, db=None):
        self.hub, self.db_url = hub, db_url
        self.check, self.every, self.first, self.clock = check, every, first, clock
        # TX.WTF's loopback base: nothing is written until it answers GET /site/title, so the
        # first write never meets TX.WTF's own startup on its database ("" when there's none)
        self.ready_url, self.ready = ready_url.rstrip("/"), not ready_url
        self.busy_timeout = busy_timeout
        self._core, self._db = core, db  # txwtf.core and txwtf.core.db (tests: stand-ins)
        self._engine = None
        self.pushed: dict[str, str] | None = None  # the hub's values last written
        self.next_pass = 0.0  # when to read TX.WTF back (0: at the next step)
        self.failing = ""  # the last error logged, so a failure is logged once until it clears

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
        """Set each of VALUES ("" for a logo: TX.WTF's own default), and clear an uploaded logo file
        wherever a logo comes from a URL."""
        core, _ = self._modules()
        async with self._session() as session:
            for name, value in values.items():
                if name in FILE_IDS and not value:
                    value = self._default(name)
                await getattr(core, f"set_{name}")(session, value, do_commit=False)
                if name in FILE_IDS:
                    await getattr(core, f"set_{FILE_IDS[name]}")(session, None, do_commit=False)
            await session.commit()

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
        right what differs. Returns the settings written. Nothing is written before TX.WTF is up."""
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
        return sorted(diff)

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
        if self._engine is not None:
            await self._engine.dispose()
            self._engine = None
