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

import asyncio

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
    """The caller's share roots: ``get``; ``set`` with ``[{tag, name?}, …]`` (``[]`` shares
    nothing); ``refresh``, built again now (FU4a: one build at a time, at most once a minute).
    Returns them, each with its files, bytes, what was left out and its state (``ready``,
    ``indexing`` or ``waiting``); the index's totals; while building, ``progress`` (``total``,
    ``done``, ``hashed``, ``root``, ``current``); and ``push`` where the state is pushed. The tag
    list is :func:`share_tags`."""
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
    elif op == "refresh":
        why = p.refresh_share()
        if why:
            return {"ok": False, "error": why}
    elif op != "get":
        return {"ok": False, "error": f"no share operation {op!r}"}
    idx = p.index
    building = bool(p.building is not None and not p.building.done())
    st = p.share_state if building else None
    counts = idx.per_root(p.roots) if idx is not None else {}
    names = [r.name for r in p.roots]
    at = names.index(st["root"]) if st is not None and st["root"] in names else -1

    def state(i: int) -> str:
        if st is None:
            return "indexing" if building else "ready"
        return "ready" if i < at else ("indexing" if i == at else "waiting")
    out = {"ok": True,
           "roots": [{"tag": r.tag, "name": r.name, **counts.get(r.name, {"files": 0, "size": 0,
                                                                          "skipped": {}}),
                      "state": state(i)} for i, r in enumerate(p.roots)],
           "files": len(idx.entries) if idx is not None else 0,
           "size": idx.size if idx is not None else 0,
           "skipped": dict(idx.skipped) if idx is not None else {},
           "building": building}
    if st is not None:
        out["progress"] = {k: st[k] for k in ("total", "done", "hashed", "root", "current")}
    if p.share_push():
        out["push"] = p.share_push()
    return out


TAGS_MAX = 500  # tags the Share tab's picker is given at most (FU4a)


async def share_tags(hub, principal) -> dict:
    """``share op=tags`` (FU4a): the caller's own file tags, ``[{tag, files, size}]``, the most
    files first, at most TAGS_MAX, from the TX.WTF database this hub stores in. Its TX.WTF id is
    its principal's, never an argument. Where the hub has no such database, it says so, and the
    picker is left to typing."""
    from .storage import SharedFiles
    p, why = _proxy(hub, principal)
    if p is None:
        return {"ok": False, "error": why}
    uid = txwtf_user(principal)
    if hub.dc.store is None or uid is None:
        return {"ok": False, "error": "your tags aren't listed on this hub: type one"}
    try:
        tags = await SharedFiles(hub.dc.store).tag_counts(uid, TAGS_MAX)
    except Exception:  # noqa: BLE001 - said, not raised
        return {"ok": False, "error": "the hub can't read your tags right now: try again shortly"}
    return {"ok": True, "tags": tags}


def uploads(hub, principal) -> dict:
    """The caller's uploads (FU4a): those under way (``nick``, ``path``, ``size``, ``sent``,
    ``rate``, ``seconds``), the last 20 finished or broken (``outcome``, ``ago``), its slots
    (``used``, ``total``, ``mini_used``, ``mini_total``), how many wait for one, the bytes sent
    this run, and ``push`` where it is pushed. A downloader is its NMDC nick alone: never an
    address."""
    p, why = _proxy(hub, principal)
    if p is None:
        return {"ok": False, "error": why}
    out = {"ok": True, **p.uploads.view(p.up_slots)}
    if p.uploads_push():
        out["push"] = p.uploads_push()
    return out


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
        if op == "add_folder":  # rpc.py awaits add_folder for this op
            return {"ok": False, "error": "add_folder runs through add_folder()"}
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


# -- browsing (FU3a, browse.py) ---------------------------------------------------------------------

def _listed(p, user, refresh=False):
    """USER's list as P's account holds it, fetched if need be: (Kept, None) or (None, an answer
    saying why not)."""
    k = p.browser.get(str(user or ""), bool(refresh))
    if isinstance(k, str):
        return None, {"ok": False, "error": k}
    return k, None


