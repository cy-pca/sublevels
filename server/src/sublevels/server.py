"""Run the sublevels service: the NMDC hub, the HTTP API, the room-call exports and the published
subtree, on one ``pycvc.ariadne.Host`` (libcvc ARIADNE_SCRIPTING_HOSTS.md 6.5).

Under plain python (a pycvc beside it)::

    python -m sublevels.server [--http-listen ADDR:PORT] [--nmdc-listen ADDR:PORT]
                               [--nmdcs-listen ADDR:PORT]

In arisrvx, through the launcher beside this package (arisrvx's ``--python`` takes a script path,
and passes the program no arguments)::

    arisrvx --python server/main.py --doc server/share/sublevels/server.ari [relay flags]

The HTTP address is ``--http-listen``, else ``$SUBLEVELS_HTTP_LISTEN``, else 127.0.0.1:8411; ``off``
serves no HTTP. The hub's settings come from ``SUBLEVELS_*`` variables (``nmdc.HubConfig.from_env``):
it listens for NMDC on ``$SUBLEVELS_NMDC_LISTEN`` (0.0.0.0:411) and for NMDCS on
``$SUBLEVELS_NMDCS_LISTEN`` (0.0.0.0:4111, with ``$SUBLEVELS_TLS_CERT`` and ``$SUBLEVELS_TLS_KEY``).
The admin API's token is read from ``$SUBLEVELS_ADMIN_TOKEN_FILE`` (or ``$SUBLEVELS_ADMIN_TOKEN``).
SIGTERM or SIGINT stops it: uvicorn drains, the hub closes its connections, then the loop ends.
"""

from __future__ import annotations

import argparse
import logging
import os
from dataclasses import dataclass, field
from typing import Any, Sequence

from . import NAMESPACE, __version__, api, bridge, rpc
from . import txwtf_service as txwtf
from .nmdc import Hub, HubConfig, start_listeners
from .nmdc.hublists import Publisher
from .nmdc.listener import pick_transport
from .db import open_database
from .service import Service

log = logging.getLogger("sublevels.server")

DEFAULT_HTTP = "127.0.0.1:8411"


@dataclass
class Server:
    """One run of the service: its host, the service, the HTTP app and the room-call names."""

    host: Any
    service: Service
    app: Any
    hub: Hub
    exports: list[str] = field(default_factory=list)
    db: Any = None  # sublevels.db.Database, or None (no data directory and no SUBLEVELS_DB_URL)


def admin_token(env=None) -> str:
    env = os.environ if env is None else env
    path = env.get("SUBLEVELS_ADMIN_TOKEN_FILE")
    if path:
        with open(path, encoding="utf-8") as f:
            return f.readline().strip()
    return env.get("SUBLEVELS_ADMIN_TOKEN", "").strip()


