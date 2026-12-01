"""The hub's own accounts (P6 §1): registered nicks, their passwords and their roles.

Each account has a role: ``user``, ``op`` or ``admin``. A nick without an account is always
``user``. Accounts from TX.WTF come with S5; until then the hub keeps its own, in its database
(``sublevels.db``, D17). It reads them at startup and every 5 seconds after, so an account made or
changed from the command line reaches a running hub, and roles can change while it runs. A hub
without a database reads ``SUBLEVELS_ACCOUNTS_FILE`` (JSON) for the run; with one, that file is
imported into it (``sublevels.db.legacy``) whenever the file changes.

Passwords are stored as argon2id hashes (passwords.py), never in the clear, and checked off the
hub's loop. Accounts are managed with::

    python -m sublevels.nmdc.accounts [--db URL] add NICK [--role op]   # the password from stdin
    python -m sublevels.nmdc.accounts [--db URL] add NICK --generate    # one made and printed once
    python -m sublevels.nmdc.accounts [--db URL] role NICK admin
    python -m sublevels.nmdc.accounts [--db URL] exempt NICK on   # may log in from a refused location
    python -m sublevels.nmdc.accounts [--db URL] remove NICK
    python -m sublevels.nmdc.accounts [--db URL] list

``--db`` defaults to the hub's: ``SUBLEVELS_DB_URL``, else ``$SUBLEVELS_DATA_DIR/sublevels.sqlite3``.
Given a JSON file first (``python -m sublevels.nmdc.accounts FILE add NICK``), they work on that
file instead, as before D17.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import tempfile
import time

from .passwords import (generate_password, hash_password, needs_rehash, run_hashing,  # noqa: F401
                        verify_password)

log = logging.getLogger("sublevels.accounts")

ROLES = ("user", "op", "admin")
RANK = {r: i for i, r in enumerate(ROLES)}


def _key(nick: str) -> str:
    return nick.casefold()


class Accounts:
    """``Accounts`` (hub.py), in memory: from the database (``db``), read again every
    ``recheck`` seconds once :meth:`start` has run, or from a JSON file (:meth:`from_json`)."""

    def __init__(self, db=None, *, recheck: float = 5.0):
        self.db = db
        self.recheck = recheck
        self.accounts: dict[str, dict] = {}
        self.on_change = None  # called after a reload changed something
        self.timer = None
        self._loop = None

    @classmethod
    def from_json(cls, path: str) -> "Accounts":
        a = cls()
        a.accounts = _parse(_read(path), path)
        return a

    # -- the database --------------------------------------------------------------------------

    @staticmethod
    async def fetch(conn) -> list[dict]:
        import sqlalchemy as sa

        from ..db.models import Account

        return [dict(r._mapping) for r in await conn.execute(sa.select(Account.__table__))]

    def load(self, rows: list[dict]) -> None:
        accounts = {r["key"]: {"nick": r["nick"], "password": r["password"], "role": r["role"]
                               if r["role"] in ROLES else "user",
                               "location_exempt": bool(r["location_exempt"])} for r in rows}
        changed = accounts != self.accounts
        self.accounts = accounts
        if changed and self.on_change:
            self.on_change()

    def start(self, call_later, loop=None) -> None:
        """Read the accounts again every ``recheck`` seconds, on the database's loop; the result
        is applied on the hub's (``loop``)."""
        if self.db is None:
            return
        self._loop = loop or asyncio.get_event_loop()

        def again():
            fut = self.db.submit(_fetch_on, self.db)
            fut.add_done_callback(self._fetched)
            self.timer = call_later(self.recheck, again)

        self.timer = call_later(self.recheck, again)

    def _fetched(self, fut) -> None:
        try:
            rows = fut.result()
        except Exception as e:
            log.warning("accounts: could not read them again (%s): keeping the ones read", e)
            return
        try:
            self._loop.call_soon_threadsafe(self.load, rows)
        except RuntimeError:  # the hub's loop has closed
            pass

    def stop(self) -> None:
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None

    def put(self, nick: str, password_hash: str, role: str = "user",
            location_exempt: bool = False) -> None:
        """Add or replace an account (in memory, and queued for the database)."""
        if role not in ROLES:
            raise ValueError(f"role {role!r}: one of {', '.join(ROLES)}")
        self.accounts[_key(nick)] = {"nick": nick, "password": password_hash, "role": role,
                                     "location_exempt": bool(location_exempt)}
        if self.db is not None:
            row = _row(nick, password_hash, role, location_exempt)
            self.db.op(lambda conn: put_account(conn, row))

    # -- what the hub asks -----------------------------------------------------------------------

    def is_registered(self, nick: str) -> bool:
        return _key(nick) in self.accounts

    def check(self, nick: str, password: str) -> bool:
        a = self.accounts.get(_key(nick))
        return a is not None and verify_password(password, a["password"])

    async def check_async(self, nick: str, password: str, address: str = "") -> bool:
        """``check``, off the hub's loop (an argon2id hash costs about 64 MiB and 0.1 s). A good
        password on a hash from before #109 is hashed again with argon2id."""
        a = self.accounts.get(_key(nick))
        if a is None:
            return False
        ok = await run_hashing(verify_password, password, a["password"])
        if ok and needs_rehash(a["password"]):
            fresh = await run_hashing(hash_password, password)
            now = self.accounts.get(_key(nick))
            if now is not None and now["password"] == a["password"]:  # unchanged meanwhile
                self.put(now["nick"], fresh, now["role"], now["location_exempt"])
        return ok

    def remove(self, nick: str) -> bool:
        """Remove an account (in memory, and queued for the database). False if there was none."""
        k = _key(nick)
        if self.accounts.pop(k, None) is None:
            return False
        if self.db is not None:
            self.db.op(lambda conn: delete_account(conn, k))
        return True

    def role(self, nick: str) -> str:
        a = self.accounts.get(_key(nick))
        return a["role"] if a else "user"

    def is_operator(self, nick: str) -> bool:
        return RANK[self.role(nick)] >= RANK["op"]

    def location_exempt(self, nick: str) -> bool:
        """The account may log in from a location the policy refuses (D12)."""
        a = self.accounts.get(_key(nick))
        return bool(a and a["location_exempt"])


