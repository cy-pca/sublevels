"""The NMDC hub: login (P2), chat (P3), search (P4) and connection signalling (P5).

The hub knows connections only through a small interface (``Conn``: ``write(bytes)`` and
``close()``), so it is tested without sockets; ``listener.py`` puts it on asyncio. Every message
handler runs on the one event loop, so the hub takes no locks.

Text: messages are decoded with the hub's code page on the way in (P1 §2). The decode is one to
one, so encoding the text again gives back the bytes the client sent: the hub forwards what it
must forward verbatim ($MyINFO, $SR, $To) by re-encoding the decoded text, and writes its own text
escaped (P1 §3).
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import logging
import os
import re
import secrets
import time
import zlib
from collections import Counter, deque
from typing import Any, Callable, Protocol

from .. import NAMESPACE, __version__
from . import myinfo as mi
from .codec import code_page, escape, key_matches, make_lock, unescape
from .config import HubConfig
from .counters import Counters
from .analytics import Analytics
from .bans import Bans, until_text
from . import documents as documents_mod
from .documents import Documents
from .geo import UNKNOWN, GeoDB, LocationPolicy
from .limits import Bucket, Rate, Window, client_group
from .operators import OpError, Operators
from ..media import MediaSettings
from ..participants import Participant, clean_version, declared_label, nick_safe, with_label

log = logging.getLogger("sublevels.nmdc")

# Connection states (P2 §1).
LOCK, NICK, PASS, INFO, ONLINE, CLOSED = "lock", "nick", "pass", "info", "online", "closed"

HUB_SUPPORTS = "NoGetINFO NoHello UserIP2 BotList HubTopic HubINFO UserCommand"

# Fan-out groups: every online user; those that want $Hello (no NoHello); those that receive
# active searches (not ChatOnly) and passive ones (active or unknown mode, not ChatOnly); the
# operators, and those of them that receive $UserIP for others (UserIP2).
ALL, HELLO, SEARCH, SEARCH_ACTIVE, OPS, OPS_USERIP = (
    "all", "hello", "search", "search_active", "ops", "ops_userip")
GROUPS = (ALL, HELLO, SEARCH, SEARCH_ACTIVE, OPS, OPS_USERIP)
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_NICK_BANNED = set(" $|<>")
_TTH = re.compile(r"TTH:[A-Z2-7]{39}")
_PORT = re.compile(r"(\d{1,5})([A-Za-z]*)")
# What a pinger may not do (P9 §2): dropped.
_COUNTED = {"$MyINFO": "myinfo_in", "$MCTo:": "mcto"}
_PINGER_DROPS = frozenset({"$To:", "$Search", "$SR", "$ConnectToMe", "$RevConnectToMe"})
# Short client names some tags carry, as users know them, for the user list's software column (the
# row's `client` keeps the tag's own name). DC++ writes "<++ V:…>"; add others as captures show them.
CLIENT_NAMES = {"++": "DC++"}
BOT_TAG = f"<sublevels V:{__version__},M:A,H:0/0/1,S:0>"  # the bot's client tag (P3 §4, #118)
# An app's hub counts, normal/registered/op (sublevels.hello; docs/CLIENT_MULTIHUB.md §8)
HUB_COUNTS = re.compile(r"[0-9]{1,3}/[0-9]{1,3}/[0-9]{1,3}")
RECENT = 4096  # connections' rows kept in memory (Hub.recent)
CHAT_KEEP = 100  # main-chat lines published for native clients (Hub.chat_log)
CLIENT_ACCOUNT_TTL = 120.0  # seconds a relay client's account is kept unheard (Hub.note_client)
ACCOUNT_CLIENTS = 8  # client ids one TX.WTF account may hold an account on at once


def _size(n: int) -> str:
    """A share as a user list shows it: ``0 B``, ``512.0 KiB``, ``1.5 GiB``."""
    n = float(n or 0)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024 or unit == "TiB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return ""


def _chat_line(m: dict) -> str:
    """A published chat line as a view shows it: ``[HH:MM] nick: text`` (UTC), or ``* nick text``
    for /me."""
    when = time.strftime("%H:%M", time.gmtime(m["time"]))
    if m["kind"] == "me":
        return f"[{when}] * {m['nick']} {m['text'][4:]}"
    return f"[{when}] {m['nick']}: {m['text']}"


def _in_net(address, net) -> bool:
    try:
        return ipaddress.ip_address(address) in net
    except (ValueError, TypeError):
        return False


class Conn(Protocol):
    def write(self, data: bytes) -> None: ...

    def close(self) -> None: ...


class Accounts(Protocol):
    """Registered nicks: ``role(nick)`` (``user``, ``op`` or ``admin``) is optional; without it,
    ``is_operator`` gives ``op``."""

    """Registered nicks (P2 §4). M1 has none; TX.WTF accounts come in M2."""

    def is_registered(self, nick: str) -> bool: ...

    def check(self, nick: str, password: str) -> bool: ...

    def is_operator(self, nick: str) -> bool: ...


class NoAccounts:
    def is_registered(self, nick: str) -> bool:
        return False

    def check(self, nick: str, password: str) -> bool:
        return False

    def is_operator(self, nick: str) -> bool:
        return False


def json_text(v) -> str:
    import json
    return json.dumps(list(v) if isinstance(v, tuple) else v)


def nick_key(nick: str) -> str:
    """Nicks are unique case-insensitively, as decoded text (P1 §2, P2 §3)."""
    return nick.casefold()


def _plain_ip(ip: str) -> str:
    """An IPv4-mapped IPv6 address as IPv4; anything else as given."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped is not None:
        return str(a.ipv4_mapped)
    return str(a)


def _is_ipv6(ip: str) -> bool:
    return ":" in ip


def _address(ip: str, port: str) -> str:
    """``ip:port`` as NMDC writes it; an IPv6 address in brackets (P5 §4)."""
    return f"[{ip}]:{port}" if _is_ipv6(ip) else f"{ip}:{port}"


class Session:
    """One connection, from accept to close."""

    __slots__ = ("id", "conn", "ip", "port", "protocol", "tls", "state", "nick", "key", "supports",
                 "lock", "info", "info_text", "info_sent", "info_bytes", "info_due", "info_timer", "is_op",
                 "identity", "connected_at", "online_at", "want_nicklist", "bad_lines",
                 "malformed", "received", "chat_rate", "pm_rate", "search_rate", "search_notice",
                 "last_search", "sr_sent", "ctm_rate", "ctm_remote", "bytes_in", "bytes_out",
                 "close_reason", "login_timer", "fanout", "groups", "pinger", "pinger_timer",
                 "visit", "location", "account", "opened_wall", "role", "last_pm",
                 "location_refusal", "refusal", "keyed", "hubinfo_due", "supports_sent", "pass_pending", "grant", "grant_timer",
                 "legacy_identity", "txwtf_guest")

    def __init__(self, sid: int, conn: Conn, ip: str, port: int, protocol: str, tls: bool,
                 now: float, limits):
        self.id = sid
        self.conn = conn
        self.ip = _plain_ip(ip)
        self.port = port
        self.protocol = protocol  # "nmdc" or "nmdcs"
        self.tls = tls
        self.state = LOCK
        self.nick = ""
        self.key = ""
        self.supports: frozenset[str] = frozenset()
        self.lock = b""
        self.info: mi.MyInfo | None = None
        self.info_text = ""  # the latest $MyINFO as decoded, with its '|'
        self.info_sent = ""  # the one others last got
        self.info_bytes = b""  # info_sent, encoded once for every user list and broadcast
        self.info_due = 0.0  # when the next update may go out (P2 §5)
        self.info_timer = None
        self.is_op = False
        self.identity = ""
        self.legacy_identity = ""  # the pre-/64 id of an IPv6 connection (Hub.legacy_identity_of)
        self.connected_at = now
        self.online_at = 0.0
        self.want_nicklist = False
        self.bad_lines = 0
        self.malformed = Window(limits.malformed_per_minute, 60.0)
        self.received: list[tuple[float, int]] = []  # (time, bytes) read while online
        self.chat_rate = Rate(limits.chat_lines, limits.chat_window, limits.chat_burst, now)
        self.pm_rate = Rate(limits.pm_count, limits.pm_window, None, now)
        self.search_rate = Bucket(limits.search_count, limits.search_window, limits.search_burst,
                                  now)
        self.search_notice = -1e9
        self.last_search = -1e9
        self.sr_sent: dict[str, int] = {}  # target key -> results sent since its last search
        self.ctm_rate = Window(limits.ctm_count, limits.ctm_window)
        self.ctm_remote: dict[str, Window] = {}
        self.bytes_in = 0
        self.bytes_out = 0
        self.close_reason = ""
        self.login_timer = None
        # The connection's fan-out when the hub's loop does not write it itself (the native
        # engine's, which keeps groups of its own), or None; and the fan-out groups it is in.
        self.fanout = getattr(conn, "fanout", None)
        self.groups: set[str] = set()
        self.location = UNKNOWN  # where the address is (D11), looked up before $Lock
        # The location policy refused it, but an exempt account may still log in (D12): the line
        # it is sent if it does not. "" when the policy admitted it.
        self.location_refusal = ""
        self.account = ""  # the registered nick it logged in with, if any
        self.role = "user"  # P6 §1: from its account
        self.last_pm: dict[str, tuple[float, str]] = {}  # target key -> (time, text): $Kick's reason
        self.opened_wall = time.time()
        self.refusal = ""  # why the hub refused it, as counted (P11 §6.3)
        self.pinger = False  # a hub list's pinger (P9 §2): BotINFO in $Supports, or $BotINFO
        self.pinger_timer = None
        self.visit: dict | None = None  # its entry in Hub.visits
        self.keyed = False  # its $Key came (P2 §1: before or after $ValidateNick)
        self.hubinfo_due = False  # a $BotINFO before $Hello: $HubINFO follows the $Hello
        self.supports_sent = False  # the hub's own $Supports went (once per connection)
        self.pass_pending = False  # its $MyPass is being checked (off the hub's loop)
        self.grant = None  # a TX.WTF login's session (txwtf_accounts.Grant): memory only
        self.grant_timer = None  # its end (no renewal without the password)
        # an NMDC guest's TX.WTF guest session for this connection (txwtf_guests.GuestGrant, DM3b):
        # memory only, and not a login: the hub's roles and accounts never see it
        self.txwtf_guest = None

    @property
    def mode(self) -> str:
        return self.info.mode if self.info else mi.UNKNOWN

    @property
    def passive(self) -> bool:
        return self.mode == mi.PASSIVE

    @property
    def online(self) -> bool:
        return self.state == ONLINE


