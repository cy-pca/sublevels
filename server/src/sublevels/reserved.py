"""TX.WTF's usernames as registered nicks (P2 §3, spec #91; Joe, 2026-11-30: "We should reject
users that try to change their name to a registered user").

Every username on the hub's TX.WTF is a nick no guest may take, on NMDC or in the app, compared
after Unicode NFKC and case folding (so ``TFX`` and a full-width ``ｔｆｘ`` are ``tfx``). The hub
checks it at ``$ValidateNick`` and at every rename, against a cached list, never a query on the hub's
path (D17):

- the list is read from TX.WTF's database (its ``user`` table) on an async engine, at start, at
  least every ``EVERY`` seconds, and soon after the embedded TX.WTF creates or renames an account
  (:func:`install_refresh_hook`, on its ``/user`` routes);
- a failed read keeps the last list; with no list at all, nothing is refused, and the hub says so
  in its log.

A guest who took a nick before its account existed keeps it until they leave: the check is at login
and rename, never of who is online. An op can kick them (P6).
"""

from __future__ import annotations

import asyncio
import logging
import time
import unicodedata
from typing import Awaitable, Callable, Iterable

log = logging.getLogger("sublevels.reserved")

EVERY = 300.0  # seconds between reads of the list
SOON = 2.0  # seconds after an account change before the list is read again


def fold(name: str) -> str:
    """A name as names are compared: NFKC, case-folded, NFKC again."""
    return unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", name).casefold())


# P2 §3 (D19): `@` names a federated server's account here (TX.WTF's shadow accounts,
# `<user>@<home domain>`), so no one else may take such a nick.
AT_REFUSAL = "Nicks with @ are for accounts from federated servers. Choose another nick."


def federated_shape(nick: str) -> bool:
    """Whether NICK has the shape of a federated server's account (it contains `@`)."""
    return "@" in nick


def refusal(nick: str) -> str:
    return (f"The nick {nick} belongs to a registered account. Choose another nick, or sign in on "
            "the sublevels app.")


class ReservedNames:
    def __init__(self, load: Callable[[], Awaitable[Iterable[str]]] | None, *,
                 clock=time.monotonic, every: float = EVERY):
        """``load()``: TX.WTF's usernames (:func:`txwtf_loader`), or None when the hub has no way to
        read them (an external TX.WTF without its database URL)."""
        self.load = load
        self.clock = clock
        self.every = every
        self.names: set[str] | None = None
        # each folded name's account username as TX.WTF spells it, where only one account folds to
        # it (TX.WTF matches usernames exactly; the hub folds nicks)
        self.spellings: dict[str, str] = {}
        self.read_at = 0.0
        self.error = ""
        self._soon: asyncio.TimerHandle | None = None
        self._warned = False

    @property
    def known(self) -> bool:
        return self.names is not None

    def holds(self, nick: str) -> bool:
        """Whether ``nick`` is an account's. With no list yet, False (logins go ahead)."""
        if self.names is None:
            if not self._warned:
                self._warned = True
                log.warning("reserved nicks: no list of TX.WTF's usernames%s, so no nick is "
                            "refused as an account's", f" ({self.error})" if self.error else "")
            return False
        return fold(nick) in self.names

    def spelling(self, nick: str) -> str:
        """``nick`` as its account spells it (``TFX`` for ``tfx``), else ``nick`` as typed."""
        return self.spellings.get(fold(nick), nick)

    async def refresh(self) -> bool:
        if self.load is None:
            return False
        try:
            names = [n for n in await self.load() if n]
            got = {fold(n) for n in names}
        except Exception as e:  # TX.WTF's database is away: keep what we had
            self.error = f"{type(e).__name__}: {e}"
            log.warning("reserved nicks: reading TX.WTF's usernames failed (%s); keeping the "
                        "last list (%s names)", self.error,
                        "no" if self.names is None else len(self.names))
            return False
        changed = got != self.names
        spellings: dict[str, str | None] = {}
        for n in names:
            spellings[fold(n)] = n if fold(n) not in spellings else None  # two: none is chosen
        self.spellings = {k: v for k, v in spellings.items() if v is not None}
        self.names, self.read_at, self.error, self._warned = got, self.clock(), "", False
        if changed:
            log.info("reserved nicks: %d TX.WTF usernames", len(got))
        return True

    def soon(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        """Read the list again shortly (an account was created or renamed)."""
        try:
            loop = loop or asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._soon is None or self._soon.cancelled():
            def go():
                self._soon = None
                loop.create_task(self.refresh())
            self._soon = loop.call_later(SOON, go)

    async def run(self) -> None:
        """Read the list now and every ``every`` seconds, for as long as the hub runs."""
        while True:
            await self.refresh()
            await asyncio.sleep(self.every)

    def stats(self) -> dict:
        return {"known": self.known, "names": len(self.names or ()), "error": self.error or None}


def txwtf_loader(db_url: str) -> Callable[[], Awaitable[list[str]]]:
    """Read TX.WTF's usernames from its database at ``db_url`` (an async SQLAlchemy URL, as the
    embedded TX.WTF's TXWTF_API_DB_URL is), on an engine of its own."""
    import sqlalchemy as sa
    from sqlalchemy.ext.asyncio import create_async_engine

    engine = create_async_engine(db_url, pool_size=1, max_overflow=0) \
        if not db_url.startswith("sqlite") else create_async_engine(db_url)
    users = sa.table("user", sa.column("username"))

    async def load() -> list[str]:
        async with engine.connect() as conn:
            return [r[0] for r in await conn.execute(sa.select(users.c.username))]
    return load


def install_refresh_hook(app, reserved: ReservedNames) -> None:
    """On the embedded TX.WTF's app: a change to an account reads the list again soon. That is a
    write to its ``/user`` routes that succeeds (a registration, a rename, and ``POST
    /user/login/oidc``, which can create a federated server's shadow account), or a federated
    sign-in completing at ``GET /federation/auth/callback`` (TX.WTF 0.6.0's route; it answers with
    a redirect), which creates one (P2 §3, D19)."""
    @app.middleware("http")
    async def reserved_names_refresh(request, call_next):
        response = await call_next(request)
        path = request.url.path
        if ((request.method in ("POST", "PUT", "PATCH") and path.startswith("/user")
             and response.status_code < 300)
                or (request.method == "GET" and path == "/federation/auth/callback"
                    and response.status_code < 400)):
            reserved.soon()
        return response