def build(host: Any = None, config: HubConfig | None = None) -> Server:
    """Make (or adopt) the program's Host and put the service on it: the hub made, the exports
    registered, the HTTP app made. Nothing is served or published until :func:`serve`."""
    if host is None:
        from pycvc.ariadne import Host, current_host

        host = current_host() or Host()
    service = Service(host)
    cfg = config or HubConfig.from_env()
    from .nmdc.accounts import Accounts
    from .nmdc.listener import config_problem

    # What the listeners can't start with, said before anything is made: `sublevels check` (arisrvx
    # check) fails on it too, rather than `serve` crash-looping.
    problem = config_problem(cfg)
    if problem:
        log.error("%s", problem)
        raise RuntimeError(problem)

    # arisrvx check imports the program and binds nothing: it makes or migrates no database.
    db = None if getattr(host, "checking", False) else open_database(cfg)
    accounts = None
    if db is not None:
        accounts = Accounts(db)
    elif cfg.accounts_file:
        accounts = Accounts.from_json(cfg.accounts_file)
    hub = Hub(cfg, tree=host, accounts=accounts, call_later=host.loop.call_later, db=db)
    hub.load()
    if accounts is not None:
        log.info("accounts: %d", len(accounts.accounts))
    hub.check_ready()
    service.hub = hub
    service.guest_settings.db = db  # kept in D17 (guest_settings.py)
    service.hublists = Publisher(hub)
    log.info("connection log: %s", "on" if hub.connlog is not None else
             "off" + (" (SUBLEVELS_CONNLOG=off)" if db is not None else " (no database)"))
    if bridge.available(host):
        # The relay's room in arisrvx; under plain python, the hub's (SUBLEVELS_ROOM).
        bridge.RoomBridge(hub, host, getattr(host, "room", None) or hub.config.room)
    else:
        log.warning("this host has no bridged-users API (arisrvx and pycvc before 4.0.2): NMDC "
                    "users are not put in the conference room")
    from . import streams

    # The relay's byte streams (libcvc 4.0.17): refused, every one, until FU5 (streams.py). A host
    # without the hooks is warned of there, since its relay would admit them all.
    service.streams = streams.install(host, hub.counters)
    from .hublist.service import Hublist, HublistConfig

    hcfg = HublistConfig.from_env(data_dir=hub.config.data_dir)
    if hcfg.enabled:
        if db is None:
            raise ValueError("SUBLEVELS_HUBLIST=on needs the hub's database for its entries: "
                             "SUBLEVELS_DB_URL, or a data directory")
        # The hub's own entries: its plain address (not for a TLS-only hub) and its nmdcs:// one.
        plain, tls = hub.listed_address(), hub.listed_tls_address()
        own = [a for a in ([] if hub.config.tls_required else [plain]) + [tls] if a]
        service.hublist = Hublist(hcfg, db=db, geo=hub.geo.lookup, tree=host, own=own,
                                  own_kp=lambda: hub.keyprint, own_country=hub.config.country,
                                  own_listing=lambda: {"icon": hub.config.hub_icon_url,
                                                       "logo": hub.config.hub_logo_url,
                                                       "network": hub.config.hub_category})
        hub.hublist = service.hublist  # its +hublist
    from .hublist.public import PublicLists, parse_sources

    own = None
    if service.hublist is not None:  # this server's own list, among the client's Public hubs
        own = (service.hublist.cfg.name or "sublevels", lambda: service.hublist.listed(limit=2000))
    service.public_lists = PublicLists(
        lambda: parse_sources(hub.config.public_lists), own=own,
        here=lambda: {a for a in (hub.listed_address(), hub.listed_tls_address()) if a},
        allow_private=hub.config.public_lists_allow_private)
    service.admin_token = admin_token()
    from . import media

    # /media/: other sites' pictures and videos for the browser page, for TX.WTF's signed-in users
    # (service.identity, once serve() has judged TX.WTF), as the hub's settings allow.
    service.media = media.for_service(service)
    return Server(host, service, api.create_app(service), hub, rpc.register(service), db)


def authenticate(server: Server, plan) -> None:
    """Judge the relay's connections (docs/IDENTITY.md §3, I2): TX.WTF sessions get their
    principals and roles, so the room-call admin functions work for TX.WTF admins with no shared
    token. On when the hub has a TX.WTF (``SUBLEVELS_AUTH=off`` keeps the relay's own check)."""
    from .identity import Authenticator, local_url

    mode = (os.environ.get("SUBLEVELS_AUTH") or "auto").strip().lower()
    if mode not in ("auto", "off"):
        raise ValueError(f"SUBLEVELS_AUTH {mode!r}: auto or off")
    host = server.host
    if mode != "off" and plan.mode == "off" and hasattr(host, "authenticate") \
            and hasattr(server.hub.accounts, "check_async"):
        # No TX.WTF: the hub's own accounts sign in on the relay too (P2 §4), over TLS only.
        tls = (os.environ.get("SUBLEVELS_RELAY_TLS") or "").strip().lower() in ("1", "true", "yes")
        base = Authenticator.from_env("")
        auth = Authenticator("", room_token=base.room_token, accounts=server.hub.accounts,
                             relay_tls=tls)
        host.authenticate(auth)
        server.service.identity = auth
        _read_scope(server)
        log.info("identity: no TX.WTF; the hub's own accounts sign in on the relay (%s)",
                 "TLS" if tls else "loopback only: sublevels serve --relay-tls for others")
        return
    if mode == "off" or plan.mode == "off" or not plan.url or not hasattr(host, "authenticate"):
        log.info("identity: the relay's own check (no TX.WTF to verify sessions against%s)",
                 ", SUBLEVELS_AUTH=off" if mode == "off" else "")
        return
    auth = Authenticator.from_env(local_url(plan.url))
    host.authenticate(auth)
    server.service.identity = auth
    from .links import Links

    # A guest connection that signs in links to the account (links.py, an interim).
    hub = server.hub
    server.service.links = Links(lambda token: auth.session(token, "a link"), oplog=hub.oplog,
                                 relay_log=hub.log_relay,
                                 name_of=lambda pid: hub.native_names.get(pid, ""))
    # Every admitted connection opens its relay row (D13), and a guest principal admitted again
    # inherits no link.
    auth.on_admit = server.service.links.admit
    _read_scope(server, server.service.links)
    log.info("identity: TX.WTF sessions at %s become principals; %s", auth.txwtf_url,
             "the room token admits guests" if auth.room_token else "guests are admitted")


