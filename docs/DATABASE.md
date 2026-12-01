# The hub's database (D17)

Everything sublevels keeps is in one database:
- accounts, bans and documents (the message of the day, the rules and the topic);
- the connection log and the operator log;
- analytics;
- the hub list's entries and pings.

One setting names it, and the schema is Alembic's from the first revision. The code is in
`server/src/sublevels/db/`.

## Choosing the database

| `SUBLEVELS_DB_URL` | what it is |
|---|---|
| (unset), with a data directory | SQLite, `<data_dir>/sublevels.sqlite3` |
| (unset), no data directory | none: bans, documents and the topic last for the run, and nothing is logged |
| `sqlite:///PATH` | SQLite in a file (`sqlite+aiosqlite`) |
| `sqlite://` | SQLite in memory, for the run (tests) |
| `postgresql://USER:PASS@HOST/DB` | PostgreSQL (`asyncpg`), in the schema `SUBLEVELS_DB_SCHEMA` (default `sublevels`) |
| `mysql://USER:PASS@HOST/DB` | MySQL or MariaDB (`aiomysql`, `utf8mb4`), in database `DB` |

- **Where the password goes.** Put it in the hub's environment file (`/etc/sublevels/<hub>.env`,
  mode 0600), never on a command line. Logs show the URL with the password hidden.
- **Upgrades.** `SUBLEVELS_DB_UPGRADE=auto` (the default) brings the database to the newest
  revision at startup. With `off`, the hub only checks the revision and refuses to start if the
  database is behind; run `sublevels db upgrade` first.
- **The connection log.** `SUBLEVELS_CONNLOG=off` keeps the database but logs no connections, and
  then no operator log or analytics either.

## One server for the hub and TX.WTF

There is one database server per deployment. sublevels and TX.WTF each keep their tables apart on
it:

| backend | sublevels | TX.WTF |
|---|---|---|
| PostgreSQL | schema `sublevels` | schema `txwtf` |
| MySQL / MariaDB | database named in the URL | database `txwtf` |
| SQLite | `sublevels.sqlite3` | `txwtf.sqlite3`, beside it (SQLite has no schemas: one file per app) |

When sublevels runs TX.WTF embedded and TX.WTF has no database URL of its own, sublevels sets one
from its own URL, so both come from one setting: the same server, TX.WTF's own schema, database or
file (`txwtf_service.database_env`).
- **Both of TX.WTF's names.** TX.WTF's app reads `TXWTF_API_DB_URL` and its command line and
  migrations read `TXWTF_DB_URL`, so both get the URL. A URL given under either name goes to the
  other. Its JWT secret likewise: `TXWTF_API_JWT_SECRET` and `TXWTF_JWT_SECRET`.
- **Set the secret.** Without one, TX.WTF makes a new one each start, which ends every TX.WTF
  session, and every native sign-in to the hub, at a restart; sublevels warns.
- **On PostgreSQL** it also sets `TXWTF_DB_SCHEMA` (`SUBLEVELS_TXWTF_DB_SCHEMA`, default
  `txwtf`). TX.WTF 0.6.0 reads no schema setting, so its tables go where its role's
  `search_path` says: give the `txwtf` role `ALTER ROLE txwtf SET search_path = txwtf` (below),
  and connect as it.
- **Migrations.** sublevels' version table is `sublevels_alembic_version`, so neither app's
  migrations can take the other's for its own.
- **Models.** sublevels' models are on a SQLModel registry of their own, so TX.WTF's models never
  join them, even in one process.

**PostgreSQL, once per server**, as its superuser (the hub makes its schema if it may):

```sql
CREATE ROLE sublevels LOGIN PASSWORD '…';
CREATE ROLE txwtf LOGIN PASSWORD '…';
CREATE DATABASE hubs OWNER sublevels;
\c hubs
CREATE SCHEMA sublevels AUTHORIZATION sublevels;
CREATE SCHEMA txwtf AUTHORIZATION txwtf;
ALTER ROLE sublevels SET search_path = sublevels;
ALTER ROLE txwtf SET search_path = txwtf;   -- TX.WTF 0.6.0 reads no schema setting
```

**Two hubs on one server** get a schema each: `SUBLEVELS_DB_SCHEMA=wintermute` and
`SUBLEVELS_DB_SCHEMA=paladin`, or one database each on MySQL. A schema holds one hub: bans,
accounts and documents are not keyed by hub.

## Database I/O never blocks the hub

