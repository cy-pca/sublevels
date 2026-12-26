# Running a sublevels hub as a service

How to run one or more sublevels hubs on a Linux host under systemd. This covers
docs/MIGRATION_FROM_VERLIHUB.md's gaps G2 (the unit) and G3 (importing bans and accounts). The
plan's decisions (MD1-MD7) are Joe's; nothing here assumes them.

## 1. Install

```sh
sudo useradd --system --home-dir /var/lib/sublevels --shell /usr/sbin/nologin sublevels
sudo cvcpkg install sublevels --prefix /opt/sublevels
/opt/sublevels/bin/sublevels version
```

`sublevels` brings arisrvx, pycvc and the Python packages it runs on. Allow about 1 GB for the
prefix.

## 2. The unit

```sh
/opt/sublevels/bin/sublevels unit | sudo tee /etc/systemd/system/sublevels@.service
sudo systemctl daemon-reload
```

`sublevels unit` prints a template unit for the install it runs from, so `ExecStart` names that
install. Each instance is one hub: `sublevels@main`, `sublevels@paladin`, and so on. The unit:

- runs as the `sublevels` user, with only `CAP_NET_BIND_SERVICE`, so it can take port 411;
- keeps the hub's data in `/var/lib/sublevels/<hub>` (`SUBLEVELS_DATA_DIR`, created by systemd and
  owned by the user): accounts, bans, documents, the connection log and its salt;
- reads the hub's settings from `/etc/sublevels/<hub>.env`;
- restarts on failure, stops with SIGTERM (the hub closes its connections and the relay drains), and
  runs with a read-only system, no home directories and a private `/tmp`.

## 3. A hub's settings

`/etc/sublevels/main.env` (readable by root and the `sublevels` group only):

```sh
# sublevels serve's flags: the relay's ports, the hub's listeners, its HTTP API.
SUBLEVELS_SERVE_ARGS=--room main --state-listen 0.0.0.0:7700 --media-listen 0.0.0.0:7701 --ws-listen 0.0.0.0:7702 --nmdc 0.0.0.0:411 --nmdcs off --http 127.0.0.1:8411 --no-txwtf
SUBLEVELS_HUB_NAME=sublevels.net
SUBLEVELS_PUBLIC_ADDRESS=hub.sublevels.net
SUBLEVELS_TLS_CERT=/var/lib/sublevels/main/tls/fullchain.pem
SUBLEVELS_TLS_KEY=/var/lib/sublevels/main/tls/privkey.pem
# TLS and plain NMDC on 411 (G1, P7 §1): nmdcs:// and dchub:// to the same address.
SUBLEVELS_DETECT_TLS=1
SUBLEVELS_ADMIN_TOKEN_FILE=/etc/sublevels/main.admin-token
# The hub's database (D17, docs/DATABASE.md). Without this line it is SQLite in the data directory
# (/var/lib/sublevels/main/sublevels.sqlite3). One server for every hub and TX.WTF, a schema each:
SUBLEVELS_DB_URL=postgresql://sublevels:PASSWORD@db.internal/hubs
SUBLEVELS_DB_SCHEMA=main
```

Any `SUBLEVELS_*` setting can go here (server/src/sublevels/nmdc/config.py lists them). The media
relay's (`SUBLEVELS_MEDIA_RELAY*`: the browser app's pictures and videos from other sites, through
the hub, for signed-in TX.WTF users) are in [SERVER_SETUP.md](SERVER_SETUP.md) §7b; it is on by
default and answers at the `--http` address under `/media/`, which the site's Apache proxies.
Calls are in §7d there. With TX.WTF embedded, the relay is its call relay, at
`SUBLEVELS_CALLS_URL` (default `wss://$TXWTF_LOCAL_DOMAIN/relay-ws`), and `--no-calls` turns
that off. §7e there says which relay URLs `/.well-known/sublevels` lists
(`SUBLEVELS_RELAY_PUBLISH`, default `auto`). Adding `--relay-tls` to the flags above, whose state
plane is already public, lists `grpcs://hub.sublevels.net:7700` for native clients. The admin token
is one line, mode 0640, owner root, group `sublevels`:

