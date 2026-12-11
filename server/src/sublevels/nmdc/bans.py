"""Bans (P6 §4): who may not connect, until when, and why.

A ban's target is ``nick:<nick>``, ``id:<client id>``, ``ip:<address>``, ``net:<cidr>`` or
``account:<name>`` (P6 §3). An ``ip:`` ban on an IPv6 address covers its /64, since one host can use
any address in it (``limits.client_group``); on an IPv4 address it is that address alone. The same
holds for the addresses an ``id:`` or ``nick:`` ban records. A ``nick:`` ban made while the user is
online also records its client id, so it holds at connect too. Bans have a start, an end or none
(permanent), a reason and who made it. With a database (``sublevels.db``, D17) they survive restarts: the hub reads them at
startup, checks them in memory, and writes each change back through the database's writer, so a
check never waits for the database. An expired ban stops applying and stays, marked ``expired`` in
listings, until it is removed.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import time
from dataclasses import asdict, dataclass, field

from .limits import client_group

log = logging.getLogger("sublevels.bans")

KINDS = ("nick", "id", "ip", "net", "account")
_DURATION = re.compile(r"(\d+)([mhd])")
_UNIT = {"m": 60, "h": 3600, "d": 86400}


class BanError(ValueError):
    pass


def parse_target(text: str) -> tuple[str, str]:
    """``kind:value`` (a bare nick is ``nick:``), checked and normalised."""
    kind, sep, value = text.partition(":")
    if not sep or kind not in KINDS:
        kind, value = "nick", text
    value = value.strip()
    if not value:
        raise BanError("no target")
    if kind == "ip":
        try:
            value = str(ipaddress.ip_address(value))
        except ValueError:
            raise BanError(f"{value!r} is not an address") from None
    elif kind == "net":
        try:
            value = str(ipaddress.ip_network(value, strict=False))
        except ValueError:
            raise BanError(f"{value!r} is not a network") from None
    return kind, value


def parse_duration(text: str) -> float | None:
    """``<n>m``, ``<n>h``, ``<n>d`` as seconds, or None for ``perm``."""
    if text == "perm":
        return None
    m = _DURATION.fullmatch(text)
    if m is None or int(m.group(1)) == 0:
        raise BanError(f"{text!r} is not a duration (<n>m, <n>h, <n>d or perm)")
    return float(int(m.group(1)) * _UNIT[m.group(2)])


@dataclass
class Ban:
    id: int
    kind: str
    value: str
    start: float
    end: float | None  # None: permanent
    reason: str
    by: str
    client_id: str = ""  # for a nick: ban, the user's client id when it was made
    extra: dict = field(default_factory=dict)

    @property
    def target(self) -> str:
        return f"{self.kind}:{self.value}"

    def active(self, now: float) -> bool:
        return self.end is None or now < self.end

    def as_dict(self, now: float) -> dict:
        return {**asdict(self), "target": self.target, "permanent": self.end is None,
                "expired": not self.active(now)}


def _unmapped(a):
    """An IPv4-mapped IPv6 address as its IPv4 address, so ``net:`` bans on IPv4 match it."""
    mapped = getattr(a, "ipv4_mapped", None)
    return mapped if mapped is not None else a


def _covers(ban: Ban, group: str) -> bool:
    """Whether an ``id:`` or ``nick:`` ban's recorded addresses include ``group``
    (``limits.client_group`` of the connecting address)."""
    return any(client_group(a) == group for a in ban.extra.get("addresses", ()))


def until_text(ban: Ban) -> str:
    """The refusal line's ``until <time>`` or ``permanently`` (P6 §4)."""
    if ban.end is None:
        return "permanently"
    return "until " + time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ban.end))


