"""Imports for moving a hub to sublevels (docs/MIGRATION_FROM_VERLIHUB.md, gap G3), from neutral
CSV files an operator exports on the old host, never from another hub's tables.

    python -m sublevels.migrate bans FILE (--api URL --token-file F | --db URL | --data-dir DIR)
                                [--dry-run]
    python -m sublevels.migrate accounts FILE (--db URL | --data-dir DIR | --accounts-file A)
                                [--one-time-passwords OUT] [--dry-run]

**Bans** (3.3): ``kind,value,start,end,reason,by``, times UTC ISO 8601, ``end`` empty for a
permanent ban. ``kind`` is ``ip``, ``net``, ``nick``, ``id``, ``account``, or ``range`` (``a-b``,
an address range, added as the CIDRs that cover it exactly). A ban that has already ended is
skipped. Each is added with the hub's own ban code, so it is checked like any other: through the
admin API (``POST /admin/bans`` with ``until`` and ``start``) while the hub runs, or into the
hub's database (D17: ``--db URL``, or ``--data-dir DIR`` for the one there) while it is stopped:
a running hub numbers its bans from what it read at startup, and would write over them.

**Accounts** (3.1): ``nick,role,location_exempt``, role ``user``, ``op`` or ``admin`` (a Verlihub
class maps to one as 3.1 says, before the export), ``location_exempt`` ``true`` or empty. Each
account gets a random password. With ``--one-time-passwords OUT`` they are written to OUT (mode
0600), for an operator to deliver (3.2 option B); without it no one learns them, so the nick is
held for its owner until a password is set for it (option A: TX.WTF hub passwords, identity I3).
An account that already exists keeps its password; its role and exemption are updated. Accounts
go into the hub's database (``--db URL`` or ``--data-dir DIR``; a running hub sees them within
5 s), or into a JSON file (``--accounts-file``), which the hub imports whenever it changes.

Every row that is skipped or refused is printed with its line number and why. ``--dry-run`` checks
the file and changes nothing.
"""

from __future__ import annotations

import argparse
import calendar
import csv
import ipaddress
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.request

from .nmdc.accounts import ROLES, _read, _row, _write, hash_password
from .nmdc.bans import BanError, Bans, parse_target

BAN_FIELDS = ("kind", "value", "start", "end", "reason", "by")
ACCOUNT_FIELDS = ("nick", "role", "location_exempt")


def parse_iso(text: str) -> float | None:
    """UTC ISO 8601 (``2026-11-29T12:00:00Z``, the ``Z`` or ``+00:00`` optional) as Unix seconds;
    None for empty."""
    t = text.strip()
    if not t:
        return None
    t = t.removesuffix("Z").removesuffix("+00:00").replace(" ", "T")
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            return float(calendar.timegm(time.strptime(t, fmt)))
        except ValueError:
            continue
    raise ValueError(f"{text!r} is not a UTC ISO 8601 time")


def ban_rows(path: str, now: float):
    """(line, target, start, end, reason, by) for each ban to add; (line, None, why) for the rest."""
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    if rows and [c.strip().lower() for c in rows[0]] == list(BAN_FIELDS):
        rows = rows[1:]
        first = 2
    else:
        first = 1
    for n, row in enumerate(rows, first):
        if not row or all(not c.strip() for c in row):
            continue
        if len(row) != 6:
            yield n, None, f"{len(row)} fields, not 6"
            continue
        kind, value, start, end, reason, by = (c.strip() for c in row)
        try:
            s, e = parse_iso(start), parse_iso(end)
        except ValueError as err:
            yield n, None, str(err)
            continue
        if e is not None and e <= now:
            yield n, None, "already ended"
            continue
        if kind == "range":
            try:
                a, _, b = value.partition("-")
                nets = list(ipaddress.summarize_address_range(ipaddress.ip_address(a.strip()),
                                                              ipaddress.ip_address(b.strip())))
            except (ValueError, TypeError) as err:
                yield n, None, f"range {value!r}: {err}"
                continue
            for net in nets:
                yield n, f"net:{net}", s, e, reason, by
            continue
        try:
            k, v = parse_target(f"{kind}:{value}")
        except BanError as err:
            yield n, None, str(err)
            continue
        if k != kind:
            yield n, None, f"unknown kind {kind!r}"
            continue
        yield n, f"{k}:{v}", s, e, reason, by


def _open_db(args):
    """The hub's database, from --db, else SUBLEVELS_DB_URL, else the data directory's."""
    from .db import Database, resolve_url

    url = resolve_url(getattr(args, "db", "") or os.environ.get("SUBLEVELS_DB_URL", ""),
                      getattr(args, "data_dir", "") or "")
    if not url:
        raise SystemExit("no database: give --db URL or --data-dir DIR")
    db = Database(url, schema=os.environ.get("SUBLEVELS_DB_SCHEMA") or "sublevels").start()
    db.prepare(os.environ.get("SUBLEVELS_DB_UPGRADE") or "auto")
    return db


def import_bans(args) -> int:
    now = time.time()
    db = bans = None
    if not (args.api or args.dry_run):
        db = _open_db(args)
        bans = Bans(db)
        bans.load(db.read_sync(Bans.fetch))
    try:
        return _import_bans(args, now, bans)
    finally:
        if db is not None:
            db.close()  # writes what was queued