```sh
head -c 32 /dev/urandom | base64 | tr -d '=+/' | sudo tee /etc/sublevels/main.admin-token >/dev/null
sudo chown root:sublevels /etc/sublevels/main.admin-token && sudo chmod 0640 /etc/sublevels/main.admin-token
```

## 4. The certificate

The hub reloads its certificate when the file changes, without dropping connections (P7 §1).
Give it a copy it can read: a certbot deploy hook,
`/etc/letsencrypt/renewal-hooks/deploy/sublevels-main`:

```sh
#!/bin/sh
set -e
d=/var/lib/sublevels/main/tls
install -d -o sublevels -g sublevels -m 0750 "$d"
install -o sublevels -g sublevels -m 0640 "$RENEWED_LINEAGE/fullchain.pem" "$d/fullchain.pem"
install -o sublevels -g sublevels -m 0600 "$RENEWED_LINEAGE/privkey.pem" "$d/privkey.pem"
```

Run it once by hand (`RENEWED_LINEAGE=/etc/letsencrypt/live/hub.sublevels.net sh <hook>`) before
the first start. The keyprint changes at every renewal (MIGRATION 3.6, MD5). With `--relay-tls`,
the relay reads the certificate only at start (until transfix/libcvc#1656), so end the hook with
`systemctl try-restart sublevels@main`, which drops connected users ([SERVER_SETUP.md](SERVER_SETUP.md)
§7e).

## 5. Start

```sh
sudo systemctl enable --now sublevels@main
systemctl status sublevels@main
journalctl -u sublevels@main -f
curl -fsS http://127.0.0.1:8411/healthz
```

## 6. Importing bans and accounts (G3)

From neutral CSV files exported on the old host (MIGRATION 3.1, 3.3), never from another hub's
tables. Check a file first with `--dry-run`.

```sh
# Bans: kind,value,start,end,reason,by (UTC ISO 8601; end empty for a permanent ban).
# While the hub runs, through its admin API:
sudo -u sublevels /opt/sublevels/bin/python3.12 -m sublevels.migrate bans bans.csv \
  --api http://127.0.0.1:8411 --token-file /etc/sublevels/main.admin-token
# Or with the hub stopped, into its database (--db URL, or --data-dir for SQLite there; with
# SUBLEVELS_DB_URL and SUBLEVELS_DB_SCHEMA from the env file):
sudo -u sublevels env $(sudo grep -E '^SUBLEVELS_DB_' /etc/sublevels/main.env | xargs) \
  /opt/sublevels/bin/python3.12 -m sublevels.migrate bans bans.csv --data-dir /var/lib/sublevels/main

# Accounts: nick,role,location_exempt (role user, op or admin), into the hub's database.
sudo -u sublevels env $(sudo grep -E '^SUBLEVELS_DB_' /etc/sublevels/main.env | xargs) \
  /opt/sublevels/bin/python3.12 -m sublevels.migrate accounts accounts.csv \
  --data-dir /var/lib/sublevels/main --one-time-passwords /root/otp-main.csv
```

- **Ranges.** A ban of kind `range` (`a-b`) is added as the CIDRs that cover it exactly. A ban that
  has already ended is skipped. Every skipped row is printed with its line and why.
- **Passwords.** `--one-time-passwords` writes each new account's random password to a file (mode
  0600) for an operator to deliver: MIGRATION 3.2's option B. Without it no one learns them, and
  the nick is held for its owner until a password is set: option A, TX.WTF hub passwords, identity
  I3.
- **Accounts.** The hub reads its accounts again every 5 s, so imported ones apply while it runs.
- **Bans.** The hub reads its bans only at start and numbers new ones from them, which is why a
  running hub takes its bans through the API.

## 7. Several hubs on one host

Each instance needs its own ports: the relay's three, `--nmdc`, `--nmdcs` and `--http`. It also
needs its own env file and data directory, which the unit gives it per instance, and its own schema
on the shared database server (`SUBLEVELS_DB_SCHEMA`, or a database each on MySQL). With calls, each
needs its own `SUBLEVELS_CALLS_URL` too, a WebSocket route to its own relay's `--ws-listen` port:
a call link must reach the relay whose key file holds its TX.WTF's keys.
