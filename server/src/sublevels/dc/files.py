"""The relay calls for files (P5 §6.5), as plain functions of the hub and the acting principal;
rpc.py exports them as ``sublevels.files.search``, ``sublevels.files.results`` and
``sublevels.files.queue``. Each answers ``{"ok": True, …}`` or ``{"ok": False, "error": …}``.

- **search** sends the caller's search as its proxy's active ``$Search`` (P4 §1, P5 §6.3) and
  returns the search's id.
- **results** gives that search's file results so far, one row per TTH with every user who has it
  (so a download can use them all as sources), largest number of sources first.
- **queue** lists, adds (``{tth, size, name, sources, folder}``), removes and retries downloads
  into the caller's TX.WTF storage (queue.py), and (FU2b) pauses, resumes, sets a download's
  priority (``{id, priority: low|normal|high}``) and moves it (``{id, folder, name?}``).
- **share** gets or sets the caller's share roots (F2, FILES §2.4): TX.WTF tags whose files NMDC
  users may then browse and download. Nothing is shared until the user names a tag here. The roots
  are kept with the account (keep.py, FU2) and shared again whenever its client opens its proxy,
  and only while the client is there (#200 review, S1).
- **settings** gets or sets the account's other settings: its download folder (FU2). Both are the
  TX.WTF user's, by id; ``ok: false`` while the hub can't read what it keeps.

Only signed-in TX.WTF accounts on a hub with the DC proxy and the embedded TX.WTF can download;
:func:`available` says whether, and why not, for the client to show.
"""

from __future__ import annotations

from .storage import StorageError, txwtf_user


def _proxy(hub, principal):
    if hub is None or getattr(hub, "dc", None) is None:
        return None, "this hub has no DC proxy"
    return hub.dc.open(principal)


def available(hub, principal) -> dict:
    """Whether the caller can search and download NMDC users' files here, and why not."""
    if hub is None or getattr(hub, "dc", None) is None or not hub.dc.on:
        return {"search": False, "download": False, "why": "this hub's DC proxy is off"}
    if not str((principal or {}).get("id") or "").startswith(("txwtf:", "account:")):
        return {"search": False, "download": False,
                "why": "sign in to search and download NMDC users' files"}
    if hub.dc.store is None:
        return {"search": True, "download": False,
                "why": "this hub has no storage to download into"}
    if txwtf_user(principal) is None:
        return {"search": True, "download": False,
                "why": "only accounts with storage on this hub can download"}
    return {"search": True, "download": True, "why": ""}


def search(hub, principal, query: str = "", type_: str = "any", size: int = 0,
           max_size: bool = False, tth: str = "") -> dict:
    p, why = _proxy(hub, principal)
    if p is None:
        return {"ok": False, "error": why}
    try:
        sid = p.search(str(query or ""), type_=str(type_ or "any"), size=int(size or 0),
                       max_size=bool(max_size), tth=str(tth or ""))
    except (TypeError, ValueError) as e:
        return {"ok": False, "error": str(e)}
    path = p.push_path()  # its results pushed there, for this account's connections alone (FU2c)
    return {"ok": True, "id": sid, **({"path": path} if path else {})}


RESULTS_LIMIT = 500  # rows a results call gives at most (FU2c)


def results(hub, principal, search_id: int = 0, since=None, limit: int = 200) -> dict:
    """A search's file results, one row per TTH with every user who has it (FU2c).

    - Without SINCE (an older client): all of them, the most shared first, as ``results``.
    - With SINCE, a cursor: only the rows changed after it, whole (upserts by TTH), the oldest
      change first, at most LIMIT (500 at most), as ``rows``. ``seq`` is the cursor to ask with
      next; ``more`` says the limit cut the answer; ``done`` that the search's window (the hub's
      sr_window, 30 s) is over, so nothing more will come; ``reset`` that SINCE isn't this
      search's (ahead of it), so the client starts again from these rows.
    - ``expired``: the hub keeps no results for this id (pushed out by newer searches, kept past
      10 minutes, or the hub restarted): search again.

    Only the caller's own proxy's searches: ids are the hub's, from a random start each run, and a
    proxy holds only its own account's."""
    p, why = _proxy(hub, principal)
    if p is None:
        return {"ok": False, "error": why}
    sid = int(search_id or p.search_id)
    f = p.results_for(sid)
    if since is None:  # the whole set, as before FU2c
        rows = list(f.rows.values()) if f is not None else []
        out = sorted(rows, key=lambda x: (-len(x["sources"]), -x["free"], x["name"]))
        return {"ok": True, "id": sid, "results": out, "expired": f is None,
                "seq": f.seq if f is not None else 0}
    if f is None:
        return {"ok": True, "id": sid, "rows": [], "seq": 0, "more": False, "done": True,
                "expired": True, "reset": False}
    try:
        since, limit = int(since), max(1, min(RESULTS_LIMIT, int(limit or 200)))
    except (TypeError, ValueError):
        return {"ok": False, "error": "since and limit are numbers"}
    reset = since < 0 or since > f.seq
    rows, cursor, more = f.since(0 if reset else since, limit)
    done = p.manager.clock() - f.at > hub.limits.sr_window
    return {"ok": True, "id": sid, "rows": rows, "seq": cursor, "more": more,
            "done": done and not more, "expired": False, "reset": reset}