- **Its own thread.** The database has a thread of its own, with its own event loop and
  SQLAlchemy's async engine.
- **Writes.** The hub's loop only queues writes: connection rows, operator-log entries and
  analytics values, and changes to bans, documents, accounts and the hub list. The writer takes up
  to 5000 a transaction.
  - A failed batch is tried again after 0.5, 1, 2, 4 and 8 s. Then each item is tried alone, so
    one bad row costs only itself.
  - Past 200 000 waiting rows, new rows are dropped and counted; changes to state are never
    dropped.
  - `GET /admin/stats` shows the writer under `database` (queued, written, dropped, failed, the
    last error).
- **Reads the hub needs at once come from memory.**
  - The bans, documents, accounts and the hub list are read at startup and kept in memory.
  - Accounts are read again every 5 s, so `sublevels accounts` reaches a running hub.
  - The last 4096 connections are kept for `!info`, and for the addresses a ban covers. An `id:`
    or `nick:` ban then widens to older addresses once the log answers.
- **Reads that can wait are awaited** on the database's loop: the connection log, the operator log
  and analytics history in the admin API and console.
- **Measured** (`tests/test_db.py`, and the numbers in the PR):
  - With every statement taking 300 ms, chat round trips over loopback stayed at 0.26 ms median and
    0.68 ms worst, while the hub logged connections and an operator read the log.
  - With a fast SQLite file, the median is 0.74 ms against 0.27 ms with no database. The cost is
    Python sharing the GIL with the writer's thread, not waiting for it.

## By hand

```sh
sublevels db --unit sublevels@<hub> upgrade    # to the newest revision, on that unit's database
sublevels db --unit sublevels@<hub> current    # where it is, and the newest
sublevels db --env-file /etc/sublevels/<hub>.env --env-file /etc/hubs-db/sublevels.env current
sublevels db [--db URL] check              # the models and the migrations agree
sublevels db [--db URL] import --data-dir /var/lib/sublevels/main
sublevels accounts --env-file /etc/sublevels/<hub>.env add NICK --role op --generate
sublevels accounts [--db URL] role|exempt|remove|list ...
```

Each names its database: `--db URL`, `SUBLEVELS_DB_URL`, `--env-file` the hub's environment files
(repeatable, applied in order, so a later file's value wins, as in the unit), or `--unit NAME`, which
reads that unit's own `EnvironmentFile` list from `systemctl show` (the database's URL may be in a
root-only file of its own, such as `/etc/hubs-db/sublevels.env`). The files are read as `KEY=VALUE`
lines, never run, so run the command as a user that may read them. There is no default: a
default SQLite file would be a different database from the running hub's, so without one of these
they refuse. Each prints the database it opened (its password redacted) before it changes anything.

### Changing the schema

Every change to `db/models.py` comes with a revision:

1. Run `python -m sublevels.db revision -m "what changed"`. It writes the revision from the models
   against a scratch SQLite at head.
2. Check the file it wrote, and use `sa.String` rather than SQLModel's `AutoString`.
3. `tests/test_db.py` fails when the models and the migrations disagree, on each backend in CI.

## Moving from the files sublevels kept before D17

At startup, and with `sublevels db import --data-dir DIR`, the hub imports what is still in its
data directory. Each file is imported once, and the database records it in `meta`.

| file | what is imported |
|---|---|
| `accounts.json` | every account, replacing the database's of the same nick; imported again whenever the file changes, and the same goes for `SUBLEVELS_ACCOUNTS_FILE` |
| `bans.json` | the bans, by their numbers; one the database already has is kept |
| `documents.json` | the message of the day, the rules and the topic, where the database has none |
| `connections.sqlite3` | the connection log, the operator log, analytics |
| `hublist.sqlite3` | the entries the database lacks, and their pings |

A file that cannot be read is logged and tried again at the next start; the hub starts without it.
The files are left in place; remove them once the import is checked. `SUBLEVELS_CONNLOG=<URL>` and
`SUBLEVELS_HUBLIST_DB` are gone: the hub refuses them and says to use `SUBLEVELS_DB_URL`.

## CI

The `db` job runs the whole test suite on four backends:
- SQLite in memory;
- SQLite in a file;
- PostgreSQL 16, as a service container;
- MySQL 8.4, as a service container.

`SUBLEVELS_TEST_DB` picks the backend (`tests/conftest.py`). On PostgreSQL and MySQL, the run's
schema is migrated once, and each test starts with its tables empty.