async def _fetch_on(db) -> list[dict]:
    async with db.connection() as conn:
        return await Accounts.fetch(conn)


def _row(nick: str, password_hash: str, role: str, exempt: bool, now: float | None = None) -> dict:
    now = round(time.time() if now is None else now, 3)
    return {"key": _key(nick), "nick": nick, "password": password_hash, "role": role,
            "location_exempt": bool(exempt), "created_at": now, "updated_at": now}


async def put_account(conn, row: dict) -> None:
    """Add or replace ``row``'s account, keeping when it was made."""
    import sqlalchemy as sa

    from ..db.models import Account

    t = Account.__table__
    old = (await conn.execute(sa.select(t.c.created_at).where(t.c.key == row["key"]))).first()
    if old is not None:
        await conn.execute(t.update().where(t.c.key == row["key"]).values(
            {k: v for k, v in row.items() if k not in ("key", "created_at")}))
    else:
        await conn.execute(t.insert(), [row])


async def delete_account(conn, key: str) -> None:
    from ..db.models import Account

    t = Account.__table__
    await conn.execute(t.delete().where(t.c.key == key))


def _parse(data: dict, where: str) -> dict[str, dict]:
    accounts = {}
    for nick, a in (data.get("accounts") or {}).items():
        role = a.get("role", "user")
        if role not in ROLES or not isinstance(a.get("password"), str):
            raise ValueError(f"{where}: account {nick!r}: bad role or password")
        accounts[_key(nick)] = {"nick": nick, "password": a["password"], "role": role,
                                "location_exempt": bool(a.get("location_exempt", False))}
    return accounts


def _read(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {"accounts": {}}


def _write(path: str, data: dict) -> None:
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".accounts.", dir=d)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, sort_keys=True)
    os.replace(tmp, path)


COMMANDS = ("add", "role", "exempt", "remove", "list")


