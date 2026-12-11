"""What the hub keeps of each account's DC proxy (FU2, docs/CLIENT_FILES.md §3; P5 §6.5): its
download queue (``dc_queue``) and its settings (``dc_accounts``: the download folder and the share
roots), in the hub's database.

- **Read once, at startup** (:meth:`Kept.load`): every account's settings and queue rows, held in
  memory by the proxy's key (the account's nick, folded). An account's proxy takes them when it
  starts, so its settings and its history are the account's on every device.
- **Written through the database's writer** as they change (:meth:`save_item`, :meth:`drop_item`,
  :meth:`save_settings`): ordered, off the hub's loop.
- **Downloads into TX.WTF storage outlive the client** (Joe, 2026-12-11, CLIENT_FILES Q1): an account
  with a download still to do (:data:`PENDING`) gets its proxy back at startup, and the proxy is kept
  while one is left, whether or not its client is there.

Without a database (tests, a hub with ``SUBLEVELS_DB_URL`` off) it keeps them for the run only.
"""

from __future__ import annotations

import json
import logging
import time

log = logging.getLogger("sublevels.dc")

PENDING = ("queued", "running", "waiting")  # a download still to do
ROW_FIELDS = ("id", "tth", "size", "name", "folder", "sources", "state", "tries", "added_at",
              "error", "failed", "result")


def _json(text, default):
    try:
        v = json.loads(text) if text else default
    except ValueError:
        return default
    return v if isinstance(v, type(default)) else default


class Kept:
    def __init__(self, db=None, clock=time.time):
        self.db, self.clock = db, clock
        self.settings: dict[str, dict] = {}  # account key -> {user_id, downloads_folder, share_roots}
        self.queues: dict[str, list[dict]] = {}  # account key -> its rows, oldest first
        self.usernames: dict[str, tuple[str, int]] = {}  # account key -> (username, user id)

    # -- reading, at startup ----------------------------------------------------------------------

    async def load(self) -> None:
        if self.db is None:
            return
        import sqlalchemy as sa

        from ..db.models import DcAccount, DcQueueItem
        a, q = DcAccount.__table__, DcQueueItem.__table__

        async def go(conn):
            accounts = (await conn.execute(sa.select(a))).mappings().all()
            rows = (await conn.execute(sa.select(q).order_by(q.c.account, q.c.id))).mappings().all()
            return [dict(r) for r in accounts], [dict(r) for r in rows]
        try:
            accounts, rows = await self.db.read(go)
        except Exception as e:  # noqa: BLE001 - an old database (no migration yet): keep nothing
            log.warning("dc proxy: its kept queues and settings can't be read (%s)", e)
            return
        for r in accounts:
            self.settings[r["account"]] = {
                "user_id": r["user_id"], "downloads_folder": r["downloads_folder"] or "",
                "share_roots": _json(r["share_roots"], [])}
        for r in rows:
            item = {k: r[k] for k in ROW_FIELDS}
            item["sources"] = _json(r["sources"], [])
            item["failed"] = _json(r["failed"], {})
            item["result"] = _json(r["result"], {})
            self.queues.setdefault(r["account"], []).append(item)
            self.usernames[r["account"]] = (r["username"], r["user_id"])
        pending = self.pending()
        log.info("dc proxy: kept settings for %d accounts, queues for %d (%d with downloads to do)",
                 len(self.settings), len(self.queues), len(pending))

    def pending(self) -> dict[str, tuple[str, int]]:
        """The accounts with a download still to do: key -> (username, TX.WTF user id)."""
        return {k: self.usernames[k] for k, rows in self.queues.items()
                if k in self.usernames and any(r["state"] in PENDING for r in rows)}

    # -- writing ----------------------------------------------------------------------------------

    def save_item(self, key: str, username: str, user_id: int | None, item: dict) -> None:
        """Add or replace one queue row (``item`` as :meth:`queue.Item.row` gives it)."""
        rows = self.queues.setdefault(key, [])
        for i, r in enumerate(rows):
            if r["id"] == item["id"]:
                rows[i] = item
                break
        else:
            rows.append(item)
        if user_id is not None:
            self.usernames[key] = (username, user_id)
        if self.db is None or user_id is None:
            return
        from ..db.models import DcQueueItem
        t = DcQueueItem.__table__
        row = {**{k: item[k] for k in ROW_FIELDS}, "account": key, "user_id": user_id,
               "username": username, "sources": json.dumps(item["sources"]),
               "failed": json.dumps(item["failed"]), "result": json.dumps(item["result"])}

        async def put(conn):
            await conn.execute(t.delete().where(t.c.account == key, t.c.id == item["id"]))
            await conn.execute(t.insert(), [row])
        self.db.op(put)

    def drop_item(self, key: str, item_id: int) -> None:
        rows = self.queues.get(key, [])
        self.queues[key] = [r for r in rows if r["id"] != item_id]
        if self.db is None:
            return
        from ..db.models import DcQueueItem
        t = DcQueueItem.__table__

        async def put(conn):
            await conn.execute(t.delete().where(t.c.account == key, t.c.id == item_id))
        self.db.op(put)

    def save_settings(self, key: str, user_id: int | None, **changes) -> dict:
        """Change an account's settings (``downloads_folder``, ``share_roots``); returns them."""
        s = self.settings.setdefault(key, {"user_id": user_id, "downloads_folder": "",
                                           "share_roots": []})
        s.update(changes)
        if user_id is not None:
            s["user_id"] = user_id
        if self.db is None or s["user_id"] is None:
            return s
        from ..db.models import DcAccount
        t = DcAccount.__table__
        row = {"account": key, "user_id": s["user_id"], "downloads_folder": s["downloads_folder"],
               "share_roots": json.dumps(s["share_roots"]), "updated_at": self.clock()}

        async def put(conn):
            await conn.execute(t.delete().where(t.c.account == key))
            await conn.execute(t.insert(), [row])
        self.db.op(put)
        return s