def _import_bans(args, now, bans) -> int:
    added = skipped = 0
    token = ""
    if args.api:
        with open(args.token_file, encoding="utf-8") as f:
            token = f.readline().strip()
    for row in ban_rows(args.file, now):
        if row[1] is None:
            print(f"line {row[0]}: skipped: {row[2]}")
            skipped += 1
            continue
        n, target, start, end, reason, by = row
        by = by or "import"
        if args.dry_run:
            added += 1
            continue
        if args.api:
            body = {"target": target, "reason": reason, "by": by, "start": start,
                    **({"until": end} if end is not None else {"duration": "perm"})}
            req = urllib.request.Request(args.api.rstrip("/") + "/admin/bans", method="POST",
                                         data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json",
                                                  "Authorization": f"Bearer {token}"})
            try:
                urllib.request.urlopen(req, timeout=10).read()
            except urllib.error.HTTPError as err:
                print(f"line {n}: refused: {target}: HTTP {err.code} "
                      f"{err.read().decode(errors='replace')[:200]}")
                skipped += 1
                continue
        else:
            kind, _, value = target.partition(":")
            bans.add(kind, value, None if end is None else end - now, reason, by, start=start)
        added += 1
    verb = "would add" if args.dry_run else "added"
    print(f"bans: {verb} {added}, skipped {skipped}")
    return 1 if skipped and not added else 0


def import_accounts(args) -> int:
    with open(args.file, newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    if rows and [c.strip().lower() for c in rows[0]] == list(ACCOUNT_FIELDS):
        rows = rows[1:]
        first = 2
    else:
        first = 1
    db = None
    if args.accounts_file:
        data = _read(args.accounts_file)
        accounts = data.setdefault("accounts", {})
    else:
        db = _open_db(args)
        from .nmdc.accounts import Accounts
        accounts = {r["nick"]: {"password": r["password"], "role": r["role"],
                                "location_exempt": r["location_exempt"]}
                    for r in db.read_sync(Accounts.fetch)}
        data = {"accounts": accounts}
    try:
        return _import_accounts(args, rows, first, data, accounts, db)
    finally:
        if db is not None:
            db.close()


def _import_accounts(args, rows, first, data, accounts, db) -> int:
    keys = {n.casefold(): n for n in accounts}
    issued = []
    added = updated = skipped = 0
    for n, row in enumerate(rows, first):
        if not row or all(not c.strip() for c in row):
            continue
        if len(row) not in (2, 3):
            print(f"line {n}: skipped: {len(row)} fields, not 2 or 3")
            skipped += 1
            continue
        nick, role = row[0].strip(), row[1].strip().lower()
        exempt = len(row) == 3 and row[2].strip().lower() in ("true", "1", "yes")
        if role not in ROLES or not nick or any(c in nick for c in " $|<>"):
            print(f"line {n}: skipped: nick {nick!r} or role {role!r} is not usable")
            skipped += 1
            continue
        old = keys.get(nick.casefold())
        if old is not None:
            accounts[old].update(role=role, location_exempt=exempt)
            updated += 1
            continue
        password = secrets.token_urlsafe(12)
        accounts[nick] = {"password": hash_password(password), "role": role,
                          "location_exempt": exempt}
        keys[nick.casefold()] = nick
        issued.append((nick, password))
        added += 1
    if not args.dry_run:
        if db is None:
            _write(args.accounts_file, data)
        else:
            from .nmdc.accounts import put_account
            for nick, a in accounts.items():
                row = _row(nick, a["password"], a["role"], bool(a["location_exempt"]))
                db.op(lambda conn, row=row: put_account(conn, row))
        if args.one_time_passwords and issued:
            fd = os.open(args.one_time_passwords, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                w.writerow(["nick", "one_time_password"])
                w.writerows(issued)
    verb = "would add" if args.dry_run else "added"
    print(f"accounts: {verb} {added}, updated {updated}, skipped {skipped}"
          + (f"; one-time passwords in {args.one_time_passwords}"
             if args.one_time_passwords and issued and not args.dry_run else ""))
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m sublevels.migrate",
                                description="Import bans and accounts from neutral CSV files.")
    sub = p.add_subparsers(dest="what", required=True)
    b = sub.add_parser("bans", help="kind,value,start,end,reason,by")
    b.add_argument("file")
    where = b.add_mutually_exclusive_group(required=True)
    where.add_argument("--api", help="the running hub's HTTP API, http://host:port")
    where.add_argument("--db", help="the stopped hub's database URL (D17)")
    where.add_argument("--data-dir", help="the stopped hub's data directory (its database)")
    b.add_argument("--token-file", help="the admin token, with --api")
    b.add_argument("--dry-run", action="store_true")
    a = sub.add_parser("accounts", help="nick,role,location_exempt")
    a.add_argument("file")
    to = a.add_mutually_exclusive_group(required=True)
    to.add_argument("--db", help="the hub's database URL (D17)")
    to.add_argument("--data-dir", help="the hub's data directory (its database)")
    to.add_argument("--accounts-file", help="a JSON accounts file, imported when it changes")
    a.add_argument("--one-time-passwords", metavar="OUT")
    a.add_argument("--dry-run", action="store_true")
    args = p.parse_args(argv)
    if args.what == "bans":
        if args.api and not args.token_file:
            p.error("--api needs --token-file")
        return import_bans(args)
    return import_accounts(args)


if __name__ == "__main__":
    sys.exit(main())
