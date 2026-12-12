"""sublevels' tables, as SQLModel models (roadmap D17), on a registry of their own, so TX.WTF's
models (SQLModel's default registry) never join sublevels' metadata or its migrations.

Times are seconds since the epoch, as doubles: MySQL's FLOAT would round them to the minute.
Every string that is indexed has a length, as MySQL needs. The hub reads the small tables
(accounts, bans, documents, the hub list) once at startup and keeps them in memory; it writes them
back through the database's writer (``sublevels.db.Database``), so it never waits for one.

A change here needs a migration: ``python -m sublevels.db revision -m "what changed"``, then
check the file it writes. ``tests/test_db.py`` fails when the models and the migrations disagree.
"""

from __future__ import annotations

from typing import Optional

import sqlalchemy as sa
from sqlalchemy.orm import registry
from sqlmodel import Field, SQLModel

Time = sa.Double
BigId = sa.BigInteger().with_variant(sa.Integer, "sqlite")  # SQLite's rowid is an INTEGER


class Model(SQLModel, registry=registry()):
    pass


metadata = Model.metadata


# -- the connection log (D13), the operator log (P6 §7), analytics (D14) --------------------------

class Connection(Model, table=True):
    __tablename__ = "connections"
    id: Optional[int] = Field(default=None, sa_column=sa.Column(BigId, primary_key=True,
                                                                autoincrement=True))
    hub: str = Field(max_length=64)
    opened_at: float = Field(sa_type=Time, index=True)
    closed_at: Optional[float] = Field(default=None, sa_type=Time)
    nick: Optional[str] = Field(default=None, max_length=64, index=True)
    account: Optional[str] = Field(default=None, max_length=64)
    client_id: Optional[str] = Field(default=None, max_length=64, index=True)
    address: Optional[str] = Field(default=None, max_length=64, index=True)
    port: Optional[int] = None
    country: Optional[str] = Field(default=None, max_length=2)
    region: Optional[str] = Field(default=None, max_length=128)
    city: Optional[str] = Field(default=None, max_length=128)
    asn: Optional[int] = Field(default=None, sa_type=sa.BigInteger, index=True)  # P11 §6.5
    asn_org: Optional[str] = Field(default=None, max_length=128)
    client: Optional[str] = Field(default=None, max_length=64)
    version: Optional[str] = Field(default=None, max_length=32)
    protocol: Optional[str] = Field(default=None, max_length=16)
    tls: Optional[bool] = None
    bytes_in: Optional[int] = Field(default=None, sa_type=sa.BigInteger)
    bytes_out: Optional[int] = Field(default=None, sa_type=sa.BigInteger)
    pinger: Optional[bool] = None
    close_reason: Optional[str] = Field(default=None, max_length=128)
    online_at: Optional[float] = Field(default=None, sa_type=Time)  # logged in (P11 §6.3)
    refusal: Optional[str] = Field(default=None, max_length=32)  # why it was refused, if it was


class OperatorAction(Model, table=True):
    __tablename__ = "operator_log"
    id: Optional[int] = Field(default=None, sa_column=sa.Column(BigId, primary_key=True,
                                                                autoincrement=True))
    at: float = Field(sa_type=Time, index=True)
    hub: Optional[str] = Field(default=None, max_length=64)
    action: Optional[str] = Field(default=None, max_length=32, index=True)
    actor: Optional[str] = Field(default=None, max_length=128, index=True)
    target: Optional[str] = Field(default=None, max_length=255, index=True)
    reason: Optional[str] = Field(default=None, sa_type=sa.Text)
    duration: Optional[float] = Field(default=None, sa_type=Time)
    extra: Optional[dict] = Field(default=None, sa_type=sa.JSON)


class AnalyticsSample(Model, table=True):
    """One value of one metric at one resolution's step."""
    __tablename__ = "analytics"
    __table_args__ = (sa.Index("analytics_by_metric", "hub", "res", "metric", "t"),)
    id: Optional[int] = Field(default=None, sa_column=sa.Column(BigId, primary_key=True,
                                                                autoincrement=True))
    hub: str = Field(max_length=64)
    res: str = Field(max_length=4)
    t: float = Field(sa_type=Time)
    metric: str = Field(max_length=128)
    value: float = Field(sa_type=Time)


# -- the hub's own state (P6) ---------------------------------------------------------------------