def _read_scope(server: Server, links=None) -> None:
    """With an authenticate hook: what each principal reads (scope.py), so an account's DC proxy
    can push its search results to that account's connections alone (FU2c part 2). A pycvc without
    the hook keeps the relay sending every connection everything, and the client polls."""
    if not hasattr(server.host, "read_scope"):
        log.info("identity: this pycvc has no read_scope: Files results are polled")
        return
    from . import scope

    scope.install(server.host, server.hub, links)


def split_address(address: str) -> tuple[str, int]:
    """``ADDR:PORT`` (``[v6]:PORT`` too) as (addr, port); port 0 is any free one."""
    addr, sep, port = address.rpartition(":")
    if not sep or not port.isdigit() or not 0 <= int(port) <= 65535:
        raise ValueError(f"{address!r} is not ADDR:PORT")
    return addr.strip("[]") or "127.0.0.1", int(port)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m sublevels.server",
                                description="Run the sublevels service.")
    p.add_argument("--http-listen", default=os.environ.get("SUBLEVELS_HTTP_LISTEN") or DEFAULT_HTTP,
                   metavar="ADDR:PORT",
                   help=f"where the HTTP API listens, or 'off' (default {DEFAULT_HTTP})")
    p.add_argument("--nmdc-listen", metavar="ADDR:PORT",
                   help="where the hub listens for NMDC, or 'off' ($SUBLEVELS_NMDC_LISTEN, "
                        "default 0.0.0.0:411)")
    p.add_argument("--nmdcs-listen", metavar="ADDR:PORT",
                   help="where the hub listens for NMDCS (TLS), or 'off' ($SUBLEVELS_NMDCS_LISTEN, "
                        "default 0.0.0.0:4111; needs $SUBLEVELS_TLS_CERT and $SUBLEVELS_TLS_KEY)")
    p.add_argument("--txwtf", default=os.environ.get("SUBLEVELS_TXWTF") or None,
                   metavar="embedded|URL|off",
                   help="TX.WTF in this process (embedded, the default when it is installed), a "
                        "separate instance's URL, or off ($SUBLEVELS_TXWTF)")
    p.add_argument("--txwtf-listen", default=os.environ.get("SUBLEVELS_TXWTF_LISTEN") or None,
                   metavar="ADDR:PORT",
                   help=f"where an embedded TX.WTF listens ($SUBLEVELS_TXWTF_LISTEN, default "
                        f"{txwtf.DEFAULT_LISTEN})")
    p.add_argument("--version", action="version", version=f"sublevels {__version__}")
    args = p.parse_args(argv)
    try:
        txwtf.plan(args.txwtf, args.txwtf_listen)
    except ValueError as e:
        p.error(str(e))
    for flag in ("http_listen", "nmdc_listen", "nmdcs_listen", "txwtf_listen"):
        value = getattr(args, flag)
        if value is not None and value != "off":
            try:
                split_address(value)
            except ValueError as e:
                p.error(f"--{flag.replace('_', '-')}: {e}")
    return args


