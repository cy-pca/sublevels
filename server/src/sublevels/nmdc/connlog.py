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

import ipaddress
import logging
from typing import Any

from ..db.models import AnalyticsSample, Connection, OperatorAction

log = logging.getLogger("sublevels.connlog")

COLUMNS = ("hub", "opened_at", "closed_at", "nick", "account", "client_id", "address", "port",
           "country", "region", "city", "asn", "asn_org", "client", "version", "protocol", "tls",
           "bytes_in", "bytes_out", "pinger", "close_reason", "online_at", "refusal")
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

    async def query_samples_many(self, hub: str, res: str, metrics: list[str], since: float,
                                 until: float) -> dict[str, list[tuple[float, float]]]:
        """:meth:`query_samples` for several metrics in one read."""
        sa, t = self.sa, self.samples
        q = (sa.select(t.c.metric, t.c.t, t.c.value)
             .where(t.c.hub == hub, t.c.res == res, t.c.metric.in_(metrics), t.c.t >= since,
                    t.c.t <= until).order_by(t.c.t))

        async def go(conn):
            out: dict[str, list] = {}
            for r in await conn.execute(q):
                out.setdefault(r[0], []).append((r[1], r[2]))
            return out
        return await self.db.read(go)

    async def window_rows(self, since: float, until: float) -> list[dict[str, Any]]:
        """The connections open at any time between ``since`` and ``until``, pingers left out,
        newest first, at most logstats.MAX_ROWS: what logstats.summarise reads (P11 §6.3)."""
        from .logstats import MAX_ROWS

        sa, t = self.sa, self.table
        q = (sa.select(t.c.opened_at, t.c.online_at, t.c.closed_at, t.c.country, t.c.client,
                       t.c.version, t.c.refusal)
             .where(t.c.opened_at <= until, sa.or_(t.c.closed_at.is_(None), t.c.closed_at >= since),
                    self._not_pinger())
             .order_by(t.c.opened_at.desc()).limit(MAX_ROWS))
        return await self.db.read(lambda conn: _rows(conn, q))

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

    # -- people: who has connected, online or not (D13; IDENTITY.md 3.8) -----------------------------
    #
    # A person is an account, once it logged in (account:<name>), or a client id that never did
    # (id:<client id>: a guest's id is its client hash). An account is used from several machines,
    # each with its own client id; a client id may log in to several accounts. Hub-list pingers
    # are left out.

    def _person_key(self):
        sa, t = self.sa, self.table
        logged = sa.and_(t.c.account.is_not(None), t.c.account != "")
        return sa.case((logged, sa.literal("account:", sa.String) + t.c.account),
                       else_=sa.literal("id:", sa.String) + sa.func.coalesce(t.c.client_id, ""))

    def _not_pinger(self):
        t = self.table
        return self.sa.or_(t.c.pinger.is_(None), t.c.pinger == self.sa.false())

    async def people(self, text: str = "", limit: int = 50) -> list[dict[str, Any]]:
        """People seen, newest first: each one's logins, first and last seen, how many client ids
        and addresses, and its last connection's nick, address, place and client. ``text``
        matches a nick, account, client id or address (any part, ignoring case)."""
        sa, t = self.sa, self.table
        key = self._person_key().label("key")
        # Someone: an account, or a client id. A guest's relay connection that never linked has
        # neither (pycvc 4.0.11 gives the hook no client id), so it is no one's (IDENTITY.md §3.8).
        where = [self._not_pinger(), sa.or_(sa.and_(t.c.account.is_not(None), t.c.account != ""),
                                            t.c.client_id.is_not(None))]
        if text:
            like = f"%{text.lower()}%"
            where.append(sa.or_(*(sa.func.lower(sa.func.coalesce(c, "")).like(like)
                                  for c in (t.c.nick, t.c.account, t.c.client_id, t.c.address))))
        agg = (sa.select(key, sa.func.count().label("logins"),
                         sa.func.min(t.c.opened_at).label("first_seen"),
                         sa.func.max(t.c.opened_at).label("last_seen"),
                         sa.func.count(sa.distinct(t.c.client_id)).label("client_ids"),
                         sa.func.count(sa.distinct(t.c.address)).label("addresses"))
               .where(*where).group_by(key)
               .order_by(sa.desc("last_seen"), sa.func.max(t.c.id).desc())
               .limit(max(1, min(limit, 500))).subquery())
        last = (sa.select(agg, t.c.nick, t.c.account, t.c.client_id, t.c.address, t.c.country,
                          t.c.region, t.c.city, t.c.client, t.c.version)
                .join_from(agg, t, sa.and_(self._person_key() == agg.c.key,
                                           t.c.opened_at == agg.c.last_seen))
                .order_by(agg.c.last_seen.desc(), t.c.id.desc()))

        async def go(conn):
            seen, out = set(), []
            for r in await conn.execute(last):
                if r.key in seen:  # two connections at the same instant: the later row
                    continue
                seen.add(r.key)
                out.append(dict(r._mapping))
            return out
        return await self.db.read(go)

    async def person(self, key: str, limit: int = 100, offset: int = 0) -> dict[str, Any]:
        """One person's (``account:<name>``, ``id:<client id>``, ``ip:<address>`` or
        ``nick:<nick>``) connections, newest first and paged, and their machines (client ids),
        addresses and nicks, each with first and last seen and its logins."""
        sa, t = self.sa, self.table
        kind, _, value = key.partition(":")
        col = {"account": t.c.account, "id": t.c.client_id, "ip": t.c.address}.get(kind)
        if kind == "net":  # an address range (P11 §6.4): the addresses the log has in it
            try:
                net = ipaddress.ip_network(value, strict=False)
            except ValueError:
                raise ValueError(f"{value!r} is not a network (a.b.c.d/n)") from None

            async def addresses(conn):
                return [r[0] for r in await conn.execute(
                    sa.select(t.c.address).where(t.c.address.is_not(None)).distinct())]
            inside = [a for a in await self.db.read(addresses) if _in(a, net)][:1000]
            cond = t.c.address.in_(inside) if inside else sa.false()
        elif kind == "nick":
            cond = sa.func.lower(t.c.nick) == value.lower()
        elif col is not None:
            cond = sa.func.lower(col) == value.lower() if kind == "account" else col == value
        else:
            raise ValueError(f"{key!r}: account:<name>, id:<client id>, ip:<address>, "
                             "net:<cidr> or nick:<nick>")
        where = [cond, self._not_pinger()]
        history = (sa.select(t).where(*where).order_by(t.c.opened_at.desc(), t.c.id.desc())
                   .limit(max(1, min(limit, 1000))).offset(max(0, offset)))

        def grouped(col_):
            return (sa.select(col_.label("value"), sa.func.count().label("logins"),
                              sa.func.min(t.c.opened_at).label("first_seen"),
                              sa.func.max(t.c.opened_at).label("last_seen"),
                              sa.func.max(t.c.country).label("country"),
                              sa.func.max(t.c.client).label("client"))
                    .where(*where, col_.is_not(None)).group_by(col_)
                    .order_by(sa.desc("last_seen"), sa.func.max(t.c.id).desc()).limit(200))

        async def go(conn):
            total = (await conn.execute(sa.select(sa.func.count()).select_from(t)
                                        .where(*where))).scalar()
            return {"key": key, "total": total,
                    "history": [dict(r._mapping) for r in await conn.execute(history)],
                    "machines": [dict(r._mapping) for r in await conn.execute(grouped(t.c.client_id))],
                    "addresses": [dict(r._mapping) for r in await conn.execute(grouped(t.c.address))],
                    "nicks": [dict(r._mapping) for r in await conn.execute(grouped(t.c.nick))],
                    "accounts": [dict(r._mapping) for r in await conn.execute(grouped(t.c.account))
                                 if r.value]}
        return await self.db.read(go)

    async def accounts_seen(self) -> dict[str, dict[str, Any]]:
        """Per account (case-folded): logins, client ids (its machines), first and last login, and
        its last connection's address, country and client (P11 §4, §6.4)."""
        sa, t = self.sa, self.table
        acct = sa.func.lower(t.c.account).label("acct")
        agg = (sa.select(acct, sa.func.count().label("logins"),
                         sa.func.count(sa.distinct(t.c.client_id)).label("client_ids"),
                         sa.func.min(t.c.opened_at).label("first_seen"),
                         sa.func.max(t.c.opened_at).label("last_seen"))
               .where(t.c.account.is_not(None), t.c.account != "", self._not_pinger())
               .group_by(acct).subquery())
        last = (sa.select(agg, t.c.address, t.c.country, t.c.city, t.c.client, t.c.version)
                .join_from(agg, t, sa.and_(sa.func.lower(t.c.account) == agg.c.acct,
                                           t.c.opened_at == agg.c.last_seen)))

        async def go(conn):
            return {r.acct: dict(r._mapping) for r in await conn.execute(last)}
        return await self.db.read(go)

    async def geo(self, since: float, until: float, top: int = 25) -> dict[str, Any]:
        """Where connections came from between ``since`` and ``until``: by country, region, city and
        ASN (the rows that have one), each with its logins, its people (distinct accounts and guests) and its bytes."""
        sa, t = self.sa, self.table
        where = [t.c.opened_at >= since, t.c.opened_at <= until, self._not_pinger()]
        people = sa.func.count(sa.distinct(self._person_key()))

        def by(*cols):
            return (sa.select(*cols, sa.func.count().label("logins"), people.label("people"),
                              sa.func.count(sa.distinct(t.c.client_id)).label("client_ids"),
                              sa.func.sum(sa.func.coalesce(t.c.bytes_in, 0)
                                          + sa.func.coalesce(t.c.bytes_out, 0)).label("bytes"))
                    .where(*where).group_by(*cols).order_by(sa.desc("logins"))
                    .limit(max(1, min(top, 500))))

        async def go(conn):
            totals = (await conn.execute(sa.select(
                sa.func.count(), people, sa.func.count(sa.distinct(t.c.client_id))).where(*where))).one()
            return {"since": since, "until": until, "logins": totals[0], "people": totals[1],
                    "client_ids": totals[2],
                    "countries": [dict(r._mapping) for r in await conn.execute(by(t.c.country))],
                    "regions": [dict(r._mapping) for r in await conn.execute(
                        by(t.c.country, t.c.region))],
                    "cities": [dict(r._mapping) for r in await conn.execute(
                        by(t.c.country, t.c.region, t.c.city))],
                    "asns": [dict(r._mapping) for r in await conn.execute(
                        by(t.c.asn, t.c.asn_org).where(t.c.asn.is_not(None)))]}
        return await self.db.read(go)

    def query_sync(self, **filters) -> list[dict[str, Any]]:
        """:meth:`query`, waited for: at startup (the hub's recent rows) and in tests only."""
        q = self._query(**filters)
        return self.db.read_sync(lambda conn: _rows(conn, q))


async def _rows(conn, q) -> list[dict]:
    return [dict(r._mapping) for r in await conn.execute(q)]


def _in(address: str, net) -> bool:
    try:
        return ipaddress.ip_address(address) in net
    except ValueError:
        return False