class Account(Model, table=True):
    """A registered nick (P6 §1). ``key`` is the nick case-folded."""
    __tablename__ = "accounts"
    key: str = Field(primary_key=True, max_length=64)
    nick: str = Field(max_length=64)
    password: str = Field(max_length=255)  # scrypt$N$r$p$salt$hash, never the password
    role: str = Field(default="user", max_length=8)
    location_exempt: bool = False
    created_at: Optional[float] = Field(default=None, sa_type=Time)
    updated_at: Optional[float] = Field(default=None, sa_type=Time)


class Ban(Model, table=True):
    """A ban (P6 §4). The hub numbers them itself, so ``id`` is never the database's."""
    __tablename__ = "bans"
    id: int = Field(sa_column=sa.Column(sa.Integer, primary_key=True, autoincrement=False))
    kind: str = Field(max_length=8)
    value: str = Field(max_length=255, index=True)
    start_at: float = Field(sa_type=Time)
    end_at: Optional[float] = Field(default=None, sa_type=Time)  # none: permanent
    reason: str = Field(default="", sa_type=sa.Text)
    by_actor: str = Field(default="", max_length=128)
    client_id: str = Field(default="", max_length=64)
    extra: Optional[dict] = Field(default=None, sa_type=sa.JSON)


class Document(Model, table=True):
    """The message of the day, the rules, and an admin's topic (D9, P6 §3)."""
    __tablename__ = "documents"
    name: str = Field(primary_key=True, max_length=32)
    text: str = Field(default="", sa_type=sa.Text)
    updated_at: Optional[float] = Field(default=None, sa_type=Time)
    by_actor: str = Field(default="", max_length=128)


# -- hub-list mode (P10) --------------------------------------------------------------------------

_HUBLIST_INTS = ("users", "share", "min_share", "min_slots", "max_hubs", "max_users", "operators",
                 "bots", "errcode")


class HublistEntry(Model, table=True):
    __tablename__ = "hublist_entries"
    address: str = Field(primary_key=True, max_length=300)
    state: str = Field(max_length=16, index=True)
    source: Optional[str] = Field(default=None, max_length=64)
    registered_at: Optional[float] = Field(default=None, sa_type=Time)
    updated_at: Optional[float] = Field(default=None, sa_type=Time)
    last_ping_at: Optional[float] = Field(default=None, sa_type=Time)
    last_ok_at: Optional[float] = Field(default=None, sa_type=Time)
    failing_since: Optional[float] = Field(default=None, sa_type=Time)
    fails: Optional[int] = 0
    next_ping_at: Optional[float] = Field(default=None, sa_type=Time, index=True)
    last_error: Optional[str] = Field(default=None, sa_type=sa.Text)
    name: Optional[str] = Field(default=None, sa_type=sa.Text)
    description: Optional[str] = Field(default=None, sa_type=sa.Text)
    users: Optional[int] = Field(default=None, sa_type=sa.BigInteger)
    share: Optional[int] = Field(default=None, sa_type=sa.BigInteger)
    min_share: Optional[int] = Field(default=None, sa_type=sa.BigInteger)
    min_slots: Optional[int] = Field(default=None, sa_type=sa.BigInteger)
    max_hubs: Optional[int] = Field(default=None, sa_type=sa.BigInteger)
    max_users: Optional[int] = Field(default=None, sa_type=sa.BigInteger)
    software: Optional[str] = Field(default=None, sa_type=sa.Text)
    owner: Optional[str] = Field(default=None, sa_type=sa.Text)
    operators: Optional[int] = Field(default=None, sa_type=sa.BigInteger)
    bots: Optional[int] = Field(default=None, sa_type=sa.BigInteger)
    country: Optional[str] = Field(default=None, sa_type=sa.Text)
    encoding: Optional[str] = Field(default=None, sa_type=sa.Text)
    kp: Optional[str] = Field(default=None, sa_type=sa.Text)
    icon: Optional[str] = Field(default=None, sa_type=sa.Text)  # $SetIcon's URL (P10 §4)
    logo: Optional[str] = Field(default=None, sa_type=sa.Text)  # $SetLogo's URL
    network: Optional[str] = Field(default=None, sa_type=sa.Text)  # $HubINFO's category
    topic: Optional[str] = Field(default=None, sa_type=sa.Text)
    errcode: Optional[int] = Field(default=None, sa_type=sa.BigInteger)


class HublistPing(Model, table=True):
    __tablename__ = "hublist_pings"
    id: Optional[int] = Field(default=None, sa_column=sa.Column(BigId, primary_key=True,
                                                                autoincrement=True))
    address: str = Field(max_length=300, index=True)
    at: float = Field(sa_type=Time, index=True)
    ok: bool


