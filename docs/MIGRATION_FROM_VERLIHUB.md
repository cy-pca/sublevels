# Moving the sublevels.net hubs from Verlihub to sublevels: plan

Status: proposal (docs only). Nothing here is built or changed. Section 9 lists the decisions for
Joe. This plan describes what Verlihub does on the two hubs, as features and settings. It holds no
Verlihub code, and an implementer working on the gaps in section 7 needs nothing beyond this file
and `spec/` ([CLEANROOM.md](../CLEANROOM.md)).

## 1. The hubs today

A read-only check on 2026-11-29 01:20-01:45 UTC. Nothing was restarted or edited. The hosts are VMs
in the catx LXD cluster (both on `catx-00`, project `catx`), reached as `tfx@<host>.sublevels.net`.
Where their access and credentials live is recorded in cy-pca/provisioning (`docs/CATX-CLUSTER.md`,
`docs/ARIADNE-CONFERENCE-SERVER.md`), not here.

| | wintermute.sublevels.net | paladin.sublevels.net |
|---|---|---|
| Hub name | `sublevels.net hub resurrection // wintermute` | `sublevels.net hub resurrection // paladin` |
| VM | 2 vCPU, 3.8 GiB, 49 GB disk (68% used) | 2 vCPU, 3.8 GiB, 49 GB disk (**95% used**, mostly two game servers) |
| OS, uptime | Ubuntu 22.04.5, kernel 5.15.0-82, up 422 days | Ubuntu 22.04.5, kernel 5.15.0-82, up 499 days |
| Load, memory | load 3.7-4.9 on 2 vCPUs (the atxcf jobs and bots share it); 1.5 GiB available, 1.7 GiB swap used | load ~1; 3.2 GiB available |
| Verlihub | Joe's fork, transfix/verlihub, branch `python3-support-extra-scripts` (checkout at 5247880, binaries built 2025-12-18/19). Reports itself as 1.7.0.0 | The same fork and branch line, at 2e180f4 (built 2025-12-22) |
| Plugins | Plugman only in the current run. The Python 3 plugin and the Lua plugin are installed but not loaded since the last restart (2026-06-01) | The same, since 2026-09-05 |
| Scripts | One Python script, a "Hub API" (FastAPI on port 8000, with network diagnostics on connected users' addresses). It last ran in May 2026 | The same script, last run May 2026 |
| LLM bot | Not installed (the fork's `verlihub-py-llm` branch is not deployed) | Not installed |
| How it runs | `vh --run` from root's `@reboot` cron, under Verlihub's restart wrapper; no systemd unit | The same |
| TLS | The Verlihub team's Go TLS proxy on the public address, port 411: it detects TLS on the first byte, passes the client's address to the hub, and forwards to Verlihub on `127.0.0.1:411`. Started once from `@reboot` in `screen` | The same |
| Ports from outside | 411 answers `$Lock` in plain NMDC and in TLS 1.3 | The same |
| Certificate served on 411 | **Expired 2025-12-03.** The file on disk was renewed (to 2027-01-28), but the proxy loads it once at start and has not restarted | **Expired 2025-10-07** (disk: 2027-01-09) |
| Database | MySQL 8.0.45 on localhost; the hub's schema is 1.4 MB | MySQL 8.0.45; 1.5 MB |
| Accounts, ops, bans | Not counted. Reading the tables needs database credentials, and that wasn't approved for this check (section 9, MD1). The table files are small (the ban list's file is 180 KB), so tens to a few hundred rows | Not counted (the same) |
| Message of the day | 47 lines: the hub's history, what it encourages sharing, links to the hub's page and te-home entries, the two-hub network. Last updated 2025-12-21 | The same text for paladin |
| Rules | Two rules (no forbidden pornography, no infected files) | The same |
| GeoIP | GeoLite2 Country, City and ASN loaded from `/usr/share/GeoIP` | Not loaded: the configured paths are URLs, which fail at start |
| Hub lists | te-home.net (ID 5406, network "SubLevels", added ~5 years ago, 96.8% reliability) | te-home.net (ID 4797, added ~7 years ago, 96.2%); also dchublist.org |
| Users | 22 at the check (2 ops); te-home's week: 12-40, **peak 58**; user limit 6000 | 16 at the check (2 ops); week 8-36, **peak 60** |
| Share | 28 TB now, peak 90 TB | 20 TB now, peak 78 TB |
| Recent errors | None from the hub since its last start. The old error log has only the Hub API's HTTP warnings | The same |
| Shares the host with | ngircd (IRC, 6667-6669, 6697, 9999), Apache, Redis, the atxcf jobs and Clippy | ngircd, Apache, two game servers, and **the Ariadne conference relay** (`arisrv` from `relay-4.0.9`, room `standup`, ports 7700-7702, run by `tfx` without a unit; cyprty's `/cyprty-ws` tunnel goes to 7702) |

Hub-list entries list `nmdcs://<host>:411` first and `dchub://<host>` second, so both kinds of
user arrive on port 411.

## 2. What sublevels has today

From `docs/ROADMAP.md` and `server/` on main (30c5921):

- The hub: P1-P7 and P9 on libcvc's engine, interop with ncdc, AirDC++ and EiskaltDC++, transfers,
  a 6000-user soak (D7). NMDCS on its own port (4111 by default), with the certificate reloaded
  when the file changes and the keyprint published at `/stats`.
- Operators (P6): roles `user`, `op`, `admin` from an accounts file (`--accounts-file`, scrypt
  hashes); kick, close, redirect, bans by `nick:`, `id:`, `ip:`, `net:`, `account:` kept in
  `<data_dir>/bans.json`; menus; the operator log.
- The message of the day and rules as documents operators edit (#31); hub-list push and pingers
  (P9) and hublist mode (P10); geolocation and location policy (D11, D12); the connection log
  (D13); analytics (D14); guests (IDENTITY.md 3.8-3.9); the room bridge.
- The `sublevels` command runs the conference relay (cyprty's room and ports by default), the hub,
  the HTTP API and TX.WTF in one arisrvx.
- **Not yet:** TX.WTF accounts and hub passwords (IDENTITY.md I2-I3, waiting on txwtf T1-T2 and
  libcvc L1-L6); the `sublevels` package on cvcpkg (its publish needs the
  `CVCPKG_PUBLISHER_TOKEN` secret on this repository, which is Joe's to set); a deployment
  anywhere (`hub.sublevels.net` is the roadmap's target).

## 3. Feature map

### 3.1 Registered nicks and classes → accounts and roles

Verlihub keeps registered nicks with a numeric class: registered users, VIPs, operators, "cheefs",
admins and the master. sublevels has three roles (P6 §1). The proposed mapping:

| Verlihub class | sublevels role |
|---|---|
| registered, VIP | `user` with an account (the nick is theirs). VIP's extras, such as skipping share minimums, have no equivalent (G6) |
| operator, cheef | `op` |
| admin, master | `admin` |

Disabled registrations aren't carried. Each account keeps its nick, role, and any location
exemption (D12). Last login, registration date and the registering operator go into the migration
record, not the hub.

### 3.2 Passwords

Verlihub's stored passwords can't be carried over in clear. They are either plain text or an old
unsalted or weakly salted hash, depending on its setting. sublevels stores scrypt hashes, and will
take only TX.WTF hub passwords once I3 lands (IDENTITY.md ID-D3). Two ways for users to set one
again:

- **A (recommended): TX.WTF hub passwords.** Each registered nick is held for its owner as a
  reserved name (90 days). The owner signs in to TX.WTF with the same username, issues an `nmdc`
  hub password (I3, T2), and logs in with it over NMDCS. A nick whose TX.WTF username is taken by
  someone else needs an operator to decide. This waits for I3.
- **B (interim, before I3): one-time passwords.** For each registered nick, the hub's accounts
  file gets a random password. An operator delivers it by private message on the old hub during
  the side-by-side week. The user changes it on first login with `+passwd` (a gap, G4). Their
  later move to TX.WTF follows A.

Ops and admins (two per hub at the check) are set up by Joe by hand under either option, before
the cutover.

### 3.3 Bans → P6 §4

| Verlihub ban | sublevels |
|---|---|
| by address | `ip:` |
| by address range | `net:` (a range that isn't one CIDR becomes several) |
| by nick | `nick:` |
| by nick and address together | two bans, `nick:` and `ip:` |
| by host name, share size, client prefix or e-mail | no equivalent: listed in the record and dropped (G7 if wanted) |

Each ban keeps its end (or none, for permanent), its reason and the operator who made it. Expired
bans, the kick history and the unban history aren't imported. They hold addresses, so they go into
the archive with the database dump (section 6), under the retention rule the roadmap still has to
decide ("Retention and privacy").

The import goes through a neutral file, not Verlihub's tables. An operator exports the active bans
on the old host to CSV (`kind,value,start,end,reason,by`, UTC ISO 8601, empty `end` for
permanent). A small sublevels tool (G3) reads that file and adds the bans with the hub's own ban
code, so they are checked like any other.

### 3.4 The message of the day and the rules (#31)

The current text goes into the data directory with `--motd-file` and `--rules-file`. After that,
admins edit them in the hub (#31). The text is Windows-1252-safe (D8). The links in it are
updated at the cutover:

- the te-home entries stay;
- the "Network" list gains `thistledown.sublevels.net` (S1), and its hub list
  (`https://thistledown.sublevels.net/hublist.xml.bz2`) goes under "Hublist info".

Verlihub's per-class help and FAQ files are its stock text and aren't carried. sublevels' own help
replaces them.

### 3.5 Hub lists → P9

Both hubs keep their te-home entries if they keep their addresses: te-home tracks a hub by
address, and the entries are five and seven years old. At the cutover:

- `--public-address <host>:411` and `--nmdcs-address nmdcs://<host>:411`;
- `--hublists` with two push targets (Joe, 2026-11-29): `hublist.te-home.net` and
  `thistledown.sublevels.net`, the network's own list (S1 runs it in hublist mode, D16). pwiam is
  left out unless Joe adds it, and dchublist.org lists paladin by pinging it, so nothing is pushed
  there;
- `--hub-name` with the current names, and the description "hub with experimental services" (or a
  new one).

te-home shows "Verlihub 1.7.0.0" as the software today, and will show sublevels after the cutover.
Which hub-list host Verlihub is set to push to (its `hublist_host` setting) is in the database
(MD1). The plan assumes te-home, which the entries and the message of the day confirm.

### 3.6 TLS and keyprints → P7

- **The certificate.** The Let's Encrypt certificates on each host are current on disk. sublevels
  reloads its certificate when the file changes (P7 §1), so the stale-certificate problem goes away.
  The service user needs read access to the live certificate and key: a certbot deploy hook that
  copies them into the data directory, with the right owner, is enough.
- **TLS on port 411.** Users reach both hubs as `nmdcs://<host>:411` *and* `dchub://<host>:411` on
  the same port. sublevels doesn't yet accept TLS on its plain port. P7 §1 allows it (the hub waits
  for the client's first byte, then decides), but it isn't built: G1. Without it, keeping the same
  address means picking one protocol for 411 and breaking the other kind of bookmark. This is the
  main blocker for an in-place cutover.
- **Keyprints.** A keyprint is the certificate's SHA-256, so it changes at every renewal (about
  every 60 days with Let's Encrypt). The hubs publish no keyprint today. The plan publishes it on
  `/stats` and the hub's page, and doesn't put `kp=` in hub-list entries until renewals keep it
  stable (MD5).

### 3.7 Location rules → D12

wintermute has GeoLite2 loaded; paladin's lookup is broken (URLs where file paths belong). Whether
either hub refuses countries is a database setting (MD1). The plan:

- `--geoip-db` with the GeoLite2 City file already on wintermute, copied to the new host under the
  operator's MaxMind licence;
- `location_policy` set to match whatever is configured, or `off` if nothing is;
- the `[CC]` description prefix (D13) off unless Joe wants it.

The engine-side lookup (ID4c) is waiting on the next libcvc release. Until then sublevels'
asyncio path geolocates.

### 3.8 Scripts and bots

| In use, or installed | sublevels | Gap |
|---|---|---|
| The Hub API (Python, FastAPI): hub info, users, ops, bots, share and stats as JSON, public and unauthenticated; something polled it every few seconds until May 2026 | Public `GET /stats` (the user count); the D14 counters at `/admin/stats` behind a token; the `sublevels.hubs.main` subtree for native clients | The page that read the Hub API needs pointing at `/stats` (find it first). Lists of users and shares stay operator-only. |
| The Hub API's network diagnostics on users' addresses (ping, traceroute, OS detection) | None, and none planned | Not carried: probing users' machines isn't something the hub should do. |
| The LLM bot (fork branch `verlihub-py-llm`) | Not deployed on either hub, so nothing to move. A bot that answers in the hub's chat can live in the conference room: the room bridge already joins the hub's main chat to the room | G8, if Joe wants it back |
| The Lua plugin (installed, no scripts) | Nothing to move | |
| Verlihub's per-class settings: share and slot minimums, hub limits, flood limits, redirects by reason | Global `min_share`, `min_slots`, `max_hubs` and `SUBLEVELS_LIMITS`; one redirect per operator action | G6: per-role minimums, if the database shows they're used |
| Temporary rights (an op muting a user's chat, PMs or searches for a while) | No mute | G5 |
| File triggers (`+faq`, `+help`, extra text commands) | The message of the day, the rules and the hub's help | Only if the database shows custom triggers |

### 3.9 Hosting

- **The process.** One `sublevels` per hub under a systemd unit, as an unprivileged user with
  `CAP_NET_BIND_SERVICE` for 411. That replaces the `@reboot` cron lines and `screen`. The
  recipe has no unit yet: G2.
- **The relay on paladin.** `sublevels` always starts a conference relay, on cyprty's ports
  (7700-7702) by default, and those ports are taken by the relay cyprty uses. On paladin, either
  sublevels' relay *becomes* cyprty's relay (same room and ports; the hub's users then appear in
  cyprty's room through the bridge), or sublevels runs its relay on other ports. The first changes
  cyprty's server, so it is paws' and Joe's call (MD4). A `--no-relay` mode, or joining an
  existing relay, would avoid the choice: G9.
- **Disk.** paladin has 2.6 GB free. The cvcpkg prefix (arisrvx, pycvc and the Python packages)
  needs room, so paladin needs space freed first (MD6).

### 3.10 The database (D17)

Each deployment gets one database server, shared by sublevels and TX.WTF, each with its own role
and schema (D17, cy-pca/sublevels#51). On every new home (thistledown first, then wintermute and
paladin):

- **PostgreSQL 18.4 from cvcpkg** (`postgresql-server`, `postgresql-client`), set up the way
  txwtf's `deploy/systemd/install-services.sh` sets up its own. The cluster lives in its own prefix
  and state directory, runs as an unprivileged unit, listens on 127.0.0.1 and a local socket only,
  and its memory settings fit the VM (thistledown has 1.8 GiB).
- **One database and two schemas:**
  - role `sublevels`, which owns schema `sublevels`;
  - role `txwtf`, which owns schema `txwtf`;
  - each role's `search_path` is its own schema, and neither has rights on the other's.
- **Credentials** go in a root-only environment file (mode 0600) that the units read with
  `EnvironmentFile=`. They are never in a repository, a log or a report.
- The hub uses the async driver (`asyncpg-cp312`), and its schema comes from Alembic
  (`alembic-cp312`). Migrations run before the unit starts.
- **Verlihub's MySQL is not reused.** Its data reaches sublevels only through the neutral CSV
  imports (G3), and it is retired with Verlihub (S4).
- **Until D17 merges,** the hub keeps its data in JSON and SQLite files in its data directory.
  D17's one-time import moves those into PostgreSQL (MD8).
- Backups are a daily `pg_dump` of both schemas, as txwtf's backup timer does, kept off the host.

## 4. DNS and cutover

Both names keep their addresses (`wintermute.sublevels.net`, `paladin.sublevels.net`, in the
sublevels.net zone on ns11/ns12, transfix/dns-zones), and the hub moves **in place on each VM**.
That keeps users' favourites, the hub-list entries and their history. Moving a name to another
host instead would need a DNS change, a TTL wait, and a fresh hub-list entry.

Run side by side first, on the same VM:

1. sublevels starts on spare ports (plain 4110, NMDCS 4111, relay and HTTP on loopback or spare
   ports), with hub lists off, the migrated accounts, bans, message of the day and rules.
2. Verlihub's message of the day and topic announce the date, and give the side address for anyone
   who wants to try it.
3. At the cutover, the old hub sends every user to the new one: an operator redirect to
   `dchub://<host>:4110`. P6 captured that AirDC++ and EiskaltDC++ follow a redirect and ncdc
   asks its user to `/connect`. Verlihub and the proxy then stop.
4. sublevels restarts on 411 (with G1, TLS and plain on the same port) and hub lists on. Clients
   reconnect to their favourite, which is 411 again. The side ports close.

Without G1, step 4 has to pick plain or NMDCS for 411. That's not recommended (MD3).

`thistledown.sublevels.net` is a new name for the first sublevels hub (S1, section 5).
`hub.sublevels.net` stays the roadmap's later hub on the arisrvx host with TX.WTF and the rooms.
Whether wintermute and paladin later fold into it is a separate decision, after M3.

## 5. Stages

Each stage starts only when everything listed before it is true.

### S0. Before anything runs

- The database is read (MD1): counts of accounts by class, active bans by kind, custom triggers,
  per-class settings, and the hub-list and GeoIP settings. The feature map is adjusted to match.
- The `sublevels` package is on cvcpkg (Joe sets `CVCPKG_PUBLISHER_TOKEN`, then a publish run), or
  the test hub runs from a pinned checkout.
- G2, a systemd unit and an install note in `server/README.md`.
- Decisions MD2-MD6 are made.

### S1. The first sublevels hub: thistledown

`thistledown.sublevels.net` (38.57.161.74), a third address, on the catx VM thistledown (Joe,
2026-11-29, in place of a new `hub.sublevels.net` VM; MD2). It shares the host with nothing
else, so neither legacy hub nor cyprty is touched. It runs:

- the `sublevels` command under systemd as an unprivileged user, with its own relay and room;
- NMDC on 411, and NMDCS on 4111 with a current Let's Encrypt certificate until G1 lets 411 take
  both; the keyprint is published;
- the legacy hubs' message of the day, with a new era line, and their rules;
- the deployment's PostgreSQL (3.10), with the hub's data in schema `sublevels` once D17 lands;
- a push registration with te-home's list (`hublist.te-home.net:2501`, P9), so it is listed;
- **hublist mode** (D16, P10): registrations on 2501 and `/hublist.xml.bz2` behind the host's web
  server on 443. It lists itself, and wintermute and paladin push to it after their cutovers.

The team tries it with their usual clients. Exit criteria, over two weeks:

- no crash or restart that the unit didn't ask for;
- a certificate renewal reloaded with no dropped connections (forced with a short-lived
  certificate, or a staging renewal);
- bans and edited documents surviving a restart;
- the room bridge working;
- the rollback steps in section 6 rehearsed once.

### S2. wintermute

Before:

- S1's criteria met;
- G1 built and tested with AirDC++, EiskaltDC++ and ncdc on both `dchub://` and `nmdcs://` to the
  same port;
- the password option chosen (3.2) and, for B, G4 built;
- a VM snapshot taken (Joe's OK; neither VM has snapshots today);
- D17 merged, and the deployment's PostgreSQL (3.10) installed on wintermute with its roles and
  schemas;
- seven days of notice in the message of the day.

Then the side-by-side week and the cutover in section 4. After: two weeks at the hub's normal
load (te-home's week shows 12-40 users), watching the connection log, refusals and errors.

### S3. paladin

Before:

- S2 stable for two weeks, including a peak above 40 users;
- MD4 settled with paws, and the relay handled as decided: cyprty's room must keep working
  through the cutover (its `/cyprty-ws` tunnel and the 7700-7701 clients);
- at least 10 GB free on the disk (MD6);
- the deployment's PostgreSQL (3.10) installed, with paladin's own roles and schemas;
- a snapshot, and notice as for S2.

Then the same steps.

### S4. Retiring Verlihub

Thirty days after S3 with no rollback:

- each hub's database is dumped to an encrypted archive off the host, kept under the retention
  rule;
- the `@reboot` lines, Verlihub, the proxy and the Hub API's virtualenv are removed;
- the fork's deploy checkouts in `~/src` on each host go.

The roadmap's question about archiving transfix/verlihub stays where it is (M4).

## 6. Rollback

- **Before the cutover**, rollback is stopping the side-port sublevels. Nothing else has changed.
- **After it**, Verlihub's database and binaries are untouched. Rollback is:
  1. stop the sublevels unit;
  2. start Verlihub and the TLS proxy as their `@reboot` lines do;
  3. tell users in the message of the day.

  Bans and accounts made in sublevels during the window are re-entered by hand from sublevels' ban
  list and operator log. The VM snapshot is the fallback if the host itself is damaged.
- **Triggers for rolling back:** the hub down for more than 15 minutes with no fix in sight; a
  common client that can't log in or transfer; or users reporting lost registrations that the
  chosen password option can't fix within a day.

## 7. Gaps to build

| # | What | Needed by |
|---|---|---|
| G1 | TLS and plain NMDC on the same port (P7 §1's optional first-byte detection), with the wait configurable | S2 (in-place cutover) |
| G2 | A systemd unit (unprivileged user, `CAP_NET_BIND_SERVICE`, restart on failure), with an install note | S1 |
| G3 | A ban import from the neutral CSV in 3.3, and an account import (nick, role, exemption) from a similar CSV | S1 |
| G4 | `+passwd` for a logged-in user over NMDCS | S2, option B only |
| G5 | Muting chat, private messages or searches for a time | Only if the database shows Verlihub's temporary rights in use |
| G6 | Share and slot minimums per role | Only if used |
| G7 | Bans by client prefix or share | Only if used |
| G8 | A chat bot in the room, bridged to the hub | If Joe wants the LLM bot back |
| G9 | `sublevels` without its own relay, or joined to an existing one | S3, if MD4 keeps cyprty's relay separate |

## 8. Telling users

- **Seven days before:** the message of the day and the topic give the date, the side address
  (`dchub://<host>:4110`), and what changes for registered users (3.2).
- **At the cutover:** a hub-wide chat line, then the redirect.
- **After:** the new hub's message of the day carries a short "moved to sublevels" note for a
  month, with how to get a password, and the te-home entries show the new software.
- Registered users who haven't come back within 90 days lose their reserved nick.

## 9. Decisions for Joe

| # | Question | Recommendation |
|---|---|---|
| MD1 | Read each hub's database (counts only, plus settings), with the hub's own database account or the maintenance account, by you or with your OK | Yes. The feature map has unknowns until then |
| MD2 | Where the test hub runs | Decided (Joe, 2026-11-29): thistledown, `thistledown.sublevels.net` |
| MD3 | Same address in place, or a new port or host | In place, after G1 |
| MD4 | On paladin: sublevels' relay becomes cyprty's, or stays separate | Ask paws. Separate (G9) is the lower-risk default |
| MD5 | Keyprints in hub-list entries | Not until renewals keep the keyprint stable |
| MD6 | Free space on paladin (the game servers use about 21 GB) | Your call; the hub needs about 10 GB free |
| MD7 | Password option A (wait for I3) or B (one-time passwords now) | A, if I3 is within a month of S2; otherwise B |
| MD8 | thistledown before D17: bring the hub up on its SQLite files now and move to PostgreSQL with D17's import, or wait for D17 | Joe's call. Up now gets the team trying it sooner; the import is tested anyway |
