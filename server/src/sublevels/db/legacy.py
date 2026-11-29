"""The one-time import of what sublevels kept before D17, into the hub's database.

Before D17 the hub kept a data directory of separate files. Each is imported once, and the
database records it (``meta``: ``import:<kind>:<path>``), so a restart does not import it again:

- ``accounts.json`` (and ``SUBLEVELS_ACCOUNTS_FILE``): the accounts, each replacing the database's
  account of the same nick. This one is imported again whenever the file changes, so a deployment
  that still writes it (an interop run, say) keeps working.
- ``bans.json``: the bans, by their numbers; a ban the database already has is kept.
- ``documents.json``: the message of the day, the rules and the topic, where the database has none.
- ``connections.sqlite3``: the connection log, the operator log and the analytics samples.
- ``hublist.sqlite3``: the hub list's entries (those the database lacks) and their pings.

A file that cannot be read is logged and left for the next start; the hub starts without it.
The files are left where they are, and are not read again; once the import has been checked they
can be removed. The hub runs this at startup (``Database`` ready, before it serves);
``python -m sublevels.db import --data-dir DIR`` runs it by hand.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import sqlite3
import time

log = logging.getLogger("sublevels.db")

CHUNK = 5000


def _sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


async def _meta(conn, key: str) -> str | None:
    import sqlalchemy as sa

    from .models import Meta

    t = Meta.__table__
    r = (await conn.execute(sa.select(t.c.value).where(t.c.key == key))).first()
    return r[0] if r is not None else None


async def _mark(conn, key: str, value: str) -> None:
    from .models import Meta

    t = Meta.__table__
    await conn.execute(t.delete().where(t.c.key == key))
    await conn.execute(t.insert(), [{"key": key[:191], "value": value}])


async def _insert(conn, table, rows: list[dict]) -> int:
    for i in range(0, len(rows), CHUNK):
        await conn.execute(table.insert(), rows[i:i + CHUNK])
    return len(rows)


async def _keys(conn, column) -> set:
    import sqlalchemy as sa

    return {r[0] for r in await conn.execute(sa.select(column))}


# -- each file ------------------------------------------------------------------------------------

async def _accounts(conn, path: str) -> int:
    from ..nmdc.accounts import _parse, _row, put_account

    with open(path, encoding="utf-8") as f:
        accounts = _parse(json.load(f), path)
    for a in accounts.values():
        await put_account(conn, _row(a["nick"], a["password"], a["role"], a["location_exempt"]))
    return len(accounts)


async def _bans(conn, path: str) -> int:
    from .models import Ban

    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    t = Ban.__table__
    have = await _keys(conn, t.c.id)
    rows = [{"id": int(b["id"]), "kind": b["kind"], "value": b["value"],
             "start_at": float(b["start"]), "end_at": None if b.get("end") is None
             else float(b["end"]), "reason": b.get("reason", ""), "by_actor": b.get("by", ""),
             "client_id": b.get("client_id", ""), "extra": b.get("extra") or None}
            for b in data.get("bans", []) if int(b["id"]) not in have]
    return await _insert(conn, t, rows)


async def _documents(conn, path: str) -> int:
    from .models import Document

    with open(path, encoding="utf-8") as f:
        saved = json.load(f)
    t = Document.__table__
    have = await _keys(conn, t.c.name)
    rows = [{"name": n, "text": d["text"], "updated_at": d.get("updated"),
             "by_actor": str(d.get("by", ""))} for n, d in saved.items()
            if isinstance(d, dict) and isinstance(d.get("text"), str) and n not in have
            and n in ("motd", "rules", "topic")]
    return await _insert(conn, t, rows)


def _read_sqlite(path: str, tables: dict[str, tuple[str, ...]]) -> dict[str, list[dict]]:
    """``{table: rows}`` from an old SQLite file, only the columns asked for that it has."""
    out = {}
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        c.row_factory = sqlite3.Row
        have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for name, cols in tables.items():
            if name not in have:
                continue
            got = {r[1] for r in c.execute(f'PRAGMA table_info("{name}")')}
            use = [x for x in cols if x in got]
            out[name] = [dict(r) for r in c.execute(
                f'SELECT {", ".join(chr(34) + x + chr(34) for x in use)} FROM "{name}"')]
    finally:
        c.close()
    return out


async def _connections(conn, path: str) -> int:
    from ..nmdc.connlog import ACTION_COLUMNS, COLUMNS
    from .models import AnalyticsSample, Connection, OperatorAction

    got = await asyncio.to_thread(_read_sqlite, path, {
        "connections": COLUMNS, "operator_log": ACTION_COLUMNS,
        "analytics": ("hub", "res", "t", "metric", "value")})
    n = 0
    for name, table in (("connections", Connection.__table__),
                        ("operator_log", OperatorAction.__table__),
                        ("analytics", AnalyticsSample.__table__)):
        rows = got.get(name, [])
        if name == "operator_log":
            for r in rows:
                if isinstance(r.get("extra"), str):
                    try:
                        r["extra"] = json.loads(r["extra"])
                    except ValueError:
                        r["extra"] = None
        n += await _insert(conn, table, rows)
    return n


async def _hublist(conn, path: str) -> int:
    from .models import HublistEntry, HublistPing

    e, p = HublistEntry.__table__, HublistPing.__table__
    got = await asyncio.to_thread(_read_sqlite, path, {
        "hublist_entries": tuple(c.name for c in e.columns),
        "hublist_pings": ("address", "at", "ok")})
    have = await _keys(conn, e.c.address)
    entries = [r for r in got.get("hublist_entries", []) if r["address"] not in have]
    for r in got.get("hublist_pings", []):
        r["ok"] = bool(r["ok"])
    return await _insert(conn, e, entries) + await _insert(conn, p, got.get("hublist_pings", []))


KINDS = {"accounts.json": ("accounts", _accounts), "bans.json": ("bans", _bans),
         "documents.json": ("documents", _documents),
         "connections.sqlite3": ("connections", _connections),
         "hublist.sqlite3": ("hublist", _hublist)}


async def import_files(db, files: list[tuple[str, str]]) -> dict[str, int]:
    """Import each (kind, path) not imported yet (``accounts``: again when it changed), each in a
    transaction of its own. Returns how many rows each brought in."""
    fns = {k: fn for k, fn in KINDS.values()}
    done = {}
    for kind, path in files:
        path = os.path.abspath(path)
        if not os.path.isfile(path):
            continue
        key = f"import:{kind}:{path}"
        sha = _sha(path)
        try:
            async with db.connection(begin=True) as conn:
                seen = await _meta(conn, key)
                if seen is not None and (kind != "accounts" or seen.split(" ", 1)[0] == sha):
                    continue
                n = await fns[kind](conn, path)
                await _mark(conn, key, f"{sha} "
                            f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}")
        except (ValueError, KeyError, TypeError, sqlite3.Error) as e:
            # A damaged file: said, and tried again at the next start; the hub starts without it.
            log.error("database: could not import %s (%s): %s: %s", path, kind,
                      type(e).__name__, e)
            continue
        done[path] = n
        log.info("database: imported %s (%s): %d row(s)", path, kind, n)
    return done


def legacy_files(data_dir: str = "", accounts_file: str = "") -> list[tuple[str, str]]:
    files = []
    if data_dir:
        for name, (kind, _) in KINDS.items():
            files.append((kind, os.path.join(data_dir, name)))
    if accounts_file:
        files.append(("accounts", accounts_file))
    return files