def hub_config(args: argparse.Namespace) -> HubConfig:
    cfg = HubConfig.from_env()
    if args.nmdc_listen:
        cfg = cfg.with_(nmdc_listen=args.nmdc_listen)
    if args.nmdcs_listen:
        cfg = cfg.with_(nmdcs_listen=args.nmdcs_listen)
    return cfg


def follow_hub_in_txwtf(hub, plan, txwtf_db: str, loop, media=None):
    """TX.WTF's name, description and logos are the hub's (SERVER_SETUP §5b): an embedded one is
    set to match and kept so (txwtf_site.SiteSync, which fetches a logo kept on another site
    through MEDIA, the hub's media relay); one elsewhere is only compared, once."""
    if plan.mode == "embedded":
        if not txwtf_db:
            log.warning("txwtf: no database URL (TXWTF_API_DB_URL), so its name, description and "
                        "logos can't be set to the hub's")
            return None
        from .txwtf_site import SiteSync

        from .identity import local_url

        sync = SiteSync(hub, txwtf_db, ready_url=local_url(plan.url), media=media)
        sync.start(loop.call_later, loop)
        return sync
    if plan.mode == "external":
        async def compare():
            import httpx

            try:
                async with httpx.AsyncClient(timeout=10) as c:
                    r = await c.get(plan.url.rstrip("/") + "/site/title")
                title = r.json()  # a JSON string
            except Exception as e:  # noqa: BLE001 - a note, nothing depends on it
                log.info("txwtf: couldn't read %s's title (%s)", plan.url, e)
                return
            if isinstance(title, str) and title.strip() != hub.config.name:
                log.warning('txwtf: %s calls itself "%s", the hub "%s": they should match, and '
                            "only its operator can change it there (SERVER_SETUP §5a)", plan.url,
                            title.strip(), hub.config.name)
        loop.create_task(compare())
    return None


def follow_calls(calls, plan, txwtf_db: str, loop):
    """An embedded TX.WTF's calls set to the hub's relay, its call keys kept in the relay's file
    (txwtf_calls.HubCalls); or, with calls off, its relay_url cleared. TX.WTF elsewhere or off:
    nothing to set, and said."""
    if plan.mode != "embedded":
        log.info("calls: off (%s)", calls.why)
        return None
    if not txwtf_db:
        calls.on, calls.why = False, "no TX.WTF database URL (TXWTF_API_DB_URL) to set calls in"
        log.warning("calls: off (%s)", calls.why)
        return None
    from .identity import local_url
    from .txwtf_calls import HubCalls

    hub_calls = HubCalls(calls, txwtf_db, ready_url=local_url(plan.url))
    hub_calls.start(loop.call_later, loop)
    return hub_calls


def use_txwtf_accounts(hub, plan, reserved, env=None, transport=None) -> None:
    """With TX.WTF, its accounts are the hub's (P2 §4, #112): every username a registered nick, the
    password checked by logging in to TX.WTF over HTTP (loopback when embedded). Hub-local accounts
    are inactive meanwhile, and named here. The bot's lines and the admin console name it by its
    host (``hub.txwtf_host``: identity.provider_host)."""
    from .identity import local_url, parse_roles, provider_host
    from .nmdc.txwtf_accounts import TxwtfAccounts

    env = os.environ if env is None else env
    local = getattr(hub.accounts, "accounts", None) or {}
    if local:
        log.warning("accounts: TX.WTF is on, so the hub's own accounts are inactive: %s",
                    ", ".join(sorted(a["nick"] for a in local.values())))
    if hasattr(hub.accounts, "stop"):
        hub.accounts.stop()
    host = provider_host(plan.mode, plan.url, env, hub.config.public_address)
    accounts = TxwtfAccounts(local_url(plan.url), reserved,
                             parse_roles(env.get("SUBLEVELS_TXWTF_ROLES", "")),
                             domain=env.get("TXWTF_LOCAL_DOMAIN", ""), host=host,
                             session_seconds=hub.config.txwtf_session_seconds,
                             transport=transport)
    accounts.hub = hub
    hub.txwtf_host = host
    from .nmdc.txwtf_dms import TxwtfDms
    hub.txwtf_dms = TxwtfDms(hub, accounts)  # DM3a; started with the accounts' re-checks
    # DM3b: NMDC guests as TX.WTF guests of their own, signed in by the hub's service account (one
    # holding GuestLoginAsHub). Its password stays in the environment: never logged.
    from .nmdc.txwtf_guests import HubGuests, guests_max, service_password
    service = env.get("SUBLEVELS_TXWTF_HUB_ACCOUNT", "").strip()
    password = service_password(env) if service else ""
    if service and password:
        hub.txwtf_guests = HubGuests(hub, accounts, service, password,
                                     max_guests=guests_max(env))
        log.info("accounts: NMDC guests are TX.WTF guests of their own for each session, "
                 "signed in by the service account %s (at most %d at once)", service,
                 hub.txwtf_guests.max_guests)
    elif service:
        log.warning("accounts: SUBLEVELS_TXWTF_HUB_ACCOUNT is set but no password is: NMDC "
                    "guests stay NMDC's (SUBLEVELS_TXWTF_HUB_PASSWORD or _PASSWORD_FILE)")
    accounts.on_change = hub.refresh_roles
    hub.accounts = accounts
    log.info("accounts: TX.WTF's (%s, %s): NMDC logs in with the TX.WTF password, over TLS; "
             "the bot names it %s", plan.mode, accounts.base,
             host or "by no host (set TXWTF_LOCAL_DOMAIN or SUBLEVELS_PUBLIC_ADDRESS)")


