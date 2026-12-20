"""Calls through the hub's relay (docs/CALLS.md §9, C4): the relay is the embedded TX.WTF's call
relay.

TX.WTF rings, mints each member's call token and publishes the keys that sign them; the relay
admits a link that brings a token signed by one of those keys, for its audience and issuer, into
the call's own room (``call-<id>``; libcvc ARIADNE_CALLS.md §4). ``bin/sublevels`` gives arisrvx
the three flags that takes, ``--call-keys FILE --call-issuer ISSUER --call-audience URL``, and
tells the program what it gave (``SUBLEVELS_CALL_KEYS_FILE``, ``SUBLEVELS_CALLS_ISSUER``,
``SUBLEVELS_CALLS_URL``; ``SUBLEVELS_CALLS=off`` and ``SUBLEVELS_CALLS_OFF`` when it gave none,
and why). :class:`HubCalls` then, once the embedded TX.WTF has started:

- writes FILE: TX.WTF's call key set (``call_tokens.call_keys_jwks``), with TX.WTF's own
  ``write_jwks_file``, which replaces it in one step, and sends the relay SIGHUP, which reads it
  again at once (it would within 10 s). It reads the set again every ``every`` seconds and writes
  it when it changed, so a rotation (``txwtf rotate-call-key``) reaches the relay with no
  restart. A rotated key is published an hour before it signs. arisrvx takes SIGHUP on a thread
  of its own only when it was given ``--call-keys`` (it is fatal otherwise), so the hub sends it
  only when its own command line has that flag for FILE (``/proc/self/cmdline``); elsewhere the
  relay's own 10 s re-read takes the file.
- then sets TX.WTF's ``calls.relay_url`` to URL, so TX.WTF offers no call before the relay holds
  the keys that sign it: the relay's public WebSocket URL (on thistledown
  ``wss://<host>/relay-ws``). It is the token's audience and where clients open the link, so the
  two can't differ. Without it TX.WTF's calls are off.
- checks ISSUER is TX.WTF's own (OIDC discovery's, ``oidc.oidc_issuer``: ``https://`` and its
  ``federation.local_domain`` setting, else ``TXWTF_LOCAL_DOMAIN``). The relay refuses every token
  of another issuer, so a hub whose issuer isn't the one it gave the relay turns calls off (no
  ``relay_url``) and says how to fix it, rather than ring calls no one can join.
- with ``--no-guests`` (``SUBLEVELS_ALLOW_GUESTS=0``), sets ``calls.allow_anonymous`` off: a hub
  that admits no guests rings none, and lets none ring anyone. Otherwise the hub leaves it as
  TX.WTF's admin set it.

With calls off (``--no-calls``, TX.WTF elsewhere or off, no data directory for FILE, or no URL),
the hub clears ``calls.relay_url``, so TX.WTF's calls are off too: the relay was given no call
flags and admits no call link.

It writes as txwtf_site.py does: in process, through TX.WTF's own functions (``txwtf.core``'s
settings, ``call_tokens``), as its system principal, on TX.WTF's database. Failures are logged and
retried on the next pass; they never stop the hub. Embedded only: TX.WTF elsewhere has its own
relay to name.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import time
from dataclasses import dataclass

log = logging.getLogger("sublevels")

EVERY = 30.0  # seconds between reads of TX.WTF's call key set


@dataclass
class CallsPlan:
    on: bool
    url: str = ""  # the relay's public WebSocket URL: calls.relay_url, and the tokens' audience
    issuer: str = ""  # the issuer the relay was given (--call-issuer)
    keys_file: str = ""  # the key set the relay reads (--call-keys)
    no_guests: bool = False  # --no-guests: calls.allow_anonymous off
    why: str = ""  # why calls are off

    def as_tree(self) -> dict:
        return {"on": self.on, "url": self.url, "why": self.why}


def plan(env=None, txwtf_mode: str = "embedded") -> CallsPlan:
    """What bin/sublevels gave the relay, from the environment it set (see the module)."""
    env = os.environ if env is None else env
    no_guests = (env.get("SUBLEVELS_ALLOW_GUESTS", "1").strip().lower()
                 in ("0", "false", "no", "off"))
    asked = env.get("SUBLEVELS_CALLS", "on").strip().lower()
    if asked in ("0", "false", "no", "off"):
        return CallsPlan(False, no_guests=no_guests,
                         why=env.get("SUBLEVELS_CALLS_OFF", "").strip() or "--no-calls")
    if txwtf_mode != "embedded":
        return CallsPlan(False, no_guests=no_guests,
                         why="calls need the hub's own TX.WTF (--txwtf embedded)")
    url = env.get("SUBLEVELS_CALLS_URL", "").strip()
    issuer = env.get("SUBLEVELS_CALLS_ISSUER", "").strip()
    keys = env.get("SUBLEVELS_CALL_KEYS_FILE", "").strip()
    if not (url and issuer and keys):
        return CallsPlan(False, no_guests=no_guests,
                         why="the relay has no call keys (run the hub with bin/sublevels, which "
                             "gives arisrvx --call-keys, --call-issuer and --call-audience)")
    return CallsPlan(True, url, issuer, keys, no_guests)


def relay_takes_hup(keys_file: str, cmdline: str = "/proc/self/cmdline") -> bool:
    """Whether this process is a relay given ``--call-keys KEYS_FILE``: arisrvx then takes SIGHUP
    on a thread of its own, to read the file again. Without the flag SIGHUP would end it, so
    anything else (no /proc, another program, other flags) is False."""
    try:
        with open(cmdline, "rb") as f:
            argv = f.read().split(b"\0")
    except OSError:
        return False
    want = os.fsencode(keys_file)
    return any(a == b"--call-keys" and i + 1 < len(argv) and argv[i + 1] == want
               for i, a in enumerate(argv))


class HubCalls:
    """The embedded TX.WTF's calls, set to the hub's relay, and its key set kept in FILE."""

    def __init__(self, plan: CallsPlan, db_url: str, *, ready_url: str = "", every: float = EVERY,
                 first: float = 2.0, busy_timeout: float = 30.0, clock=time.monotonic,
                 core=None, db=None, tokens=None, oidc=None):
        self.plan, self.db_url = plan, db_url
        self.every, self.first, self.clock = every, first, clock
        # TX.WTF's loopback base: nothing is written until it answers, so the first write never
        # meets TX.WTF's own start on its database ("" when there's none to wait for)
        self.ready_url, self.ready = ready_url.rstrip("/"), not ready_url
        self.busy_timeout = busy_timeout
        self._core, self._db, self._tokens, self._oidc = core, db, tokens, oidc  # tests: stand-ins
        self._engine = None
        self.set_up = False  # the settings written (or calls found off and cleared)
        self.hup = None  # whether this process's relay takes SIGHUP for FILE (relay_takes_hup)
        self.written = None  # the key set last written to FILE
        self.failing = ""  # the last error logged, so a failure is logged once until it clears

    # -- TX.WTF ------------------------------------------------------------------------------------

    def _modules(self):
        if self._core is None:
            import txwtf.core as core
            import txwtf.core.call_tokens as tokens
            import txwtf.core.db as db
            import txwtf.core.oidc as oidc

            self._core, self._db, self._tokens, self._oidc = core, db, tokens, oidc
        return self._core, self._db, self._tokens, self._oidc

    def _session(self):
        core, db, _, _ = self._modules()
        if self._engine is None:
            if self.db_url.startswith("sqlite"):  # as txwtf_site.SiteSync's: wait, never WAL it
                from sqlalchemy.ext.asyncio import create_async_engine

                self._engine = create_async_engine(self.db_url,
                                                   connect_args={"timeout": self.busy_timeout})
            else:
                self._engine = db.get_engine(self.db_url)
        return db.get_session(self._engine, user_id=db.SYSTEM_USER_ID)

    async def _get(self, session, key: str) -> str:
        core, _, _, _ = self._modules()
        try:
            v = await core.get_setting(session, "calls", key, check_ownership=False)
        except Exception:  # noqa: BLE001 - TX.WTF raises for a setting never set
            return ""
        return "" if v is None else str(v)

    async def wait_ready(self) -> bool:
        """Whether TX.WTF has finished starting: it answers GET /calls/config."""
        if self.ready:
            return True
        import httpx

        try:
            async with httpx.AsyncClient(timeout=5) as c:
                r = await c.get(self.ready_url + "/calls/config")
            self.ready = r.status_code == 200
        except httpx.HTTPError:
            self.ready = False
        return self.ready

    # -- the passes --------------------------------------------------------------------------------

    async def setup(self) -> list[str]:
        """Once: TX.WTF's issuer checked, its key set written for the relay, then its calls set to
        the hub's relay; or, with calls off, its relay_url cleared. Returns the settings
        written."""
        core, _, _, oidc = self._modules()
        written = []
        async with self._session() as session:
            relay_url = await self._get(session, "relay_url")
            issuer = str(await oidc.oidc_issuer(session)) if self.plan.on else ""
        if self.plan.on and issuer != self.plan.issuer:
            self.plan.on = False
            self.plan.why = (f"TX.WTF's issuer is {issuer}, but the relay was given "
                             f"{self.plan.issuer}, so it would refuse every call token")
            log.error("calls: off: %s. Set TXWTF_LOCAL_DOMAIN to TX.WTF's domain, or run with "
                      "--calls-issuer %s", self.plan.why, issuer)
        if self.plan.on:
            await self.refresh()  # the relay holds the keys before TX.WTF offers a call
        async with self._session() as session:
            if self.plan.on:
                if relay_url != self.plan.url:
                    await core.set_setting(session, "calls", "relay_url", self.plan.url,
                                           do_commit=False)
                    written.append("calls.relay_url")
                if self.plan.no_guests and await self._get(session, "allow_anonymous") != "0":
                    await core.set_setting(session, "calls", "allow_anonymous", "0",
                                           do_commit=False)
                    written.append("calls.allow_anonymous")
            elif relay_url:
                await core.set_setting(session, "calls", "relay_url", "", do_commit=False)
                written.append("calls.relay_url")
            await session.commit()
        if self.plan.on:
            log.info("calls: on, at %s: TX.WTF's calls.relay_url%s; the relay admits its call "
                     "tokens (issuer %s, keys %s)", self.plan.url,
                     ", and calls.allow_anonymous off (--no-guests)" if self.plan.no_guests else "",
                     self.plan.issuer, self.plan.keys_file)
        else:
            log.info("calls: off (%s)%s", self.plan.why,
                     f"; TX.WTF's calls.relay_url cleared (was {relay_url})" if relay_url else "")
        self.set_up = True
        return written

    async def refresh(self) -> bool:
        """TX.WTF's call key set into FILE when it changed. Returns whether it wrote."""
        if not self.plan.on:
            return False
        _, _, tokens, _ = self._modules()
        async with self._session() as session:
            jwks = await tokens.call_keys_jwks(session)
        if jwks == self.written:
            return False
        tokens.write_jwks_file(jwks, self.plan.keys_file)
        self.tell_relay()
        kids = [k.get("kid", "") for k in jwks.get("keys", [])]
        if self.written is None:
            log.info("calls: %d call key(s) in %s for the relay", len(kids), self.plan.keys_file)
        else:
            log.info("calls: TX.WTF's call keys changed (now %s): %s written for the relay",
                     ", ".join(kids) or "none", self.plan.keys_file)
        self.written = json.loads(json.dumps(jwks))
        return True

    def tell_relay(self) -> bool:
        """SIGHUP to this process's relay, which reads FILE again at once, where it takes it."""
        if self.hup is None:
            self.hup = relay_takes_hup(self.plan.keys_file)
        if self.hup:
            os.kill(os.getpid(), signal.SIGHUP)
        return self.hup

    async def step(self) -> None:
        if not await self.wait_ready():
            return
        try:
            if not self.set_up:
                await self.setup()
            else:
                await self.refresh()
        except Exception as e:  # noqa: BLE001 - logged, retried on the next pass
            text = f"{type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}"
            if text != self.failing:
                log.warning("calls: could not set TX.WTF's calls to the hub's relay or write its "
                            "call keys (%s); retried every %.0f s", text, self.every)
                self.failing = text
            return
        if self.failing:
            log.info("calls: TX.WTF's calls and keys are the relay's again")
            self.failing = ""

    def start(self, call_later, loop) -> None:
        """Run :meth:`step` on LOOP: the first after ``first`` seconds (then every ``first`` until
        TX.WTF answers), then every ``every`` seconds."""
        def tick():
            loop.create_task(self._tick())

        self._schedule = (call_later, tick)
        call_later(self.first, tick)

    async def _tick(self) -> None:
        try:
            await self.step()
        finally:
            call_later, tick = self._schedule
            call_later(self.every if self.set_up else self.first, tick)

    async def close(self) -> None:
        if self._engine is not None:
            await self._engine.dispose()
            self._engine = None
