"""What the hub keeps of each account's DC proxy (FU2, docs/CLIENT_FILES.md §3; P5 §6.5): its
download queue (``dc_queue``) and its settings (``dc_accounts``: the download folder and the share
roots), in the hub's database.

- **Keyed by the TX.WTF user id.** TX.WTF usernames are case-sensitive and NMDC nicks fold, so
  "Joe" and "joe" are two accounts with one nick; the username is kept for display only, and
  nothing here is ever handed to another user id (#200 review, B1).
- **Read at startup, a little** (:meth:`Kept.load`): every account's settings, the downloads still
  to do, and each account's highest row id. An account's history (its finished and failed rows) is
  read when its client opens its proxy (:meth:`load_history`) and let go when the proxy stops
  (:meth:`evict`).
- **Written through the database's writer** as they change (:meth:`save_item`, :meth:`drop_item`,
  :meth:`save_settings`): ordered, off the hub's loop.
- **Downloads into TX.WTF storage outlive the client** (Joe, 2026-12-11, CLIENT_FILES Q1): an account
  with a download still to do (:data:`PENDING`) gets its proxy back at startup, once its account is
  checked (proxy.py). One waiting longer than :data:`MAX_AGE` fails instead.
- **A failed read** leaves :attr:`Kept.ok` false: nothing is written over what the database holds,
  no download is queued and the settings answer ``ok: false``, until a later read succeeds (the
  manager tries again every sweep).

Without a database (tests, a hub with ``SUBLEVELS_DB_URL`` off) it keeps them for the run only.
"""

from __future__ import annotations

import json
import logging
import time

log = logging.getLogger("sublevels.dc")

PENDING = ("queued", "running", "waiting")  # a download still to do
LIVE = PENDING + ("paused",)  # one whose partial file is kept (FU2b): read at startup
MAX_AGE = 7 * 86400.0  # a download still to do after this long fails (its sources are gone)
ROW_FIELDS = ("id", "tth", "size", "name", "folder", "sources", "state", "tries", "added_at",
              "error", "failed", "result", "priority", "done_bytes", "started_at", "finished_at",
              "paused_at")


def _dump(v) -> str:
    """JSON as UTF-8, not \\u escapes: MySQL's TEXT holds 65,535 bytes, and an escaped emoji
    takes 12 (#200 re-review, S-4). At the call's own limits (queue.py, share.Root.parse) a row's
    longest JSON is then about 25 KB."""
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"))


def _json(text, default):
    try:
        v = json.loads(text) if text else default
    except ValueError:
        return default
    return v if isinstance(v, type(default)) else default


def _row(r) -> dict:
    item = {k: r.get(k) for k in ROW_FIELDS}
    for k in ("priority", "done_bytes", "started_at", "finished_at", "paused_at"):  # before 0009
        item[k] = item[k] or 0
    item["sources"] = _json(r["sources"], [])
    item["failed"] = _json(r["failed"], {})
    item["result"] = _json(r["result"], {})
    return item