def serve(server: Server, http_listen: str = DEFAULT_HTTP, txwtf_mode: str | None = "off",
          txwtf_listen: str | None = None) -> int:
    """Serve until the host stops; returns its exit status."""
    from pycvc.ariadne import serve_asgi

    if http_listen != "off":
        h, p = split_address(http_listen)
        serve_asgi(server.app, host=h, port=p)
    from . import links

    from .reserved import ReservedNames, install_refresh_hook, txwtf_loader

    # TX.WTF's usernames, which no guest may take (P2 §3): read from TX.WTF's database when the
    # hub knows it (the embedded one's, or TXWTF_DB_URL for a separate one), refreshed when the
    # embedded TX.WTF changes an account.
    reserved = ReservedNames(None)

    def extend(app):
        links.install(app, server.service)
        install_refresh_hook(app, reserved)

    plan = txwtf.start(txwtf_mode, txwtf_listen, serve_asgi,
                       db_url=server.db.url if server.db else "", extend=extend)
    txwtf_db = os.environ.get("TXWTF_API_DB_URL") or os.environ.get("TXWTF_DB_URL") or ""
    if plan.mode != "off":
        reserved.load = txwtf_loader(txwtf_db) if txwtf_db else None
        server.hub.reserved = reserved
        if not txwtf_db:
            log.warning("reserved nicks: no TX.WTF database URL (TXWTF_DB_URL), so TX.WTF's "
                        "usernames can't be read and no nick is refused as an account's")
    if plan.mode != "off":
        use_txwtf_accounts(server.hub, plan, reserved)
    server.service.txwtf = plan.as_tree()
    from . import txwtf_calls

    # Calls (docs/CALLS.md §9, C4): the relay as the embedded TX.WTF's call relay, as
    # bin/sublevels gave it the call flags
    server.service.calls = txwtf_calls.plan(txwtf_mode=plan.mode)
    # What /.well-known/sublevels lists of the relay (relay_publish.py). A transport
    # SUBLEVELS_RELAY_PUBLISH names with no URL stops the hub here, before the loop runs.
    from . import relay_publish

    log.info("%s", relay_publish.report(server.hub.config, server.service.calls))
    authenticate(server, plan)
    host = server.host
    listeners = dc = calls = None
    if not getattr(host, "checking", False):  # arisrvx check binds nothing
        # The loop is not running yet (host.run() runs it), so this binds before the relay listens,
        # and a port that cannot be bound stops the program here, with its traceback.
        # On the native engine (asked for, or picked by "auto"), plain NMDC uses the host's
        # (arisrvx's, or Host(net_threads=)).
        engine = pick_transport(server.hub.config) == "engine"
        net = getattr(host, "net", None) if engine else None
        listeners = host.loop.run_until_complete(start_listeners(server.hub, net=net))
        dc = start_dc_proxy(server.hub, host.loop,
                            txwtf_db if plan.mode == "embedded" else "")
        server.service.hublists.start(host.loop)
        server.hub.analytics.start(host.loop.call_later)
        # The relay's clients, in the NMDC user list (D18); under plain python there are none.
        from .participants import Sync
        Sync(server.hub, host, getattr(host, "room", None), host.loop.call_later).start()
        if server.hub.reserved is not None and server.hub.reserved.load is not None:
            host.loop.create_task(server.hub.reserved.run())

        def sweep_links():
            if server.service.links is not None:
                server.service.links.sweep()
            host.loop.call_later(60.0, sweep_links)
        host.loop.call_later(60.0, sweep_links)
        if hasattr(server.hub.accounts, "start"):  # read again every 5 s (the command line's)
            server.hub.accounts.start(host.loop.call_later, host.loop)
        if server.hub.txwtf_dms is not None:  # TX.WTF logins' conversations, every 5 s (DM3a)
            server.hub.txwtf_dms.start()
        server.hub.site_sync = follow_hub_in_txwtf(server.hub, plan, txwtf_db, host.loop,
                                                   media=server.service.media)
        calls = follow_calls(server.service.calls, plan, txwtf_db, host.loop)
        if server.service.hublist is not None:
            host.loop.run_until_complete(server.service.hublist.start())
    server.service.start()
    server.hub.publish()
    log.info("sublevels %s: publishing %s.server and %s; room-call: %s", __version__, NAMESPACE,
             server.hub.tree_path,
             ", ".join(server.exports) or "none (this host has no room-call)")
    try:
        return host.run()
    finally:
        if listeners is not None and not host.loop.is_closed():
            host.loop.run_until_complete(server.service.hublists.close())
            host.loop.run_until_complete(listeners.close(server.hub))
            if dc is not None:
                host.loop.run_until_complete(dc.close())
            if calls is not None:
                host.loop.run_until_complete(calls.close())
        server.hub.analytics.stop()
        if server.service.media is not None and not host.loop.is_closed():
            host.loop.run_until_complete(server.service.media.aclose())
        if server.service.hublist is not None and not host.loop.is_closed():
            host.loop.run_until_complete(server.service.hublist.close())
        if hasattr(server.hub.accounts, "stop"):
            server.hub.accounts.stop()
        server.service.stop()
        if server.db is not None:  # last: what the hub queued while closing is written
            server.db.close()


