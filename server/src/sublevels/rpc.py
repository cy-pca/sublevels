"""The room-call front end: the functions native clients call with ``(room-call "sublevels.ping")``.

Each export is a thin wrapper over the service, as the HTTP routes are. They are registered with
``pycvc.ariadne.export``, which needs libcvc S2 (transfix/libcvc#1122). A host whose
``pycvc.ariadne`` predates it (arisrvx and pycvc 3.7.13+cvc.2 and older) serves HTTP and the
published subtree but takes no calls; :func:`register` then registers nothing and says so.
"""

from __future__ import annotations

import logging

from .service import Service

log = logging.getLogger("sublevels.rpc")

PING = "sublevels.ping"
WHOAMI = "sublevels.whoami"
SAY = "sublevels.say"
NICK = "sublevels.nick"
# Native operators' functions (P6 §6), each for callers with the admin role.
OPERATOR = ("sublevels.kick", "sublevels.redirect", "sublevels.ban", "sublevels.unban",
            "sublevels.bans", "sublevels.info", "sublevels.analytics")
# The admin console's (C1) own reads and edits, likewise for admins.
CONSOLE = ("sublevels.console", "sublevels.set", "sublevels.save_doc", "sublevels.register_lists")
# Who has been here, and from where (D13), for ops as well as admins (Joe, 2026-11-30).
PEOPLE = ("sublevels.people", "sublevels.person", "sublevels.geo", "sublevels.console_people",
          "sublevels.console_person", "sublevels.console_geo")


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
    def whoami(ctx):
        """Who this connection is, as the relay admitted it: for a client to show what its user
        may do (the admin console for admins). The session's hash is not said."""
        p = ctx.principal or {}
        pid = str(p.get("id") or "")
        name = str(p.get("name") or "")
        if service.hub is not None and not pid.startswith("txwtf:"):
            name = service.hub.native_names.get(pid, "")
        return {"id": pid, "name": name, "account": str(p.get("account") or ""),
                "roles": [str(r) for r in p.get("roles") or ()],
                "guest": not pid.startswith("txwtf:"),
                "guests": bool(service.hub is not None and service.hub.config.allow_guests)}

    @export(name=SAY, clients=True, timeout=5)
    def say(ctx, text, name=""):
        """The hub's main chat, from a native client: an account, or a guest under the name it
        chose (a minimal C2)."""
        if service.hub is None:
            return {"ok": False, "error": "no hub"}
        return service.hub.say_native(ctx.principal or {}, str(text), str(name or ""))

    @export(name=NICK, clients=True, timeout=5)
    def nick(ctx, name):
        """A guest's name in the hub's chat (P2 §3-4): checked, then kept for this connection's
        principal. The client then asks the relay for the same name (server.set)."""
        if service.hub is None:
            return {"ok": False, "error": "no hub"}
        got, why = service.hub.native_name(ctx.principal or {}, str(name or ""))
        return {"ok": False, "error": why} if why else {"ok": True, "name": got}

    def op(name):
        def wrap(fn):
            return export(fn, name=name, clients=True, roles=["admin"], timeout=10)
        return wrap

    @op("sublevels.kick")
    def kick(ctx, target, reason=""):
        return service.operator_call(ctx.principal, "kick", target, reason)

    @op("sublevels.redirect")
    def redirect(ctx, target, address, reason=""):
        return service.operator_call(ctx.principal, "redirect", target, address, reason)

    @op("sublevels.ban")
    def ban(ctx, target, duration, reason=""):
        return service.operator_call(ctx.principal, "ban", target, duration, reason)

    @op("sublevels.unban")
    def unban(ctx, target):
        return service.operator_call(ctx.principal, "unban", target)

    @op("sublevels.bans")
    def bans(ctx, text=""):
        return service.operator_call(ctx.principal, "bans", text)

    @op("sublevels.info")
    def info(ctx, target):
        return service.operator_call(ctx.principal, "info", target)

    @op("sublevels.analytics")
    def analytics(ctx, metric="", resolution="10s", since=""):
        return service.operator_call(ctx.principal, "analytics", metric, resolution, since)

    # The admin console (C1) over room-call, for a client signed in with TX.WTF (no admin token):
    # the same tree and edits as GET /admin/console and the admin API.

    @op("sublevels.console")
    async def console(ctx, offset=0, limit=50):
        if service.hub is None:
            return {"ok": False, "error": "no hub"}
        return {"ok": True, "tree": await service.admin_console(
            connections_offset=max(0, int(offset)), connections_limit=max(1, min(int(limit), 500)))}

    @op("sublevels.set")
    def set_(ctx, key, value):
        return _guard(lambda: service.hub.set_setting(str(key), value, _actor(ctx)))

    @op("sublevels.save_doc")
    def save_doc(ctx, name, text):
        return _guard(lambda: service.hub.set_document(str(name), str(text), _actor(ctx)))

    def staff(name):
        def wrap(fn):
            return export(fn, name=name, clients=True, roles=["op", "admin"], timeout=10)
        return wrap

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

    @op("sublevels.register_lists")
    async def register_lists(ctx):
        return {"ok": True, **(await service.register_hublists())}

    return [PING, WHOAMI, SAY, NICK, *OPERATOR, *CONSOLE, *PEOPLE]
