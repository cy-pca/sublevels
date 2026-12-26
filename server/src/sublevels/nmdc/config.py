"""The hub's settings, with the spec's defaults, and how they are read from the environment."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, replace

from .limits import Limits

DEFAULT_MOTD = ("Welcome to this sublevels hub.",
                "This is a test hub: the message of the day is a placeholder.")
# What a hub account's user hears after logging in with a password over plain NMDC (P2 §4), when the
# hub has an NMDCS address: {nick} is their nick and {nmdcs} that address. "" says nothing. (A
# TX.WTF account never logs in over plain NMDC.)
DEFAULT_PLAIN_PASSWORD_WARNING = (
    "{nick}, you logged in with your password over an unencrypted connection, so it could be read "
    "on its way here. To keep it private, connect over TLS instead: {nmdcs}")
DEFAULT_RULES = ("1. Be civil.",
                 "2. No flooding of chat, private messages or searches.",
                 "These rules are a placeholder until the operator writes the hub's own.")
# P9 §1: Verlihub's two push targets [OBS-VH].
DEFAULT_HUBLISTS = ("hublist.te-home.net", "hublist.pwiam.com")



_URL_BAD = re.compile(r"[\s$|<>\"'\x00-\x1f\x7f]")


def check_image_url(url: str, what: str = "the URL") -> str:
    """A hub icon or logo URL (P9 §2): https, and nothing NMDC would split a message on."""
    url = url.strip()
    if not url:
        return ""
    if not url.lower().startswith("https://") or len(url) > 512 or _URL_BAD.search(url):
        raise ValueError(f"{what} {url!r}: an https:// URL of at most 512 characters, with no "
                         "spaces, $, |, < or >")
    return url


def check_category(category: str) -> str:
    """A hub's category ($HubINFO's tenth field, a list's Network): 1-64 characters, no $ or |."""
    category = category.strip()
    if len(category) > 64 or re.search(r"[$|<>\x00-\x1f\x7f]", category):
        raise ValueError(f"hub category {category!r}: at most 64 characters, no $, |, < or >")
    return category


def check_media_number(name: str, value) -> int:
    """One of the media relay's numbers: a whole number, at least 1 (the redirects at least 0)."""
    try:
        v = int(str(value).strip())
    except ValueError:
        raise ValueError(f"{name}: {value!r} is not a whole number") from None
    if v < (0 if name == "media_relay_redirects" else 1):
        raise ValueError(f"{name}: {v} is out of range")
    return v


def check_plain_password_warning(text: str) -> str:
    """The warning after a password over plain NMDC: one line of at most 500 characters ("" for
    none)."""
    text = str(text).strip()
    if len(text) > 500 or any(ord(c) < 32 for c in text):
        raise ValueError("plain_password_warning: one line of at most 500 characters")
    return text