def start_dc_proxy(hub, loop, txwtf_db: str = ""):
    """The DC proxy (D20, P5 §6): its listener, and its certificate (the hub's NMDCS one, else
    one made in the data directory, else for the run). Downloads go into the embedded TX.WTF's
    storage (its database TXWTF_DB), partial files into the state directory. Off (``dc_proxy``
    false, or ``dc_proxy_listen`` off) or failing to start, the hub runs without it."""
    c = hub.config
    if not c.dc_proxy or c.dc_proxy_listen == "off":
        log.info("dc proxy: off")
        return None
    import tempfile

    from .dc.proxy import ProxyManager, cert_for
    try:
        state = (os.path.join(c.data_dir, "dc") if c.data_dir
                 else tempfile.mkdtemp(prefix="sublevels-dc-"))
        cert, key = cert_for(hub, state)
        dc = ProxyManager(hub, cert=cert, key=key)
        dc.partial_dir = os.path.join(state, "partial")
        if txwtf_db:
            from .dc.storage import TxwtfStore
            dc.store = TxwtfStore(txwtf_db)
        loop.run_until_complete(dc.start())
    except Exception as e:  # noqa: BLE001 - the hub runs on without it
        log.warning("dc proxy: not started (%s)", e)
        return None
    hub.dc = dc
    return dc


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if not logging.getLogger().handlers:  # arisrvx sets its own; plain python gets one like it
        logging.basicConfig(level=logging.INFO, format="[sublevels] %(name)s: %(levelname)s: "
                            "%(message)s")
    return serve(build(config=hub_config(args)), args.http_listen, args.txwtf, args.txwtf_listen)


if __name__ == "__main__":
    raise SystemExit(main())