class Bans:
    def __init__(self, db=None, *, wall=time.time):
        self.wall = wall
        self.db = db
        self.bans: dict[int, Ban] = {}
        self.next_id = 1

    # -- the database --------------------------------------------------------------------------

    @staticmethod
    async def fetch(conn) -> list[dict]:
        import sqlalchemy as sa

        from ..db.models import Ban as Row

        return [dict(r._mapping) for r in await conn.execute(sa.select(Row.__table__))]

    def load(self, rows: list[dict]) -> None:
        """The bans the database has (from :meth:`fetch`), at startup."""
        self.bans = {}
        for r in rows:
            b = Ban(r["id"], r["kind"], r["value"], r["start_at"], r["end_at"], r["reason"] or "",
                    r["by_actor"] or "", r["client_id"] or "", r["extra"] or {})
            self.bans[b.id] = b
        self.next_id = max([1] + [i + 1 for i in self.bans])

    def _save(self, ban: Ban) -> None:
        if self.db is None:
            return
        from ..db.models import Ban as Row

        t = Row.__table__
        row = {"id": ban.id, "kind": ban.kind, "value": ban.value, "start_at": ban.start,
               "end_at": ban.end, "reason": ban.reason, "by_actor": ban.by,
               "client_id": ban.client_id, "extra": dict(ban.extra) or None}

        async def put(conn):
            await conn.execute(t.delete().where(t.c.id == row["id"]))
            await conn.execute(t.insert(), [row])
        self.db.op(put)

    def _delete(self, ban_id: int) -> None:
        if self.db is None:
            return
        from ..db.models import Ban as Row

        t = Row.__table__

        async def drop(conn):
            await conn.execute(t.delete().where(t.c.id == ban_id))
        self.db.op(drop)

    def add(self, kind: str, value: str, seconds: float | None, reason: str, by: str,
            client_id: str = "", addresses: list[str] | None = None,
            start: float | None = None) -> Ban:
        """``addresses``: for an ``id:`` or ``nick:`` ban, where the id was last seen; the ban
        covers them too (IDENTITY.md 3.8, D9: an NMDC id is only a hash of its addresses).
        ``start``: when it began, for an imported ban (now by default); ``seconds`` runs from now."""
        now = self.wall()
        ban = Ban(self.next_id, kind, value, round(start if start is not None else now, 3),
                  None if seconds is None else round(now + seconds, 3), reason, by, client_id,
                  {"addresses": list(addresses)} if addresses else {})
        self.next_id += 1
        self.bans[ban.id] = ban
        self._save(ban)
        return ban

    def add_addresses(self, ban_id: int, addresses: list[str], most: int = 16) -> list[str]:
        """More addresses an ``id:`` or ``nick:`` ban covers (found in the connection log after
        it was made); returns the ones added."""
        ban = self.bans.get(ban_id)
        if ban is None:
            return []
        have = list(ban.extra.get("addresses", ()))
        new = [a for a in dict.fromkeys(addresses) if a and a not in have][:max(0, most - len(have))]
        if new:
            ban.extra = {**ban.extra, "addresses": have + new}
            self._save(ban)
        return new

    def remove(self, ban_id: int) -> Ban | None:
        ban = self.bans.pop(ban_id, None)
        if ban is not None:
            self._delete(ban_id)
        return ban

    def find(self, kind: str, value: str) -> list[Ban]:
        key = value.casefold() if kind in ("nick", "account") else value
        return [b for b in self.bans.values() if b.kind == kind
                and (b.value.casefold() if kind in ("nick", "account") else b.value) == key]

    def in_force(self, text: str = "") -> list[Ban]:
        now = self.wall()
        return [b for b in self.bans.values() if b.active(now)
                and (not text or text.casefold() in (b.target + " " + b.reason).casefold())]

    # -- the checks (P6 §4) ------------------------------------------------------------------------

    def at_connect(self, ip: str, client_id: str, legacy_id: str = "") -> Ban | None:
        """``ip:``, ``net:`` and ``id:`` bans (and ``nick:`` bans that recorded this id).
        ``legacy_id``: an IPv6 connection's id from before ids were per /64 (the hash of the whole
        address), so a ban made under it still holds."""
        ids = {client_id, legacy_id} - {""}
        now = self.wall()
        try:
            addr = _unmapped(ipaddress.ip_address(ip))
        except ValueError:
            addr = None
        group = client_group(ip)
        for b in self.bans.values():
            if not b.active(now):
                continue
            if b.kind == "ip" and client_group(b.value) == group:
                return b  # the address, or for IPv6 its /64
            if b.kind == "net" and addr is not None and addr in ipaddress.ip_network(b.value):
                return b
            if b.kind == "id" and b.value in ids:
                return b
            if b.kind == "nick" and b.client_id and b.client_id in ids:
                return b
            if b.kind in ("id", "nick") and _covers(b, group):
                return b  # an id's ban covers the addresses it was last seen at (D9)
        return None

    def at_nick(self, nick: str, registered: bool) -> Ban | None:
        """``nick:`` bans, and ``account:`` bans for a registered nick."""
        now = self.wall()
        k = nick.casefold()
        for b in self.bans.values():
            if b.active(now) and (b.kind == "nick" or (registered and b.kind == "account")) \
                    and b.value.casefold() == k:
                return b
        return None

    def at_account(self, account: str) -> Ban | None:
        now = self.wall()
        k = account.casefold()
        return next((b for b in self.bans.values() if b.active(now) and b.kind == "account"
                     and b.value.casefold() == k), None)

    def matches(self, ban: Ban, s) -> bool:
        """Whether ``ban`` covers session ``s`` (to close its connections when it is made)."""
        if ban.kind in ("id", "nick") and _covers(ban, client_group(s.ip)):
            return True
        ids = {s.identity, getattr(s, "legacy_identity", "")} - {""}
        if ban.kind == "nick":
            return s.nick.casefold() == ban.value.casefold() or \
                bool(ban.client_id and ban.client_id in ids)
        if ban.kind == "account":
            return bool(s.account) and s.account.casefold() == ban.value.casefold()
        if ban.kind == "id":
            return ban.value in ids
        if ban.kind == "ip":
            return client_group(s.ip) == client_group(ban.value)
        try:
            return _unmapped(ipaddress.ip_address(s.ip)) in ipaddress.ip_network(ban.value)
        except ValueError:
            return False