class Hub:
    """One NMDC hub. ``tree`` is where it publishes ``sublevels.hubs.<hub_id>`` (a
    ``pycvc.ariadne.Host``, or None)."""

    def __init__(self, config: HubConfig | None = None, *, tree: Any = None,
                 accounts: Accounts | None = None, clock: Callable[[], float] = time.monotonic,
                 call_later: Callable[[float, Callable[[], None]], Any] | None = None,
                 db: Any = None):
        """``db``: the hub's database (``sublevels.db.Database``, D17), started and migrated;
        :meth:`load` reads it before the hub serves. Without one, bans, documents and the topic
        last for the run, and there is no connection log."""
        self.config = config or HubConfig()
        self.db = db
        self.limits = self.config.limits
        self.tree = tree
        # the relay scopes what each principal reads (scope.py): per-account state, an account's
        # DC proxy's search results, may be written to the tree (FU2c part 2)
        self.read_scoped = False
        self.on_rescope: Callable[[], None] | None = None  # () -> ask every guest's scope again
        self.accounts = accounts or NoAccounts()
        self.clock = clock
        self._call_later = call_later
        self.codepage = code_page(self.config.codepage)
        self.counters = Counters()
        self.peak_users = 0  # since the hub started (P11 §6.2 users.peak)
        self.salt = self.config.identity_salt or self._stored_salt()
        self.sessions: dict[int, Session] = {}  # every connection
        self.claimed: dict[str, Session] = {}  # nick key -> the session past $ValidateNick
        self.users: dict[str, Session] = {}  # nick key -> online session
        self._ids = 0
        self._publish_timer = None
        self._bad_pass: dict[str, Window] = {}  # identity -> failures
        self.keyprint = ""  # the NMDCS certificate's (P7 §1), once the listener has loaded it
        self.bridge = None  # the room bridge (sublevels.bridge.RoomBridge), when the host has one
        self.geo = GeoDB(self.config.geoip_db, clock=clock, asn_path=self.config.geoip_asn_db)
        self.policy = LocationPolicy.from_config(self.config)
        self.connlog = None  # the connection log (connlog.ConnLog), when the hub has a database
        if db is not None and self.config.connlog != "off":
            from .connlog import ConnLog
            self.connlog = ConnLog(db)
        # The last connections' rows, newest last, in memory: for !info, and the addresses a ban
        # covers, which must not wait for the database. load() fills it from the log.
        self.recent: deque[dict] = deque(maxlen=RECENT)
        # The main chat's last lines, newest last, published under sublevels.hubs.<id>.chat for
        # native clients (STATE.md "Hubs": head, first, m.<seq>).
        self.chat_log: deque[dict] = deque(maxlen=CHAT_KEEP)
        self.chat_seq = 0
        self.documents = Documents({"motd": self.config.motd, "rules": self.config.rules}, db)
        self.topic = self.documents.topic(self.config.topic)  # an admin's !topic outlives a restart
        self.bans = Bans(db)
        self.ops = Operators(self)
        self.hublist = None  # this instance's hub list (hublist mode, D16), for +hublist
        self.analytics = Analytics(self)  # D14; sampling starts with Analytics.start()
        self.actions: deque[dict] = deque(maxlen=1000)  # the operator log, newest last (P6 §7)
        self._ban_hits: dict[str, Window] = {}  # address -> refused-by-ban attempts
        self._native_chat: dict[str, Window] = {}  # principal id -> sublevels.say lines
        self.native_names: dict[str, str] = {}  # a guest principal id -> the name it chats as
        # A relay client id -> (the TX.WTF user id its calls act as, when, the one connection's
        # pid): its user row's ``account``, which the app's Message needs (note_client, DM1).
        self.client_accounts: dict[str, tuple[str, float, str]] = {}
        # A relay client id -> the pid of its one connection that said it reads room DMs
        # (sublevels.hello's "dm", note_reader): an NMDC user's private message to it goes as a
        # room DM through the bridge (DM2), not the bot's "can't receive" (P3 §5).
        self.dm_readers: dict[str, str] = {}
        self.registry = None  # the relay's tree, for its client registry (participants.Sync)
        self._account_timer = None  # a re-publish when a row's account expires
        self._relay_cids: set[str] = set()  # the relay participants' client ids, last read
        # DM3a: NMDC TX.WTF logins' private messages as TX.WTF conversations (txwtf_dms.py), when
        # the accounts are TX.WTF's (server.py)
        self.txwtf_dms = None
        # DM3b: NMDC guests as TX.WTF guests of their own (txwtf_guests.py), when a service account
        # is set (server.py)
        self.txwtf_guests = None
        self.reserved = None  # reserved.ReservedNames: TX.WTF's usernames, no guest's (P2 §3)
        self.txwtf_host = ""  # the host its TX.WTF goes by, which lines name it by ("": none known)
        self.app_speakers: dict[str, str] = {}  # casefolded name -> name, of the app's speakers
        # D18: the relay's clients, listed to NMDC as users of the hub's writing (participants.py),
        # by nick key; and what each name declared with sublevels.hello: (label, version).
        self.participants: dict[str, "Participant"] = {}
        self.participant_bytes: dict[str, bytes] = {}
        self.participant_pids: dict[str, "Participant"] = {}  # the same, by participant id
        self._relay_participants: list["Participant"] = []  # the last relay list, without proxies
        self.dc = None  # the DC proxies (D20, sublevels.dc.proxy.ProxyManager), when running
        # Interop captures only (tools/p8_relay.py): called as (sender, remote, ip, port, suffix)
        # for each $ConnectToMe between NMDC users; an address it returns replaces the request's.
        self.ctm_hook = None
        self.declared: dict[str, tuple[str, str]] = {}
        # The hub counts a relay client's app declared with sublevels.hello (normal/registered/op,
        # docs/CLIENT_MULTIHUB.md §8), by nick key, for its tag's H:; and when each one's $MyINFO
        # last went out for a change of them, and the timer for one held back (P2 §5's window)
        self.declared_hubs: dict[str, str] = {}
        self._hubs_sent: dict[str, float] = {}
        self._hubs_timers: dict[str, Any] = {}
        self._impostors: set[tuple[str, str]] = set()  # logged: (client id, folded name)
        if hasattr(self.accounts, "on_change"):
            self.accounts.on_change = self.refresh_roles
        # Fan-out groups (see _regroup): every member, and the members on the hub's own loop,
        # which it writes to itself. Members on an engine get one broadcast() for the group.
        self.members: dict[str, set[Session]] = {g: set() for g in GROUPS}
        self.member_protocols: dict[str, Counter[str]] = {g: Counter() for g in GROUPS}
        self.loop_members: dict[str, set[Session]] = {g: set() for g in GROUPS}
        self.engines: list = []  # the transports with groups of their own (the native engine)
        # Hub-list pingers online (P9 §2): not users, so in no count, list or group; and their
        # recent visits, newest last, for the admin API.
        self.pingers: dict[int, Session] = {}
        self.visits: deque[dict] = deque(maxlen=200)
        self._bot_changed()

    def _bot_changed(self) -> None:
        """The bot's key and $MyINFO, from config.bot_nick and config.bot_description (P3 §4)."""
        bot = self.config.bot_nick
        self.bot_key = nick_key(bot)
        # With a client tag, as Verlihub's bots have theirs (<Verlihub V:…>): hub lists and
        # clients read the hub's software from it too (P3 §4, #118).
        self.bot_info = self._enc(f"$MyINFO $ALL {bot} {escape(self.config.bot_description)}"
                                  f"{BOT_TAG}$ $"
                                  f"Hub\x01$$0$|")

    # -- plumbing ----------------------------------------------------------------------------------

    def call_later(self, delay: float, fn: Callable[[], None]):
        if self._call_later is not None:
            return self._call_later(delay, fn)
        return asyncio.get_running_loop().call_later(delay, fn)

    def _enc(self, text: str) -> bytes:
        return self.codepage.encode(text)

    def _write(self, s: Session, data: bytes) -> None:
        if s.state == CLOSED:
            return
        s.bytes_out += len(data)
        self.counters.add("bytes_out", len(data))
        self.counters.add(f"bytes_out.{s.protocol}", len(data))
        self.counters.add("messages_out", data.count(b"|"))
        s.conn.write(data)

    def send(self, s: Session, text: str) -> None:
        self._write(s, self._enc(text))

    # -- fan-out groups ----------------------------------------------------------------------------

    def _want_groups(self, s: Session) -> set[str]:
        """The groups an online user belongs in, from its features and mode. A pinger is in none."""
        if s.pinger:
            return set()
        g = {ALL}
        if "NoHello" not in s.supports:
            g.add(HELLO)
        if "ChatOnly" not in s.supports:
            g.add(SEARCH)  # active searches (P4 §1)
            if s.mode in (mi.ACTIVE, mi.UNKNOWN):
                g.add(SEARCH_ACTIVE)  # passive searches go only to them
        if s.is_op:
            g.add(OPS)
            if "UserIP2" in s.supports:
                g.add(OPS_USERIP)
        return g

    def _regroup(self, s: Session) -> None:
        """Bring ``s``'s group memberships to what it should have now (none once it is offline)."""
        want = self._want_groups(s) if s.state == ONLINE else set()
        for g in s.groups - want:
            self.members[g].discard(s)
            self.member_protocols[g][s.protocol] -= 1
            self.loop_members[g].discard(s)
            if s.fanout is not None:
                s.fanout.leave(s, g)
        for g in want - s.groups:
            self.members[g].add(s)
            self.member_protocols[g][s.protocol] += 1
            if s.fanout is None:
                self.loop_members[g].add(s)
            else:
                s.fanout.join(s, g)
        s.groups = want

    def group_send(self, group: str, data: bytes, exclude: Session | None = None) -> int:
        """Send the same bytes to every member of ``group`` but ``exclude``: one broadcast() to
        each engine for its members, and a write to each of the loop's own. Returns how many."""
        members = self.members[group]
        n = len(members) - (1 if exclude is not None and exclude in members else 0)
        if n <= 0:
            return 0
        for t in self.engines:
            t.broadcast(group, data, exclude if exclude is not None and exclude.fanout is t
                        else None)
        for u in self.loop_members[group]:
            if u is not exclude and u.state != CLOSED:
                u.conn.write(data)
        self.counters.add("bytes_out", len(data) * n)
        self.counters.add("messages_out", data.count(b"|") * n)
        skip = exclude.protocol if exclude is not None and exclude in members else None
        for proto, k in self.member_protocols[group].items():  # bytes.out{proto} (analytics)
            k -= proto == skip
            if k > 0:
                self.counters.add(f"bytes_out.{proto}", len(data) * k)
        return n

    def broadcast(self, text: str, exclude: Session | None = None) -> int:
        return self.group_send(ALL, self._enc(text), exclude)


    def bot_text(self, lines: list[str]) -> str:
        """``lines`` as the bot says them: one line as ``<bot> text``; several as one message,
        ``<bot> \\r\\n<line 1>\\r\\n…\\r\\n<last>\\r\\n``, the bot's nick once (P2 §7, P3 §4), as
        Verlihub sends its MOTD. Without the ``|``."""
        bot = self.config.bot_nick
        if len(lines) == 1:
            return f"<{bot}> {escape(lines[0])}"
        return f"<{bot}> \r\n" + "".join(escape(line) + "\r\n" for line in lines)

    def bot_line(self, text: str) -> str:
        return self.bot_text([text]) + "|"

    def bot_say(self, s: Session, text: str) -> None:
        """A main-chat line from the bot that only ``s`` receives (P3 §4)."""
        self.bot_say_lines(s, [text])

    def bot_say_lines(self, s: Session, lines: list[str]) -> None:
        """Bot text of one or more lines, as one main-chat message to ``s`` (P3 §4)."""
        if lines:
            self.send(s, self.bot_text(lines) + "|")

    def bot_pm(self, s: Session, text: str) -> None:
        self.bot_pm_lines(s, [text])

    def bot_pm_lines(self, s: Session, lines: list[str]) -> None:
        if lines:
            self.send(s, f"$To: {s.nick} From: {self.config.bot_nick} ${self.bot_text(lines)}|")

    def _stored_salt(self) -> str:
        """The server's salt for client ids: kept in the data directory, so ids (and the
        connection log's records of them) stay the same across restarts; random per run
        without one."""
        path = self.config.identity_salt_file or (
            os.path.join(self.config.data_dir, "identity_salt") if self.config.data_dir else "")
        if not path:
            return secrets.token_hex(16)
        try:
            with open(path, encoding="ascii") as f:
                salt = f.read().strip()
            if salt:
                return salt
        except OSError:
            pass
        salt = secrets.token_hex(16)
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(salt + "\n")
        return salt

    def identity_of(self, ip: str) -> str:
        """[D-9]: an NMDC connection's client id, until the registry gives engine connections
        theirs: the shape of the registry's address fallback, a salted hash of the address with
        the salt per server. Every caller goes through here, so it can switch in one place. An
        IPv6 address is hashed as its /64 (limits.client_group), so a client moving within its
        /64 keeps its id; an IPv4 address's id is unchanged."""
        return hashlib.sha256(f"{self.salt}|{client_group(ip)}".encode()).hexdigest()[:16]

    def legacy_identity_of(self, ip: str) -> str:
        """The id an IPv6 connection had before ids were per /64: the hash of the whole address.
        Bans made then (``id:``, or a ``nick:`` ban's recorded id) are checked against it too. ""
        for IPv4, whose id never changed."""
        if client_group(ip) == ip:
            return ""
        return hashlib.sha256(f"{self.salt}|{ip}".encode()).hexdigest()[:16]

    def set_keyprint(self, keyprint: str) -> None:
        """The NMDCS listener loaded a certificate: clients pin this keyprint with ``?kp=``."""
        self.keyprint = keyprint
        self._dirty()

    def nmdcs_url(self) -> str:
        """``nmdcs_address`` with the keyprint (``…/?kp=SHA256/…``), so a client that follows it
        pins the certificate; "" when the hub has no NMDCS address."""
        url = self.config.nmdcs_address
        if not url:
            return ""
        if self.keyprint and "kp=" not in url:
            url = url.rstrip("/") + "/?kp=" + self.keyprint
        return url

    # -- connections -------------------------------------------------------------------------------

    def listed_address(self) -> str:
        """``public_address`` as ``host:port`` (port 411 when it names none) for $HubINFO and the
        lists; "" when there is none, or it is a loopback address (P9 §2)."""
        addr = self.config.public_address.strip()
        if not addr:
            return ""
        host, sep, port = addr.rpartition(":")
        if not sep or not port.isdigit() or host.endswith(":"):  # no port, or a bare IPv6
            host, port = addr, "411"
        host = host.strip("[]")
        try:
            if ipaddress.ip_address(host).is_loopback:
                return ""
        except ValueError:
            if host.lower() == "localhost":
                return ""
        return f"[{host}]:{port}" if _is_ipv6(host) else f"{host}:{port}"

    def listed_tls_address(self) -> str:
        """The ``nmdcs://host:port`` the lists show for TLS (P10 §3, the cluster's own hubs):
        ``nmdcs_address`` without its ``?kp=`` (the keyprint is the entry's ``KP``), else, with
        TLS on the plain port (P7 §1), the public address under ``nmdcs://``; "" for none, or
        when the hub has no public address."""
        if not self.listed_address():
            return ""
        if self.config.nmdcs_address:
            return self.config.nmdcs_address.split("?", 1)[0].rstrip("/")
        if self.config.detect_tls:
            return "nmdcs://" + self.listed_address()
        return ""

    def listed_description(self) -> str:
        return self.config.description or self.topic

    def connect(self, conn: Conn, ip: str, port: int, protocol: str = "nmdc",
                tls: bool = False) -> Session:
        now = self.clock()
        self._ids += 1
        s = Session(self._ids, conn, ip, port, protocol, tls, now, self.limits)
        s.identity = self.identity_of(s.ip)
        s.legacy_identity = self.legacy_identity_of(s.ip)
        self.sessions[s.id] = s
        self.counters.add(f"connections.{protocol}")
        s.location = self.geo.lookup(s.ip)
        # Capacity and the location policy [D-12] before $Lock (P2 §2 step 1). Bans [D-9] are
        # P6's.
        if len(self.sessions) > self.config.max_users:
            self.bot_say(s, "This hub is full. Try again later.")
            self.send(s, "$HubIsFull|")
            self._refused(s, "full")
            self.close(s, "full")
            return s
        why = self.policy.refuses(s.ip, s.location)
        if why:
            if isinstance(self.accounts, NoAccounts):
                self._refuse_location(s, why)  # nobody could be exempt
                return s
            # Held (D12): only an exempt account, with its password, gets past $ValidateNick.
            s.location_refusal = why
            self.counters.add("location_held")
        ban = self.bans.at_connect(s.ip, s.identity, s.legacy_identity)  # P6 §4 step 1
        if ban is not None:
            self._refuse_ban(s, ban)
            return s
        if self.config.tls_required and not tls:  # P7 §1
            where = self.nmdcs_url()
            self.bot_say(s, f"This hub takes TLS connections only: connect to {where}." if where
                         else "This hub takes TLS connections only (nmdcs://).")
            if where:
                self.send(s, f"$ForceMove {where}|")
            self._refused(s, "tls_required")
            self.close(s, "plain connection to a TLS-only hub")
            return s
        s.lock = make_lock()
        # "Pk=sublevels <version>", with a space, as Verlihub's "Pk=Verlihub 1.7.0.0" (P1 §4,
        # #118): hub lists show the software from it.
        self._write(s, b"$Lock " + s.lock + f" Pk=sublevels {__version__}|".encode())
        # The name alone here, as Verlihub sends it: hub lists' pingers (te-home's) take this one
        # as the hub's name. After login, " - <topic>" too (P2 §7).
        self.send(s, self.hub_name_line(full=False))
        s.login_timer = self.call_later(self.limits.login_timeout, lambda: self._login_timeout(s))
        return s

    def _login_timeout(self, s: Session) -> None:
        if s.state not in (ONLINE, CLOSED):
            self._refused(s, "login_timeout")
            self.close(s, "login timeout")

    def close(self, s: Session, reason: str) -> None:
        """Close ``s`` from the hub's side: nothing more is sent, and it leaves the hub."""
        if s.state == CLOSED:
            return
        s.close_reason = reason
        self._leave(s)
        s.conn.close()

    def disconnect(self, s: Session, reason: str = "closed by the client") -> None:
        """The connection is gone (the listener calls this from connection_lost)."""
        if s.state != CLOSED:
            s.close_reason = reason
            self._leave(s)
        self.sessions.pop(s.id, None)

    def _leave(self, s: Session) -> None:
        was_online = s.state == ONLINE
        s.state = CLOSED
        for t in (s.login_timer, s.info_timer, s.pinger_timer, s.grant_timer):
            if t is not None:
                t.cancel()
        if (s.grant is not None or s.txwtf_guest is not None) and self.txwtf_dms is not None:
            self.txwtf_dms.closed(s)
        if self.txwtf_guests is not None:
            self.txwtf_guests.closed(s)  # its TX.WTF guest session ends (DM3b)
        if s.grant is not None and hasattr(self.accounts, "closed"):
            self.accounts.closed(s)  # its TX.WTF session ends too (POST /user/logout)
        self.pingers.pop(s.id, None)
        row = self.log_row(s)
        self.recent.append(row)
        if self.connlog is not None:
            self.connlog.record(row)
        self.counters.close(s.close_reason)
        if s.nick and self.claimed.get(s.key) is s:
            del self.claimed[s.key]
        if s.groups:
            self._regroup(s)  # state is CLOSED: out of every group, before the $Quit
        if was_online and self.users.get(s.key) is s:
            del self.users[s.key]
            self.counters.add("logouts")
            self.broadcast(f"$Quit {s.nick}|")
            if self.bridge is not None:
                self.bridge.offline(s)
            if s.is_op:
                self._send_oplist_all()
            self._dirty()
        if s.close_reason not in ("closed by the client", ""):
            log.info("closed %s (%s, %s): %s", s.nick or "-", s.identity, s.protocol,
                     s.close_reason)

    def max_message(self, s: Session) -> int:
        return self.limits.online_message_max if s.online else self.limits.login_message_max

    def received(self, s: Session, n: int) -> bool:
        """Count ``n`` bytes read from ``s``; False (and ``s`` closed) past the online limit."""
        s.bytes_in += n
        self.counters.add("bytes_in", n)
        self.counters.add(f"bytes_in.{s.protocol}", n)
        if s.online:
            now = self.clock()
            cut = now - self.limits.received_window
            if s.received and s.received[0][0] <= cut:
                s.received = [e for e in s.received if e[0] > cut]
            s.received.append((now, n))
            if sum(b for _, b in s.received) > self.limits.received_bytes:
                self._refused(s, "flood")
                self.close(s, "received too much")
                return False
        return True

    def too_long(self, s: Session) -> None:
        self.counters.drop("too_long")
        self.close(s, "message too long")

    # -- messages ----------------------------------------------------------------------------------

    def message(self, s: Session, raw: bytes) -> None:
        """One message from ``s``, with its ``|``."""
        if s.state == CLOSED:
            return
        if raw == b"|":
            return  # a keepalive (P1 §1)
        self.counters.add("messages_in")
        self._raw = raw  # the bytes as sent, for $Key (binary, whatever the code page)
        text = self.codepage.decode(raw)
        first = text[0]
        if first == "$":
            sp = text.find(" ")
            name = text[:sp] if sp >= 0 else text[:-1]
            if name in _COUNTED:  # P11 §6.2's proto.myinfo and proto.mcto, handled or not
                self.counters.add(_COUNTED[name])
            handler = self._handlers.get(name)
            if s.pinger and name in _PINGER_DROPS:
                self.counters.drop("pinger")
                return
            if handler is not None and s.state in handler[0]:
                handler[1](self, s, text)
            return  # unknown, or not valid in this state: ignored (P1 §1, P2 §1)
        if first == "<":
            if s.pinger:
                self.counters.drop("pinger")
            elif s.online:
                self._chat(s, text)
            return
        self._malformed(s, "malformed")

    def _refused(self, s: Session, reason: str) -> None:
        """Count a refusal, and keep its reason for the connection log (P11 §6.3)."""
        s.refusal = s.refusal or reason
        self.counters.refuse(reason)

    def _malformed(self, s: Session, reason: str) -> None:
        self.counters.drop(reason)
        if not s.malformed.allow(self.clock()):
            self.close(s, "too many malformed messages")

    # -- login (P2) --------------------------------------------------------------------------------

    def _supports(self, s: Session, text: str) -> None:
        s.supports = frozenset(f for f in text[len("$Supports "):-1].split(" ") if f)
        if "BotINFO" in s.supports:
            s.pinger = True  # P9 §2
        # P2 §1 step 2 (#106): the hub's $Supports answers the client's at once, as Verlihub's does;
        # te-home's pinger waits for it before its $ValidateNick.
        self._send_supports(s)

    def _send_supports(self, s: Session) -> None:
        """The hub's ``$Supports``, once per connection: on the client's, else at its
        ``$ValidateNick``."""
        if not s.supports_sent:
            s.supports_sent = True
            self.send(s, f"$Supports {HUB_SUPPORTS}{' ZPipe0' if self.config.zpipe != 'off' else ''}|")

    def _key(self, s: Session, text: str) -> None:
        # Once, before or after $ValidateNick (P2 §1: the order isn't enforced, #103).
        if s.keyed:
            return
        s.keyed = True
        # The key's bytes as the client sent them: a code page's round trip changes them in a
        # utf-8 hub, where they aren't UTF-8 (P1 §2, §5).
        raw = getattr(self, "_raw", b"")
        received = raw[len(b"$Key "):-1] if raw.startswith(b"$Key ") else self._enc(
            text[len("$Key "):-1])
        if not key_matches(s.lock, received):
            self.counters.add("key_mismatch")
            if self.config.strict_key:
                self.close(s, "wrong $Key")
                return
        if s.state == LOCK:
            s.state = NICK

    def nick_problem(self, nick: str, relay: bool = True) -> str:
        """Why ``nick`` cannot be used now ("" when it can). ``relay``: a relay client's name is
        taken too (D18); not for a relay client's own rename, which the relay's registry keeps
        unique among its clients (and the client may be the one holding it)."""
        if not 1 <= len(nick) <= 64:
            return "length"
        if any(c in _NICK_BANNED for c in nick) or _CONTROL.search(nick):
            return "characters"
        if nick.startswith(".") or nick.endswith("."):
            return "dots"
        k = nick_key(nick)
        if k == self.bot_key or k in {nick_key(n) for n in self.config.reserved_nicks}:
            return "reserved"
        if self.bridge is not None and self.bridge.reserves(k):
            return "reserved"  # room users' names (P3 §5)
        if k in self.claimed or (relay and k in self.participants):
            return "taken"
        return ""

    def _validate_nick(self, s: Session, text: str) -> None:
        if s.nick or s.pass_pending:
            return  # one nick per connection (a lookup or a check may be under way)
        nick = text[len("$ValidateNick "):-1]
        needs = getattr(self.accounts, "needs_lookup", None)
        if needs is not None and needs(nick):
            # TX.WTF's accounts without its list (#94): ask its webfinger, then decide (#112)
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None
            if loop is not None:
                s.pass_pending = True

                def looked(t: asyncio.Task) -> None:
                    s.pass_pending = False
                    if s.state != CLOSED and not s.nick:
                        self._validate_nick(s, text)
                loop.create_task(self.accounts.lookup(nick)).add_done_callback(looked)
                return
        if not s.keyed and self.config.strict_key:
            # P2 §1: the order isn't enforced, but a strict hub wants the key first
            self.counters.add("key_mismatch")
            self.close(s, "$ValidateNick before $Key")
            return
        nick = text[len("$ValidateNick "):-1]
        why = self.nick_problem(nick)
        if why == "taken" and self.accounts.is_registered(nick):
            why = ""  # the right password takes the nick over (§3); checked at $MyPass
        if why:
            self.send(s, f"$ValidateDenide {nick}|")
            self._refused(s, f"nick_{why}")
            self.close(s, f"nick refused ({why})")
            return
        registered = self.accounts.is_registered(nick)
        from ..reserved import AT_REFUSAL, federated_shape
        if federated_shape(nick) and not s.pinger and not self.name_owned(nick):
            # P2 §3 (D19): `@` is for a federated server's account (a TX.WTF shadow account, which
            # name_owned counts as registered); no guest may take such a nick.
            self.bot_say(s, AT_REFUSAL)
            self.send(s, f"$ValidateDenide {nick}|")
            self._refused(s, "nick_at")
            self.close(s, "nick of a federated account's shape")
            return
        if not registered and not s.pinger and self.reserved is not None \
                and self.reserved.holds(nick):
            # P2 §3: a TX.WTF account's username, which no guest may take. Until hub passwords
            # (§4), one bot line and $ValidateDenide.
            from ..reserved import refusal
            self.bot_say(s, refusal(nick))
            self.send(s, f"$ValidateDenide {nick}|")
            self._refused(s, "nick_account")
            self.close(s, "nick of a registered account")
            return
        if not registered and not self.config.allow_guests and not s.pinger:
            s.nick = nick
            self.bot_say(s, "This hub is for registered users only.")
            self._refused(s, "guests_off")
            self.close(s, "guests off")
            return
        if s.location_refusal and not self.policy.exempts(self.accounts, nick):
            s.nick = nick
            self._refuse_location(s, s.location_refusal)
            return
        ban = self.bans.at_nick(nick, registered)  # P6 §4 step 2
        if ban is not None:
            s.nick = nick
            self._refuse_ban(s, ban)
            return
        s.nick, s.key = nick, nick_key(nick)
        self._send_supports(s)  # a client that sent no $Supports gets it here, as before
        if registered:
            if not s.tls and self.password_needs_tls():
                # P2 §4: a TX.WTF account's password is its website's too, so it never crosses
                # unencrypted, whatever password_requires_tls says (Joe, 2026-12-11). As for a
                # TLS-only hub (P7 §1), $ForceMove sends the client to the NMDCS address itself.
                where = self.nmdcs_url()
                self.bot_say(s, f"{nick} is registered. Log in over TLS"
                                f"{f' at {where}' if where else ' (nmdcs://)'}: this hub does not "
                                "take passwords in the clear.")
                if where:
                    self.send(s, f"$ForceMove {where}|")
                self._refused(s, "password_needs_tls")
                self.close(s, "password over a plain connection")
                return
            fails = self._bad_pass.get(s.identity)
            if fails is not None and not fails.room(self.clock()):
                self.bot_say(s, "Too many wrong passwords. Try again later.")
                self._refused(s, "bad_password_rate")
                self.close(s, "password retries exhausted")
                return
            s.state = PASS
            self.send(s, "$GetPass|")
            return
        self.claimed[s.key] = s
        self._hello(s)

    def _my_pass(self, s: Session, text: str) -> None:
        """P2 §4: the password, checked off the hub's loop where the accounts can (an argon2id
        hash, a TX.WTF login); the login goes on when the answer comes. Never logged."""
        if s.pass_pending:
            return
        password = text[len("$MyPass "):-1]
        check_async = getattr(self.accounts, "check_async", None)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if check_async is None or loop is None:
            self._password_checked(s, self.accounts.check(s.nick, password))
            return
        s.pass_pending = True
        task = loop.create_task(check_async(s.nick, password, address=s.ip))

        def done(t: asyncio.Task) -> None:
            s.pass_pending = False
            ok = False
            if not t.cancelled():
                if t.exception() is not None:
                    log.warning("accounts: checking %s's password failed: %s", s.nick,
                                type(t.exception()).__name__)
                else:
                    ok = t.result()  # True, a TX.WTF session, or a refusal with its line
            if s.state != CLOSED:
                self._password_checked(s, ok)
        task.add_done_callback(done)

    def _login_method(self, s: Session) -> str:
        """logins{method} (analytics): ``guest`` without an account, else the accounts' kind
        (``password`` for the hub's own, ``txwtf`` for TX.WTF's)."""
        if not s.account and s.state != PASS:
            return "guest"
        return "txwtf" if getattr(self.accounts, "source", "") == "txwtf" else "password"

    def _password_checked(self, s: Session, ok) -> None:
        """``ok``: True, or a TX.WTF login's session (kept on ``s``); false, perhaps with a bot line
        to say first (TX.WTF's two-factor)."""
        if not ok:
            if getattr(ok, "message", ""):
                self.bot_say(s, ok.message)
            w = self._bad_pass.setdefault(s.identity, Window(self.limits.bad_password_count,
                                                             self.limits.bad_password_window))
            w.hit(self.clock())
            self.send(s, "$BadPass|")
            self.counters.add(f"login_fail.{self._login_method(s)}")
            self._refused(s, "bad_password")
            self.close(s, "wrong password")
            return
        if ok is not True and getattr(ok, "token", None):  # TX.WTF's session, this login's only
            s.grant = ok
            if ok.expires is not None and hasattr(self.accounts, "end"):
                s.grant_timer = self.call_later(max(0.0, ok.expires - time.time()),
                                                lambda: self.accounts.end(s))
        old = self.claimed.get(s.key)
        if old is not None and old is not s:
            self.close(old, "logged in again elsewhere")  # the user reconnecting (P2 §3)
        ban = self.bans.at_account(s.nick)  # P6 §4 step 3
        if ban is not None:
            self._refuse_ban(s, ban)
            return
        self.claimed[s.key] = s
        s.account = s.nick
        self._set_role(s)
        if s.location_refusal:  # an exempt account, logged in with its password (D12)
            self.counters.add("location_exempted")
            self.oplog("location_exempt", "hub", s.nick, s.location_refusal, address=s.ip,
                       country=s.location.country, role=s.role)
            s.location_refusal = ""
        self._hello(s)

    def _hello(self, s: Session) -> None:
        self.send(s, f"$Hello {s.nick}|")
        s.state = INFO
        if s.hubinfo_due:  # a pinger's $BotINFO before its login (P9 §2)
            s.hubinfo_due = False
            self._write(s, self.pinger_answer())

    def password_needs_tls(self) -> bool:
        """Whether a registered nick's password is taken only over TLS (P2 §4): always for TX.WTF
        accounts; for the hub's own, as ``password_requires_tls`` says."""
        return getattr(self.accounts, "source", "") == "txwtf" or self.config.password_requires_tls

    def plain_password_warning(self, s: Session) -> str:
        """What ``s`` hears after logging in with its password over plain NMDC (P2 §4), when the
        hub has an NMDCS address to point at; "" when it says nothing."""
        text = self.config.plain_password_warning
        if not text or s.tls or not s.account or not self.config.nmdcs_address:
            return ""
        return text.replace("{nick}", s.nick).replace("{nmdcs}", self.nmdcs_url())

    def _version(self, s: Session, text: str) -> None:
        pass  # accepted and ignored (P2 §2 step 7)

    def _get_nick_list(self, s: Session, text: str) -> None:
        if s.online:
            self._send_user_list(s)
        else:
            s.want_nicklist = True

    def _my_info(self, s: Session, text: str) -> None:
        info = mi.parse(text[:-1], _is_ipv6(s.ip))
        if info is None:
            self._malformed(s, "bad_myinfo")
            return
        if info.nick != s.nick:
            if s.online:
                self.counters.drop("myinfo_nick")
            else:
                self._refused(s, "myinfo_nick")
                self.close(s, "$MyINFO for another nick")
            return
        s.info = info
        s.info_text = text
        if not s.online:
            self._go_online(s)
            return
        if s.pinger:
            return  # never announced (P9 §2)
        if text == s.info_sent:
            return  # byte-identical: not sent again (P2 §5)
        now = self.clock()
        if now >= s.info_due and s.info_timer is None:
            self._send_info(s)
        elif s.info_timer is None:
            s.info_timer = self.call_later(s.info_due - now, lambda: self._info_timer(s))
        self._dirty()

    def _info_timer(self, s: Session) -> None:
        s.info_timer = None
        if s.online and s.info_text != s.info_sent:
            self._send_info(s)

    def _info_out(self, s: Session) -> str:
        """The $MyINFO others get: the user's, with "[CC] " before the description when the hub
        shows countries (D13), and " [nmdc]" at its end, before the tag, when it labels clients
        (D18); rewrites P2 §5 allows. Every other byte is as the user wrote it."""
        text = s.info_text
        country = self.config.country_prefix and s.location.known
        head = f"$MyINFO $ALL {s.nick} "
        if not (country or self.config.client_labels) or not text.startswith(head):
            return text
        rest = text[len(head):]
        end = rest.find("$")
        if end < 0:
            return text
        description = rest[:end]
        if country:
            description = f"[{s.location.country}] {description}"
        if self.config.client_labels:
            description = with_label(description, "nmdc")
        return head + description + rest[end:]

    def _send_info(self, s: Session) -> None:
        s.info_sent = s.info_text
        s.info_bytes = self._enc(self._info_out(s))
        s.info_due = self.clock() + self.limits.myinfo_interval
        self.counters.add("myinfo_updates")
        self._regroup(s)  # the mode may have changed (P2 §5)
        self.counters.add("myinfo_out", self.group_send(ALL, s.info_bytes))
        if self.bridge is not None:
            self.bridge.updated(s)

    def _go_online(self, s: Session) -> None:
        if not s.keyed:  # P2 §1: never sent its $Key (a strict hub closed it at $ValidateNick)
            self.counters.add("key_mismatch")
        if s.location_refusal:  # never reached (only $MyPass clears it), but never let one in
            self._refuse_location(s, s.location_refusal)
            return
        if s.pinger:
            self._pinger_online(s)
            return
        now = self.clock()
        s.state = ONLINE
        s.online_at = now
        s.info_sent = s.info_text
        s.info_bytes = self._enc(self._info_out(s))
        s.info_due = now + self.limits.myinfo_interval
        if s.login_timer is not None:
            s.login_timer.cancel()
            s.login_timer = None
        self.users[s.key] = s
        # A relay client or a DC proxy listed under this nick (an online NMDC user's nick wins
        # over it) leaves the lists now, with no $Quit: the nick stays online, as this user. A
        # $Quit at the next sync would make every client drop this user (EiskaltDC++ does).
        if self.participants.pop(s.key, None) is not None:
            self.participant_bytes.pop(s.key, None)
        self._regroup(s)
        self.counters.add("logins")
        self.counters.add(f"login.{self._login_method(s)}")
        if s.is_op:
            self.send(s, f"$LogedIn {s.nick}|")
        self._send_user_list(s)
        # Everyone else (P2 §6).
        self.group_send(HELLO, self._enc(f"$Hello {s.nick}|"), s)
        self.counters.add("myinfo_out", self.group_send(ALL, s.info_bytes, s))
        self.peak_users = max(self.peak_users, len(self.users))
        if s.is_op:
            self._send_oplist_all()
        self.group_send(OPS_USERIP, self._enc(f"$UserIP {s.nick} {s.ip}|"), s)
        # Hub text (P2 §7): the name with its topic, the topic for HubTopic clients, and the
        # message of the day as one bot message, the rules pointer its last line.
        self.send(s, self._topic_line(s))
        self.bot_say_lines(s, self.documents.lines("motd")
                           + ["Type +rules to read the rules, +help for the hub's commands."])
        warning = self.plain_password_warning(s)
        if warning:
            self.bot_say(s, warning)
        if "UserCommand" in s.supports:  # P6 §5
            for line in self.ops.menus(s.role):
                self.send(s, line)
        if self.bridge is not None:
            self.bridge.online(s)
        if s.grant is not None and self.txwtf_dms is not None:
            self.txwtf_dms.opened(s)  # its conversations' first look, now (DM3a)
        elif s.grant is None and self.txwtf_guests is not None:
            self.txwtf_guests.online(s)  # a guest: a TX.WTF guest of its own (DM3b)
        self._dirty()

    # -- hub-list pingers (P9 §2) ------------------------------------------------------------------

    def _pinger_online(self, s: Session) -> None:
        """A pinger's login: it gets the user list and the hub's text, as a user does, but is not
        announced, counted or put in any group, and is closed after ``pinger_time``."""
        s.state = ONLINE
        s.online_at = self.clock()
        if s.login_timer is not None:
            s.login_timer.cancel()
            s.login_timer = None
        self._pinger_start(s)
        self._send_user_list(s)
        self.send(s, self._topic_line(s))

    def _pinger_start(self, s: Session) -> None:
        self.pingers[s.id] = s
        self.counters.add("pinger_visits")
        said = s.visit["botinfo"] if s.visit else ""  # a $BotINFO before its $MyINFO
        s.visit = {"at": round(time.time(), 3), "address": s.ip, "nick": s.nick,
                   "protocol": s.protocol, "botinfo": said}
        self.visits.append(s.visit)
        s.pinger_timer = self.call_later(self.config.pinger_time,
                                         lambda: self.close(s, "pinger time limit"))
        log.info("hub-list pinger %s from %s", s.nick, s.ip)

    def _bot_info(self, s: Session, text: str) -> None:
        """``$BotINFO <description>|``: a hub list's pinger, answered with ``$HubINFO``."""
        if not s.pinger:
            s.pinger = True
            if s.online:  # announced as a user before it said: take it back out
                self._unannounce(s)
                self._pinger_start(s)
        said = text[len("$BotINFO "):-1]
        if s.visit is not None:
            s.visit["botinfo"] = said
        else:
            s.visit = {"botinfo": said}  # kept for _pinger_start
        if s.state in (LOCK, NICK, PASS):
            s.hubinfo_due = True  # answered after its $Hello
            return
        self._write(s, self.pinger_answer())

    def _unannounce(self, s: Session) -> None:
        if self.users.get(s.key) is s:
            del self.users[s.key]
            self._regroup(s)  # a pinger: out of every group
            self.counters.add("logins", -1)
            self.counters.add(f"login.{self._login_method(s)}", -1)
            self.broadcast(f"$Quit {s.nick}|")
            if self.bridge is not None:
                self.bridge.offline(s)
            if s.is_op:
                self._send_oplist_all()
            self._dirty()

    def hub_info(self) -> str:
        """``$HubINFO`` (P9 §2): name, address, description, max users, min share, min slots, max
        hubs, hub type, owner, category and encoding."""
        c = self.config
        fields = (c.name, self.listed_address(), self.listed_description(), str(c.max_users),
                  str(c.min_share), str(c.min_slots), str(c.max_hubs), f"sublevels {__version__}",
                  c.owner, c.hub_category, self.encoding_name())
        return "$HubINFO " + "$".join(escape(f) for f in fields) + "|"

    def encoding_name(self) -> str:
        """The hub's code page as lists name it: ``CP1252``."""
        return self.config.codepage.strip().upper().replace("_", "-")

    def pinger_answer(self) -> bytes:
        """What a pinger's ``$BotINFO`` gets, in one write (P9 §2): ``$SetIcon`` and ``$SetLogo``
        when they are set, then ``$HubINFO``."""
        c = self.config
        out = []
        if c.hub_icon_url:
            out.append(f"$SetIcon {c.hub_icon_url}|")
        if c.hub_logo_url:
            out.append(f"$SetLogo {c.hub_logo_url}|")
        out.append(self.hub_info())
        return self._enc("".join(out))

    def log_row(self, s: Session) -> dict:
        """``s`` as the connection log keeps it (D13)."""
        i = s.info
        return {"hub": self.config.hub_id, "opened_at": round(s.opened_wall, 3),
                "closed_at": round(time.time(), 3) if s.state == CLOSED else None,
                "nick": s.nick, "account": s.account, "client_id": s.identity, "address": s.ip,
                "port": s.port, "country": s.location.country, "region": s.location.region,
                "city": s.location.city, "asn": s.location.asn or None,
                "asn_org": s.location.asn_org or None, "client": i.client if i else "",
                "version": mi.parse_tag(i.tag)[1].get("V", "") if i and i.tag else "",
                "protocol": s.protocol, "tls": s.tls,
                "bytes_in": s.bytes_in, "bytes_out": s.bytes_out, "pinger": s.pinger,
                "close_reason": s.close_reason,
                "online_at": round(s.opened_wall + s.online_at - s.connected_at, 3)
                if s.online_at else None, "refusal": s.refusal or None}

    def log_relay(self, row: dict) -> dict:
        """A closed relay connection (links.Links, IDENTITY.md §3.8) as a connection-log row (D13):
        protocol ``relay``, placed by the hub's geolocation, kept with the recent rows and in the
        database."""
        loc = self.geo.lookup(row.get("address") or "")
        out = {"hub": self.config.hub_id, "opened_at": row.get("opened_at"),
               "closed_at": row.get("closed_at"), "nick": row.get("nick") or None,
               "account": row.get("account") or None, "client_id": row.get("client_id"),
               "address": row.get("address"), "port": row.get("port"),
               "country": loc.country, "region": loc.region, "city": loc.city,
               "asn": loc.asn or None, "asn_org": loc.asn_org or None,
               "client": row.get("client") or "relay", "version": "", "protocol": "relay",
               "tls": None, "bytes_in": 0, "bytes_out": 0, "pinger": False,
               "close_reason": row.get("close_reason"), "online_at": row.get("online_at"),
               "refusal": None}
        self.recent.append(out)
        if self.connlog is not None:
            self.connlog.record(out)
        return out

    def addresses_of(self, client_id: str) -> list[str]:
        """The addresses ``client_id`` is or was seen at: live connections, then the recent ones
        (in memory: this never waits for the database)."""
        seen = [s.ip for s in self.sessions.values() if s.identity == client_id
                and s.state != CLOSED]
        seen += [r["address"] for r in reversed(self.recent) if r["client_id"] == client_id]
        return list(dict.fromkeys(a for a in seen if a))

    async def logged_addresses(self, client_id: str) -> list[str]:
        """The addresses the whole connection log has for ``client_id``, newest first."""
        if self.connlog is None:
            return []
        rows = await self.connlog.query(client_id=client_id, limit=200)
        return list(dict.fromkeys(r["address"] for r in rows if r["address"]))

    async def related(self, client_id: str) -> dict:
        """IDENTITY.md 3.8: the addresses an id was seen at, and the other ids seen there (a
        native client and DC++ on one machine, say, or one household's NAT)."""
        addrs = list(dict.fromkeys(self.addresses_of(client_id)
                                   + await self.logged_addresses(client_id)))
        others: dict[str, set] = {}
        for a in addrs:
            for s in self.sessions.values():
                if s.ip == a and s.identity != client_id and s.state != CLOSED:
                    others.setdefault(s.identity, set()).add(a)
            rows = (await self.connlog.query(address=a, limit=200) if self.connlog is not None
                    else [r for r in self.recent if r["address"] == a])
            for r in rows:
                if r["client_id"] and r["client_id"] != client_id:
                    others.setdefault(r["client_id"], set()).add(a)
        return {"client_id": client_id, "addresses": addrs,
                "others": {k: sorted(v) for k, v in sorted(others.items())}}

    async def connections(self, **filters) -> dict:
        """The connection log for operators: the live connections that match, and the stored
        rows (newest first)."""
        live = [self.log_row(s) for s in self.sessions.values() if s.state != CLOSED]
        for k, v in filters.items():
            if v and k not in ("limit", "offset"):
                live = [r for r in live if (str(r.get(k, "")).lower() == str(v).lower())]
        stored = await self.connlog.query(**filters) if self.connlog is not None else []
        return {"live": live, "stored": stored, "kept": self.connlog is not None,
                "attribution": self.geo.status()["attribution"]}

    # -- people, their history, and where they come from (D13, IDENTITY.md 3.8) ------------------

    @staticmethod
    def person_key(row: dict) -> str:
        """``account:<name>`` once logged in, else ``id:<client id>`` (a guest's client hash)."""
        return f"account:{row['account']}" if row.get("account") else f"id:{row.get('client_id') or ''}"

    def _live_rows(self) -> list[dict]:
        return [self.log_row(s) for s in self.sessions.values()
                if s.state != CLOSED and not s.pinger]

    async def people(self, text: str = "", limit: int = 50) -> dict:
        """Everyone seen, online now or not, newest first (ConnLog.people), with ``online``. A
        live connection is logged when it closes, so the live ones are merged in."""
        stored = await self.connlog.people(text, limit) if self.connlog is not None else []
        by = {r["key"]: {**r, "online": False} for r in stored}
        t = text.lower()
        for row in self._live_rows():
            if t and not any(t in str(row.get(k) or "").lower()
                             for k in ("nick", "account", "client_id", "address")):
                continue
            key = self.person_key(row)
            old = by.get(key)
            live = {k: row.get(k) for k in ("nick", "account", "client_id", "address", "country",
                                            "region", "city", "client", "version")}
            if old is None:
                by[key] = {"key": key, "logins": 1, "first_seen": row["opened_at"],
                           "last_seen": row["opened_at"], "client_ids": 1, "addresses": 1,
                           **live, "online": True}
            else:
                old.update(live, online=True, logins=old["logins"] + 1,
                           last_seen=max(old["last_seen"] or 0, row["opened_at"]))
        rows = sorted(by.values(), key=lambda r: -(r["last_seen"] or 0))[:max(1, min(limit, 500))]
        return {"people": rows, "kept": self.connlog is not None}

    async def person(self, key: str, limit: int = 100, offset: int = 0, actor: str = "") -> dict:
        """One person's history (ConnLog.person), with their live connections first. Opening one
        is recorded in the operator log (P11 §6.6) as ``view_history``, by ``actor``."""
        import ipaddress

        kind, _, value = key.partition(":")
        field = {"account": "account", "id": "client_id", "ip": "address", "nick": "nick",
                 "net": "address"}.get(kind)
        if field is None or not value:
            raise ValueError(f"{key!r}: account:<name>, id:<client id>, ip:<address>, "
                             "net:<cidr> or nick:<nick>")
        if kind == "net":
            try:
                net = ipaddress.ip_network(value, strict=False)
            except ValueError:
                raise ValueError(f"{value!r} is not a network (a.b.c.d/n)") from None
            match = lambda r: _in_net(r.get("address"), net)  # noqa: E731
        elif kind in ("account", "nick"):
            match = lambda r: str(r.get(field) or "").casefold() == value.casefold()  # noqa: E731
        else:
            match = lambda r: r.get(field) == value  # noqa: E731
        live = [r for r in self._live_rows() if match(r)]
        self.oplog("view_history", actor or "admin", key, "")
        if self.connlog is not None:
            out = await self.connlog.person(key, limit, offset)
        else:
            out = {"key": key, "total": 0, "history": [], "machines": [], "addresses": [],
                   "nicks": [], "accounts": []}
        return {**out, "online": live, "kept": self.connlog is not None}

    @property
    def asn_enabled(self) -> bool:
        """Whether the operator installed an ASN database (P11 §6.5)."""
        return getattr(self.geo, "asn", None) is not None

    def connections_live(self) -> dict[str, int]:
        """connections.live by proto (analytics, txwtf's name): the open NMDC and NMDCS
        connections, pingers and logins in progress included, and the relay's native
        participants."""
        live = Counter(s.protocol for s in self.sessions.values() if s.state != CLOSED)
        return {"nmdc": live.get("nmdc", 0), "nmdcs": live.get("nmdcs", 0),
                "native": len(self.participants)}

    def public_live(self) -> dict:
        """GET /stats/live (P11 §6.6): :meth:`live_stats`' public part, and the figures txwtf's
        ``GET /stats/public`` has too, under its names: ``live`` (connections and users online)
        and ``countries`` with each one's share of the users online. Countries are listed as
        they are (P11 §6.6), with an unknown one (``ZZ``) in ``other`` as txwtf has it."""
        from .analytics import UNKNOWN_COUNTRY

        out = self.live_stats(private=False)
        by_proto = self.connections_live()
        total = out["totals"]["users"]

        def share(n: int) -> float:
            return n / total if total else 0.0

        rows = [r for r in out.pop("countries") if r["key"] and r["key"] != UNKNOWN_COUNTRY]
        listed = [{"country": r["key"], "users": r["users"], "share": share(r["users"]),
                   "share_bytes": r["share"]} for r in rows]
        other = total - sum(r["users"] for r in listed)
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        out.update({
            "generated_at": now,
            "live": {"connections": sum(by_proto.values()), "users_online": total,
                     "connections_by_proto": by_proto},
            "countries": {"now": {"at": now, "total": total, "countries": listed,
                                  "other": {"users": other, "share": share(other)}}},
        })
        return out

    def live_stats(self, private: bool = True, top: int = 50) -> dict:
        """P11 §6.1's live snapshots, from the users online now. ``private`` adds what only
        operators and admins see (§6.6): modes, region, city, ASN, and addresses with their clone
        groups. Everyone may read the rest: totals, the share distribution, and by country."""
        import statistics

        users = list(self.users.values())
        shares = [(u.info.share if u.info else 0, u.nick) for u in users]
        total = sum(sh for sh, _ in shares)
        biggest = max(shares, default=(0, ""))
        out = {
            "totals": {"users": len(users), "max_users": self.config.max_users,
                       "ops": sum(1 for u in users if u.is_op), "bots": 1,
                       "share": total, "average_share": round(total / len(users)) if users else 0,
                       "name": self.config.name,
                       "uptime": round(time.time() - self.counters.started, 1)},
            "share": {"total": total,
                      "mean": round(total / len(users)) if users else 0,
                      "median": round(statistics.median(sh for sh, _ in shares)) if shares else 0,
                      "max": biggest[0], "max_nick": biggest[1] if users else "",
                      "min": min((sh for sh, _ in shares), default=0),
                      "zero": sum(1 for sh, _ in shares if sh == 0)},
        }

        def by(key) -> list[dict]:
            acc: dict = {}
            for u in users:
                k = key(u)
                n, sh = acc.get(k, (0, 0))
                acc[k] = (n + 1, sh + (u.info.share if u.info else 0))
            rows = [{"key": k, "users": n, "share": sh} for k, (n, sh) in acc.items()]
            rows.sort(key=lambda r: (-r["users"], -r["share"], str(r["key"])))
            return rows[:top]

        out["countries"] = by(lambda u: u.location.country)
        out["country_count"] = len({u.location.country for u in users if u.location.country})
        if not private:
            return out
        modes = Counter(u.mode for u in users)
        out["modes"] = {"active": modes.get(mi.ACTIVE, 0), "passive": modes.get(mi.PASSIVE, 0),
                        "socks5": modes.get(mi.SOCKS5, 0), "unknown": modes.get(mi.UNKNOWN, 0),
                        "relay": 0}  # D6's relay mode is a native client's: none on NMDC yet
        out["regions"] = by(lambda u: f"{u.location.country} {u.location.region}".strip())
        out["cities"] = by(lambda u: ", ".join(x for x in (u.location.city, u.location.region,
                                                           u.location.country) if x))
        if self.asn_enabled:  # without the ASN database there are no ASN rows (P11 §6.5)
            out["asns"] = by(lambda u: f"AS{u.location.asn} {u.location.asn_org}".strip()
                             if u.location.asn else "")
        clones: dict[str, list[str]] = {}
        for u in users:  # IPv6 users by their /64: one host can use any address in it
            clones.setdefault(client_group(u.ip), []).append(u.nick)
        out["addresses"] = sorted(
            ({"address": ip, "users": len(n), "nicks": ", ".join(sorted(n, key=str.casefold)),
              "clone": len(n) > 1} for ip, n in clones.items()),
            key=lambda r: (-r["users"], r["address"]))[:top]
        out["clone_groups"] = sum(1 for n in clones.values() if len(n) > 1)
        return out

    async def history(self, window: str = "1h") -> dict:
        """P11 §6.2 and §6.3 over a console window (analytics.WINDOWS): the named series, the
        users online by country (``sessions.active{country=<cc>}``, the top 20 and ``other``), and
        from the
        connection log, logins by day and hour, session lengths, the client mix and refusals."""
        from .analytics import RESOLUTIONS, key
        from .logstats import summarise

        got = await self.analytics.series(window)
        since, until = got["since"], got["until"]
        if self.connlog is not None:
            rows = await self.connlog.window_rows(since, until)
        else:
            rows = [r for r in self.recent if (r.get("closed_at") or until) >= since]
        rows += [self.log_row(s) for s in self.sessions.values() if s.state != CLOSED]
        if window == "all":  # from the first connection the log has
            since = min((r["opened_at"] for r in rows if r.get("opened_at")), default=since)
            since = max(since, until - 10 * 365 * 86400.0)
        log = summarise(rows, since, until, RESOLUTIONS[got["resolution"]])
        series = got["series"]
        for cc, values in log.pop("countries").items():
            series[key("sessions.active", country=cc)] = {
                "kind": "gauge", "points": [list(p) for p in zip(log["times"], values)]}
        log.pop("times")
        return {**got, "since": since, "series": series, "log": log,
                "kept": self.connlog is not None}

    async def accounts_table(self) -> dict:
        """The registered accounts (P11 §4, §6.4): each with its role, whether it is online and
        with what, its logins, its client ids (machines), and its first and last login."""
        accounts = getattr(self.accounts, "accounts", None)
        if not isinstance(accounts, dict):
            return {"accounts": [], "kept": self.connlog is not None}
        seen = await self.connlog.accounts_seen() if self.connlog is not None else {}
        online = {s.account.casefold(): s for s in self.users.values() if s.account}
        rows = []
        for key, a in sorted(accounts.items()):
            st = seen.get(key, {})
            u = online.get(key)
            row = self.log_row(u) if u is not None else {}
            rows.append({"nick": a["nick"], "role": a["role"], "location_exempt": a["location_exempt"],
                         "online": u is not None, "logins": st.get("logins", 0),
                         "client_ids": st.get("client_ids", 0),
                         "first_seen": st.get("first_seen"), "last_seen": st.get("last_seen"),
                         "address": row.get("address") or st.get("address"),
                         "country": row.get("country") or st.get("country"),
                         "client": row.get("client") or st.get("client"),
                         "share": u.info.share if u is not None and u.info else None,
                         "mode": u.mode if u is not None else "",
                         "online_since": row.get("opened_at")})
        return {"accounts": rows, "kept": self.connlog is not None}

    async def geo_stats(self, days: float = 7.0, top: int = 25) -> dict:
        """Where people connect from: online now (by country, region and city) and over the
        last ``days`` (ConnLog.geo: logins, people and bytes by country, region, city and, with
        the ASN database or rows from it, ASN)."""
        now = time.time()
        live: dict[str, dict] = {}
        for u in self.users.values():
            loc = u.location
            for level, k in (("countries", (loc.country,)), ("regions", (loc.country, loc.region)),
                             ("cities", (loc.country, loc.region, loc.city))):
                d = live.setdefault(level, {})
                d[k] = d.get(k, 0) + 1
        def rows(level, names):
            return [dict(zip(names, k), users=n) for k, n in sorted(
                live.get(level, {}).items(), key=lambda kv: -kv[1])[:top]]
        out = {"online": {"users": len(self.users),
                          "countries": rows("countries", ("country",)),
                          "regions": rows("regions", ("country", "region")),
                          "cities": rows("cities", ("country", "region", "city"))},
               "kept": self.connlog is not None,
               "attribution": self.geo.status()["attribution"]}
        if self.asn_enabled:
            acc: dict = {}
            for u in self.users.values():
                if u.location.asn:
                    k = (u.location.asn, u.location.asn_org)
                    acc[k] = acc.get(k, 0) + 1
            out["online"]["asns"] = [{"asn": k[0], "asn_org": k[1], "users": n} for k, n in sorted(
                acc.items(), key=lambda kv: (-kv[1], kv[0][0]))[:top]]
        if self.connlog is not None:
            out["history"] = await self.connlog.geo(now - max(0.0, days) * 86400.0, now, top)
            if not self.asn_enabled and not out["history"]["asns"]:
                del out["history"]["asns"]
        return out

    # -- the database (D17) -----------------------------------------------------------------------

    async def _snapshot(self, conn) -> dict:
        import sqlalchemy as sa

        from ..db.models import Connection

        snap = {"bans": await Bans.fetch(conn), "documents": await Documents.fetch(conn)}
        if hasattr(self.accounts, "fetch") and getattr(self.accounts, "db", None) is self.db:
            snap["accounts"] = await self.accounts.fetch(conn)
        if self.connlog is not None:
            t = Connection.__table__
            q = sa.select(t).order_by(t.c.opened_at.desc(), t.c.id.desc()).limit(RECENT)
            snap["recent"] = [dict(r._mapping) for r in await conn.execute(q)]
        return snap

    def _apply(self, snap: dict) -> None:
        self.bans.load(snap["bans"])
        self.documents.load(snap["documents"])
        self.topic = self.documents.topic(self.config.topic)
        nick = self.documents.setting("bot_nick", self.config.bot_nick)
        description = self.documents.setting("bot_description", self.config.bot_description)
        if (nick, description) != (self.config.bot_nick, self.config.bot_description):
            try:  # what an admin set wins over the configured bot (P3 §4)
                self.set_bot(nick, description, store=False)
            except ValueError as e:
                log.warning("the stored bot nick %r can't be used (%s): keeping %r", nick, e,
                            self.config.bot_nick)
        stored = {}  # an admin's password settings (P2 §4) win over the configured ones too
        tls = self.documents.setting("password_requires_tls", "")
        if tls in ("0", "1"):
            stored["password_requires_tls"] = tls == "1"
        if "plain_password_warning" in self.documents.settings:
            stored["plain_password_warning"] = self.documents.setting("plain_password_warning", "")
        if stored:
            self.config = self.config.with_(**stored)
        if "accounts" in snap:
            self.accounts.load(snap["accounts"])
        self.recent.clear()
        self.recent.extend(reversed(snap.get("recent", [])))

    def load(self) -> None:
        """Read the bans, documents, topic, accounts and recent connections from the database:
        at startup, before the hub serves (it waits for the database)."""
        if self.db is not None:
            self._apply(self.db.read_sync(self._snapshot))

    async def load_async(self) -> None:
        if self.db is not None:
            self._apply(await self.db.read(self._snapshot))

    # -- settings, for the admin console (C1, CLIENT_UI.md §4.9) ----------------------------------

    # What an admin may change while the hub runs, and how each value is read.
    SETTABLE = {
        "name": str, "topic": str, "description": str,
        "allow_guests": "bool", "kick_notice_all": "bool", "public_lists": "list",
        "bot_nick": "bot", "bot_description": "bot",
        "hub_icon_url": "image_url", "hub_logo_url": "image_url", "hub_category": "category",
        "location_policy": str, "location_countries": "list", "location_unknown": str,
        "location_exempt": "list", "location_exempt_accounts": "list",
        "dc_proxy": "bool", "dc_proxy_slots": "int", "dc_proxy_downloads": "int",
        "dc_proxy_rate": "int",
        "password_requires_tls": "bool", "plain_password_warning": "plain_warning",
        "media_relay": "bool", "media_relay_ticket_seconds": "media_number",
        "media_relay_tickets": "media_number", "media_relay_concurrent": "media_number",
        "media_relay_hourly_bytes": "media_number", "media_relay_image_max": "media_number",
        "media_relay_video_max": "media_number", "media_relay_redirects": "media_number",
        "media_relay_types": "media_types", "media_relay_ports": "media_ports",
        "media_relay_deny": "media_networks",
    }

    def settings(self) -> dict:
        """The hub's settings as the admin console shows them (STATE.md "Admin")."""
        c, lim = self.config, self.limits
        p = self.policy
        return {
            "name": c.name, "topic": self.topic, "description": self.listed_description(),
            "name_warning": "the name holds ' - ': EiskaltDC++ and hub lists show only what comes "
                            "before it" if " - " in c.name else "",
            "bot_nick": c.bot_nick, "bot_description": c.bot_description,
            "hub_id": c.hub_id, "transport": c.transport, "max_users": c.max_users,
            "min_share": c.min_share, "min_slots": c.min_slots, "max_hubs": c.max_hubs,
            "allow_guests": c.allow_guests, "kick_notice_all": c.kick_notice_all,
            "client_labels": c.client_labels,
            "zpipe": c.zpipe, "public_address": c.public_address,
            "public_lists": list(c.public_lists),
            "hub_icon_url": c.hub_icon_url, "hub_logo_url": c.hub_logo_url,
            "hub_category": c.hub_category, "encoding": self.encoding_name(),
            "limits": {k: getattr(lim, k) for k in ("login_timeout", "online_message_max",
                                                     "chat_lines", "chat_window", "search_count",
                                                     "search_window", "output_queue_max")},
            "tls": {"nmdcs_address": self.nmdcs_url(), "keyprint": self.keyprint,
                    "tls_required": c.tls_required,
                    "password_requires_tls": c.password_requires_tls,
                    "plain_password_warning": c.plain_password_warning,
                    "txwtf_host": self.txwtf_host},
            "policy": {"mode": p.mode, "countries": sorted(p.countries),
                       "exempt": [str(n) for n in p.exempt], "unknown": p.unknown,
                       "exempt_roles": sorted(p.exempt_roles),
                       "exempt_accounts": sorted(c.location_exempt_accounts),
                       "geo": self.geo.status()},
            "dc_proxy": {"on": c.dc_proxy, "running": bool(self.dc is not None and self.dc.on),
                         "address": self.dc.address if self.dc is not None else "",
                         "p2p_tls": c.p2p_tls, "slots": c.dc_proxy_slots,
                         "downloads": c.dc_proxy_downloads, "connects": c.dc_proxy_connects,
                         "rate": c.dc_proxy_rate,
                         "proxies": len(self.dc.proxies) if self.dc is not None else 0},
            "media_relay": MediaSettings.of(c).as_dict(),
            "settable": sorted(self.SETTABLE),
        }

    def set_setting(self, key: str, value, by: str = "") -> dict:
        """An admin's change to one setting (SETTABLE), checked as at start: a location policy
        that could not work is refused, as LocationPolicy.from_config and check_ready refuse it."""
        kind = self.SETTABLE.get(key)
        if kind is None:
            raise ValueError(f"{key!r} cannot be changed while the hub runs")
        if key == "public_lists":
            from ..hublist.public import parse_sources
            items = value if isinstance(value, list) else str(value).split(",")
            parse_sources(x for x in items if str(x).strip())  # ValueError: refused
        if kind == "bool":
            v = value if isinstance(value, bool) else str(value).strip().lower() in (
                "1", "true", "yes", "on")
        elif kind == "list":
            items = value if isinstance(value, list) else str(value).split(",")
            v = tuple(str(x).strip() for x in items if str(x).strip())
        elif kind == "image_url":
            from .config import check_image_url
            v = check_image_url(str(value), key)
        elif kind == "category":
            from .config import check_category
            v = check_category(str(value))
        elif kind == "int":
            try:
                v = int(value)
            except (TypeError, ValueError):
                raise ValueError(f"{key}: a whole number") from None
            if v < 0 or (key in ("dc_proxy_slots", "dc_proxy_downloads") and v < 1):
                raise ValueError(f"{key}: {v} is out of range")
        elif kind == "media_number":
            from .config import check_media_number
            v = check_media_number(key, value)
        elif kind == "plain_warning":
            from .config import check_plain_password_warning
            v = check_plain_password_warning(value)
        elif kind in ("media_types", "media_ports", "media_networks"):
            from .. import media
            v = {"media_types": media.check_types, "media_ports": media.check_ports,
                 "media_networks": media.check_networks}[kind](value)
        else:
            v = str(value)
        if kind == "bot":
            return self.set_bot(**{key[len("bot_"):]: str(value)}, by=by)
        if key == "topic":
            self.set_topic(v)
        else:
            cfg = self.config.with_(**{key: v})
            if key.startswith("location_"):
                policy = LocationPolicy.from_config(cfg)  # ValueError: refused, nothing changed
                if policy.on and not self.geo.status()["loaded"]:
                    raise ValueError("the location policy needs the GeoLite2 database loaded")
                self.policy = policy
            self.config = cfg
            if key in documents_mod.SETTINGS:  # kept with the documents: it outlives a restart
                self.documents.set_setting(key, ("1" if v else "0") if isinstance(v, bool) else v, by)
            self._dirty()
            if key.startswith("dc_proxy") and self.dc is not None:
                self.dc.settings_changed()
            if key == "allow_guests" and self.on_rescope is not None:
                self.on_rescope()  # what guests' connections read follows it (scope.py)
        self.oplog("set", by or "admin", key, json_text(v))
        return self.settings()

    def set_document(self, name: str, text: str, by: str = "") -> dict:
        """An operator's edit of the message of the day or the rules: stored, and published."""
        doc = self.documents.set(name, text, by)
        self._dirty()
        log.info("document %s edited%s", name, f" by {by}" if by else "")
        return doc

    def _oplist(self) -> str:
        ops = [self.config.bot_nick] + [u.nick for u in self.users.values() if u.is_op]
        return "$OpList " + "".join(f"{n}$$" for n in ops) + "|"

    def _send_oplist_all(self) -> None:
        self.broadcast(self._oplist())

    def _send_user_list(self, s: Session) -> None:
        """The user list for ``s`` (P2 §6), written as one run of bytes."""
        parts: list[bytes] = []
        if "NoHello" in s.supports or "NoGetINFO" in s.supports:
            if "NoHello" not in s.supports:
                parts.append(self._nicklist())
            parts.append(self.bot_info)
            parts.extend(u.info_bytes for u in self.users.values())
            parts.extend(self.participant_bytes.values())
            self.counters.add("myinfo_out", len(self.users) + len(self.participant_bytes))
        else:
            parts.append(self._nicklist())
        parts.append(self._enc(self._oplist()))
        if "BotList" in s.supports:
            parts.append(self._enc(f"$BotList {self.config.bot_nick}$$|"))
        if "UserIP2" in s.supports:
            if s.is_op:
                ips = "$$".join(f"{u.nick} {u.ip}" for u in self.users.values())
                parts.append(self._enc(f"$UserIP {ips}|"))
            else:
                parts.append(self._enc(f"$UserIP {s.nick} {s.ip}|"))
        self._write(s, self._maybe_zpipe(s, b"".join(parts)))

    def _maybe_zpipe(self, s: Session, data: bytes) -> bytes:
        """``data`` as one ZPipe0 block for a client that listed ZPipe0 (P7 §3), when the hub is
        set to compress and ``data`` is large enough; else as it is."""
        mode = self.config.zpipe
        if mode == "off" or "ZPipe0" not in s.supports or len(data) < self.config.zpipe_min:
            return data
        z = zlib.compress(data, 6)  # one complete stream: its end returns to plain messages
        self.counters.add("zpipe_blocks")
        self.counters.add("zpipe_saved", len(data) - len(z))
        if mode == "zon-blob":  # the probe's other framing: no client takes it
            return b"$ZOn " + z + b"|"
        return b"$ZOn|" + z  # "on" (or "zon")

    def _nicklist(self) -> bytes:
        nicks = ([self.config.bot_nick] + [u.nick for u in self.users.values()]
                 + [p.name for p in self.participants.values()])
        return self._enc("$NickList " + "".join(f"{n}$$" for n in nicks) + "|")

    def _get_info(self, s: Session, text: str) -> None:
        other = text[len("$GetINFO "):-1].split(" ")[0]
        k = nick_key(other)
        if k == self.bot_key:
            self._write(s, self.bot_info)
            return
        u = self.users.get(k)
        if u is not None:
            self._write(s, u.info_bytes)
        elif k in self.participant_bytes:
            self._write(s, self.participant_bytes[k])

    # -- chat (P3) ---------------------------------------------------------------------------------

    def _sender_ok(self, s: Session, nick: str) -> bool:
        if nick == s.nick:
            return True
        s.bad_lines += 1
        self.counters.drop("wrong_sender")
        if s.bad_lines >= self.limits.bad_sender_lines:
            self.close(s, "messages under another nick")
        return False

    def _chat(self, s: Session, text: str) -> None:
        end = text.find("> ")
        if end < 0:
            end = text.find(">")
            if end < 0:
                self._malformed(s, "bad_chat")
                return
        if not self._sender_ok(s, text[1:end]):
            return
        body = text[end + 2:-1] if text[end + 1:end + 2] == " " else text[end + 1:-1]
        if body.startswith("+") or (body.startswith("!") and s.is_op):
            self.counters.add("commands")
            self._command(s, body, private=False)
            return
        if len(self._enc(body)) > self.limits.chat_text_max:
            self.counters.drop("chat_too_long")
            self.bot_say(s, f"Message not sent: longer than {self.limits.chat_text_max} bytes.")
            return
        if not s.chat_rate.allow(self.clock()):
            self.counters.drop("chat_rate")
            self.bot_say(s, "Message not sent: you are sending too fast.")
            return
        self.counters.add("chat")
        n = self.group_send(ALL, self._enc(text))  # the sender too (P3 §1)
        self.log_chat(s.nick, unescape(body), "me" if body.startswith("/me ") else "chat")
        self.counters.add("chat_fanout", n)
        if self.bridge is not None:
            self.bridge.chat(s, body)

    def _to(self, s: Session, text: str) -> None:
        # $To: <target> From: <sender> $<<sender>> text|
        m = re.match(r"\$To: (\S+) From: (\S+) \$<([^>]*)> ?", text)
        if m is None:
            self._malformed(s, "bad_to")
            return
        target, sender, inner = m.group(1), m.group(2), m.group(3)
        if not self._sender_ok(s, sender) or not self._sender_ok(s, inner):
            return
        body = text[m.end():-1]
        k = nick_key(target)
        if k == self.bot_key:
            self.counters.add("commands")
            self._command(s, body, private=True)
            return
        if len(self._enc(body)) > self.limits.pm_text_max:
            self.counters.drop("pm_too_long")
            self.bot_pm(s, f"Message to {target} not sent: longer than "
                           f"{self.limits.pm_text_max} bytes.")
            return
        u = self.users.get(k)
        # DM3a: from an NMDC TX.WTF login to a TX.WTF account (an NMDC login, a relay client acting
        # as one, a DC proxy, an account not on the hub): the TX.WTF conversation between them,
        # which also delivers it here once TX.WTF has taken it (txwtf_dms.py)
        if self.txwtf_dms is not None and self.txwtf_dms.bridges(s, k, target):
            self._txwtf_pm(s, u, k, target, body, text)
            return
        # A room user who wrote by room DM (the bridge knows its pid) can read one back, whatever
        # its label; then a listed relay client (Hub._pm_participant).
        if u is None and self.bridge is not None and self.bridge.pm(s, target, body):
            return
        if u is None and k in self.participants:
            self._pm_participant(s, self.participants[k], body)
            return
        if u is None and self.is_app_user(target):
            # P3 §5: the app can't read room DMs until libcvc gives a relay-joined document its
            # chat verbs (transfix/libcvc#1655), so say so, rather than "not online".
            self.counters.drop("pm_participant")
            self.bot_pm(s, f"{target} is on the sublevels app and can't receive private "
                           "messages yet.")
            return
        if u is None and self.txwtf_dms is not None and self.txwtf_dms.grant(s) is not None:
            # DM3a: a TX.WTF login's message to a name the reserved list doesn't hold, which may
            # still be an account's (one made in the last seconds, before the list is read again,
            # or an external TX.WTF's, with no list): TX.WTF says (GET /user/by-username/), and
            # one that isn't gets "not online" as before
            self._txwtf_pm(s, u, k, target, body, text)
            return
        if u is None:
            self.counters.drop("pm_offline")
            self.bot_pm(s, f"{target} is not online.")
            return
        if not s.pm_rate.allow(self.clock()):
            self.counters.drop("pm_rate")
            self.bot_pm(s, "Message not sent: you are sending too fast.")
            return
        self.counters.add("pm")
        if s.is_op:  # the reason a $Kick that follows it gives (P6 §2)
            s.last_pm[u.key] = (self.clock(), body)
            if len(s.last_pm) > 64:
                s.last_pm.pop(next(iter(s.last_pm)))
        self.send(u, text)

    def _txwtf_pm(self, s: Session, u: Session | None, k: str, target: str, body: str,
                  text: str) -> None:
        """``s``'s ``$To:`` into its TX.WTF conversation with ``target`` (txwtf_dms.py), under the
        hub's PM rate."""
        if not s.pm_rate.allow(self.clock()):
            self.counters.drop("pm_rate")
            self.bot_pm(s, "Message not sent: you are sending too fast.")
            return
        if u is not None and s.is_op:  # the reason a $Kick that follows it gives (P6 §2)
            s.last_pm[u.key] = (self.clock(), body)
            if len(s.last_pm) > 64:
                s.last_pm.pop(next(iter(s.last_pm)))
        self.txwtf_dms.send(s, k, target, body, text)

    def _command(self, s: Session, body: str, private: bool) -> None:
        self.ops.command(s, body, private)  # P6 §3

    # -- operators (P6) ----------------------------------------------------------------------------

    def _set_role(self, s: Session) -> None:
        role_of = getattr(self.accounts, "role", None)
        if role_of is not None:
            s.role = role_of(s.nick)
        else:
            s.role = "op" if self.accounts.is_operator(s.nick) else "user"
        s.is_op = s.role in ("op", "admin")

    def refresh_roles(self) -> None:
        """The accounts changed: online users get their new roles, and, if one changed, the
        operator list and their menus again (P6 §5)."""
        changed = False
        for u in list(self.users.values()):
            if not u.account:
                continue
            old = u.role
            if not self.accounts.is_registered(u.nick):
                u.role, u.is_op = "user", False
            else:
                self._set_role(u)
            if u.role != old:
                changed = True
                self._regroup(u)
                if u.is_op and old == "user":
                    self.send(u, f"$LogedIn {u.nick}|")
                if "UserCommand" in u.supports:
                    for line in self.ops.menus(u.role):
                        self.send(u, line)
                self.oplog("role", "accounts", u.nick, f"{old} -> {u.role}")
        if changed:
            self._send_oplist_all()

    def check_ready(self) -> None:
        """Raise ValueError if the hub would not do what its settings say: a location policy whose
        database did not load would place no address, and so admit (or refuse) everyone. At run
        time a file that goes missing or bad keeps the database already loaded (GeoDB)."""
        if self.policy.on and not self.geo.status()["loaded"]:
            raise ValueError(f"the location policy is {self.policy.mode}, but the GeoLite2 "
                             f"database did not load from {self.config.geoip_db!r} "
                             f"({self.geo.status()['error']})")

    def _refuse_location(self, s: Session, why: str) -> None:
        """D12: one line saying why, the close, and the operator log."""
        self.bot_say(s, why)
        self._refused(s, "location")
        self.close(s, f"location policy ({s.location.country or 'unknown'})")
        self.oplog("refused_location", "hub", s.nick or s.ip, why, address=s.ip,
                   country=s.location.country)

    def _refuse_ban(self, s: Session, ban) -> None:
        """P6 §4: one line, then the close; past three tries a minute from an address, no line."""
        now = self.clock()
        key = client_group(s.ip)
        w = self._ban_hits.get(key)
        if w is None:
            if len(self._ban_hits) > 4096:
                self._ban_hits.clear()
            w = self._ban_hits[key] = Window(3, 60.0)
        if w.allow(now):
            self.bot_say(s, f"You are banned {until_text(ban)} because: {ban.reason}")
        self._refused(s, "banned")
        self.close(s, f"banned (#{ban.id} {ban.target})")
        self.oplog("refused_ban", "hub", s.nick or s.ip, ban.reason, ban=ban.id, address=s.ip)

    def oplog(self, action: str, actor: str, target: str, reason: str = "", *,
              duration: float | None = None, **extra) -> dict:
        """P6 §7: one operator action, or a refusal by ban or location policy."""
        entry = {"at": round(time.time(), 3), "hub": self.config.hub_id, "action": action,
                 "actor": actor, "target": target, "reason": reason, "duration": duration,
                 "extra": extra}
        self.actions.append(entry)
        self.counters.add(f"op_{action}")
        if self.connlog is not None:
            self.connlog.record_action(entry)
        if not action.startswith("refused_"):
            log.info("operator %s: %s %s%s", actor, action, target,
                     f" ({reason})" if reason else "")
        return entry

    def hub_name_line(self, full: bool = True) -> str:
        """``$HubName <name> - <topic>|`` (P2 §7), to every client after login: EiskaltDC++ splits
        the name at the first `` - ``, and without one keeps only the first word as the name. With
        no topic, the description stands in; with neither, the name alone. ``full=False``: the
        name alone, the one sent with ``$Lock``, which hub lists' pingers take as the name."""
        extra = self.topic or self.config.description
        name = escape(self.config.name)
        return f"$HubName {name} - {escape(extra)}|" if extra and full else f"$HubName {name}|"

    def _topic_line(self, s: Session) -> str:
        """The hub's name and topic for ``s``: ``$HubName``, and ``$HubTopic`` too for a client that
        listed ``HubTopic`` (P2 §7)."""
        if "HubTopic" in s.supports and self.topic:
            return self.hub_name_line() + f"$HubTopic {escape(self.topic)}|"
        return self.hub_name_line()

    def set_topic(self, text: str) -> None:
        """An admin's !topic: kept, and sent to everyone (P6 §3)."""
        self.topic = text
        self.documents.set_topic(text)
        for u in self.users.values():
            self.send(u, self._topic_line(u))
        self._dirty()

    # -- the hub bot (P3 §4) ------------------------------------------------------------------------

    def set_bot(self, nick: str | None = None, description: str | None = None, *,
                by: str = "", store: bool = True) -> dict:
        """An admin's change to the bot's nick or description (P3 §4, P6 §3): checked as a nick
        (P2 §3: valid, not online, not registered), kept in the database, and sent live: on a
        rename everyone gets ``$Quit <old>``, the bot's new ``$MyINFO``, ``$OpList`` and, for
        BotList clients, ``$BotList``; a new description, the new ``$MyINFO``."""
        old = self.config.bot_nick
        changes = {}
        if nick is not None and nick.strip() != old:
            nick = nick.strip()
            if nick_key(nick) != self.bot_key:  # not a change of case only
                why = self.nick_problem(nick)
                if not why and self.accounts.is_registered(nick):
                    why = "registered"
                if not why and nick_key(nick) in {nick_key(u.nick) for u in self.users.values()}:
                    why = "taken"
                if why:
                    raise ValueError(f"{nick!r} can't be the bot's nick ({why})")
            changes["bot_nick"] = nick
        if description is not None and description != self.config.bot_description:
            description = description.replace("\r", " ").replace("\n", " ").strip()
            if len(description) > 256:
                raise ValueError("the bot's description is at most 256 characters")
            changes["bot_description"] = description
        if not changes:
            return self.settings()
        self.config = self.config.with_(**changes)
        self._bot_changed()
        if "bot_nick" in changes:
            self.broadcast(f"$Quit {old}|")
            self.group_send(ALL, self.bot_info)
            self._send_oplist_all()
            botlist = self._enc(f"$BotList {self.config.bot_nick}$$|")
            for u in self.users.values():
                if "BotList" in u.supports:
                    self._write(u, botlist)
        else:
            self.group_send(ALL, self.bot_info)
        for key, value in changes.items():
            if store:
                self.documents.set_setting(key, value, by)
                self.oplog("set", by or "admin", key, value)
        self._dirty()
        return self.settings()

    def _op_command(self, s: Session, text: str, silent: bool) -> None:
        """``$Kick <victim>|`` and ``$Close <victim>|`` (P6 §2)."""
        name = "$Close " if silent else "$Kick "
        victim = text[len(name):-1].strip()
        if not s.is_op:
            self.counters.drop("kick_not_op")
            self.bot_say(s, "You are not an operator.")
            return
        reason = ""
        last = s.last_pm.get(nick_key(victim))
        if last is not None and self.clock() - last[0] <= 10.0:
            from .codec import unescape
            reason = unescape(last[1])
        try:
            self.ops.kick(s.nick, s.role, victim, reason, silent=silent)
        except OpError as e:
            self.bot_say(s, str(e))

    def _kick(self, s: Session, text: str) -> None:
        self._op_command(s, text, silent=False)

    def _close_cmd(self, s: Session, text: str) -> None:
        self._op_command(s, text, silent=True)

    def _op_force_move(self, s: Session, text: str) -> None:
        """``$OpForceMove $Who:<victim>$Where:<address>$Msg:<reason>|`` (P6 §2)."""
        if not s.is_op:
            self.counters.drop("kick_not_op")
            self.bot_say(s, "You are not an operator.")
            return
        fields = {}
        for part in text[len("$OpForceMove "):-1].split("$"):
            k, sep, v = part.partition(":")
            if sep:
                fields[k] = v
        if not fields.get("Who") or not fields.get("Where"):
            self._malformed(s, "bad_opforcemove")
            return
        from .codec import unescape
        try:
            self.ops.redirect(s.nick, s.role, fields["Who"], unescape(fields["Where"]),
                              unescape(fields.get("Msg", "")))
        except OpError as e:
            self.bot_say(s, str(e))

    # -- search (P4) -------------------------------------------------------------------------------

    @staticmethod
    def query_ok(query: str) -> bool:
        parts = query.split("?", 4)
        if len(parts) != 5:
            return False
        limit, ismax, size, kind, pattern = parts
        if limit not in ("T", "F") or ismax not in ("T", "F") or not size.isdigit():
            return False
        if not (len(kind) == 1 and "1" <= kind <= "9"):
            return False
        if kind == "9":
            return _TTH.fullmatch(pattern) is not None
        return True

    def _search(self, s: Session, text: str) -> None:
        if "ChatOnly" in s.supports:
            self.close(s, "$Search from a ChatOnly client")
            return
        rest = text[len("$Search "):-1]
        addr, sep, query = rest.partition(" ")
        if not sep or not self.query_ok(query):
            self._malformed(s, "bad_search")
            return
        now = self.clock()
        if not s.is_op and not s.search_rate.allow(now):
            self.counters.drop("search_rate")
            if now - s.search_notice >= self.limits.search_notice_interval:
                s.search_notice = now
                self.bot_say(s, "Searches are being dropped: you are searching too often.")
            return
        if addr.startswith("Hub:"):
            if addr[4:] != s.nick:
                self.counters.drop("search_nick")
                return
            out = text
            group = SEARCH_ACTIVE
            self.counters.add("search_passive")
        else:
            _, colon, port = addr.rpartition(":")
            if not colon or not port.isdigit() or not 1 <= int(port) <= 65535:
                self.counters.drop("search_port")
                return
            out = f"$Search {_address(s.ip, port)} {query}|"
            if out != text:
                self.counters.add("search_rewritten")
            group = SEARCH
            self.counters.add("search_active")
        s.last_search = now
        s.sr_sent.clear()
        n = self.group_send(group, self._enc(out), s)
        self.counters.add("search_fanout", n)
        if self.dc is not None:  # the DC proxies' shares answer too (F2, P8 §7)
            if addr.startswith("Hub:"):
                self.dc.search_in(query, reply_to=s)
            else:
                self.dc.search_in(query, address=(s.ip, int(port)))

    def _sr(self, s: Session, text: str) -> None:
        rest = text[len("$SR "):-1]
        source, sep, _ = rest.partition(" ")
        if not sep or source != s.nick:
            self.counters.drop("sr_source")
            return
        cut = rest.rfind("\x05")
        if cut < 0 or rest.count("\x05") < 2 or cut == len(rest) - 1:
            self.counters.drop("sr_no_target")  # an active search's result, or no target
            return
        target = rest[cut + 1:]
        u = self.users.get(nick_key(target))
        if u is None:
            proxy = self._proxy(target)
            if proxy is not None:  # a result for a DC proxy's search (P5 §6.2)
                self.dc.sr(proxy, s, rest[:cut])
                return
            self.counters.drop("sr_offline")
            return
        if self.clock() - u.last_search > self.limits.sr_window:
            self.counters.drop("sr_late")
            return
        sent = u.sr_sent.get(s.key, 0)
        if sent >= self.limits.sr_per_target:
            self.counters.drop("sr_limit")
            return
        u.sr_sent[s.key] = sent + 1
        self.counters.add("sr")
        self.send(u, f"$SR {rest[:cut]}|")

    # -- connection signalling (P5) ----------------------------------------------------------------

    def _proxy(self, nick: str):
        """The listed DC proxy (P5 §6) with this nick, if any."""
        if self.dc is None:
            return None
        p = self.participants.get(nick_key(nick))
        return self.dc.get(p.name) if p is not None and p.proxy else None

    def proxy_search(self, proxy, query: str) -> int:
        """A DC proxy's search for its client (P5 §6.3, P4 §1): active, from the proxy's own
        address (no rewrite: it is the hub's), to every user who takes searches, passive ones
        included; returns how many it went to. With an IPv6 proxy address too, a user on IPv6 is
        given that one, so its UDP results come from the address its hub connection has."""
        if not self.query_ok(query):
            raise ValueError("a malformed search")
        self.counters.add("search_active")
        v6 = getattr(self.dc, "address6", "")
        if not v6:
            n = self.group_send(SEARCH, self._enc(f"$Search {self.dc.address} {query}|"))
        else:
            n = 0
            for u in list(self.members[SEARCH]):
                if u.state != CLOSED:
                    self.send(u, f"$Search {self.dc.address_for(u.ip)} {query}|")
                    n += 1
        self.dc.search_in(query, searcher_proxy=proxy)
        self.counters.add("search_fanout", n)
        return n

    def _remote(self, s: Session, nick: str) -> Session | None:
        k = nick_key(nick)
        if k == s.key or k == self.bot_key:
            return None
        return self.users.get(k)

    def _ctm_allowed(self, s: Session, remote: Session) -> bool:
        now = self.clock()
        per = s.ctm_remote.get(remote.key)
        if per is None:
            per = s.ctm_remote[remote.key] = Window(self.limits.ctm_per_remote,
                                                    self.limits.ctm_window)
            if len(s.ctm_remote) > 256:  # forget remotes with nothing in their window
                cut = now - self.limits.ctm_window
                for k in [k for k, w in s.ctm_remote.items() if not w.times or w.times[-1] <= cut]:
                    del s.ctm_remote[k]
        if not s.ctm_rate.room(now) or not per.room(now):
            self.counters.drop("ctm_rate")
            return False
        s.ctm_rate.allow(now)
        per.allow(now)
        return True

    def _connect_to_me(self, s: Session, text: str) -> None:
        parts = text[len("$ConnectToMe "):-1].split(" ")
        if len(parts) == 2:
            sender, (remote_nick, addr) = None, parts
        elif len(parts) == 3:
            sender, remote_nick, addr = parts
            if sender != s.nick:
                self.counters.drop("ctm_sender")
                return
        else:
            self._malformed(s, "bad_ctm")
            return
        remote = self._remote(s, remote_nick)
        proxy = self._proxy(remote_nick) if remote is None else None
        if remote is None and proxy is None:
            self.counters.drop("ctm_remote")
            return
        _, colon, portpart = addr.rpartition(":")
        m = _PORT.fullmatch(portpart) if colon else None
        if m is None or not 1 <= int(m.group(1)) <= 65535:
            self.counters.drop("ctm_port")
            return
        if not self._ctm_allowed(s, remote or proxy):
            return
        if proxy is not None:
            # to a DC proxy: it connects out to the address the hub sees for S (P5 §6.2); the
            # NAT-traversal suffixes N and R are ignored (P8 §2.6)
            if m.group(2) not in ("", "S"):
                self.counters.drop("ctm_suffix")
                return
            self.counters.add("ctm")
            self.dc.ctm(s, proxy, s.ip, int(m.group(1)), m.group(2) == "S")
            return
        where = _address(s.ip, m.group(1)) + m.group(2)
        if self.ctm_hook is not None:
            where = self.ctm_hook(s, remote, s.ip, int(m.group(1)), m.group(2)) or where
        head = f"$ConnectToMe {sender} " if sender else "$ConnectToMe "
        self.counters.add("ctm")
        self.send(remote, f"{head}{remote_nick} {where}|")

    def _rev_connect_to_me(self, s: Session, text: str) -> None:
        parts = text[len("$RevConnectToMe "):-1].split(" ")
        if len(parts) != 2 or parts[0] != s.nick:
            self.counters.drop("rctm_sender")
            return
        remote = self._remote(s, parts[1])
        if remote is None:
            proxy = self._proxy(parts[1])
            if proxy is not None and self._ctm_allowed(s, proxy):
                self.counters.add("rctm")
                self.dc.rctm(s, proxy)  # the hub answers for it (P5 §6.2)
                return
            if proxy is None:
                self.counters.drop("rctm_remote")
            return
        if s.passive and remote.passive:
            # NAT traversal between two passive users is To capture (P5 §2): not forwarded yet.
            self.counters.drop("rctm_both_passive")
            self.bot_say(s, f"{remote.nick} is passive too: neither of you can accept a "
                            "connection, so no transfer is possible.")
            return
        if not self._ctm_allowed(s, remote):
            return
        self.counters.add("rctm")
        self.send(remote, text)

    _handlers: dict[str, tuple[frozenset, Callable]] = {}

    # -- state for native clients and operators ----------------------------------------------------

    @property
    def tree_path(self) -> str:
        return f"{NAMESPACE}.hubs.{self.config.hub_id}"

    def log_chat(self, nick: str, text: str, kind: str = "chat") -> None:
        """One main-chat line, for the published log (kind: chat, me, bot or bridged)."""
        self.chat_seq += 1
        self.chat_log.append({"seq": self.chat_seq, "time": round(time.time(), 3), "nick": nick,
                              "text": text, "kind": kind})
        self._dirty()

    def native_name(self, principal: dict, wanted: str = "",
                    client: dict | None = None) -> tuple[str, str]:
        """The name a native client chats as, and why it can't have ``wanted`` ("" when it can).
        An account is its username. A guest (allow_guests) names itself: the relay's
        ``guest-<hex>`` to start with, then any name an NMDC nick could be (P2 §3) that isn't a
        registered account's (P2 §4) or an online NMDC user's. Two active guests can't share one:
        the relay's registry keeps names unique (the client takes it there too, server.set). The
        hub can't tell a guest's new connection from another guest's (a guest's principal is its
        connection's until IDENTITY.md L1), so it doesn't try. ``client``: the caller's registry
        record (``ctx.client``, ID4c), by which a listed participant holding ``wanted`` is the
        caller's own entry, not someone else's (its label may not be its hello's yet)."""
        pid = str(principal.get("id") or "")
        if pid.startswith(("txwtf:", "account:")):  # an account: its own name
            return str(principal.get("name") or pid), ""
        if not self.config.allow_guests:
            return "", "this hub is for registered users only: sign in to chat"
        pid = self.name_key(principal)
        wanted = wanted.strip()
        if not wanted:
            have = self.native_names.get(pid)
            return (have, "") if have else ("", "choose a name first")
        k = nick_key(wanted)
        why = self.nick_problem(wanted, relay=False) if len(wanted) <= 32 else "length"
        if why == "taken" or k in {nick_key(u.nick) for u in self.users.values()}:
            why = "taken by a user online"
        elif not why and "@" in wanted and not self.name_owned(wanted):
            from ..reserved import AT_REFUSAL
            return "", AT_REFUSAL  # P2 §3 (D19): `@` is for a federated server's account
        elif not why and self.reserved is not None and self.reserved.holds(wanted):
            from ..reserved import refusal
            return "", refusal(wanted)  # P2 §3: a TX.WTF account's username (its accounts, #112)
        elif not why and self.accounts.is_registered(wanted):
            why = "registered: sign in to use it"
        elif not why and k in self.participants and self.participants[k].label == "cyprty" \
                and not self._own_entry(self.participants[k], client):
            # a conference client's relay name: it never takes a name at the hub, so whoever asks
            # for it here is someone else (D18). Not the caller's own entry, listed before its
            # hello (the app asks for its name first, sublevels.nick, then says hello)
            why = "taken by a user online"
        if why:
            return "", f"{wanted!r} can't be used ({why})"
        if len(self.native_names) > 4096 and pid not in self.native_names:
            self.native_names.pop(next(iter(self.native_names)))
        self.native_names[pid] = wanted
        return wanted, ""

    @staticmethod
    def name_key(principal: dict) -> str:
        """Whose name a guest chats under (native_names): its principal's, or, for a TX.WTF guest
        a relay connection is linked to (DM3c), that connection's, so the name it chose before the
        link stays its own after it."""
        from ..identity import TXWTF_GUEST

        pid = str(principal.get("id") or "")
        return str(principal.get("via") or pid) if pid.startswith(TXWTF_GUEST) else pid

    @staticmethod
    def _own_entry(p, client: dict | None) -> bool:
        """Whether participant P is the caller's own registry entry (its record, ctx.client)."""
        cid = str((client or {}).get("client_id") or "")
        return bool(cid) and p.client_id == cid

    def is_app_user(self, name: str) -> bool:
        """Whether ``name`` is a sublevels app user's: a guest's chosen name, or a name that has
        spoken through sublevels.say. (pycvc 4.0.11 tells the program nothing when a relay
        connection closes, so this may still be true of one who has left.)"""
        k = name.casefold()
        return k in self.app_speakers or any(n.casefold() == k for n in self.native_names.values())

    def say_native(self, principal: dict, text: str, name: str = "",
                   client: dict | None = None) -> dict:
        """A native client's main-chat line (sublevels.say): through the room bridge, as the
        conference room's users speak in NMDC (``[room]name``, a prefix no NMDC nick may take),
        under the hub's chat limits. An account speaks as its username; a guest as the name it
        chose (``name``, checked by native_name), when the hub takes guests."""
        if self.bridge is None:
            return {"ok": False, "error": "this hub has no room bridge to speak through"}
        who, why = self.native_name(principal, name, client)
        if why:
            return {"ok": False, "error": why}
        text = text.replace("\r", " ").replace("\n", " ").strip()
        if not text:
            return {"ok": False, "error": "nothing to say"}
        if len(self._enc(text)) > self.limits.chat_text_max:
            return {"ok": False, "error": f"longer than {self.limits.chat_text_max} bytes"}
        key = str(principal["id"])
        rate = self._native_chat.get(key)
        if rate is None:
            from .limits import Window
            rate = self._native_chat[key] = Window(self.limits.chat_lines,
                                                   self.limits.chat_window)
        if not rate.allow(self.clock()):
            self.counters.drop("native_chat_rate")
            return {"ok": False, "error": "you are sending too fast"}
        name = self.bridge.say(who, text)
        self.app_speakers[who.casefold()] = who
        if len(self.app_speakers) > 4096:
            self.app_speakers.pop(next(iter(self.app_speakers)))
        self.counters.add("native_chat")
        return {"ok": True, "as": name}

    # -- everyone on the relay, in the NMDC user list (D18, participants.py) ------------------------

    def _participant_hubs(self, p: Participant) -> str:
        """The H: of a relay client's tag: the hub counts its app declared (sublevels.hello), else
        1/0/0, this hub alone. A DC proxy is the hub's own entry, and stays 1/0/0."""
        if p.proxy:
            return "1/0/0"
        return self.declared_hubs.get(nick_key(p.name), "1/0/0")

    def _participant_tag(self, p: Participant) -> str:
        if p.proxy:  # a DC proxy (P5 §6.1): active, with its slots
            return f"<{p.label} V:{p.version or '0'},M:A,H:1/0/0,S:{p.slots}>"
        return f"<{p.label} V:{p.version or '0'},M:P,H:{self._participant_hubs(p)},S:0>"

    def _participant_info(self, p: Participant) -> str:
        """A relay client's $MyINFO, written by the hub (P2 §5): the label as its description's
        end and as its tag's client, passive, no share. A signed-in account's DC proxy (P5 §6.1)
        is active, with its slots, its share, and the TLS bit (0x10) when the proxy has TLS."""
        tag = self._participant_tag(p)
        description = f"[{p.label}]{tag}" if self.config.client_labels else tag
        flag = chr(0x01 | (0x10 if p.proxy and p.tls else 0))
        share = p.share if p.proxy else 0
        return f"$MyINFO $ALL {p.name} {description}$ $Ariadne{flag}$${share}$|"

    def refresh_participants(self) -> None:
        """List the DC proxies again (one started, stopped, or its settings changed)."""
        self.set_participants(self._relay_participants)

    def set_participants(self, got: list[Participant]) -> None:
        """The relay's clients now (participants.Sync): each new one gets $Hello and its $MyINFO
        to NMDC users, a changed one its new $MyINFO, and one gone (or renamed) $Quit. An online
        NMDC user's nick wins over a relay client of the same name. The DC proxies (P5 §6) are
        listed with them, ahead of a relay client of the same name."""
        self._relay_participants = [p for p in got if not p.proxy]
        # A client id gone from the registry takes its account with it (note_client).
        cids = {p.client_id for p in self._relay_participants if p.client_id}
        for cid in self._relay_cids - cids:
            self.dm_readers.pop(cid, None)
            if self.client_accounts.pop(cid, None) is not None:
                self._dirty()
        self._relay_cids = cids
        if self.dc is not None:
            got = self.dc.participants() + self._relay_participants
        new: dict[str, Participant] = {}
        for p in got:
            k = nick_key(p.name)
            if k != self.bot_key and k not in self.users and k not in new:
                new[k] = p
        changed = False
        for k in list(self.participants):
            old = self.participants[k]
            if k not in new or new[k].name != old.name:
                del self.participants[k]
                self.participant_bytes.pop(k, None)
                self.broadcast(f"$Quit {old.name}|")
                changed = True
        for k, p in new.items():
            old = self.participants.get(k)
            if old == p:
                continue
            data = self._enc(self._participant_info(p))
            self.participants[k] = p
            self.participant_bytes[k] = data
            if old is None:
                self.group_send(HELLO, self._enc(f"$Hello {p.name}|"))
                self.counters.add("participants_in")
            self.counters.add("myinfo_out", self.group_send(ALL, data))
            changed = True
        self.participant_pids = {p.pid: p for p in self.participants.values()}
        if changed:
            self._dirty()

    def declare(self, principal: dict, label: str, version: str = "", hubs: str = "") -> dict:
        """sublevels.hello: which client a relay connection is (P2 §5), for its label. Kept by the
        caller's own name, as the hub knows it from its principal: an account's username, or the
        name a guest took with sublevels.nick (the app takes its relay name so at once). Never a
        name or a registry entry the caller gives: libcvc 4.0.11 can't say which entry is the
        caller's (transfix/libcvc#1657). A label is informational: nothing is granted by it.

        ``hubs`` is the app's hub counts, ``normal/registered/op`` (docs/CLIENT_MULTIHUB.md §8),
        for its tag's H: in place of 1/0/0; "" or a malformed value leaves the last ones. Like a
        label it is informational, and like a $MyINFO update it goes out at most once every
        myinfo_interval (P2 §5)."""
        label = declared_label(label)
        if not label:
            return {"ok": False, "error": "a label is one of sublevels, nicotina, cyprty, ariadne"}
        pid = str(principal.get("id") or "")
        who = (str(principal.get("name") or "") if pid.startswith(("txwtf:", "account:"))
               else self.native_names.get(self.name_key(principal), ""))
        if not who:
            return {"ok": False, "error": "no name to label"}
        key = who.casefold()
        if key not in self.declared and len(self.declared) >= 4096:
            self.declared.pop(next(iter(self.declared)))
        self.declared[key] = (label, clean_version(version))
        k = nick_key(nick_safe(who))
        p = self.participants.get(k)
        counted = False  # new hub counts, kept before any $MyINFO below is written
        if (HUB_COUNTS.fullmatch(hubs or "") and sum(int(n) for n in hubs.split("/")) >= 1
                and self.declared_hubs.get(k) != hubs):
            if k not in self.declared_hubs and len(self.declared_hubs) >= 4096:
                self.declared_hubs.pop(next(iter(self.declared_hubs)))
            self.declared_hubs[k] = hubs
            counted = True
        if p is not None and (p.label, p.version) != self.declared[key]:
            from dataclasses import replace
            self.set_participants([q if q is not p else replace(
                p, label=label, version=self.declared[key][1]) for q in self.participants.values()])
        elif counted:
            self._hubs_changed(k)
        out = {"ok": True, "label": label, "name": who}
        if k in self.declared_hubs:
            out["hubs"] = self.declared_hubs[k]
        return out

    def _hubs_changed(self, k: str) -> None:
        """Relay client ``k``'s hub counts changed: its $MyINFO again, now, or once the update
        window since the last one has passed."""
        p = self.participants.get(k)
        if p is None or k in self._hubs_timers:
            return
        wait = self._hubs_sent.get(k, float("-inf")) + self.limits.myinfo_interval - self.clock()
        if wait > 0:
            def later():
                self._hubs_timers.pop(k, None)
                self._hubs_changed(k)
            self._hubs_timers[k] = self.call_later(wait, later)
            return
        data = self._enc(self._participant_info(p))
        if data != self.participant_bytes.get(k):
            self.participant_bytes[k] = data
            self.counters.add("myinfo_out", self.group_send(ALL, data))
            self._hubs_sent[k] = self.clock()
            if len(self._hubs_sent) > 4096:
                self._hubs_sent.pop(next(iter(self._hubs_sent)))
            self._dirty()

    def note_client(self, client, principal: dict) -> None:
        """Which TX.WTF account a relay connection's calls act as, for its user row's ``account``
        (DM1: the app's Message opens a TX.WTF DM with it). ``client`` is the call's ``ctx.client``,
        the relay's record of the caller (libcvc 4.0.14, ID4c), and ``principal`` who the call acts
        as (rpc.acting): a ``txwtf:`` account, signed in or linked, or a TX.WTF guest linked
        (``txguest:``, DM3c), whose DMs are TX.WTF's too.

        A record is a device's (its client id), not a connection's, and it is an identifier, not a
        credential: a device with no device id is hashed on its addresses, so every page behind
        the site's proxy could share one, and one device may hold several connections. libcvc
        4.0.14 doesn't say which connection made a call (transfix/libcvc#1653 would). So the hub
        takes it only when the record is verified (its device proved its key) and has exactly one
        open relay connection, which must then be the caller's, and keeps that connection's pid:
        the row shows it only while it is still that connection and still the only one
        (relay_account). Anything else (a guest, a hub account, two connections, an unverified
        record) clears it. A sign-out shows on the next whoami, a quiet connection after
        ``CLIENT_ACCOUNT_TTL`` seconds, and a record that leaves the registry at once."""
        from ..identity import txwtf_id
        from ..participants import connections

        cid = str(client.get("client_id") or "") if isinstance(client, dict) else ""
        if not cid:
            return
        uid = txwtf_id(principal)
        pid = ""
        if uid is not None and client.get("verified") in (True, 1, "1", "true") \
                and self.registry is not None:
            pids, verified = connections(self.registry, cid)
            pid = pids[0] if verified and len(pids) == 1 else ""
        old = self.client_accounts.get(cid)
        if not pid:
            if self.client_accounts.pop(cid, None) is not None:
                self._dirty()
            return
        now = self.clock()
        account = str(uid)
        if old is None and not self._room_for(cid, account, now):
            return  # full: none here rather than someone else's dropped
        self.client_accounts[cid] = (account, now, pid)
        if old is None or old[0] != account or old[2] != pid or now - old[1] > CLIENT_ACCOUNT_TTL:
            self._dirty()

    def _room_for(self, cid: str, account: str, now: float) -> bool:
        """Whether client id ``cid`` may be noted: the expired entries go first, an account keeps
        at most ``ACCOUNT_CLIENTS`` client ids (its oldest goes), and a full map takes no more."""
        for c, (_, seen, _) in list(self.client_accounts.items()):
            if now - seen > CLIENT_ACCOUNT_TTL:
                del self.client_accounts[c]
        mine = [c for c, e in self.client_accounts.items() if e[0] == account]
        if len(mine) >= ACCOUNT_CLIENTS:
            del self.client_accounts[min(mine, key=lambda c: self.client_accounts[c][1])]
        return len(self.client_accounts) < 4096

    def relay_account(self, p: Participant) -> str:
        """The TX.WTF user id on relay participant ``p``'s row: noted from its own connection
        (note_client), not expired, and that connection still the record's only one, verified."""
        from ..participants import connections

        got = self.client_accounts.get(p.client_id or "")
        if got is None or self.registry is None:
            return ""
        account, seen, pid = got
        if self.clock() - seen > CLIENT_ACCOUNT_TTL or pid != p.pid:
            return ""
        pids, verified = connections(self.registry, p.client_id)
        return account if verified and pids == [pid] else ""

    def note_reader(self, client, reads: str) -> None:
        """Whether a relay connection reads room DMs (DM2: the app on a libcvc with the room and
        chat verbs on ``relay:`` documents, transfix/libcvc#1807), from its own sublevels.hello:
        ``reads`` lists what it reads, "dm" among them. Kept for the record's one open connection
        (its pid), as an account is (note_client): with two open, which said it can't be told.
        A claim, not a credential: a false one only sends that connection's own messages to where
        it can't read them."""
        from ..participants import connections

        cid = str(client.get("client_id") or "") if isinstance(client, dict) else ""
        if not cid:
            return
        says = "dm" in {r.strip() for r in str(reads or "").split(",")}
        pids = connections(self.registry, cid)[0] if self.registry is not None else []
        if says and len(pids) == 1:
            if cid not in self.dm_readers and len(self.dm_readers) >= 4096:
                self.dm_readers.pop(next(iter(self.dm_readers)))
            self.dm_readers[cid] = pids[0]
        else:
            self.dm_readers.pop(cid, None)

    def reads_dms(self, p: Participant) -> bool:
        """Whether relay participant ``p``'s connection said it reads room DMs (note_reader)."""
        return bool(p.pid) and self.dm_readers.get(p.client_id or "") == p.pid

    def client_account(self, client_id: str) -> str:
        """The TX.WTF user id last noted for a relay client id (note_client), unexpired, or ""."""
        got = self.client_accounts.get(client_id or "")
        return got[0] if got is not None and self.clock() - got[1] <= CLIENT_ACCOUNT_TTL else ""

    def _accounts_expire(self) -> None:
        self._account_timer = None
        now = self.clock()
        for c, (_, seen, _) in list(self.client_accounts.items()):
            if now - seen > CLIENT_ACCOUNT_TTL:
                del self.client_accounts[c]
        self._dirty()

    def name_owned(self, name: str) -> bool:
        """Whether ``name`` is an account's (P2 §3): a hub account's, or a TX.WTF username."""
        return bool(name) and (self.accounts.is_registered(name) or (
            self.reserved is not None and self.reserved.holds(name)))

    def refuse_impostors(self, impostors: list[Participant]) -> None:
        """Relay clients holding an account's name (participants.split): kept out of NMDC (the
        caller lists them nowhere) and logged once each. libcvc 4.0.11 gives a program no way to
        rename or close a registry entry, nor its principal; transfix/libcvc#1657 asks for them,
        and for a verdict that refuses the name in the first place."""
        from ..reserved import fold
        for p in impostors:
            key = (p.client_id, fold(p.username))
            if key in self._impostors:
                continue
            if len(self._impostors) >= 4096:
                self._impostors.clear()
            self._impostors.add(key)
            self.counters.drop("participant_impostor")
            self.oplog("refused_name", "hub", p.username, "an account's name on the relay",
                       client_id=p.client_id, pid=p.pid, label=p.label)
            log.warning("participants: %s (%s) holds an account's name on the relay; kept out of "
                        "NMDC", p.username, p.client_id)

    def _pm_participant(self, s: Session, p: Participant, body: str) -> None:
        """An NMDC user's private message to a relay client: a room DM through the bridge (P3 §5)
        to a conference client, or to an app connection that said it reads room DMs (DM2,
        note_reader). Anyone else (an older app, nicotina, a plain document) can't read one, so
        the bot says so."""
        if not s.pm_rate.allow(self.clock()):
            self.counters.drop("pm_rate")
            self.bot_pm(s, "Message not sent: you are sending too fast.")
            return
        if self.bridge is not None and (p.label == "cyprty" or self.reads_dms(p)):
            self.bridge.dm_to(s, p.pid, p.name, body)
            return
        where = {"sublevels": "the sublevels app", "nicotina": "nicotina"}.get(p.label, "the relay")
        self.counters.drop("pm_participant")
        self.bot_pm(s, f"{p.name} is on {where} and can't receive private messages yet.")

    def _dirty(self) -> None:
        if self.tree is None or self._publish_timer is not None:
            return
        self._publish_timer = self.call_later(self.config.publish_interval, self._publish_now)

    def _publish_now(self) -> None:
        self._publish_timer = None
        self.publish()

    def publish(self) -> None:
        """Write ``sublevels.hubs.<hub_id>``: the hub's name, topic and user list. Addresses are
        never published."""
        if self.tree is None:
            return
        # a user's country, as NMDC shows it: only with country_prefix on (ops and admins read it
        # in the console's Info either way)
        def country(u) -> str:
            return u.location.country if self.config.country_prefix else ""

        users = {}
        for u in self.users.values():
            i = u.info
            users[f"u{u.id}"] = {"nick": u.nick, "description": i.description if i else "",
                                 "client": i.client if i else "", "mode": u.mode,
                                 "share": i.share if i else 0, "protocol": u.protocol,
                                 "op": u.is_op, "country": country(u)}
        # The same, as the rows a user table binds (C2, STATE.md "Hubs"): ops first, then by nick,
        # every field text, the share as a size. The bot leads, as the user list shows it.
        # Each row's tag fields too (STATE.md "Hubs", LAYOUT §2): the client and its version (V:,
        # with "software" both, as DC clients show them), slots (S:), hubs (H: as written), the
        # raw tag, the connection, the e-mail and the exact share in bytes. Never an address.
        def tagged(client: str, version: str, slots="", hubs="", tag="", connection="", email="",
                   share=0) -> dict:
            return {"client": client, "version": version,
                    "software": f"{CLIENT_NAMES.get(client, client)} {version}".strip(),
                    "slots": slots, "hubs": hubs,
                    "tag": tag, "connection": connection, "email": email,
                    "share_exact": str(int(share))}

        # ``via``: "nmdc" on an NMDC user's row (the app writes to them over room DMs, DM2).
        # The TX.WTF user id of the accounts the hub knows to be TX.WTF's (a TX.WTF login over
        # NMDC, a relay client whose calls act as one, a DC proxy), for the app's Message (DM1),
        # is beside the rows, in ``rows_accounts.<i>``, which only signed-in principals and TX.WTF
        # guests read (scope.py), and only where the relay scopes reads. A TX.WTF guest's too (an NMDC guest's,
        # DM3b; the app's own, DM3c); never a relay guest's with none, nor a hub account's.
        # ``rows_nmdc_guests.<i>`` marks an NMDC guest's (its TX.WTF guest of one session): no app
        # can answer a call for it, so the app offers Call to a TX.WTF login's NMDC row alone (C4).
        accounts: dict[str, str] = {}
        nmdc_guests: dict[str, str] = {}

        def account(a, nmdc_guest=False) -> dict:
            if a and self.read_scoped:
                accounts[str(len(rows))] = str(a)
                if nmdc_guest:
                    nmdc_guests[str(len(rows))] = "1"
            return {}

        rows = [{"nick": self.config.bot_nick, "share": "0 B", "description":
                 self.config.bot_description, "mode": "A", "country": "", "tls": "", "op": "bot",
                 **tagged("sublevels", __version__, "0", "0/0/1",
                          BOT_TAG, "Hub")}]
        for u in sorted(self.users.values(), key=lambda u: (not u.is_op, u.nick.casefold())):
            i = u.info
            rows.append({"nick": u.nick, "share": _size(i.share if i else 0),
                         "description": i.description if i else "", "mode": u.mode,
                         "country": country(u), "tls": "TLS" if u.tls else "",
                         "op": "op" if u.is_op else "",
                         **(tagged(i.client, i.version,
                                   "" if i.slots is None else str(i.slots), i.hubs, i.tag,
                                   i.connection, i.email, i.share) if i else tagged("", "")),
                         "via": "nmdc",  # an NMDC user: the app's Message is a room DM (DM2)
                         # a TX.WTF login's account, or an NMDC guest's TX.WTF guest (DM3b)
                         **account(getattr(u.grant, "user_id", "")
                                   or getattr(u.txwtf_guest, "user_id", ""),
                                   nmdc_guest=not getattr(u.grant, "user_id", ""))})
        for p in sorted(self.participants.values(), key=lambda p: p.name.casefold()):
            rows.append({"nick": p.name, "share": "0 B", "description": f"[{p.label}]",
                         "mode": "P", "country": "", "tls": "", "op": "",
                         **tagged(p.label, p.version, "0", self._participant_hubs(p),
                                  self._participant_tag(p), "Ariadne"),
                         **account(p.account or self.relay_account(p))})
        # A relay row's account lapses CLIENT_ACCOUNT_TTL after its last whoami: publish again
        # then, so it doesn't linger in the tree.
        now = self.clock()
        shown = [self.client_accounts[p.client_id][1] for p in self.participants.values()
                 if not p.account and p.client_id in self.client_accounts
                 and now - self.client_accounts[p.client_id][1] <= CLIENT_ACCOUNT_TTL]
        if shown and self._account_timer is None:
            wait = max(0.5, min(shown) + CLIENT_ACCOUNT_TTL - now + 0.5)
            self._account_timer = self.call_later(wait, self._accounts_expire)
        share_total = sum((u.info.share if u.info else 0) for u in self.users.values())
        self.tree.set_tree(self.tree_path, {
            "name": self.config.name, "topic": self.topic, "bot": self.config.bot_nick,
            "nmdcs": {"address": self.nmdcs_url(), "keyprint": self.keyprint},
            "room": self.config.room,
            "documents": self.documents.as_tree(),
            "geo_attribution": self.geo.status()["attribution"] or "",
            "share_total": _size(share_total),
            "series": {"users": self.analytics.public_series()},  # Analytics' too: kept
            "users": {"count": len(self.users) + len(self.participants), "list": users,
                      "rows": rows, "rows_accounts": accounts, "rows_nmdc_guests": nmdc_guests,
                      # for a view that only binds (a program walking the list costs steps)
                      "names": "\n".join([("@" if u.is_op else "") + u.nick for u in sorted(
                          self.users.values(), key=lambda u: (not u.is_op, u.nick.casefold()))]
                          + sorted((p.name for p in self.participants.values()), key=str.casefold))},
            "chat": {"head": self.chat_seq + 1,
                     "first": self.chat_log[0]["seq"] if self.chat_log else self.chat_seq + 1,
                     "m": {str(m["seq"]): m for m in self.chat_log},
                     "lines": "\n".join(_chat_line(m) for m in self.chat_log)},
        })

    def stats(self) -> dict:
        """D14's counters and the live values (the admin API's)."""
        live = Counter(s.protocol for s in self.sessions.values() if s.state != CLOSED)
        clients = Counter((u.info.client or "?") if u.info else "?" for u in self.users.values())
        modes = Counter(u.mode for u in self.users.values())
        return {
            "hub": self.config.hub_id,
            "users": len(self.users),
            "pingers": len(self.pingers),
            "bans": len(self.bans.in_force()),
            "nmdcs_keyprint": self.keyprint,
            "connections": dict(live),
            "tls_connections": sum(1 for s in self.sessions.values()
                                   if s.tls and s.state != CLOSED),
            "logging_in": sum(1 for s in self.sessions.values()
                              if s.state not in (ONLINE, CLOSED)),
            "clients": dict(clients.most_common()),
            "modes": dict(modes),
            "countries": dict(Counter(u.location.country or "?" for u in self.users.values())
                              .most_common()),
            "geo": self.geo.status(),
            "share": sum(u.info.share for u in self.users.values() if u.info),
            "transport": self.config.transport,
            **({"engine": self.engines[0].stats()} if self.engines else {}),
            "database": self.db.stats() if self.db is not None else None,
            **self.counters.snapshot(),
        }


