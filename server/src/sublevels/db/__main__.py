"""``python -m sublevels.db`` (``sublevels db``): the hub's database by hand.

    python -m sublevels.db [--db URL] upgrade [REVISION]   # to the newest revision, or REVISION
    python -m sublevels.db [--db URL] downgrade REVISION   # back to REVISION ("base": nothing)
    python -m sublevels.db [--db URL] current              # the revision it is at, and the newest
    python -m sublevels.db [--db URL] check                # the models and the migrations agree
    python -m sublevels.db [--db URL] import [--data-dir DIR] [--accounts-file FILE]
    python -m sublevels.db revision -m MESSAGE             # a new revision, from the models

``--db`` defaults to the hub's: ``SUBLEVELS_DB_URL``, else ``$SUBLEVELS_DATA_DIR/sublevels.sqlite3``;
``SUBLEVELS_DB_SCHEMA`` is the PostgreSQL schema (``sublevels``).
"""

from __future__ import annotations

import argparse
import logging
import os
import sys

from . import Database, DatabaseError, redact, resolve_url
from . import migrations as m


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="sublevels db", description="The hub's database (D17).")
    p.add_argument("--db", default="", metavar="URL")
    p.add_argument("--schema", default=os.environ.get("SUBLEVELS_DB_SCHEMA") or "sublevels")
    sub = p.add_subparsers(dest="cmd", required=True)
    up = sub.add_parser("upgrade")
    up.add_argument("revision", nargs="?", default="head")
    down = sub.add_parser("downgrade")
    down.add_argument("revision")
    sub.add_parser("current")
    sub.add_parser("check")
    imp = sub.add_parser("import", help="bring in the files sublevels kept before D17")
    imp.add_argument("--data-dir", default=os.environ.get("SUBLEVELS_DATA_DIR", ""))
    imp.add_argument("--accounts-file", default=os.environ.get("SUBLEVELS_ACCOUNTS_FILE", ""))
    rev = sub.add_parser("revision", help="write a new revision from the models (check it)")
    rev.add_argument("-m", "--message", required=True)
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")
    logging.getLogger("alembic.runtime.plugins").setLevel(logging.WARNING)

    if args.cmd == "revision":  # against a scratch database at the newest revision
        db = Database("sqlite+aiosqlite://").start()
        try:
            db.prepare()
            db.call(m.revision, db, args.message)
        finally:
            db.close()
        return 0

    url = resolve_url(args.db or os.environ.get("SUBLEVELS_DB_URL", ""),
                      os.environ.get("SUBLEVELS_DATA_DIR", ""))
    if not url:
        print("no database: give --db URL, or set SUBLEVELS_DB_URL or SUBLEVELS_DATA_DIR",
              file=sys.stderr)
        return 2
    try:
        db = Database(url, schema=args.schema).start()
    except DatabaseError as e:
        print(e, file=sys.stderr)
        return 1
    try:
        if args.cmd == "upgrade":
            if args.revision == "head":
                print(db.prepare("auto"))
            else:
                if db.kind == "postgresql":
                    db.call(db._make_schema)
                print(db.call(m.upgrade, db, args.revision))
        elif args.cmd == "downgrade":
            print(db.call(m.downgrade, db, args.revision) or "base")
        elif args.cmd == "current":
            print(f"{redact(url)}: at {db.call(m.current, db) or 'none'}; newest {m.head()}")
        elif args.cmd == "check":
            db.prepare("auto")
            diff = db.call(m.check, db)
            for d in diff:
                print(d)
            if diff:
                print(f"the models and the migrations differ ({len(diff)}): write a revision",
                      file=sys.stderr)
                return 1
            print("the models and the migrations agree")
        elif args.cmd == "import":
            from .legacy import import_files, legacy_files

            db.prepare("auto")
            files = legacy_files(args.data_dir, args.accounts_file)
            if not files:
                print("nothing to import: give --data-dir or --accounts-file", file=sys.stderr)
                return 2
            done = db.call(import_files, db, files)
            for path, n in done.items():
                print(f"{path}: {n}")
            if not done:
                print("nothing new to import")
    except DatabaseError as e:
        print(e, file=sys.stderr)
        return 1
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