def txwtf_on(env=None) -> bool:
    """Whether the hub runs with a TX.WTF (SUBLEVELS_TXWTF: embedded, the default when txwtf is
    installed, or a URL), whose accounts are then the hub's and these inactive (#109)."""
    value = ((os.environ if env is None else env).get("SUBLEVELS_TXWTF") or "embedded").strip()
    if value == "off":
        return False
    if value != "embedded":
        return True
    try:
        import txwtf.api  # noqa: F401
    except ImportError:
        return False
    return True


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    p = argparse.ArgumentParser(prog="python -m sublevels.nmdc.accounts",
                                description="Manage the hub's accounts.")
    p.add_argument("--db", default="", metavar="URL",
                   help="the hub's database (default: $SUBLEVELS_DB_URL, else "
                        "$SUBLEVELS_DATA_DIR/sublevels.sqlite3)")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="add or replace an account; the password is read from stdin, "
                                   "or with --generate made and printed once")
    a.add_argument("nick")
    a.add_argument("--role", choices=ROLES, default="user")
    a.add_argument("--generate", action="store_true",
                   help="make a password and print it once on stdout (give it to its owner, who "
                        "changes it with +passwd)")
    r = sub.add_parser("role", help="change an account's role")
    r.add_argument("nick")
    r.add_argument("role", choices=ROLES)
    ex = sub.add_parser("exempt", help="let an account log in from a refused location (D12)")
    ex.add_argument("nick")
    ex.add_argument("on", choices=("on", "off"))
    rm = sub.add_parser("remove")
    rm.add_argument("nick")
    sub.add_parser("list")
    path = ""
    if argv and argv[0] not in COMMANDS and not argv[0].startswith("-"):
        path = argv.pop(0)  # a JSON file first, as before D17
    args = p.parse_args(argv)
    args.file = path
    password = ""
    if args.cmd == "add" and args.generate:
        password = generate_password()
        print(password)  # stdout only, once: never logged
    elif args.cmd == "add":
        if sys.stdin.isatty():
            import getpass
            password = getpass.getpass(f"password for {args.nick}: ")
        else:
            password = sys.stdin.readline().rstrip("\n")
        if not password:
            print("no password given", file=sys.stderr)
            return 2
    if args.file:
        return _main_json(args, password)
    return _main_db(args, password)


def _main_json(args, password: str) -> int:
    data = _read(args.file)
    accounts = data.setdefault("accounts", {})
    found = next((n for n in accounts if _key(n) == _key(getattr(args, "nick", ""))), None)
    if args.cmd == "list":
        for n, acc in sorted(accounts.items()):
            ex = "\tlocation-exempt" if acc.get("location_exempt") else ""
            off = "\tinactive (TX.WTF is on)" if txwtf_on() else ""
            print(f"{n}\t{acc.get('role', 'user')}{ex}{off}")
        return 0
    if args.cmd == "add":
        if found and found != args.nick:
            del accounts[found]
        old = accounts.get(found, {}) if found else {}
        accounts[args.nick] = {"password": hash_password(password), "role": args.role,
                               "location_exempt": bool(old.get("location_exempt", False))}
    elif found is None:
        print(f"no account {args.nick!r}", file=sys.stderr)
        return 1
    elif args.cmd == "role":
        accounts[found]["role"] = args.role
    elif args.cmd == "exempt":
        accounts[found]["location_exempt"] = args.on == "on"
    else:
        del accounts[found]
    _write(args.file, data)
    return 0


def _main_db(args, password: str) -> int:
    from ..db import Database, redact, resolve_url
    from ..db.models import Account

    url = resolve_url(args.db or os.environ.get("SUBLEVELS_DB_URL", ""),
                      os.environ.get("SUBLEVELS_DATA_DIR", ""))
    if not url:
        print("no database: give --db URL, or set SUBLEVELS_DB_URL or SUBLEVELS_DATA_DIR",
              file=sys.stderr)
        return 2
    db = Database(url, schema=os.environ.get("SUBLEVELS_DB_SCHEMA") or "sublevels").start()
    try:
        db.prepare(os.environ.get("SUBLEVELS_DB_UPGRADE") or "auto")
        t = Account.__table__

        async def go():
            async with db.connection(begin=True) as conn:
                rows = {r["key"]: r for r in await Accounts.fetch(conn)}
                k = _key(getattr(args, "nick", ""))
                if args.cmd == "list":
                    for r in sorted(rows.values(), key=lambda r: r["nick"]):
                        ex = "\tlocation-exempt" if r["location_exempt"] else ""
                        off = "\tinactive (TX.WTF is on)" if txwtf_on() else ""
                        print(f"{r['nick']}\t{r['role']}{ex}{off}")
                    return 0
                if args.cmd == "add":
                    old = rows.get(k)
                    await put_account(conn, _row(args.nick, hash_password(password), args.role,
                                                 bool(old and old["location_exempt"])))
                    return 0
                if k not in rows:
                    print(f"no account {args.nick!r}", file=sys.stderr)
                    return 1
                now = round(time.time(), 3)
                if args.cmd == "role":
                    await conn.execute(t.update().where(t.c.key == k).values(role=args.role,
                                                                             updated_at=now))
                elif args.cmd == "exempt":
                    await conn.execute(t.update().where(t.c.key == k).values(
                        location_exempt=args.on == "on", updated_at=now))
                else:
                    await conn.execute(t.delete().where(t.c.key == k))
                return 0
        rc = db.call(go)
        if args.cmd != "list" and rc == 0:
            print(f"{args.cmd} {args.nick}: done, in {redact(url)}; a running hub sees it within "
                  "5 s", file=sys.stderr)
        return rc
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