_AFTER_LOCK = frozenset({LOCK, NICK})
# P2 §1 (#103): a client's login messages come in any order before it is online (te-home's pinger
# sends $ValidateNick before $Key); each is taken once, where it still means something.
_LOGIN = frozenset({LOCK, NICK, PASS, INFO})
Hub._handlers = {
    "$Supports": (_LOGIN, Hub._supports),
    "$Key": (_LOGIN, Hub._key),
    "$ValidateNick": (_AFTER_LOCK, Hub._validate_nick),
    "$MyPass": (frozenset({PASS}), Hub._my_pass),
    "$Version": (frozenset({INFO}), Hub._version),
    "$GetNickList": (frozenset({INFO, ONLINE}), Hub._get_nick_list),
    "$MyINFO": (frozenset({INFO, ONLINE}), Hub._my_info),
    "$BotINFO": (_LOGIN | {ONLINE}, Hub._bot_info),
    "$Kick": (frozenset({ONLINE}), Hub._kick),
    "$Close": (frozenset({ONLINE}), Hub._close_cmd),
    "$OpForceMove": (frozenset({ONLINE}), Hub._op_force_move),
    "$GetINFO": (frozenset({ONLINE}), Hub._get_info),
    "$To:": (frozenset({ONLINE}), Hub._to),
    "$Search": (frozenset({ONLINE}), Hub._search),
    "$SR": (frozenset({ONLINE}), Hub._sr),
    "$ConnectToMe": (frozenset({ONLINE}), Hub._connect_to_me),
    "$RevConnectToMe": (frozenset({ONLINE}), Hub._rev_connect_to_me),
}
