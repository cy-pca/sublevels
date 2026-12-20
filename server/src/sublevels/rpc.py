"""The room-call front end: the functions native clients call with ``(room-call "sublevels.ping")``.

Each export is a thin wrapper over the service, as the HTTP routes are. They are registered with
``pycvc.ariadne.export``, which needs libcvc S2 (transfix/libcvc#1122). A host whose
``pycvc.ariadne`` predates it (arisrvx and pycvc 3.7.13+cvc.2 and older) serves HTTP and the
published subtree but takes no calls; :func:`register` then registers nothing and says so.
"""

from __future__ import annotations

import logging

from .identity import signed_in
from .service import Service

log = logging.getLogger("sublevels.rpc")

PING = "sublevels.ping"
WHOAMI = "sublevels.whoami"
SAY = "sublevels.say"
NICK = "sublevels.nick"
# Which client a relay connection is, for its label in the NMDC user list (D18, P2 §5).
HELLO = "sublevels.hello"
# A guest connection's link to the account its user signed in to (links.py, an interim).
LINK = ("sublevels.link_begin", "sublevels.unlink")
# A guest's settings, kept per client id until libcvc keeps a document's (guest_settings.py).
GUEST = ("sublevels.guest_settings", "sublevels.guest_settings_set")
# The client's Public hubs (LAYOUT §9): the hub lists configured on this hub, by name.
PUBLIC = ("sublevels.public_lists", "sublevels.public_hubs")
# Native operators' functions (P6 §6), for ops and admins, under P6's rules for each role (an op
# may not ban for good or past op_max_ban, nor lift another's ban); analytics too (P11 §6.6).
OPERATOR = ("sublevels.kick", "sublevels.redirect", "sublevels.ban", "sublevels.unban",
            "sublevels.bans", "sublevels.info", "sublevels.analytics")
# The admin console's (C1) own read, for ops and admins (P11 §6.6: an op sees it all, and the
# settings read-only), and its edits, for admins.
CONSOLE = ("sublevels.console", "sublevels.set", "sublevels.save_doc", "sublevels.register_lists")
# The hub's own accounts (#109), for admins: listed, made (the password in the reply alone, once),
# removed, and given a role.
ACCOUNTS = ("sublevels.accounts", "sublevels.account_add", "sublevels.account_remove",
            "sublevels.account_role")
# NMDC users' files through the caller's DC proxy (D20, P5 §6.5): search, its results, and the
# download queue into the caller's TX.WTF storage. Signed-in accounts only (Q4).
FILES = ("sublevels.files.search", "sublevels.files.results", "sublevels.files.queue",
         "sublevels.files.share", "sublevels.files.settings", "sublevels.files.list",
         "sublevels.files.list_find", "sublevels.files.uploads")
# Who has been here, and from where (D13), for ops as well as admins (Joe, 2026-11-30).
PEOPLE = ("sublevels.people", "sublevels.person", "sublevels.geo", "sublevels.console_people",
          "sublevels.console_person", "sublevels.console_geo", "sublevels.series",
          "sublevels.console_series")


def available() -> bool:
    """Whether this host's ``pycvc.ariadne`` has room-call exports."""
    try:
        from pycvc.ariadne import export  # noqa: F401
    except ImportError:
        return False
    return True


def _actor(ctx) -> str:
    p = ctx.principal or {}
    return str(p.get("name") or p.get("id") or "native operator")


LINK_ARG = "__link"  # a call's last argument {"__link": <secret>}: the app's link secret (links.py)


def take_link(args: tuple, kwargs: dict) -> tuple[tuple, str | None]:
    """A call's arguments without its link secret, and the secret. The secret's dict arrives as
    the last argument, or as the keyword arguments when it is the call's only argument (a lone dict
    argument is the function's keyword arguments, ARIADNE §9.8.1). ``kwargs`` loses it in place."""
    if LINK_ARG in kwargs:
        return args, str(kwargs.pop(LINK_ARG))
    if args and isinstance(args[-1], dict) and set(args[-1]) == {LINK_ARG}:
        return args[:-1], str(args[-1][LINK_ARG])
    return args, None


def with_link(fn):
    """Strip the link secret off ``fn``'s arguments, onto ``ctx.link_secret``."""
    import functools
    import inspect

    @functools.wraps(fn)
    async def run(ctx, *args, **kwargs):
        args, ctx.link_secret = take_link(args, kwargs)
        got = fn(ctx, *args, **kwargs)
        return await got if inspect.isawaitable(got) else got
    return run