# -- the share index (D20 F2, docs/FILES.md §2.4, §2.6) ------------------------------------------

class ShareFile(Model, table=True):
    """A shared TX.WTF file's Tiger Tree Hash (P12), cached per file and content: the hub hashes a
    server-readable file once, and again only when its SHA-256 changes. Until TX.WTF keeps content
    hashes itself (cy-pca/txwtf#45), they are kept here."""
    __tablename__ = "share_files"
    user_id: int = Field(sa_column=sa.Column(sa.BigInteger, primary_key=True, autoincrement=False))
    file_id: int = Field(sa_column=sa.Column(sa.BigInteger, primary_key=True, autoincrement=False))
    sha256: str = Field(max_length=64)
    size: int = Field(sa_type=sa.BigInteger)
    tth: str = Field(max_length=39, index=True)
    # the tree's level at tth.block_size_for(size), 24 bytes a leaf (a tthl answer, P8 §4.3): kept
    # so that tthl never hashes the file again (at most 512 leaves, 12 KiB)
    leaves: Optional[bytes] = Field(default=None, sa_type=sa.LargeBinary)
    hashed_at: float = Field(sa_type=Time)


# -- each account's DC proxy: its queue and its settings (FU2, docs/CLIENT_FILES.md) ----------------

class DcQueueItem(Model, table=True):
    """A download in an account's DC proxy queue (P5 §6.5). Kept so that a download into TX.WTF
    storage goes on while its client is away and after a restart (Joe, 2026-12-11, CLIENT_FILES Q1),
    and so that the queue and its recent history are the account's on every device. Keyed by the
    TX.WTF user id (TX.WTF usernames are case-sensitive; NMDC nicks fold)."""
    __tablename__ = "dc_queue"
    user_id: int = Field(sa_column=sa.Column(sa.BigInteger, primary_key=True,
                                             autoincrement=False))  # the file's TX.WTF user
    id: int = Field(sa_column=sa.Column(sa.BigInteger, primary_key=True, autoincrement=False))
    username: str = Field(max_length=191)  # for display: its proxy is listed under it
    tth: str = Field(max_length=39)
    size: int = Field(sa_type=sa.BigInteger)
    name: str = Field(sa_type=sa.Text)
    folder: str = Field(sa_type=sa.Text)
    sources: str = Field(sa_type=sa.Text)  # JSON: the users' nicks
    state: str = Field(max_length=16, index=True)  # queued, running, waiting, done, failed
    tries: int = 0
    added_at: float = Field(sa_type=Time)
    error: str = Field(default="", sa_type=sa.Text)
    failed: str = Field(default="{}", sa_type=sa.Text)  # JSON: each source's last failure
    result: str = Field(default="{}", sa_type=sa.Text)  # JSON: the stored file (done), no URL
    # FU2b (0009): its order in the account's queue, what its partial file holds verified, and
    # when it started and finished; None in a row from before
    priority: Optional[int] = Field(default=None)  # -1 low, 0 normal, 1 high
    done_bytes: Optional[int] = Field(default=None, sa_type=sa.BigInteger)
    started_at: Optional[float] = Field(default=None, sa_type=Time)
    finished_at: Optional[float] = Field(default=None, sa_type=Time)
    paused_at: Optional[float] = Field(default=None, sa_type=Time)  # a paused one: 7 days on


class DcAccount(Model, table=True):
    """An account's DC proxy settings (FU2): its download folder and its share roots (TX.WTF tags,
    FILES §2.4), on whichever device they were set. Keyed by the TX.WTF user id."""
    __tablename__ = "dc_accounts"
    user_id: int = Field(sa_column=sa.Column(sa.BigInteger, primary_key=True,
                                             autoincrement=False))
    username: str = Field(max_length=191)  # for display
    downloads_folder: str = Field(default="", sa_type=sa.Text)
    share_roots: str = Field(default="[]", sa_type=sa.Text)  # JSON: [{tag, name}]
    updated_at: float = Field(sa_type=Time)


# -- bookkeeping ----------------------------------------------------------------------------------

class Meta(Model, table=True):
    """What this database has seen: the legacy files imported, and when (``import:<path>``)."""
    __tablename__ = "meta"
    key: str = Field(primary_key=True, max_length=191)
    value: str = Field(default="", sa_type=sa.Text)


TABLES = {m.__tablename__: m.__table__ for m in (Connection, OperatorAction, AnalyticsSample,
                                                  Account, Ban, Document, HublistEntry,
                                                  HublistPing, ShareFile, DcQueueItem,
                                                  DcAccount, Meta)}