class Kept:
    def __init__(self, db=None, clock=time.time):
        self.db, self.clock = db, clock
        self.ok = True  # False after a failed read: nothing written, nothing queued
        self.settings: dict[int, dict] = {}  # user id -> {username, downloads_folder, share_roots}
        self.queues: dict[int, list[dict]] = {}  # user id -> its rows in memory, oldest first
        self.usernames: dict[int, str] = {}  # user id -> its username (display)
        self.next_ids: dict[int, int] = {}  # user id -> past its highest row id, in memory or not
        self.histories: set[int] = set()  # the accounts whose whole queue is in memory

    # -- reading ----------------------------------------------------------------------------------

    async def load(self) -> bool:
        """At startup (and after a failed read): the settings, what is still to do, the row ids."""
        if self.db is None:
            return True
        import sqlalchemy as sa

        from ..db.models import DcAccount, DcQueueItem
        a, q = DcAccount.__table__, DcQueueItem.__table__

        async def go(conn):
            accounts = (await conn.execute(sa.select(a))).mappings().all()
            rows = (await conn.execute(sa.select(q).where(q.c.state.in_(LIVE))
                                       .order_by(q.c.user_id, q.c.id))).mappings().all()
            ids = (await conn.execute(sa.select(q.c.user_id, sa.func.max(q.c.id))
                                      .group_by(q.c.user_id))).all()
            return [dict(r) for r in accounts], [dict(r) for r in rows], list(ids)
        try:
            accounts, rows, ids = await self.db.read(go)
        except Exception as e:  # noqa: BLE001 - nothing is written over the database until it reads
            if self.ok:
                log.warning("dc proxy: its kept queues and settings can't be read (%s): no "
                            "downloads are queued until they can", e)
            self.ok = False
            return False
        self.ok = True
        for r in accounts:
            self.settings[int(r["user_id"])] = {
                "username": r["username"], "downloads_folder": r["downloads_folder"] or "",
                "share_roots": _json(r["share_roots"], [])}
        for uid, top in ids:
            self.next_ids[int(uid)] = max(self.next_ids.get(int(uid), 1), int(top or 0) + 1)
        old = self.clock() - MAX_AGE
        for r in rows:
            uid, item = int(r["user_id"]), _row(r)
            self.usernames[uid] = r["username"]
            if item["state"] in PENDING and float(item["added_at"] or 0) < old:  # sources gone
                item.update(state="failed", error="it waited more than 7 days for its sources")
                self.save_item(uid, r["username"], item)
                continue
            if item["state"] == "paused" and float(item["paused_at"] or item["added_at"] or 0) < old:
                # paused and left: its partial file goes with it (the startup sweep)
                item.update(state="failed", error="it was paused for more than 7 days")
                self.save_item(uid, r["username"], item)
                continue
            mine = self.queues.setdefault(uid, [])
            if all(x["id"] != item["id"] for x in mine):
                mine.append(item)
        log.info("dc proxy: kept settings for %d accounts, %d with downloads to do",
                 len(self.settings), len(self.pending()))
        return True

    async def load_history(self, user_id: int) -> list[dict]:
        """The account's finished and failed rows, once its client opens its proxy; returns the
        rows that weren't in memory yet."""
        if self.db is None or not self.ok or user_id in self.histories:
            return []
        import sqlalchemy as sa

        from ..db.models import DcQueueItem
        q = DcQueueItem.__table__

        async def go(conn):
            return [dict(r) for r in (await conn.execute(
                sa.select(q).where(q.c.user_id == user_id).order_by(q.c.id))).mappings().all()]
        try:
            rows = await self.db.read(go)
        except Exception as e:  # noqa: BLE001 - the history is shown next time
            log.info("dc proxy: user %s's download history not read (%s)", user_id, e)
            return []
        mine = self.queues.setdefault(user_id, [])
        have = {x["id"] for x in mine}
        new = [_row(r) for r in rows if r["id"] not in have]
        mine.extend(new)
        mine.sort(key=lambda x: x["id"])
        self.histories.add(user_id)
        return new

    def partials(self) -> set[tuple[int, str]]:
        """(user id, TTH) of each download whose partial file is kept: still to do, or paused."""
        return {(uid, r["tth"]) for uid, rows in self.queues.items() for r in rows
                if r["state"] in LIVE}

    def evict(self, user_id: int) -> None:
        """Its proxy stopped: keep only what is still to do, or paused, in memory (the rest is in
        the database)."""
        if self.db is None:
            return
        rows = [r for r in self.queues.get(user_id, []) if r["state"] in LIVE]
        if rows:
            self.queues[user_id] = rows
        else:
            self.queues.pop(user_id, None)
        self.histories.discard(user_id)

    def pending(self) -> dict[int, str]:
        """The accounts with a download still to do: user id -> username."""
        return {uid: self.usernames.get(uid, "") for uid, rows in self.queues.items()
                if any(r["state"] in PENDING for r in rows)}

    # -- writing ----------------------------------------------------------------------------------

    def save_item(self, user_id: int | None, username: str, item: dict) -> None:
        """Add or replace one queue row (``item`` as :meth:`queue.Item.row` gives it)."""
        if user_id is None or not self.ok:
            return
        rows = self.queues.setdefault(user_id, [])
        for i, r in enumerate(rows):
            if r["id"] == item["id"]:
                rows[i] = item
                break
        else:
            rows.append(item)
        self.usernames[user_id] = username
        self.next_ids[user_id] = max(self.next_ids.get(user_id, 1), int(item["id"]) + 1)
        if self.db is None:
            return
        from ..db.models import DcQueueItem
        t = DcQueueItem.__table__
        row = {**{k: item[k] for k in ROW_FIELDS}, "user_id": user_id, "username": username,
               "sources": _dump(item["sources"]), "failed": _dump(item["failed"]),
               "result": _dump(item["result"])}

        async def put(conn):
            await conn.execute(t.delete().where(t.c.user_id == user_id, t.c.id == item["id"]))
            await conn.execute(t.insert(), [row])
        self.db.op(put)

    def drop_item(self, user_id: int | None, item_id: int) -> None:
        if user_id is None or not self.ok:
            return
        self.queues[user_id] = [r for r in self.queues.get(user_id, []) if r["id"] != item_id]
        if self.db is None:
            return
        from ..db.models import DcQueueItem
        t = DcQueueItem.__table__

        async def put(conn):
            await conn.execute(t.delete().where(t.c.user_id == user_id, t.c.id == item_id))
        self.db.op(put)

    def fail_pending(self, user_id: int, why: str) -> list[str]:
        """Every download the account still has to do, or paused, fails with WHY (its account
        didn't pass the check); returns their TTHs, whose partial files go."""
        tths = []
        for r in list(self.queues.get(user_id, [])):
            if r["state"] in LIVE:
                self.save_item(user_id, self.usernames.get(user_id, ""),
                               {**r, "state": "failed", "error": why})
                tths.append(r["tth"])
        return tths

    def expire(self, skip: set[int]) -> list[tuple[int, str]]:
        """Fail the kept rows past their age (keep.MAX_AGE: queued that long ago, or paused that
        long ago) of the accounts not in SKIP (those with a proxy expire their own: queue.py);
        returns (user id, TTH) of each, whose partial file goes (#202 re-review, S-1)."""
        old = self.clock() - MAX_AGE
        out = []
        for uid, rows in list(self.queues.items()):
            if uid in skip:
                continue
            for r in list(rows):
                if r["state"] in PENDING and float(r["added_at"] or 0) < old:
                    why = "it waited more than 7 days for its sources"
                elif r["state"] == "paused" and float(r["paused_at"] or r["added_at"] or 0) < old:
                    why = "it was paused for more than 7 days"
                else:
                    continue
                self.save_item(uid, self.usernames.get(uid, ""),
                               {**r, "state": "failed", "error": why})
                out.append((uid, r["tth"]))
        return out

    def paused_only(self) -> dict[int, str]:
        """The accounts whose kept downloads are all paused (no proxy comes back for them, but
        their account is still checked): user id -> username."""
        pending = self.pending()
        return {uid: self.usernames.get(uid, "") for uid, rows in self.queues.items()
                if uid not in pending and any(r["state"] == "paused" for r in rows)}

    def save_settings(self, user_id: int, username: str, **changes) -> dict | None:
        """Change an account's settings (``downloads_folder``, ``share_roots``); returns them, or
        None when nothing can be kept now (a failed read)."""
        if not self.ok:
            return None
        s = self.settings.setdefault(user_id, {"username": username, "downloads_folder": "",
                                               "share_roots": []})
        s.update(changes)
        s["username"] = username
        if self.db is None:
            return s
        from ..db.models import DcAccount
        t = DcAccount.__table__
        row = {"user_id": user_id, "username": username,
               "downloads_folder": s["downloads_folder"],
               "share_roots": _dump(s["share_roots"]), "updated_at": self.clock()}

        async def put(conn):
            await conn.execute(t.delete().where(t.c.user_id == user_id))
            await conn.execute(t.insert(), [row])
        self.db.op(put)
        return s
