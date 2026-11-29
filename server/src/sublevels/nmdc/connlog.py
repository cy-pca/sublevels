"""The connection log (roadmap D13): one row per connection, kept across restarts.

Each row has the times in and out, nick, account, client id, address and port, country, region
and city, client and version, protocol and TLS, bytes each way, whether it was a hub-list pinger,
and why it closed. Rows are written when a connection ends; live connections are the hub's own
(``Hub.sessions``), and the admin API shows both. The same database keeps the operator log (P6 §7)
and the analytics samples (D14).

The rows go to the hub's database (``sublevels.db``, D17), through its writer: the hub's loop
only queues them, and the writer stores them in batches, so a slow database never delays the
hub. Reading them (the admin API) is ``await``ed on the database's own loop. Once the registry's
record (ARISRV_IDENTITY §2.2) is available, this log stays: the registry keeps records for one run
only.
"""

from __future__ import annotations

import logging
from typing import Any

from ..db.models import AnalyticsSample, Connection, OperatorAction

log = logging.getLogger("sublevels.connlog")

COLUMNS = ("hub", "opened_at", "closed_at", "nick", "account", "client_id", "address", "port",
           "country", "region", "city", "client", "version", "protocol", "tls", "bytes_in",
           "bytes_out", "pinger", "close_reason")
ACTION_COLUMNS = ("at", "hub", "action", "actor", "target", "reason", "duration", "extra")


class ConnLog:
    def __init__(self, db):
        import sqlalchemy as sa

        self.sa, self.db = sa, db
        self.table = Connection.__table__
        self.actions = OperatorAction.__table__
        self.samples = AnalyticsSample.__table__

    @property
    def written(self) -> int:
        return self.db.written

    # -- writes (from the hub's loop: never block) ------------------------------------------------

    def record(self, row: dict) -> None:
        """Queue one ended connection's row."""
        self.db.write(self.table, {c: row.get(c) for c in COLUMNS})

    def record_samples(self, hub: str, res: str, t: float, values: dict) -> None:
        """Queue one analytics sample (D14)."""
        for m, v in values.items():
            self.db.write(self.samples, {"hub": hub, "res": res, "t": t, "metric": m,
                                         "value": float(v)})

    def prune_samples(self, now: float) -> None:
        """Queue the removal of samples older than their resolution keeps (analytics.RETENTION)."""
        from .analytics import RETENTION

        t = self.samples

        async def prune(conn):
            for res, keep in RETENTION.items():
                if keep is not None:
                    await conn.execute(t.delete().where(t.c.res == res, t.c.t < now - keep))
        self.db.op(prune)

    def record_action(self, entry: dict) -> None:
        """Queue one operator-log entry."""
        self.db.write(self.actions, {k: entry.get(k) for k in ACTION_COLUMNS})

    def flush(self, timeout: float = 30.0) -> None:
        """Wait until what is queued is written (at shutdown, and in tests)."""
        self.db.flush_sync(timeout)

    # -- reads (awaited, on the database's loop) --------------------------------------------------

    async def query_samples(self, hub: str, res: str, metric: str, since: float,
                            until: float) -> list[tuple[float, float]]:
        sa, t = self.sa, self.samples
        q = (sa.select(t.c.t, t.c.value).where(t.c.hub == hub, t.c.res == res,
                                               t.c.metric == metric, t.c.t >= since,
                                               t.c.t <= until).order_by(t.c.t))

        async def go(conn):
            return [(r[0], r[1]) for r in await conn.execute(q)]
        return await self.db.read(go)

    async def query_actions(self, *, actor: str = "", target: str = "", action: str = "",
                            limit: int = 100) -> list[dict[str, Any]]:
        sa, t = self.sa, self.actions
        q = sa.select(t).order_by(t.c.at.desc(), t.c.id.desc()).limit(max(1, min(limit, 1000)))
        for col, v in (("actor", actor), ("target", target), ("action", action)):
            if v:
                q = q.where(t.c[col] == v)
        return await self.db.read(lambda conn: _rows(conn, q))

    def _query(self, *, nick: str = "", address: str = "", client_id: str = "",
               country: str = "", limit: int = 100, offset: int = 0):
        sa, t = self.sa, self.table
        q = (sa.select(t).order_by(t.c.opened_at.desc(), t.c.id.desc())
             .limit(max(1, min(limit, 1000))).offset(max(0, offset)))
        if nick:
            q = q.where(sa.func.lower(t.c.nick) == nick.lower())
        if address:
            q = q.where(t.c.address == address)
        if client_id:
            q = q.where(t.c.client_id == client_id)
        if country:
            q = q.where(t.c.country == country.upper())
        return q

    async def query(self, **filters) -> list[dict[str, Any]]:
        """The newest rows first, filtered by any of nick (ignoring case), address, client id and
        country; ``offset`` skips that many (a page)."""
        q = self._query(**filters)
        return await self.db.read(lambda conn: _rows(conn, q))

    def query_sync(self, **filters) -> list[dict[str, Any]]:
        """:meth:`query`, waited for: at startup (the hub's recent rows) and in tests only."""
        q = self._query(**filters)
        return self.db.read_sync(lambda conn: _rows(conn, q))


async def _rows(conn, q) -> list[dict]:
    return [dict(r._mapping) for r in await conn.execute(q)]
