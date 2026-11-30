"""The hub list's entries (P10 §3): one per hub, keyed by its normalised address, with its state
and what registrations and pings said about it, and the pings' history for reliability.

States: ``pending`` (registered, not yet seen by the pinger), ``listed``, ``hidden`` (by an
operator), ``banned`` (its registrations are refused) and ``dropped`` (unreachable for 48 hours;
re-listed by its next successful ping). Only ``listed`` entries are in the list clients load.

The entries, and the last 7 days' pings, are kept in memory, read from the hub's database
(``sublevels.db``, D17) at startup; each change is written back through the database's writer, so
neither a registration nor a ping, nor the list's XML, waits for the database.
"""

from __future__ import annotations

import collections
import re
import time
from typing import Any

STATES = ("pending", "listed", "hidden", "banned", "dropped")
DROP_AFTER = 48 * 3600.0
RELIABILITY_WINDOW = 7 * 86400.0
_ADDR = re.compile(r"(?:(dchub|nmdcs)://)?(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9.-]+)(?::(\d{1,5}))?/?")

FIELDS = ("name", "description", "users", "share", "min_share", "min_slots", "max_hubs",
          "max_users", "software", "owner", "operators", "bots", "country", "encoding", "kp",
          "topic", "errcode", "icon", "logo", "network")


def normalise(address: str) -> str:
    """``host``, ``host:port`` or a ``dchub://`` / ``nmdcs://`` URI as ``scheme://host:port``:
    ``dchub`` without a scheme and 411 without a port, as [DCNF] does; the host in lower case.
    Raises ValueError for anything else."""
    a = address.strip()
    a = a.split("?", 1)[0]  # no ?kp= in the key: the keyprint is a field
    m = _ADDR.fullmatch(a)
    if m is None:
        raise ValueError(f"{address!r} is not a hub address")
    port = int(m.group(3) or 411)
    if not 1 <= port <= 65535:
        raise ValueError(f"{address!r}: bad port")
    return f"{m.group(1) or 'dchub'}://{m.group(2).lower()}:{port}"


class Store:
    def __init__(self, db=None, *, clock=time.time):
        self.db, self.clock = db, clock
        self.entries: dict[str, dict] = {}
        self.pings: dict[str, collections.deque] = {}  # address -> (at, ok), oldest first

    # -- the database --------------------------------------------------------------------------

    @staticmethod
    async def fetch(conn, now: float | None = None) -> dict:
        import sqlalchemy as sa

        from ..db.models import HublistEntry, HublistPing

        since = (time.time() if now is None else now) - RELIABILITY_WINDOW
        e, p = HublistEntry.__table__, HublistPing.__table__
        return {"entries": [dict(r._mapping) for r in await conn.execute(sa.select(e))],
                "pings": [tuple(r) for r in await conn.execute(
                    sa.select(p.c.address, p.c.at, p.c.ok).where(p.c.at >= since)
                    .order_by(p.c.at))]}

    def load(self, snap: dict) -> None:
        self.entries = {r["address"]: r for r in snap["entries"]}
        self.pings = {}
        for address, at, ok in snap["pings"]:
            self.pings.setdefault(address, collections.deque()).append((at, bool(ok)))

    def _save(self, entry: dict) -> None:
        if self.db is None:
            return
        from ..db.models import HublistEntry

        t = HublistEntry.__table__
        row = {c.name: entry.get(c.name) for c in t.columns}

        async def put(conn):
            await conn.execute(t.delete().where(t.c.address == row["address"]))
            await conn.execute(t.insert(), [row])
        self.db.op(put)

    # -- entries -----------------------------------------------------------------------------------

    def get(self, address: str) -> dict | None:
        e = self.entries.get(address)
        return dict(e) if e is not None else None

    def all(self, state: str | None = None) -> list[dict]:
        return [dict(e) for a, e in sorted(self.entries.items())
                if not state or e["state"] == state]

    def register(self, address: str, source: str, fields: dict) -> dict:
        """A hub's push (§1): created ``pending``, or updated; a banned one is left alone."""
        now = self.clock()
        vals = {k: v for k, v in fields.items() if k in FIELDS}
        e = self.entries.get(address)
        if e is None:
            e = {"address": address, "state": "pending", "source": source, "registered_at": now,
                 "updated_at": now, "last_ping_at": None, "last_ok_at": None,
                 "failing_since": None, "fails": 0, "next_ping_at": now, "last_error": None,
                 **{f: None for f in FIELDS}}
            self.entries[address] = e
        else:
            e.update(source=source, updated_at=now)
        e.update(vals)
        self._save(e)
        return dict(e)

    def set_state(self, address: str, state: str) -> dict | None:
        if state not in STATES:
            raise ValueError(f"state {state!r}: one of {', '.join(STATES)}")
        e = self.entries.get(address)
        if e is None:
            return None
        e.update(state=state, updated_at=self.clock())
        self._save(e)
        return dict(e)

    def delete(self, address: str) -> bool:
        found = self.entries.pop(address, None) is not None
        self.pings.pop(address, None)
        if self.db is not None:
            from ..db.models import HublistEntry, HublistPing

            e, p = HublistEntry.__table__, HublistPing.__table__

            async def drop(conn):
                await conn.execute(p.delete().where(p.c.address == address))
                await conn.execute(e.delete().where(e.c.address == address))
            self.db.op(drop)
        return found

    # -- pings -------------------------------------------------------------------------------------

    def due(self, now: float, limit: int) -> list[dict]:
        rows = [e for e in self.entries.values() if e["state"] in ("pending", "listed", "dropped")
                and e["next_ping_at"] is not None and e["next_ping_at"] <= now]
        rows.sort(key=lambda e: e["next_ping_at"])
        return [dict(e) for e in rows[:limit]]

    def record_ping(self, address: str, ok: bool, fields: dict, next_at: float,
                    error: str = "") -> dict | None:
        """One ping's outcome: the fields it read, the next ping, and the state it implies."""
        now = self.clock()
        e = self.entries.get(address)
        if e is None:
            return None
        vals: dict[str, Any] = {k: v for k, v in fields.items() if k in FIELDS}
        vals.update(last_ping_at=now, next_ping_at=next_at, last_error=error or None)
        state = e["state"]
        if ok:
            vals.update(last_ok_at=now, failing_since=None, fails=0)
            if state in ("pending", "dropped"):
                state = "listed"
        else:
            since = e["failing_since"] or now
            vals.update(failing_since=since, fails=(e["fails"] or 0) + 1)
            if state == "listed" and now - since >= DROP_AFTER:
                state = "dropped"
        vals["state"] = state
        e.update(vals)
        q = self.pings.setdefault(address, collections.deque())
        q.append((now, ok))
        while q and q[0][0] < now - RELIABILITY_WINDOW:
            q.popleft()
        self._save(e)
        if self.db is not None:
            from ..db.models import HublistPing

            p = HublistPing.__table__
            self.db.write(p, {"address": address, "at": now, "ok": ok})

            async def prune(conn):
                await conn.execute(p.delete().where(p.c.address == address,
                                                    p.c.at < now - RELIABILITY_WINDOW))
            self.db.op(prune)
        return dict(e)

    def reliability(self, address: str) -> float | None:
        """The share of the last 7 days' pings that succeeded, 0-100; None with no pings."""
        since = self.clock() - RELIABILITY_WINDOW
        got = [ok for at, ok in self.pings.get(address, ()) if at >= since]
        if not got:
            return None
        return 100.0 * sum(1 for ok in got if ok) / len(got)

    def close(self) -> None:
        pass  # the database is the hub's, closed with it
