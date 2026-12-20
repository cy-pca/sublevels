"""The HTTP API: a FastAPI app over the service.

- ``GET /healthz``: up, and the version.
- ``GET /stats``: the live user count, which is public (D14).
- ``GET /admin/stats``: D14's counters and live values, for operators.
- ``GET /documents/motd`` and ``GET /documents/rules``: the hub's message of the day and rules
  (D9), which anyone may read; ``PUT /admin/documents/<name>`` with ``{"text": ..., "by": ...}``
  replaces one.
- ``GET /admin/connections/related?client_id=``: the addresses an id was seen at, and the other
  ids seen at them (IDENTITY.md 3.8).
- ``GET /admin/connections``: the connection log (D13), live and stored, filtered by ``nick``,
  ``address``, ``client_id`` or ``country``, newest first (``limit``, default 100; ``offset``
  for the next page).
- ``GET /admin/console``: everything the admin console shows, as its state subtree
  (spec/client/STATE.md "Admin"), with ``connections_offset`` and ``connections_limit`` for the
  connection log's page.
- ``GET /admin/settings`` and ``PUT /admin/settings`` (``{"key", "value", "by"}``): the hub's
  settings for the admin console, and an admin's change to one of those it may change while the
  hub runs (``settable``); ``POST /admin/redirect`` (``{"nick", "address", "reason", "by"}``).
- ``GET /admin/bans``, ``POST /admin/bans`` (``{"target", "duration", "reason", "by"}``),
  ``DELETE /admin/bans/<id>``; ``POST /admin/kick`` (``{"nick", "reason", "by"}``); and
  ``GET /admin/oplog``, the operator log (P6 §4, §7). The admin API acts as an admin.
- ``GET /admin/analytics``: the metrics there are; with ``metric`` (and ``resolution`` 10s, 1m
  or 1h, ``since``, ``until``, Unix seconds; the last hour by default), its points (D14).
- In hublist mode (D16, P10 §4): ``GET /hublist.xml``, ``/hublist.xml.bz2`` and
  ``/hublist-<cc>.xml.bz2``, with ``ETag`` and ``Last-Modified``; and for operators
  ``GET /admin/hublist`` (the entries, by ``state``), ``PUT /admin/hublist/state`` (``{"address",
  "state"}``: listed, hidden, banned...), ``DELETE /admin/hublist/entry?address=`` and
  ``POST /admin/hublist/ping`` (``{"address"}``: ping it now) and ``POST /admin/hublist/mirrors``
  (fetch the mirrors now).
- ``GET /hublists`` and ``GET /hublists/<name>.json?q=``: the public hub lists this hub is
  configured with (``SUBLEVELS_PUBLIC_LISTS``), by name, fetched and cached by the hub
  (hublist/public.py); and ``GET /.well-known/sublevels``, the hub's discovery document
  (Service.discovery). Public: anyone may read them, from any origin, at most 60 a minute from
  one address.
- ``GET /admin/hublists``: the hub-list targets, each registration's result and the pingers'
  visits (P9, D15); ``POST /admin/hublists/register`` registers with every push target now.
- ``POST /media/ticket`` (``{"url"}``, a TX.WTF session as the bearer) and
  ``GET /media/fetch/<ticket>``: the media relay, other sites' pictures and videos for the browser
  page (media.py).

The ``/admin`` routes take ``Authorization: Bearer <token>`` (the service's ``admin_token``;
without one they are off). The admin document and stored history are M2's.
"""

from __future__ import annotations

import hmac

from email.utils import formatdate

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import Response

from . import __version__
from .nmdc.documents import NAMES, DocumentError
from .service import Service

PUBLIC_RATE = (60, 60.0)  # the public JSON routes: requests a minute from one address
MAX_FILTER = 100  # characters of a hub list's filter (?q=) used


