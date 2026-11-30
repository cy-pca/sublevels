"""A guest's settings, kept by the hub per client id (an INTERIM: until libcvc keeps a document's
settings across runs, the spec writer's condition 4 of 2026-11-30).

A guest's app keeps nothing between runs but its client id (the relay's registry keeps its last
name, ARISRV_IDENTITY §2.3). So the hub keeps the rest for it: its nick, its description and its
``me.*`` preferences, under ``guest:<client id>`` in D17's ``meta`` table (in memory without a
database), and the app reads them back when it joins (``sublevels.guest_settings``).

The client id comes from the app (``server.whoami``'s ``client_id``), because a call's context
doesn't carry it in pycvc 4.0.11. A client could so read or write another client id's settings;
they are a name and display preferences, nothing that admits anyone to anything, and client ids
are not shown to other users. When libcvc keeps documents' settings, this goes.
"""

from __future__ import annotations

import json
import re

_CLIENT_ID = re.compile(r"[0-9A-Za-z_-]{8,64}")
MAX_PREFS = 32
MAX_VALUE = 256
MAX_FAVORITES = 50  # favorite hubs (STATE favorites.hubs): name, address, description; no password
MAX_CACHED = 4096


def check(settings: dict) -> dict:
    """``{nick, description, prefs: {key: text}}``, bounded; raises ValueError."""
    if not isinstance(settings, dict):
        raise ValueError("settings are a dict")
    out: dict = {}
    for key, most in (("nick", 32), ("description", 128)):
        v = settings.get(key)
        if v is not None:
            v = str(v)
            if len(v) > most or any(ord(c) < 32 for c in v):
                raise ValueError(f"{key}: at most {most} characters, no control characters")
            out[key] = v
    prefs = settings.get("prefs") or {}
    if not isinstance(prefs, dict) or len(prefs) > MAX_PREFS:
        raise ValueError(f"prefs: a dict of at most {MAX_PREFS}")
    clean = {}
    for k, v in prefs.items():
        if not re.fullmatch(r"[A-Za-z0-9_]{1,32}", str(k)) or len(str(v)) > MAX_VALUE:
            raise ValueError(f"prefs.{k}: a key of letters, digits and _, a value of at most "
                             f"{MAX_VALUE} characters")
        clean[str(k)] = str(v)
    if clean:
        out["prefs"] = clean
    favs = settings.get("favorites")
    if favs is not None:
        if not isinstance(favs, list) or len(favs) > MAX_FAVORITES:
            raise ValueError(f"favorites: a list of at most {MAX_FAVORITES}")
        out["favorites"] = []
        for f in favs:
            if not isinstance(f, dict):
                raise ValueError("favorites: each a dict of name, address, description")
            fav = {k: str(f.get(k) or "")[:MAX_VALUE] for k in ("name", "address", "description")}
            if not fav["address"]:
                raise ValueError("favorites: each has an address")
            out["favorites"].append(fav)  # never a password: STATE keeps those with the host
    return out


class GuestSettings:
    def __init__(self, db=None):
        self.db = db
        self.cache: dict[str, dict] = {}

    @staticmethod
    def _key(client_id: str) -> str:
        if not _CLIENT_ID.fullmatch(str(client_id or "")):
            raise ValueError("not a client id")
        return f"guest:{client_id}"

    async def get(self, client_id: str) -> dict:
        key = self._key(client_id)
        if key in self.cache or self.db is None:
            return dict(self.cache.get(key, {}))
        from .db.models import Meta

        return await self._read(key, Meta)

    async def _read(self, key: str, meta) -> dict:
        import sqlalchemy as sa

        t = meta.__table__

        async def go(conn):
            return (await conn.execute(sa.select(t.c.value).where(t.c.key == key))).scalar()
        raw = await self.db.read(go)
        try:
            got = check(json.loads(raw)) if raw else {}
        except (ValueError, TypeError):
            got = {}
        self._cache(key, got)
        return dict(got)

    def put(self, client_id: str, settings: dict) -> dict:
        """Merge ``settings`` into what is kept for ``client_id`` (as read by :meth:`get`, which
        the app does when it joins); returns the whole."""
        key = self._key(client_id)
        new = check(settings)
        old = self.cache.get(key, {})
        merged = {**old, **{k: v for k, v in new.items() if k != "prefs"}}
        if "prefs" in new or "prefs" in old:
            merged["prefs"] = {**old.get("prefs", {}), **new.get("prefs", {})}
            if len(merged["prefs"]) > MAX_PREFS:
                raise ValueError(f"prefs: at most {MAX_PREFS}")
        self._cache(key, merged)
        if self.db is not None:
            from .db.models import Meta

            t = Meta.__table__
            row = {"key": key, "value": json.dumps(merged, separators=(",", ":"))}

            async def write(conn):
                await conn.execute(t.delete().where(t.c.key == key))
                await conn.execute(t.insert(), [row])
            self.db.op(write)
        return dict(merged)

    def _cache(self, key: str, value: dict) -> None:
        self.cache[key] = value
        while len(self.cache) > MAX_CACHED:
            self.cache.pop(next(iter(self.cache)))