async def acting(service, ctx) -> dict:
    """Who a call's connection acts as: the account it is linked to (links.py), when the call
    carries the link's secret, else its own principal. Every staff and admin function asks this,
    and only this (rpc.register's gate)."""
    links = getattr(service, "links", None)
    if links is None:
        return dict(ctx.principal or {})
    return await links.acting(ctx.principal or {}, getattr(ctx, "link_secret", None))


def _guard(fn) -> dict:
    """An edit's result as ``{"ok": True, ...}``, or its refusal as ``{"ok": False, "error"}``."""
    try:
        got = fn()
    except (ValueError, KeyError) as e:
        return {"ok": False, "error": str(e).strip("'")}
    return {"ok": True, **(got if isinstance(got, dict) else {})}


def register(service: Service) -> list[str]:
    """Export the service's room-call functions; returns their names (none without S2)."""
    try:
        from pycvc.ariadne import export
    except ImportError:
        log.warning("this host's pycvc.ariadne has no export (libcvc S2): %s is not callable",
                    PING)
        return []

    @export(name=PING, clients=True, timeout=5)
    def ping(ctx):
        return service.ping(str(ctx.principal.get("id") or ""))

    @export(name=WHOAMI, clients=True, timeout=5)
    @with_link
    async def whoami(ctx):
        """Who this connection is: as the relay admitted it, or the account it is linked to
        (links.py): for a client to show what its user may do (the admin console for admins).
        The app calls it every 30 s, which tells the hub the connection is still there. The
        session's hash is not said."""
        p = await acting(service, ctx)
        pid = str(p.get("id") or "")
        name = str(p.get("name") or "")
        if service.hub is not None:
            service.hub.note_client(getattr(ctx, "client", None), p)  # its row's account (DM1)
        if service.hub is not None and not signed_in(pid):
            name = service.hub.native_names.get(service.hub.name_key(p), "")
        from .dc import files
        if service.hub is not None and getattr(service.hub, "dc", None) is not None:
            service.hub.dc.touch(p)  # the client is still here: its DC proxy lives on
        return {"id": pid, "name": name, "account": str(p.get("account") or ""),
                "roles": [str(r) for r in p.get("roles") or ()],
                "guest": not signed_in(pid), "linked": "via" in p,
                "guests": bool(service.hub is not None and service.hub.config.allow_guests),
                "files": files.available(service.hub, p)}

    @export(name=SAY, clients=True, timeout=5)
    @with_link
    async def say(ctx, text, name=""):
        """The hub's main chat, from a native client: an account (signed in, or linked), or a
        guest under the name it chose (a minimal C2)."""
        if service.hub is None:
            return {"ok": False, "error": "no hub"}
        return service.hub.say_native(await acting(service, ctx), str(text), str(name or ""),
                                      getattr(ctx, "client", None))

    @export(name=NICK, clients=True, timeout=5)
    @with_link
    async def nick(ctx, name):
        """A guest's name in the hub's chat (P2 §3-4): checked, then kept for this connection's
        principal. The client then asks the relay for the same name (server.set)."""
        if service.hub is None:
            return {"ok": False, "error": "no hub"}
        got, why = service.hub.native_name(await acting(service, ctx), str(name or ""),
                                           getattr(ctx, "client", None))
        return {"ok": False, "error": why} if why else {"ok": True, "name": got}

    @export(name=HELLO, clients=True, timeout=5)
    @with_link
    async def hello(ctx, label, version="", reads="", hubs="", *_):
        """Which client this is (``sublevels``, ``nicotina``, ``cyprty`` or ``ariadne``) and its
        version, for its label in the NMDC user list (D18, P2 §5), kept by the caller's own name
        as the hub knows it (Hub.declare). ``reads``: what it reads, comma-separated: "dm" for
        room DMs (DM2), so NMDC users' private messages reach it (Hub.note_reader, by the
        caller's own record, ctx.client). ``hubs``: the app's hub counts, normal/registered/op,
        for its tag's H: (docs/CLIENT_MULTIHUB.md §8). Any further arguments are ignored: a
        caller can't say which entry is its own (transfix/libcvc#1657). Informational."""
        if service.hub is None:
            return {"ok": False, "error": "no hub"}
        p = await acting(service, ctx)
        service.hub.note_client(getattr(ctx, "client", None), p)
        service.hub.note_reader(getattr(ctx, "client", None), str(reads or ""))
        return service.hub.declare(p, str(label or ""), str(version or ""),
                                   hubs if isinstance(hubs, str) else "")

    @export(name=LINK[0], clients=True, timeout=5)
    def link_begin(ctx):
        """A one-time code (60 s) for this guest connection to link to the account its user
        signs in to: POST /sublevels/link {nonce} with the TX.WTF session (links.py)."""
        links = getattr(service, "links", None)
        if links is None:
            return {"ok": False, "error": "this hub has no website to link to"}
        try:
            return {"ok": True, "nonce": links.begin(str((ctx.principal or {}).get("id") or ""))}
        except ValueError as e:
            return {"ok": False, "error": str(e)}

    @export(name=GUEST[0], clients=True, timeout=5)
    async def guest_settings(ctx, client_id):
        """A guest's kept settings (guest_settings.py, an interim): {nick, description, prefs}."""
        try:
            return {"ok": True, "settings": await service.guest_settings.get(str(client_id))}
        except ValueError as e:
            return {"ok": False, "error": str(e)}

    @export(name=GUEST[1], clients=True, timeout=5)
    def guest_settings_set(ctx, client_id, settings):
        try:
            return {"ok": True, "settings": service.guest_settings.put(str(client_id), settings)}
        except ValueError as e:
            return {"ok": False, "error": str(e)}

    @export(name=PUBLIC[0], clients=True, timeout=5)
    def public_lists(ctx):
        """The hub lists configured on this hub (STATE hublists.sources)."""
        pl = service.public_lists
        return {"ok": True, "sources": pl.listing() if pl is not None else []}

    @export(name=PUBLIC[1], clients=True, timeout=45)
    async def public_hubs(ctx, name, text=""):
        """The hubs of the configured list ``name`` (never a URL: hublist/public.py), filtered by
        ``text``."""
        pl = service.public_lists
        if pl is None:
            return {"ok": False, "error": "this hub serves no public lists"}
        try:
            return {"ok": True, **await pl.hubs(str(name), str(text or ""))}
        except KeyError as e:
            return {"ok": False, "error": str(e).strip("'\"")}

    @export(name=LINK[1], clients=True, timeout=5)
    def unlink(ctx):
        """Sign-out: this connection is a guest again."""
        links = getattr(service, "links", None)
        pid = str((ctx.principal or {}).get("id") or "")
        return {"ok": True, "unlinked": bool(links is not None and links.unlink(pid))}

    def gate(name, roles):
        """Export ``fn`` for callers that act (acting()) with one of ``roles``; anyone else gets
        ``forbidden``. The check is this program's, not the relay's ``roles=``, since a linked
        guest's roles are known only here. ``ctx.principal`` is then the acting principal."""
        import inspect

        from pycvc.ariadne import CallError

        def wrap(fn):
            async def run(ctx, *args, **kwargs):
                args, ctx.link_secret = take_link(args, kwargs)
                p = await acting(service, ctx)
                if not set(p.get("roles") or ()) & set(roles):
                    raise CallError("forbidden", f"{name} is for {' and '.join(roles)} only")
                ctx.principal = p
                got = fn(ctx, *args, **kwargs)
                return await got if inspect.isawaitable(got) else got
            run.__name__ = fn.__name__
            run.__doc__ = fn.__doc__
            return export(run, name=name, clients=True, timeout=10)
        return wrap

    def op(name):
        return gate(name, ["admin"])

    def staff(name):
        return gate(name, ["op", "admin"])

    @staff("sublevels.kick")
    def kick(ctx, target, reason=""):
        return service.operator_call(ctx.principal, "kick", target, reason)

    @staff("sublevels.redirect")
    def redirect(ctx, target, address, reason=""):
        return service.operator_call(ctx.principal, "redirect", target, address, reason)

    @staff("sublevels.ban")
    def ban(ctx, target, duration, reason=""):
        return service.operator_call(ctx.principal, "ban", target, duration, reason)

    @staff("sublevels.unban")
    def unban(ctx, target):
        return service.operator_call(ctx.principal, "unban", target)

    @staff("sublevels.bans")
    def bans(ctx, text=""):
        return service.operator_call(ctx.principal, "bans", text)

    @staff("sublevels.info")
    def info(ctx, target):
        return service.operator_call(ctx.principal, "info", target)

    @staff("sublevels.analytics")
    def analytics(ctx, metric="", resolution="10s", since=""):
        return service.operator_call(ctx.principal, "analytics", metric, resolution, since)

    # The admin console (C1) over room-call, for a client signed in with TX.WTF (no admin token):
    # the same tree and edits as GET /admin/console and the admin API.

    @staff("sublevels.console")
    async def console(ctx, offset=0, limit=50):
        if service.hub is None:
            return {"ok": False, "error": "no hub"}
        tree = await service.admin_console(
            connections_offset=max(0, int(offset)), connections_limit=max(1, min(int(limit), 500)))
        # The console shows the settings editable to an admin only (STATE.md "Admin").
        tree["role"] = "admin" if "admin" in (ctx.principal.get("roles") or ()) else "op"
        return {"ok": True, "tree": tree}

    @op("sublevels.set")
    def set_(ctx, key, value):
        return _guard(lambda: service.hub.set_setting(str(key), value, _actor(ctx)))

    @op(ACCOUNTS[0])
    def accounts(ctx):
        acc = service.hub.accounts if service.hub is not None else None
        rows = getattr(acc, "accounts", None)
        if rows is None:
            return {"ok": False, "error": "this hub's accounts aren't its own"}
        return {"ok": True, "accounts": [{"nick": a["nick"], "role": a["role"],
                                          "location_exempt": a["location_exempt"]}
                                         for a in sorted(rows.values(), key=lambda a: a["nick"])]}

    @op(ACCOUNTS[1])
    async def account_add(ctx, nick, role="user"):
        """A hub-local account; its password is in this reply alone, shown once (never logged)."""
        if service.hub is None:
            return {"ok": False, "error": "no hub"}
        return await service.hub.ops.add_account(_actor(ctx), str(nick), str(role or "user"))

    @op(ACCOUNTS[2])
    def account_remove(ctx, nick):
        if service.hub is None or not hasattr(service.hub.accounts, "remove"):
            return {"ok": False, "error": "this hub's accounts aren't its own"}
        if not service.hub.accounts.remove(str(nick)):
            return {"ok": False, "error": f"{nick} has no account"}
        service.hub.oplog("unregister", _actor(ctx), str(nick), "")
        service.hub.refresh_roles()
        return {"ok": True}

    @op(ACCOUNTS[3])
    def account_role(ctx, nick, role):
        from .nmdc.accounts import ROLES, _key

        acc = service.hub.accounts if service.hub is not None else None
        rows = getattr(acc, "accounts", None)
        if rows is None:
            return {"ok": False, "error": "this hub's accounts aren't its own"}
        a = rows.get(_key(str(nick)))
        if a is None or role not in ROLES:
            return {"ok": False, "error": f"no account {nick!r}" if a is None
                    else f"a role is one of {', '.join(ROLES)}"}
        acc.put(a["nick"], a["password"], role, a["location_exempt"])
        service.hub.oplog("set_role", _actor(ctx), a["nick"], role)
        service.hub.refresh_roles()
        return {"ok": True, "nick": a["nick"], "role": role}

    @op("sublevels.save_doc")
    def save_doc(ctx, name, text):
        return _guard(lambda: service.hub.set_document(str(name), str(text), _actor(ctx)))

    @staff("sublevels.people")
    async def people(ctx, text="", limit=50):
        if service.hub is None:
            return {"ok": False, "error": "no hub"}
        return {"ok": True, **await service.hub.people(str(text), int(limit))}

    @staff("sublevels.person")
    async def person(ctx, key, limit=100, offset=0):
        if service.hub is None:
            return {"ok": False, "error": "no hub"}
        try:
            return {"ok": True, **await service.hub.person(str(key), int(limit), int(offset),
                                                           actor=_actor(ctx))}
        except ValueError as e:
            return {"ok": False, "error": str(e)}

    @staff("sublevels.geo")
    async def geo(ctx, days=7, top=25):
        if service.hub is None:
            return {"ok": False, "error": "no hub"}
        return {"ok": True, **await service.hub.geo_stats(float(days), int(top))}

    # The same, shaped for the admin console (nmdc/console.py), one state-set-tree each.

    @staff("sublevels.console_people")
    async def console_people(ctx, text="", limit=50):
        from .nmdc.console import people_tree
        return {"ok": True, "tree": await people_tree(service.hub, str(text), int(limit))}

    @staff("sublevels.console_person")
    async def console_person(ctx, key, limit=100, offset=0):
        from .nmdc.console import person_tree
        try:
            return {"ok": True, "tree": await person_tree(service.hub, str(key), int(limit),
                                                          int(offset), actor=_actor(ctx))}
        except ValueError as e:
            return {"ok": False, "error": str(e)}

    @staff("sublevels.console_geo")
    async def console_geo(ctx, days=7, top=25):
        from .nmdc.console import geo_tree
        return {"ok": True, "tree": await geo_tree(service.hub, float(days), int(top))}

    @staff("sublevels.series")
    async def series(ctx, window="1h"):
        if service.hub is None:
            return {"ok": False, "error": "no hub"}
        try:
            return {"ok": True, **await service.hub.history(str(window))}
        except ValueError as e:
            return {"ok": False, "error": str(e)}

    @staff("sublevels.console_series")
    async def console_series(ctx, window="1h"):
        from .nmdc.console import series_tree
        try:
            return {"ok": True, "tree": await series_tree(service.hub, str(window))}
        except ValueError as e:
            return {"ok": False, "error": str(e)}

    @export(name=FILES[0], clients=True, timeout=10)
    @with_link
    async def files_search(ctx, query="", type="any", size=0, max_size=False, tth=""):
        """A search of NMDC users' files, as the caller's DC proxy's active $Search."""
        from .dc import files
        return files.search(service.hub, await acting(service, ctx), query, type, size,
                            max_size, tth)

    @export(name=FILES[1], clients=True, timeout=10)
    @with_link
    async def files_results(ctx, search_id=0, since=None, limit=200):
        """A search's file results, one row per TTH with every user who has it: all of them, or
        with ``since`` (a cursor) only what changed after it (FU2c)."""
        from .dc import files
        return files.results(service.hub, await acting(service, ctx), search_id, since, limit)

    @export(name=FILES[2], clients=True, timeout=10)
    @with_link
    async def files_queue(ctx, op="list", arg=None):
        """The caller's downloads into its TX.WTF storage: list, add {tth, size, name, sources,
        folder}, remove <id>, retry <id>."""
        from .dc import files
        if str(op or "") == "add_folder":  # a folder of a browsed list, expanded in a thread
            return await files.add_folder(service.hub, await acting(service, ctx), arg)
        return files.queue(service.hub, await acting(service, ctx), str(op or "list"), arg)

    @export(name=FILES[3], clients=True, timeout=10)
    @with_link
    async def files_share(ctx, op="get", roots=None):
        """The caller's share roots (TX.WTF tags; nothing is shared until it names one): get,
        set [{tag, name}, …], refresh (FU4a), or tags (its own file tags, FU4a)."""
        from .dc import files
        if str(op or "") == "tags":  # the caller's own file tags, read from its TX.WTF database
            return await files.share_tags(service.hub, await acting(service, ctx))
        return files.share(service.hub, await acting(service, ctx), str(op or "get"), roots)

    @export(name=FILES[4], clients=True, timeout=10)
    @with_link
    async def files_settings(ctx, op="get", value=None):
        """The caller's DC proxy settings, the account's on every device (FU2): get, or set
        {downloads_folder}. ``kept`` says whether the account has any yet."""
        from .dc import files
        return files.settings(service.hub, await acting(service, ctx), str(op or "get"), value)

    @export(name=FILES[5], clients=True, timeout=10)
    @with_link
    async def files_list(ctx, user="", path=None, offset=0, limit=500, refresh=False):
        """One folder of USER's file list ("" for the caller's own share), fetched by the
        caller's DC proxy if need be: its state (fetching, ready or failed), subfolders and
        files, paged (FU3a)."""
        from .dc import files
        return files.browse(service.hub, await acting(service, ctx), user, path, offset, limit,
                            refresh)

    @export(name=FILES[6], clients=True, timeout=10)
    @with_link
    async def files_list_find(ctx, user="", query="", offset=0, limit=500):
        """The files in USER's list whose path holds every term of QUERY, paged (FU3a)."""
        from .dc import files
        return await files.browse_find(service.hub, await acting(service, ctx), user, query,
                                       offset, limit)

    @export(name=FILES[7], clients=True, timeout=10)
    @with_link
    async def files_uploads(ctx):
        """The caller's uploads: under way, the last finished, its slots (FU4a)."""
        from .dc import files
        return files.uploads(service.hub, await acting(service, ctx))

    @op("sublevels.register_lists")
    async def register_lists(ctx):
        return {"ok": True, **(await service.register_hublists())}

    return [PING, WHOAMI, SAY, NICK, HELLO, *LINK, *GUEST, *PUBLIC, *OPERATOR, *CONSOLE,
            *ACCOUNTS, *PEOPLE, *FILES]