def browse(hub, principal, user: str = "", path=None, offset: int = 0, limit: int = 500,
           refresh: bool = False) -> dict:
    """One folder of USER's file list ("" for the caller's own share): its subfolders (with the
    files, bytes and folders below each), then its files, from OFFSET, at most LIMIT (1000).
    ``state`` is fetching (``bytes`` so far), ready (its ``age`` in seconds) or failed
    (``error``); the first call starts the fetch and answers at once. PATH is the folder's names,
    a list (or ``/``-separated)."""
    from . import browse as B
    p, why = _proxy(hub, principal)
    if p is None:
        return {"ok": False, "error": why}
    k, refused = _listed(p, user, refresh)
    if k is None:
        return refused
    names = B.names_of(path)
    out = {"ok": True, **k.view(p.manager.clock()), "path": names}
    push = p.browser.push_path()  # its state pushed there (scope.py): the client reads it
    if push:
        out["push"] = push
    if k.state != "ready":
        return {**out, "dirs": [], "files": [], "total": 0, "more": False}
    d = k.find(names)
    if d is None:
        return {"ok": False, "error": "no such folder in that list", "path": names}
    try:
        return {**out, **B.page(k, d, int(offset or 0), int(limit or B.PAGE))}
    except (TypeError, ValueError):
        return {"ok": False, "error": "offset and limit are numbers"}


async def browse_find(hub, principal, user: str = "", query: str = "", offset: int = 0,
                      limit: int = 500) -> dict:
    """The files in USER's list whose path holds every term of QUERY, each with its folder's
    names (``path``), from OFFSET, at most LIMIT, at most 5000 matches. The list must be in
    (``files.list`` first). It reads the list in a thread, one find at a time an account."""
    from . import browse as B
    p, why = _proxy(hub, principal)
    if p is None:
        return {"ok": False, "error": why}
    k, refused = _listed(p, user)
    if k is None:
        return refused
    out = {"ok": True, **k.view(p.manager.clock())}
    if k.state != "ready":
        return {**out, "files": [], "total": 0, "more": False}
    try:
        offset, limit = int(offset or 0), int(limit or B.PAGE)
    except (TypeError, ValueError):
        return {"ok": False, "error": "offset and limit are numbers"}
    got = await B.find_async(p.browser, k, str(query or ""), offset, limit)
    if isinstance(got, str):
        return {"ok": False, "error": got}
    return {**out, **got}


async def add_folder(hub, principal, arg=None) -> dict:
    """``queue add_folder {user, path, folder}``: every file under PATH in USER's list, each with
    USER as its source, into FOLDER/<PATH's own name>/<the folders below it>. Every name from the
    list is cleaned as a single file's is (browse.folder_items, in a thread, off the hub's loop,
    one at a time an account); at most browse.FOLDER_FILES new files a call (those queued already
    skipped and counted), the queue's own limits and the quota on top."""
    from . import browse as B
    p, why = _proxy(hub, principal)
    if p is None:
        return {"ok": False, "error": why}
    if not available(hub, principal)["download"]:
        return {"ok": False, "error": available(hub, principal)["why"]}
    a = arg if isinstance(arg, dict) else {}
    user = str(a.get("user") or "").strip()
    if not user:
        return {"ok": False, "error": "whose folder?"}
    refused = p.manager.account_source(p, user)  # another account's list: browsed, not fetched
    if refused is not None:
        return {"ok": False, "error": refused}
    k = p.browser.lists.get(user.casefold())
    if k is None or k.state != "ready":
        return {"ok": False, "error": f"get {user}'s list first"}
    names = B.names_of(a.get("path"))
    d = k.find(names)
    if d is None:
        return {"ok": False, "error": "no such folder in that list"}
    q = p.queue
    known = frozenset(it.tth for it in q.items.values() if it.state not in ("done", "failed"))
    if p.browser.adding:  # one walk at a time an account: the hub's threads are everyone's
        return {"ok": False, "error": "still adding a folder: try again in a moment"}
    p.browser.adding = True
    try:
        items, already, deep, seen = await asyncio.to_thread(
            B.folder_items, d, names[-1] if names else k.user,
            str(a.get("folder") or "/Downloads"), B.FOLDER_FILES, known)
    except StorageError as e:
        return {"ok": False, "error": str(e)}
    finally:
        p.browser.adding = False
    queued = 0
    total = k.sums.get(id(d), (0, 0, 0))[0]  # the files under PATH, from the list's sums
    left = {"over_cap": max(0, total - seen), "too_deep": deep, "queue_full": 0, "bad": 0}
    known = set(known)
    for i, (folder, f, name) in enumerate(items):
        try:
            q.add(f.tth, f.size, name, [k.user], folder)
        except StorageError:
            left["bad"] += 1
            continue
        except ValueError as e:
            if "at most" in str(e):  # the queue is full: none of the rest fits either
                left["queue_full"] = len(items) - i
                break
            left["bad"] += 1
            continue
        if f.tth in known:
            already += 1
        else:
            known.add(f.tth)
            queued += 1
    q.pump()
    return {"ok": True, "queued": queued, "already": already,
            "left_out": {k_: v for k_, v in left.items() if v}, "items": q.list()}