MAX_ROOTS = 16
UNREAD = "the hub can't read its kept download settings right now: try again shortly"


def share(hub, principal, op: str = "get", roots=None) -> dict:
    """The caller's share roots: ``get``, or ``set`` with ``[{tag, name?}, …]`` (``[]`` shares
    nothing). Returns them, with the index's files, bytes, what was left out, and whether it is
    being built."""
    from .share import Root

    p, why = _proxy(hub, principal)
    if p is None:
        return {"ok": False, "error": why}
    if op == "set":
        if not available(hub, principal)["download"]:
            return {"ok": False, "error": available(hub, principal)["why"]}
        if not hub.dc.kept.ok:
            return {"ok": False, "error": UNREAD}
        items = roots if isinstance(roots, (list, tuple)) else []
        if len(items) > MAX_ROOTS:
            return {"ok": False, "error": f"at most {MAX_ROOTS} share roots"}
        try:
            parsed = [Root.parse(r if isinstance(r, dict) else {"tag": str(r)}) for r in items]
            names = [r.name.casefold() for r in parsed]
            if len(set(names)) != len(names):
                raise ValueError("two share roots with one name")
            p.set_roots(parsed)
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        hub.dc.kept.save_settings(p.user_id, p.account,
                                  share_roots=[{"tag": r.tag, "name": r.name} for r in parsed])
    elif op != "get":
        return {"ok": False, "error": f"no share operation {op!r}"}
    idx = p.index
    return {"ok": True, "roots": [{"tag": r.tag, "name": r.name} for r in p.roots],
            "files": len(idx.entries) if idx is not None else 0,
            "size": idx.size if idx is not None else 0,
            "skipped": dict(idx.skipped) if idx is not None else {},
            "building": bool(p.building is not None and not p.building.done())}


def settings(hub, principal, op: str = "get", value=None) -> dict:
    """The account's DC proxy settings (FU2): ``get``, or ``set`` with ``{downloads_folder}``. The
    answer says whether the account has any kept yet (``kept``), so a client may bring a device's
    folder once, and holds the share roots too (set through :func:`share`). A TX.WTF account's
    only; ``ok: false`` while the hub can't read what it keeps (never ``kept: false`` then)."""
    from .storage import StorageError, clean_folder

    p, why = _proxy(hub, principal)
    if p is None:
        return {"ok": False, "error": why}
    if p.user_id is None:
        return {"ok": False, "error": "only accounts with storage on this hub have download settings"}
    kept = hub.dc.kept
    if not kept.ok:
        return {"ok": False, "error": UNREAD}
    if op == "set":
        if not available(hub, principal)["download"]:
            return {"ok": False, "error": available(hub, principal)["why"]}
        v = value if isinstance(value, dict) else {}
        changes = {}
        if "downloads_folder" in v:
            try:
                changes["downloads_folder"] = clean_folder(str(v["downloads_folder"] or ""))
            except (StorageError, ValueError) as e:
                return {"ok": False, "error": str(e)}
        kept.save_settings(p.user_id, p.account, **changes)
    elif op != "get":
        return {"ok": False, "error": f"no settings operation {op!r}"}
    s = kept.settings.get(p.user_id)
    return {"ok": True, "kept": s is not None,
            "downloads_folder": (s or {}).get("downloads_folder") or "",
            "share_roots": list((s or {}).get("share_roots") or [])}


def queue(hub, principal, op: str = "list", arg=None) -> dict:
    p, why = _proxy(hub, principal)
    if p is None:
        return {"ok": False, "error": why}
    q = p.queue
    try:
        if op == "add":
            a = arg if isinstance(arg, dict) else {}
            if not available(hub, principal)["download"]:
                return {"ok": False, "error": available(hub, principal)["why"]}
            it = q.add(a.get("tth", ""), a.get("size", -1), a.get("name", ""),
                       a.get("sources") or [], a.get("folder") or "/Downloads")
            q.pump()
            return {"ok": True, "item": it.view(q.clock()), "items": q.list()}
        if op == "remove":
            if not q.remove(int(arg)):
                return {"ok": False, "error": "no such download"}
        elif op == "retry":
            q.retry(int(arg))
            q.pump()
        elif op == "pause":
            q.pause(int(arg))
        elif op == "resume":
            q.resume(int(arg))
            q.pump()
        elif op == "priority":  # {id, priority: low|normal|high}
            a = arg if isinstance(arg, dict) else {}
            q.set_priority(int(a.get("id")), a.get("priority"))
            q.pump()
        elif op == "move":  # {id, folder, name?}
            a = arg if isinstance(arg, dict) else {}
            q.move(int(a.get("id")), str(a.get("folder") or ""), str(a.get("name") or ""))
        elif op != "list":
            return {"ok": False, "error": f"no queue operation {op!r}"}
    except (StorageError, TypeError, ValueError) as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "items": q.list()}