@dataclass(frozen=True)
class HubConfig:
    hub_id: str = "main"  # its node under sublevels.hubs
    room: str = "standup"  # the conference room this hub's users belong to (the relay's --room)
    name: str = "sublevels"
    topic: str = ""
    bot_nick: str = "sublevels"
    bot_description: str = "the hub"
    # The documents' text until an operator edits them (documents.py, D9).
    motd: tuple[str, ...] = DEFAULT_MOTD
    rules: tuple[str, ...] = DEFAULT_RULES
    # Where the hub keeps what must outlive a restart (the edited documents); "" keeps nothing.
    data_dir: str = ""
    codepage: str = "cp1252"  # [D-8]
    max_users: int = 10000  # online and logging in; past it, $HubIsFull
    reserved_nicks: tuple[str, ...] = ()
    strict_key: bool = False  # P1 §5: a wrong $Key closes the connection
    # P2 §4, for the hub's own accounts only: refuse a password over plain NMDC (only NMDCS takes
    # one). Off by default (Joe, 2026-12-11): a plain login is taken, and warned
    # (plain_password_warning). An admin may change both while the hub runs; the change is kept
    # with the documents. A TX.WTF account's password is taken over TLS only, always.
    password_requires_tls: bool = False
    plain_password_warning: str = DEFAULT_PLAIN_PASSWORD_WARNING
    tls_required: bool = False  # P7 §1
    nmdcs_address: str = ""  # the nmdcs:// address the bot names, e.g. nmdcs://hub.example:4111
    # The hub's own country (ISO 3166 alpha-2) for its own hub-list entries, where the pinger's
    # geolocation has none (no GeoLite2 database, say).
    country: str = ""
    # TLS on the plain port too (P7 §1): the hub waits detect_tls_ms for a client's first byte, and
    # a TLS record (0x16) makes it an NMDCS connection; nothing in time, or any other byte, and it
    # is plain. It adds the wait to every plain login, so it is off by default. It needs the native
    # engine with TLS (libcvc 4.0.10+) and the certificate (tls_cert, tls_key).
    detect_tls: bool = False
    detect_tls_ms: int = 300
    # Listeners (P7 §1). "off" for none. Port 411 needs privileges a service may not have.
    nmdc_listen: str = "0.0.0.0:411"
    nmdcs_listen: str = "0.0.0.0:4111"
    tls_cert: str = ""
    tls_key: str = ""
    identity_salt: str = ""  # [D-9]: "" reads identity_salt_file, else a random one per run
    # The salt's file, which the relay and TX.WTF are to share (IDENTITY.md 3.8, ARISRV L5);
    # "" is <data_dir>/identity_salt.
    identity_salt_file: str = ""
    # Guests: unregistered nicks (IDENTITY.md 3.9). Off, only registered nicks log in; hub-list
    # pingers, which are not users, still may.
    allow_guests: bool = True
    publish_interval: float = 1.0  # seconds between writes of the sublevels.hubs subtree
    # The listen backlog: connections waiting for the loop to accept them. A burst of logins at
    # 6000+ users [D-7] overflows asyncio's default of 100.
    listen_backlog: int = 1024
    # Plain NMDC's transport: "engine" (libcvc's native connection engine, ARIADNE_NET_ENGINE N2:
    # its I/O threads read and write, and a fan-out is one broadcast), "asyncio" (the hub's loop
    # reads and writes every socket: the fallback), or "auto" (the default: the engine when this
    # pycvc has it and no capture_dir is set, else asyncio). NMDCS stays on asyncio until the
    # engine has TLS (N3).
    transport: str = "auto"
    net_threads: int = 2  # the engine's I/O threads, when the hub makes its own (plain python)
    # Interop runs: write each connection's messages, both ways, to <capture_dir>/<id>-<protocol>
    # .log. It records what clients send in clear, passwords included: for test hubs only.
    capture_dir: str = ""
    # Hub lists (P9, roadmap D15). The hub is registered only once it has a public address: the
    # plain-NMDC address users reach it at, "host" or "host:port". Without one, nothing is pushed
    # and $HubINFO gives no address (it never gives a loopback one).
    public_address: str = ""
    description: str = ""  # for lists and $HubINFO; "" uses the topic
    owner: str = ""  # $HubINFO's owner: the operator's contact
    # What hub lists show on the hub's page (P9 §2, P10 §4): the URLs of its small icon and its
    # logo (https, images the operator hosts; sent as $SetIcon and $SetLogo to a pinger), and its
    # network or category ($HubINFO's tenth field; te-home.net's "Network"). "" sends nothing.
    hub_icon_url: str = ""
    hub_logo_url: str = ""
    hub_category: str = ""
    # What the hub asks of users, as lists and $HubINFO advertise it. Enforcing them is the share
    # and slot rules' (D9, later); pingers will be exempt from them (P9 §2).
    min_share: int = 0  # bytes
    min_slots: int = 0
    max_hubs: int = 0
    minshare_prefix: bool = True  # "[MINSHARE:<n>MB] " before a pushed description (P9 §1)
    # Targets: "host[:port][;key=standard|legacy][;method=push|pinger]" (see hublists.Target).
    hublists: tuple[str, ...] = DEFAULT_HUBLISTS
    # The hub lists the client's Public hubs view may show (LAYOUT §9): "name=url" entries the
    # hub fetches itself (hublist/public.py). Only these: a client names one, never a URL.
    public_lists: tuple[str, ...] = ()
    # Let a public list be at a loopback, private or link-local address (hublist/public.py). For
    # a deploy that lists its own LAN's hubs only; never settable while the hub runs.
    public_lists_allow_private: bool = False
    # Where clients reach this hub's relay from outside, for /.well-known/sublevels (api.py): its
    # public URLs, grpc(s)://host:port or ws(s)://host/path (on thistledown
    # "grpcs://HOST:7700,wss://HOST/relay-ws"). Each wins for its scheme. Without a grpcs:// one,
    # it's derived from the relay's TLS and state plane (below); without a wss:// one, it's the
    # calls' relay URL when calls are on (txwtf_calls.py). See relay_publish.py.
    relay_public: tuple[str, ...] = ()
    # Which of those discovery lists (relay_publish.py): ("auto",) the TLS ones the hub has (the
    # plain ones too only when public_address is loopback or private), () none
    # (SUBLEVELS_RELAY_PUBLISH=off), or the transports named (grpcs, wss, grpc, ws), each of which
    # must then have a URL. TLS first, grpcs:// first: the order clients try them.
    relay_publish: tuple[str, ...] = ("auto",)
    # What bin/sublevels gave the relay, for the derived grpcs:// URL: its gRPC planes over TLS
    # (--relay-tls), its state plane's address (--state-listen), and the site's name the URL
    # gives (TXWTF_LOCAL_DOMAIN; "" is the public address's host).
    relay_tls: bool = False
    relay_state_listen: str = ""
    relay_site: str = ""
    hublist_interval: float = 900.0  # seconds between pushes to each target
    hublist_jitter: float = 120.0  # up to this much random delay on each
    pinger_time: float = 60.0  # a pinger is closed this long after it logs in (P9 §2)
    # A TX.WTF login's session length (P2 §4, #112): asked of TX.WTF as expire_delta; the user is
    # disconnected when it ends (no renewal without the password).
    txwtf_session_seconds: int = 43200
    # Geolocation (D11): a GeoLite2 City database the operator downloaded ("" for none).
    geoip_db: str = ""
    geoip_asn_db: str = ""  # a GeoLite2 ASN database (P11 §6.5): ASN breakdowns; none without it
    # Location policy (D12), applied before $Lock: "off", "deny" (the countries) or "allow"
    # (only the countries); exempt networks bypass it; unplaceable addresses "admit" or "refuse".
    location_policy: str = "off"
    location_countries: tuple[str, ...] = ()
    location_exempt: tuple[str, ...] = ()
    location_unknown: str = "admit"
    # Who may still log in from a refused location (D12): accounts with these roles, these
    # accounts, and accounts flagged location_exempt in the accounts file. They must log in with
    # their password; nobody else gets past $ValidateNick.
    location_exempt_roles: tuple[str, ...] = ("op", "admin")
    location_exempt_accounts: tuple[str, ...] = ()
    country_prefix: bool = False  # "[CC] " before descriptions in $MyINFO (D13, P2 §5)
    client_labels: bool = True  # " [nmdc]", " [sublevels]", ... ending descriptions (D18, P2 §5)
    # The database (D17, sublevels.db): a URL; "" is <data_dir>/sublevels.sqlite3 when there is a
    # data directory, and none (everything for the run, in memory) when there is not. db_schema is
    # sublevels' schema on PostgreSQL; db_upgrade "auto" migrates it at startup, "off" only checks.
    db_url: str = ""
    db_schema: str = "sublevels"
    db_upgrade: str = "auto"
    # The connection log (D13), in the database: "off" keeps none.
    connlog: str = ""
    # Operators (P6). The hub's accounts are in the database; this JSON file (accounts.py) is
    # imported into it when it changes, or read for the run when there is no database. "" is
    # <data_dir>/accounts.json when that exists.
    accounts_file: str = ""
    op_max_ban: float = 86400.0  # the longest ban an op (not an admin) may make, in seconds
    kick_notice_all: bool = False  # the "<op> is kicking <victim>" line to everyone, not just ops
    kick_reconnect_block: float = 0.0  # seconds a kick bans the victim's address (0: none)
    # ZPipe0 (P7 §3): the user list at login, compressed, to clients that list ZPipe0. "on" (the
    # default) writes $ZOn| and then one zlib stream, the framing AirDC++ 2.14.0 and EiskaltDC++
    # 2.6.2 both take; "off" sends no $ZOn and leaves ZPipe0 out of $Supports; "zon-blob"
    # ($ZOn <stream>|, as [NMDC] prints it) is only for interop/zpipe_probe.py: neither client
    # takes it. zpipe_min: the smallest list compressed.
    zpipe: str = "on"
    zpipe_min: int = 4096
    # The DC proxy (D20, P5 §6, FILES §2.3, Q4): a hub-side NMDC peer for each signed-in account,
    # so NMDC users see it as active and it downloads for it. Guests never get one.
    # dc_proxy: the operator's switch. dc_proxy_listen: the one listener for every proxy (plain
    # and TLS, by the first byte), "off" for none; "[::]:412" is both families (P5 §4).
    # dc_proxy_address: the ip:port NMDC users are told to connect to, or an IPv4 and an IPv6 one
    # comma-separated ("" is public_address's host, resolved for each family the listener takes,
    # and the listener's port).
    # p2p_tls: "require" (TLS both ways, P8 §2.4) or "prefer". dc_proxy_check_address: an
    # inbound connection must come from its nick's hub address (P8 §2.2). The rest are per
    # account: upload slots shown in $MyINFO, files downloaded at once, connection requests a
    # minute (P8 §8), and bytes a second downloaded (0: no cap). dc_proxy_partials_max: the bytes
    # every account's partial downloads may hold on the hub's disk together (FU2b; 0: no cap).
    # dc_proxy_hash_threads: threads in each of the two hashing pools, resume checks and stored
    # files' checks (download.py; 0: half the CPUs, 2 to 8). dc_proxy_list_entries: the entries
    # every account's browsed file lists may hold together (FU3a, browse.py; about 200 bytes
    # each); one list larger than it can't be browsed here.
    dc_proxy: bool = True
    dc_proxy_listen: str = "0.0.0.0:412"
    dc_proxy_address: str = ""
    p2p_tls: str = "require"
    dc_proxy_check_address: bool = True
    dc_proxy_allow_private: bool = False  # tests and interop runs on one host only
    dc_proxy_slots: int = 3
    dc_proxy_downloads: int = 3
    dc_proxy_connects: int = 10
    dc_proxy_rate: int = 0
    dc_proxy_partials_max: int = 64 << 30
    dc_proxy_hash_threads: int = 0
    dc_proxy_list_entries: int = 300_000
    # The media relay (media.py; libcvc's ARIADNE_SHELL_SH18b §8): pictures and videos from other
    # sites for the browser page, through the hub's own origin, for signed-in TX.WTF users only.
    # media_relay: the operator's switch. Its limits: a ticket's life in seconds; per account,
    # tickets a minute, fetches at once and bytes an hour; the largest picture and video, in
    # bytes; the types it passes (sniffed from the bytes); the ports it connects to; the
    # redirects it follows; and networks it refuses besides loopback, private, link-local,
    # multicast, reserved and its own addresses, which it always refuses.
    media_relay: bool = True
    media_relay_ticket_seconds: int = 600
    media_relay_tickets: int = 10
    media_relay_concurrent: int = 2
    media_relay_hourly_bytes: int = 1 << 30
    media_relay_image_max: int = 16 << 20
    media_relay_video_max: int = 256 << 20
    media_relay_types: tuple[str, ...] = ("png", "jpeg", "gif", "webp", "mp4", "webm")
    media_relay_ports: tuple[int, ...] = (80, 443)
    media_relay_redirects: int = 3
    media_relay_deny: tuple[str, ...] = ()
    limits: Limits = field(default_factory=Limits)

    def with_(self, **kw) -> "HubConfig":
        return replace(self, **kw)

    @classmethod
    def from_env(cls, env=None) -> "HubConfig":
        """Settings from ``SUBLEVELS_*`` variables; anything unset keeps its default."""
        env = os.environ if env is None else env
        kw = {}
        text = {"SUBLEVELS_HUB_NAME": "name", "SUBLEVELS_HUB_TOPIC": "topic",
                "SUBLEVELS_BOT_NICK": "bot_nick", "SUBLEVELS_CODEPAGE": "codepage",
                "SUBLEVELS_BOT_DESCRIPTION": "bot_description",
                "SUBLEVELS_NMDC_LISTEN": "nmdc_listen", "SUBLEVELS_NMDCS_LISTEN": "nmdcs_listen",
                "SUBLEVELS_TLS_CERT": "tls_cert", "SUBLEVELS_TLS_KEY": "tls_key",
                "SUBLEVELS_NMDCS_ADDRESS": "nmdcs_address",
                "SUBLEVELS_IDENTITY_SALT": "identity_salt",
                "SUBLEVELS_NMDC_CAPTURE_DIR": "capture_dir", "SUBLEVELS_ROOM": "room",
                "SUBLEVELS_NMDC_TRANSPORT": "transport",
                "SUBLEVELS_PUBLIC_ADDRESS": "public_address",
                "SUBLEVELS_HUB_DESCRIPTION": "description", "SUBLEVELS_HUB_OWNER": "owner",
                "SUBLEVELS_HUB_ICON_URL": "hub_icon_url", "SUBLEVELS_HUB_LOGO_URL": "hub_logo_url",
                "SUBLEVELS_HUB_CATEGORY": "hub_category",
                "SUBLEVELS_DATA_DIR": "data_dir", "SUBLEVELS_GEOIP_DB": "geoip_db",
                "SUBLEVELS_GEOIP_ASN_DB": "geoip_asn_db",
                "SUBLEVELS_LOCATION_POLICY": "location_policy",
                "SUBLEVELS_LOCATION_UNKNOWN": "location_unknown", "SUBLEVELS_CONNLOG": "connlog",
                "SUBLEVELS_ACCOUNTS_FILE": "accounts_file", "SUBLEVELS_ZPIPE": "zpipe",
                "SUBLEVELS_IDENTITY_SALT_FILE": "identity_salt_file",
                "SUBLEVELS_DB_URL": "db_url", "SUBLEVELS_DB_SCHEMA": "db_schema",
                "SUBLEVELS_DB_UPGRADE": "db_upgrade",
                "SUBLEVELS_DC_PROXY_LISTEN": "dc_proxy_listen",
                "SUBLEVELS_DC_PROXY_ADDRESS": "dc_proxy_address", "SUBLEVELS_P2P_TLS": "p2p_tls"}
        for var, name in text.items():
            if env.get(var):
                kw[name] = env[var]
        if env.get("SUBLEVELS_HUB_COUNTRY"):
            cc = env["SUBLEVELS_HUB_COUNTRY"].strip()
            if not re.fullmatch(r"[A-Za-z]{2}", cc):
                raise ValueError(f"SUBLEVELS_HUB_COUNTRY {cc!r}: a two-letter ISO country code")
            kw["country"] = cc.upper()
        for name in ("hub_icon_url", "hub_logo_url"):
            if kw.get(name):
                kw[name] = check_image_url(kw[name], name)
        if kw.get("hub_category"):
            kw["hub_category"] = check_category(kw["hub_category"])
        if kw.get("connlog", "off") != "off":
            raise ValueError("SUBLEVELS_CONNLOG takes only 'off' now: the connection log is in "
                             "the hub's database (SUBLEVELS_DB_URL); `sublevels db import` brings "
                             "an old connections.sqlite3 in")
        if env.get("SUBLEVELS_LIMITS"):
            # "name=value,name=value" over the Limits defaults (soaks and tests).
            from dataclasses import fields as _fields
            types = {f.name: f.type for f in _fields(Limits)}
            over = {}
            for part in env["SUBLEVELS_LIMITS"].split(","):
                name, _, value = part.partition("=")
                name = name.strip()
                if name not in types:
                    raise ValueError(f"SUBLEVELS_LIMITS: no limit {name!r}")
                over[name] = float(value) if types[name] in (float, "float") else int(value)
            kw["limits"] = Limits(**over)
        if env.get("SUBLEVELS_NET_THREADS"):
            kw["net_threads"] = int(env["SUBLEVELS_NET_THREADS"])
        for var, name in {"SUBLEVELS_MOTD_FILE": "motd", "SUBLEVELS_RULES_FILE": "rules"}.items():
            if env.get(var):  # the text until an operator edits it
                with open(env[var], encoding="utf-8") as f:
                    kw[name] = tuple(f.read().rstrip("\n").split("\n"))
        for var, name in {"SUBLEVELS_LOCATION_COUNTRIES": "location_countries",
                          "SUBLEVELS_LOCATION_EXEMPT": "location_exempt",
                          "SUBLEVELS_LOCATION_EXEMPT_ROLES": "location_exempt_roles",
                          "SUBLEVELS_LOCATION_EXEMPT_ACCOUNTS": "location_exempt_accounts"}.items():
            if env.get(var):
                kw[name] = tuple(v.strip() for v in env[var].split(",") if v.strip())
        if env.get("SUBLEVELS_PUBLIC_LISTS"):
            from ..hublist.public import parse_sources
            v = tuple(t.strip() for t in env["SUBLEVELS_PUBLIC_LISTS"].split(",") if t.strip())
            parse_sources(v)  # ValueError: refused at start
            kw["public_lists"] = v
        if env.get("SUBLEVELS_RELAY_PUBLIC"):
            v = tuple(t.strip() for t in env["SUBLEVELS_RELAY_PUBLIC"].split(",") if t.strip())
            for url in v:
                if not url.startswith(("grpc://", "grpcs://", "ws://", "wss://")):
                    raise ValueError(f"SUBLEVELS_RELAY_PUBLIC: {url!r} is not a grpc(s):// or "
                                     "ws(s):// URL")
            kw["relay_public"] = v
        if env.get("SUBLEVELS_RELAY_PUBLISH"):
            from ..relay_publish import parse as parse_relay_publish
            kw["relay_publish"] = parse_relay_publish(env["SUBLEVELS_RELAY_PUBLISH"])
        if env.get("SUBLEVELS_RELAY_STATE_LISTEN"):
            kw["relay_state_listen"] = env["SUBLEVELS_RELAY_STATE_LISTEN"].strip()
        if env.get("TXWTF_LOCAL_DOMAIN"):
            kw["relay_site"] = env["TXWTF_LOCAL_DOMAIN"].strip().lower()
        if env.get("SUBLEVELS_HUBLISTS"):
            v = env["SUBLEVELS_HUBLISTS"].strip()
            kw["hublists"] = () if v == "off" else tuple(t.strip() for t in v.split(",")
                                                        if t.strip())
        for var, name in {"SUBLEVELS_MIN_SHARE": "min_share", "SUBLEVELS_MIN_SLOTS": "min_slots",
                          "SUBLEVELS_MAX_HUBS": "max_hubs"}.items():
            if env.get(var):
                kw[name] = int(env[var])
        for var, name in {"SUBLEVELS_OP_MAX_BAN": "op_max_ban",
                          "SUBLEVELS_KICK_RECONNECT_BLOCK": "kick_reconnect_block"}.items():
            if env.get(var):
                kw[name] = float(env[var])
        if env.get("SUBLEVELS_HUBLIST_INTERVAL"):
            kw["hublist_interval"] = float(env["SUBLEVELS_HUBLIST_INTERVAL"])
        if env.get("SUBLEVELS_DETECT_TLS_MS"):
            kw["detect_tls_ms"] = int(env["SUBLEVELS_DETECT_TLS_MS"])
        for var, name in {"SUBLEVELS_DC_PROXY_SLOTS": "dc_proxy_slots",
                          "SUBLEVELS_DC_PROXY_DOWNLOADS": "dc_proxy_downloads",
                          "SUBLEVELS_DC_PROXY_CONNECTS": "dc_proxy_connects",
                          "SUBLEVELS_DC_PROXY_RATE": "dc_proxy_rate",
                          "SUBLEVELS_DC_PROXY_PARTIALS_MAX": "dc_proxy_partials_max",
                          "SUBLEVELS_DC_PROXY_HASH_THREADS": "dc_proxy_hash_threads",
                          "SUBLEVELS_DC_PROXY_LIST_ENTRIES": "dc_proxy_list_entries"}.items():
            if env.get(var):
                kw[name] = int(env[var])
        from ..media import check_networks, check_ports, check_types

        for var, name in {"SUBLEVELS_MEDIA_RELAY_TICKET_SECONDS": "media_relay_ticket_seconds",
                          "SUBLEVELS_MEDIA_RELAY_TICKETS": "media_relay_tickets",
                          "SUBLEVELS_MEDIA_RELAY_CONCURRENT": "media_relay_concurrent",
                          "SUBLEVELS_MEDIA_RELAY_HOURLY_BYTES": "media_relay_hourly_bytes",
                          "SUBLEVELS_MEDIA_RELAY_IMAGE_MAX": "media_relay_image_max",
                          "SUBLEVELS_MEDIA_RELAY_VIDEO_MAX": "media_relay_video_max",
                          "SUBLEVELS_MEDIA_RELAY_REDIRECTS": "media_relay_redirects"}.items():
            if env.get(var):
                kw[name] = check_media_number(name, env[var])
        for var, (name, check) in {
                "SUBLEVELS_MEDIA_RELAY_TYPES": ("media_relay_types", check_types),
                "SUBLEVELS_MEDIA_RELAY_PORTS": ("media_relay_ports", check_ports),
                "SUBLEVELS_MEDIA_RELAY_DENY": ("media_relay_deny", check_networks)}.items():
            if env.get(var):
                kw[name] = check(env[var])
        if kw.get("p2p_tls", "require") not in ("require", "prefer"):
            raise ValueError(f"SUBLEVELS_P2P_TLS {kw['p2p_tls']!r}: require or prefer")
        if env.get("SUBLEVELS_ZPIPE_MIN"):
            kw["zpipe_min"] = int(env["SUBLEVELS_ZPIPE_MIN"])
        if "SUBLEVELS_PLAIN_PASSWORD_WARNING" in env:
            kw["plain_password_warning"] = check_plain_password_warning(
                env["SUBLEVELS_PLAIN_PASSWORD_WARNING"])
        if env.get("SUBLEVELS_MAX_USERS"):
            kw["max_users"] = int(env["SUBLEVELS_MAX_USERS"])
        if env.get("SUBLEVELS_TXWTF_SESSION_SECONDS"):
            kw["txwtf_session_seconds"] = int(env["SUBLEVELS_TXWTF_SESSION_SECONDS"])
        for var, name in {"SUBLEVELS_STRICT_KEY": "strict_key",
                          "SUBLEVELS_TLS_REQUIRED": "tls_required",
                          "SUBLEVELS_COUNTRY_PREFIX": "country_prefix",
                          "SUBLEVELS_PUBLIC_LISTS_ALLOW_PRIVATE": "public_lists_allow_private",
                          "SUBLEVELS_CLIENT_LABELS": "client_labels",
                          "SUBLEVELS_KICK_NOTICE_ALL": "kick_notice_all",
                          "SUBLEVELS_PASSWORD_REQUIRES_TLS": "password_requires_tls",
                          "SUBLEVELS_ALLOW_GUESTS": "allow_guests",
                          "SUBLEVELS_DETECT_TLS": "detect_tls",
                          "SUBLEVELS_DC_PROXY": "dc_proxy",
                          "SUBLEVELS_DC_PROXY_CHECK_ADDRESS": "dc_proxy_check_address",
                          "SUBLEVELS_DC_PROXY_ALLOW_PRIVATE": "dc_proxy_allow_private",
                          "SUBLEVELS_MEDIA_RELAY": "media_relay",
                          "SUBLEVELS_RELAY_TLS": "relay_tls"}.items():
            if env.get(var):
                kw[name] = env[var].strip().lower() in ("1", "true", "yes", "on")
        if env.get("SUBLEVELS_RESERVED_NICKS"):
            kw["reserved_nicks"] = tuple(n for n in env["SUBLEVELS_RESERVED_NICKS"].split(",") if n)
        return cls(**kw)