def create_app(service: Service) -> FastAPI:
    app = FastAPI(title="sublevels", version=__version__)
    from .links import install

    install(app, service)  # POST /sublevels/link (links.py)
    from .media import install as install_media

    install_media(app, service)  # POST /media/ticket, GET /media/fetch/<ticket> (media.py)

    # Public, read-only JSON a client on any origin may read (the native client's Public hubs,
    # docs/CLIENT_MULTIHUB.md §5.1, and its discovery of the hub, §3): cached by a client for 5
    # minutes, and at most PUBLIC_RATE of them a minute from one address (429 past it).
    from .links import client_address
    from .nmdc.limits import Window, client_group

    public_windows: dict[str, Window] = {}

    def public(request: Request, response: Response) -> None:
        key = client_group(client_address(request)) or "?"
        w = public_windows.get(key)
        if w is None:
            if len(public_windows) >= 4096:
                public_windows.pop(next(iter(public_windows)))
            w = public_windows[key] = Window(*PUBLIC_RATE)
        if not w.allow(service.clock()):
            raise HTTPException(429, "too many requests: try again in a minute",
                                headers={"Retry-After": "60"})
        response.headers["Cache-Control"] = "public, max-age=300"
        response.headers["Access-Control-Allow-Origin"] = "*"

    # The client's Public hubs (LAYOUT §9): the lists configured on this hub, by name only. A
    # client never names a URL, so the hub fetches only what its operator configured.
    @app.get("/hublists")
    def public_lists(request: Request, response: Response) -> dict:
        public(request, response)
        pl = service.public_lists
        return {"sources": pl.listing() if pl is not None else []}

    @app.get("/hublists/{name}.json")
    async def public_hubs(name: str, request: Request, response: Response, q: str = "") -> dict:
        public(request, response)
        pl = service.public_lists
        if pl is None:
            raise HTTPException(404, "this hub serves no public lists")
        try:
            return await pl.hubs(name, q[:MAX_FILTER])
        except KeyError as e:
            raise HTTPException(404, str(e).strip("'\""))

    # What a client that found this hub by its $Lock (Pk=sublevels) needs for its own features:
    # its relay and its TX.WTF site (Service.discovery).
    @app.get("/.well-known/sublevels")
    def well_known_sublevels(request: Request, response: Response) -> dict:
        public(request, response)
        return service.discovery()

    @app.get("/healthz")
    def healthz() -> dict:
        return service.health()

    @app.get("/stats")
    def stats() -> dict:
        return service.public_stats()

    @app.get("/stats/live")
    def stats_live() -> dict:
        """Anyone may read: the hub's totals, its share distribution, live connections and users
        online, and users by country with their shares (P11 §6.6; the names of txwtf's
        /stats/public where they mean the same). Nothing that names a user or an address."""
        return service.public_live()

    def operator(authorization: str = Header(default="")) -> None:
        token = service.admin_token
        if not token:
            raise HTTPException(404, "the admin API is off (no admin token)")
        scheme, _, given = authorization.partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(given.encode(), token.encode()):
            raise HTTPException(401, "a bearer token is required",
                                headers={"WWW-Authenticate": "Bearer"})

    @app.get("/admin/stats", dependencies=[Depends(operator)])
    def admin_stats() -> dict:
        return service.admin_stats()

    def _name(name: str) -> str:
        if service.hub is None or name not in NAMES:
            raise HTTPException(404, f"no document {name!r}")
        return name

    @app.get("/documents/{name}")
    def document(name: str) -> dict:
        return service.hub.documents.get(_name(name))

    @app.put("/admin/documents/{name}", dependencies=[Depends(operator)])
    def set_document(name: str, text: str = Body(...), by: str = Body(default="")) -> dict:
        try:
            return service.hub.set_document(_name(name), text, by)
        except DocumentError as e:
            raise HTTPException(422, f"{name}: {e}")

    @app.get("/admin/connections", dependencies=[Depends(operator)])
    async def admin_connections(nick: str = "", address: str = "", client_id: str = "",
                                country: str = "", limit: int = 100, offset: int = 0) -> dict:
        if service.hub is None:
            raise HTTPException(404, "no hub")
        return await service.hub.connections(nick=nick, address=address, client_id=client_id,
                                             country=country, limit=limit, offset=offset)

    from .nmdc.operators import OpError

    def _ops():
        if service.hub is None:
            raise HTTPException(404, "no hub")
        return service.hub.ops

    @app.get("/admin/bans", dependencies=[Depends(operator)])
    def admin_bans(filter: str = "") -> dict:
        return {"bans": _ops().bans(filter)}

    @app.post("/admin/bans", dependencies=[Depends(operator)])
    async def admin_ban(target: str = Body(...), duration: str = Body(""), reason: str = Body(""),
                        by: str = Body("admin API"), until: float | None = Body(None),
                        start: float | None = Body(None)) -> dict:
        # ``until``/``start`` (Unix seconds) take the place of ``duration`` for an imported ban.
        # On the hub's loop (not a worker thread), so the ban can widen from the connection log.
        if until is None and not duration:
            raise HTTPException(422, "a duration, or until")
        try:
            return _ops().ban(by, "admin", target, duration, reason, until=until, start=start)
        except OpError as e:
            raise HTTPException(422, str(e))

    @app.delete("/admin/bans/{ban_id}", dependencies=[Depends(operator)])
    def admin_unban(ban_id: int, by: str = "admin API") -> dict:
        try:
            return _ops().unban(by, "admin", f"#{ban_id}")
        except OpError as e:
            raise HTTPException(404, str(e))

    @app.get("/admin/console", dependencies=[Depends(operator)])
    async def admin_console(connections_offset: int = 0, connections_limit: int = 50) -> dict:
        if service.hub is None:
            raise HTTPException(404, "no hub")
        return await service.admin_console(
            connections_offset=max(0, connections_offset),
            connections_limit=max(1, min(connections_limit, 500)))

    @app.get("/admin/console/people", dependencies=[Depends(operator)])
    async def admin_console_people(q: str = "", limit: int = 50) -> dict:
        from .nmdc.console import people_tree
        return await people_tree(_ops().hub, q, limit)

    @app.get("/admin/console/person/{key:path}", dependencies=[Depends(operator)])
    async def admin_console_person(key: str, limit: int = 100, offset: int = 0,
                                   by: str = "admin console") -> dict:
        from .nmdc.console import person_tree
        try:
            return await person_tree(_ops().hub, key, limit, offset, actor=by)
        except ValueError as e:
            raise HTTPException(422, str(e))

    @app.get("/admin/console/geo", dependencies=[Depends(operator)])
    async def admin_console_geo(days: float = 7.0, top: int = 25) -> dict:
        from .nmdc.console import geo_tree
        return await geo_tree(_ops().hub, days, top)

    @app.get("/admin/console/series", dependencies=[Depends(operator)])
    async def admin_console_series(window: str = "1h") -> dict:
        from .nmdc.console import series_tree
        try:
            return await series_tree(_ops().hub, window)
        except ValueError as e:
            raise HTTPException(422, str(e))

    @app.get("/admin/settings", dependencies=[Depends(operator)])
    def admin_settings() -> dict:
        # The admin API's token is an admin's (P6 §1); the console shows its edits to that role.
        return {"role": "admin", **_ops().hub.settings()}

    @app.put("/admin/settings", dependencies=[Depends(operator)])
    def admin_set(key: str = Body(...), value=Body(...), by: str = Body("admin API")) -> dict:
        try:
            return {"role": "admin", **_ops().hub.set_setting(key, value, by)}
        except ValueError as e:
            raise HTTPException(422, str(e))

    @app.post("/admin/redirect", dependencies=[Depends(operator)])
    def admin_redirect(nick: str = Body(...), address: str = Body(...), reason: str = Body(""),
                       by: str = Body("admin API")) -> dict:
        try:
            return _ops().redirect(by, "admin", nick, address, reason)
        except OpError as e:
            raise HTTPException(422, str(e))

    @app.post("/admin/kick", dependencies=[Depends(operator)])
    def admin_kick(nick: str = Body(...), reason: str = Body(""),
                   by: str = Body("admin API")) -> dict:
        try:
            return _ops().kick(by, "admin", nick, reason)
        except OpError as e:
            raise HTTPException(422, str(e))

    @app.get("/admin/oplog", dependencies=[Depends(operator)])
    async def admin_oplog(actor: str = "", target: str = "", action: str = "",
                          limit: int = 100) -> dict:
        hub = _ops().hub
        live = [a for a in hub.actions if (not actor or a["actor"] == actor)
                and (not target or a["target"] == target)
                and (not action or a["action"] == action)][-limit:][::-1]
        stored = await hub.connlog.query_actions(actor=actor, target=target, action=action,
                                                 limit=limit) if hub.connlog is not None else []
        return {"recent": live, "stored": stored}

    @app.get("/admin/analytics", dependencies=[Depends(operator)])
    async def admin_analytics(metric: str = "", resolution: str = "10s",
                              since: float | None = None, until: float | None = None) -> dict:
        try:
            return await service.analytics(metric, resolution, since, until)
        except ValueError as e:
            raise HTTPException(422, str(e))

    def _hublist():
        if service.hublist is None:
            raise HTTPException(404, "this server is not a hub list (SUBLEVELS_HUBLIST)")
        return service.hublist

    def _list_file(name: str, request: Request) -> Response:
        got = _hublist().lists.get(name)
        if got is None:
            raise HTTPException(404, f"no {name}")
        body, etag, mtime = got
        headers = {"ETag": etag, "Last-Modified": formatdate(mtime, usegmt=True),
                   "Cache-Control": "public, max-age=300"}
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=headers)
        kind = "application/x-bzip2" if name.endswith(".bz2") else "application/xml"
        return Response(body, media_type=kind, headers=headers)

    @app.get("/hublist.xml")
    def hublist_xml(request: Request):
        return _list_file("hublist.xml", request)

    @app.get("/hublist.xml.bz2")
    def hublist_bz2(request: Request):
        return _list_file("hublist.xml.bz2", request)

    @app.get("/hublist-{cc}.xml.bz2")
    def hublist_country(cc: str, request: Request):
        return _list_file(f"hublist-{cc.lower()}.xml.bz2", request)

    @app.get("/admin/hublist", dependencies=[Depends(operator)])
    def admin_hublist(state: str = "") -> dict:
        h = _hublist()
        return {"stats": h.stats(), "entries": h.entries(state)}

    @app.put("/admin/hublist/state", dependencies=[Depends(operator)])
    def admin_hublist_state(address: str = Body(...), state: str = Body(...)) -> dict:
        try:
            e = _hublist().set_state(address, state)
        except ValueError as err:
            raise HTTPException(422, str(err))
        if e is None:
            raise HTTPException(404, f"no entry {address!r}")
        return e

    @app.delete("/admin/hublist/entry", dependencies=[Depends(operator)])
    def admin_hublist_delete(address: str) -> dict:
        try:
            if not _hublist().delete(address):
                raise HTTPException(404, f"no entry {address!r}")
        except ValueError as err:
            raise HTTPException(422, str(err))
        return {"ok": True}

    @app.post("/admin/hublist/mirrors", dependencies=[Depends(operator)])
    async def admin_hublist_mirrors() -> dict:
        return await _hublist().mirror_once()

    @app.post("/admin/hublist/ping", dependencies=[Depends(operator)])
    async def admin_hublist_ping(address: str = Body(..., embed=True)) -> dict:
        from .hublist.store import normalise

        h = _hublist()
        try:
            e = h.store.get(normalise(address))
        except ValueError as err:
            raise HTTPException(422, str(err))
        if e is None:
            raise HTTPException(404, f"no entry {address!r}")
        got = await h.ping_one(e)
        h.lists.built_at = -1e18  # an operator's ping shows in the next list, not in 5 minutes
        return got or {"busy": True}

    @app.get("/admin/stats/live", dependencies=[Depends(operator)])
    def admin_stats_live() -> dict:
        """P11 §6.1's live snapshots in full: modes, places, networks, addresses and clones."""
        return _ops().hub.live_stats()

    @app.get("/admin/people", dependencies=[Depends(operator)])
    async def admin_people(q: str = "", limit: int = 50) -> dict:
        """Everyone seen, online or not: accounts, and guests by client id (D13)."""
        return await _ops().hub.people(q, limit)

    @app.get("/admin/people/{key:path}", dependencies=[Depends(operator)])
    async def admin_person(key: str, limit: int = 100, offset: int = 0,
                           by: str = "admin API") -> dict:
        """One person's logins, machines (client ids), addresses and nicks: key is
        account:<name>, id:<client id>, ip:<address> or nick:<nick>."""
        try:
            return await _ops().hub.person(key, limit, offset, actor=by)
        except ValueError as e:
            raise HTTPException(422, str(e))

    @app.get("/admin/accounts", dependencies=[Depends(operator)])
    async def admin_accounts() -> dict:
        """The registered accounts, with their logins, machines and last login (P11 §4)."""
        return await _ops().hub.accounts_table()

    @app.get("/admin/geo", dependencies=[Depends(operator)])
    async def admin_geo(days: float = 7.0, top: int = 25) -> dict:
        """Where users connect from: now, and over the last `days`."""
        return await _ops().hub.geo_stats(days, top)

    @app.get("/admin/series", dependencies=[Depends(operator)])
    async def admin_series(window: str = "1h") -> dict:
        """P11 §6.2-§6.3 over a window (1h, 1d, 1w, 1m or all): the named series, users by
        country, and the connection log's logins, sessions, clients and refusals."""
        try:
            return await _ops().hub.history(window)
        except ValueError as e:
            raise HTTPException(422, str(e))

    @app.get("/admin/connections/related", dependencies=[Depends(operator)])
    async def admin_related(client_id: str) -> dict:
        if service.hub is None:
            raise HTTPException(404, "no hub")
        return await service.hub.related(client_id)

    @app.get("/admin/hublists", dependencies=[Depends(operator)])
    def admin_hublists() -> dict:
        return service.admin_hublists()

    @app.post("/admin/hublists/register", dependencies=[Depends(operator)])
    async def register_hublists() -> dict:
        return await service.register_hublists()

    return app
