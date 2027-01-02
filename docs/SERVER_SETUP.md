# Setting up a sublevels server, start to finish

How to bring up a public sublevels site on one Linux host. It covers the NMDC hub, its embedded
TX.WTF (accounts and sign-in), the browser app, the hub lists, mail and backups, and the first
admin. It follows thistledown.sublevels.net, the first one (2026-11-29 and 30); its values are the
examples. [DEPLOY.md](DEPLOY.md) is the reference for the unit and the hub's settings;
[DATABASE.md](DATABASE.md) and [IDENTITY.md](IDENTITY.md) are the designs behind them.

## What you end up with

| Address | What answers |
|---|---|
| `dchub://HOST:411`, `nmdcs://HOST:411` | The hub: plain NMDC and TLS on one port, told apart by the first byte |
| `nmdcs://HOST:4111` | NMDCS only, for clients that want a TLS-only port |
| `HOST:2501` | Push registrations from other hubs, in hublist mode |
| `https://HOST/` | The sublevels app (arigl-web), with TX.WTF sign-in |
| `https://HOST/app` | TX.WTF's own pages: sign-up, sign-in, admin |
| `https://HOST/hublist.xml.bz2` | The hub list, in hublist mode |
| `wss://HOST/relay-ws` | The relay's WebSocket for the browser app, and the call links (§7d) |
| `grpcs://HOST:7700` | The relay's gRPC state plane over TLS, for native clients (§7e), when it's published |
| `https://HOST/media/` | The media relay: other sites' pictures and videos for the browser app, for signed-in users (§7b) |

Behind Apache, on loopback only: the relay (7700-7702; 7700 is public instead when §7e publishes
grpcs://), the hub's HTTP API (8411), TX.WTF (8086) and PostgreSQL (5432).

## 1. The host

- **A VM with a public address.** Ubuntu 24.04 works; 2 vCPU and 2 GB is enough to start. Inbound
  411, 4111, 2501, 80 and 443 must reach it, and 412 over **both TCP and UDP** for the DC proxy
  (§7a), and 7700 over TCP to publish the relay as grpcs:// (§7e). Check each from outside with a
  throwaway listener
  before installing anything: a closed port can time out instead of refusing, so silence proves
  nothing.
- **A name**, as an A record, for example `thistledown.sublevels.net → 38.57.161.74`. TX.WTF needs a
  name with no port: nicotina's sign-in names its credential `txwtf.<host>`, which can't hold a `:`.
- **Packages:** `apache2`, `certbot`, `python3-certbot-apache`, `git`, `python3-venv`, `bzip2`.
- **A service user:** `useradd --system --home-dir /var/lib/sublevels --shell /usr/sbin/nologin sublevels`.
- **The cvcpkg CLI** in its own venv: `python3 -m venv /opt/cvcpkg-cli && /opt/cvcpkg-cli/bin/pip install "cvcpkg @ git+https://github.com/cy-pca/cvcpkg@master"`.

## 2. The certificate

1. Make an Apache vhost for the name (`ServerName HOST`, a DocumentRoot such as `/var/www/HOST`).
2. `certbot --apache -d HOST --redirect` gives a Let's Encrypt certificate, HTTPS and the renewal
   timer.
3. The hub reads its own copy. Add a certbot deploy hook that installs `fullchain.pem` and
   `privkey.pem` into `/var/lib/sublevels/<hub>/tls/`, owned by `sublevels`, and run it once by hand
   ([DEPLOY.md §4](DEPLOY.md)). The hub reloads the copy when it changes; nothing restarts.

The keyprint (`SHA256/…`, shown at the hub API's `/stats`) changes at every renewal.

## 3. Install

```sh
/opt/cvcpkg-cli/bin/cvcpkg install sublevels==X txwtf-full==Y txwtf-cp312==Z \
    libcvc==4.0.21+cvc.2 arisrvx==4.0.21+cvc.1 pycvc-cp312==4.0.21+cvc.1 \
    --prefix /opt/sublevels --config release --link shared --no-fallback-to-source
```

- **TX.WTF and its web app.** `txwtf-full` is the backend (`txwtf-cp312`) and its web app
  (`txwtf-spa`), from cy-pca/txwtf-spa. The hub points TX.WTF at the web app
  (`TXWTF_WEB_DIR=<prefix>/share/txwtf-spa/web`) unless the unit sets it.
- **Pin libcvc, arisrvx and pycvc together.** `sublevels` asks for `arisrvx >=4.0.21` with no libcvc
  version, and an unpinned resolve can pick `libcvc-cuda`. Use the three pins `server/ci/install.sh`
  uses, which are the ones TX.WTF's backend (`txwtf-cp312`, Z) pins, and cvcpkg 2.5.18 or later,
  which keeps exact pins.
- **Never install into a running prefix.** cvcpkg replaces shared libraries in place, and the
  running hub crashes (it segfaulted in libgrpc on thistledown). Stop the unit first.
- **After every upgrade, delete the package's `__pycache__`** (`find /opt/sublevels/lib/python3.12/site-packages/sublevels -name __pycache__ -prune -exec rm -rf {} +`).
  cvcpkg gives every installed file the same timestamp. A `.pyc` that root wrote under an older
  version then still matches any same-size source, so Python runs the old code. thistledown
  reported 0.2.1 after the 0.2.2 upgrade this way.
- **Install as root with umask 022.** A restrictive umask (077) left the prefix unreadable to the
  `sublevels` user, and the unit failed with 203/EXEC.

## 4. The database: one PostgreSQL for the hub and TX.WTF

One server per deployment, with schema `sublevels` for the hub and schema `txwtf` for TX.WTF (D17,
[DATABASE.md](DATABASE.md)).

1. **The server:** `cvcpkg install postgresql-server postgresql-client` into its own prefix, for
   example `/opt/postgresql-18.4`. On Ubuntu 24.04 you need postgresql-server **18.4+cvc.4 or later**
   (cvc.3 and older link Ubuntu 22.04's ICU 70 and won't start).
2. **Credentials:** generate a password each for the superuser and the `sublevels` and `txwtf`
   roles. Keep them in root-only env files (mode 0600), for example `/etc/hubs-db/sublevels.env`
   holding `SUBLEVELS_DB_URL=postgresql://sublevels:…@127.0.0.1:5432/hubs` and
   `SUBLEVELS_DB_SCHEMA=sublevels`. Never put them on a command line or in a repository.
3. **A unit** running `postgres` as a `postgres` system user, on `127.0.0.1` only, sized for the VM,
   with statement logging off (so `ALTER ROLE … PASSWORD` never reaches a log).
4. **initdb, then the database:**
   - `initdb` with scram-sha-256 and the builtin C.UTF-8 locale (this build has no ICU);
   - database `hubs` owned by `sublevels`;
   - schemas `sublevels` and `txwtf`, each owned by its role;
   - `ALTER ROLE … IN DATABASE hubs SET search_path` to its own schema;
   - `REVOKE ALL` from `PUBLIC` on `public` and on the database.

   Send the SQL to `psql` on stdin, never as arguments. TX.WTF doesn't read `TXWTF_DB_SCHEMA`, so the
   `txwtf` role's search_path is what puts its tables in `txwtf`.

The hub's Alembic migrations run when it starts, and the hub imports any pre-D17 data files from
its data directory once.

## 5. TX.WTF, embedded

TX.WTF runs inside the hub's process (`--txwtf embedded --txwtf-listen 127.0.0.1:8086`) and is
the account root: sign-in, accounts and roles (IDENTITY.md).

1. **Its secrets**, in a root-only env file read by the unit, for example `/etc/sublevels/<hub>-txwtf.env`:
   - `TXWTF_ENV=production`;
   - `TXWTF_API_DB_URL` and `TXWTF_DB_URL`: the `txwtf` role's URL with `postgresql+asyncpg://`. The
     embedded app reads the first and the `txwtf` CLI the second; since #64 the hub copies one to
     the other;
   - `TXWTF_API_JWT_SECRET` and `TXWTF_JWT_SECRET`: one random secret;
   - `TXWTF_LOCAL_DOMAIN=HOST`. The hub names its TX.WTF by this host in what it says to users
     (the bot's lines, the admin console), and without it by `SUBLEVELS_PUBLIC_ADDRESS`'s host;
   - `TXWTF_FEDERATION_ENABLED=1` for a hub whose TX.WTF joins a federation ring (5c); leave it
     unset otherwise;
   - `TXWTF_STORAGE_PATH` under the hub's state directory (the unit's file system is read-only
     elsewhere).
2. **Its schema**, once, as the service user, from a directory under its state directory:
   - `txwtf init-db --skip-root-user` creates the tables, TX.WTF's system user and its `user` and
     `root` (admin) groups, **and no accounts**;
   - then, with `share/txwtf/alembic.ini`: `alembic stamp head`, then `alembic upgrade head`.
3. **The unit:** a drop-in for `sublevels@<hub>` that adds `EnvironmentFile=` for this file and the
   database file, `WorkingDirectory=` the TX.WTF directory, and `Requires=`/`After=` the PostgreSQL
   unit.

Restart the hub twice and check that TX.WTF's rows are still there. Its default database URL is
in-memory SQLite, so a missing `TXWTF_API_DB_URL` loses every account at restart.

### 5b. Its name, description and logos are the hub's (Joe, 2026-12-05)

For a sublevels hub, the embedded TX.WTF and the NMDC hub are one service, so they always show the
same name, description and logos. The hub is the source of truth and sets TX.WTF to match:

TX.WTF's web app (`/app`) now comes from the `txwtf-spa` package, which `txwtf-full` installs into
the prefix. The hub sets `TXWTF_WEB_DIR=<prefix>/share/txwtf-spa/web`; to serve another copy, set
`TXWTF_WEB_DIR` in the unit's TX.WTF env file.

| TX.WTF setting | From the hub (P9 §2, `HubConfig`) |
|---|---|
| `site_title` | the hub's name (`name`, `SUBLEVELS_HUB_NAME`), the name alone with no ` - topic` |
| `site_description` | the hub's description as lists get it: `description`, or the topic when that is empty |
| `site_logo` | `hub_logo_url` (`$SetLogo`) |
| `site_logo_small` | `hub_icon_url` (`$SetIcon`) |

- **When:** once TX.WTF's app is up at start, and again whenever any source changes at run time:
  `!topic`, a hub setting changed from the admin console or `sublevels client`, or a bot or hub
  rename. Every 5 minutes the hub also reads the four settings back and puts them right if they
  differ, logging `txwtf: site_title was "…", set to the hub's` once per change. So an edit made in
  TX.WTF's own admin page is undone, and the hub's settings are where to change these.
- **Logos:** TX.WTF prefers an uploaded logo file (`site_logo_file_id`, `site_logo_small_file_id`)
  over the URL. An empty `hub_logo_url` or `hub_icon_url` clears the matching TX.WTF setting, so
  TX.WTF falls back to its own default image. A hub that wants its logo everywhere sets both URLs.
- **A logo on another site is copied to the hub's own origin (0.3.15).**
  - **Why:** the browser page may reach only the hub's origin (its `app.policy`, §8), so
    nicotina's sign-in can't show a logo kept elsewhere, such as one on the hub's WordPress site.
    The media relay (§7b) can't help there: it serves signed-in users only, and the sign-in form
    has none.
  - **What:** when `hub_logo_url` or `hub_icon_url` is an http(s) URL on another host than the
    hub's site (`TXWTF_LOCAL_DOMAIN`, else `SUBLEVELS_PUBLIC_ADDRESS`'s host, §5), the hub fetches
    it once, and again when the URL changes. It stores the copy as TX.WTF's uploaded logo file.
    `/social/site-info` then gives it as `logo_file_url` (`logo_small_file_url`), an `/uploads/...`
    path on the hub's origin that TX.WTF serves without a sign-in. `site_logo` and
    `site_logo_small` stay the URLs.
  - **The fetch:**
    - It follows the media relay's rules for where it may connect: `media_relay_ports`,
      `media_relay_redirects` and `media_relay_deny`, and never a private address or the hub's own.
    - It sends no credential, and it runs even with `SUBLEVELS_MEDIA_RELAY=off`.
    - It takes at most 1 MiB, and only a PNG, JPEG, GIF, WebP or ICO picture. The type is judged
      by the file's first bytes, not by the server's `Content-Type`.
  - **The copy** is a public file of TX.WTF's system user with purpose `sublevels-site-logo`, and
    the setting and the URL in its metadata. It is kept out of TX.WTF's search and media grid. A
    copy found at start is used again, not fetched again. A replaced one is soft-deleted, as
    TX.WTF deletes files.
  - **A new image at the same URL is not fetched again:** the hub copies a URL once. To pick it up:
    - change the URL, for example by adding `?v=2`;
    - or delete the hub's copy in TX.WTF. It is the file with purpose `sublevels-site-logo`, and
      its id is site-info's `logo_file_id` (`logo_small_file_id` for the icon). The next 5-minute
      pass fetches the image again.
  - **When the fetch fails,** the last good copy stays. With none, TX.WTF shows the URL. The hub
    logs `txwtf: could not copy the hub's logo from <host>: …` once, and the next 5-minute pass
    tries again.
  - **This inverts the earlier rule for such URLs.** Up to 0.3.14, a URL cleared the uploaded file
    so that the URL showed. Now, for a URL on another site, the file is the hub's copy of it. A
    logo on the hub's own host, a relative one, or none still clears the file setting, so the URL
    or TX.WTF's default shows. Either way, a file set from TX.WTF's admin page gives way to the
    hub's at the next pass.
  - **It needs TX.WTF 0.7.3 or later** (txwtf-cp312 0.7.3, which the recipe asks for). TX.WTF
    0.7.2's `/social/site-info` gives no `*_file_url` at all (fixed by cy-pca/txwtf#87). With 0.7.2,
    the copy is made and served, but nicotina's sign-in still finds no logo.
- **How:** in process, through TX.WTF's own settings functions (`txwtf.core.set_site_title`,
  `set_site_description`, `set_site_logo`, `set_site_logo_small`, and the two `*_file_id`
  setters), run as TX.WTF's system principal (a session from `txwtf.core.db.get_session(engine,
  user_id=SYSTEM_USER_ID)`, as `txwtf group` does; `cli_context` only sets up profiling) on
  TX.WTF's database. TX.WTF gets no sublevels code and no new API (ID-D3: TX.WTF stays unaware of
  the hub).
- **Embedded only.** A TX.WTF elsewhere (5a) is not the hub's to change. Its operator sets these
  there, and the hub logs once at start if its title differs from the hub's name.
- **Failures** (TX.WTF not installed, its database down) are logged and retried on the next
  5-minute pass. They never stop the hub.
- **Tests:** an embedded TX.WTF on SQLite.
  - After start, TX.WTF's `GET /site/title`, `/site/description`, `/site/logo` and
    `/site/logo/small` give the hub's values.
  - With no `description`, `!topic` changes `/site/description`.
  - Changing the logo setting moves `/site/logo`.
  - A logo on another site, fetched from a stand-in site through the relay's checks:
    - it is copied once, served from `/uploads/` signed out, and found again after a restart;
    - the last copy is kept when a later fetch fails, and the next pass retries;
    - a file over 1 MiB, or one that isn't a picture, is not copied;
    - a logo on the hub's own host, or a relative one, needs no copy;
    - a file set through TX.WTF's admin API gives way to the hub's.
  - A title set through TX.WTF's admin API is put back by the next pass (the pass can be run on
    demand in tests).

### 5c. Joining a federation ring (D19)

A hub's embedded TX.WTF can be a member of a TX.WTF federation ring, such as ring 0 with tx.wtf and
social.sublevels.net (cy-pca/txwtf-fleet `fleet.yaml`, cy-pca/provisioning TXWTF-FLEET.md §5). It
is set up like any member, with TX.WTF's own admin API. Nothing in it is sublevels-specific.

1. **Discovery:** Apache must pass `/.well-known/` to TX.WTF, except `acme-challenge` (§8). Peers
   read `/.well-known/txwtf`, and federated sign-in reads `/.well-known/openid-configuration` and
   its keys. `/federation/*`, `/oauth/*` and `/auth/*` already reach TX.WTF through §8's catch-all.
2. **Enable:** set `TXWTF_FEDERATION_ENABLED=1` (§5) and restart. Then, as TX.WTF's admin:
   - `PUT /admin/federation/settings` with the local domain, `enabled: true` and an `allowlist`
     peering policy;
   - `PUT /admin/federation/auth/settings` with `enabled: true`, `provisioning: auto` and
     `subject_format: federated`. Do this **before** registering any OIDC client, the hub's own
     (ID-D8) included.
3. **Peer** with every ring member, in both directions, and add each one as a federated-auth
   provider. Use txwtf-fleet's `configure-federation.sh` once it can reach a member over HTTP that
   isn't on the fleet's LXD hosts (in progress). Record the hub in `fleet.yaml`'s ring and in
   TXWTF-FLEET.md.
4. **Check:**
   - `/.well-known/txwtf` answers from outside;
   - `GET /auth/federated/providers` lists the ring;
   - a peer lists the hub as an active peer.

Posts between members, federated sign-in in nicotina and the app, and federated NMDC login are
D19's later steps. Joining the ring alone gives none of them.

### 5a. A TX.WTF elsewhere

A hub can use a TX.WTF that runs on its own (`--txwtf https://tx.example`) rather than embedded. It
needs only that base URL: the hub calls TX.WTF's ordinary HTTP API (`POST /user/login`, `GET
/user/`, `POST /user/logout`, webfinger), just as it does with an embedded one over loopback. TX.WTF
trusts `X-Forwarded-For` only from loopback and private addresses, so across the internet its
login limit counts the hub's address.

## 6. The first admin

**Register the operator's account first, before the site is announced.** TX.WTF makes the first
account that signs up (user id 1, after its system user, id 0) its super-admin: `is_admin`, and a
member of the `root` group. Registration is open by default, so whoever signs up first on a new site
owns it.

1. Open `https://HOST/app` and sign up.
2. Check: `select id, username, is_admin from txwtf."user"` shows id 1 with `is_admin` true, and
   `txwtf.groupassociation` has it in `root`.
3. That account is the hub's `admin` when it signs in. The relay's authenticate hook (#62) asks
   TX.WTF's `/user/` and gives site admins `admin` and `op`.
   - Other groups map with `SUBLEVELS_TXWTF_ROLES=group=role,…`.
   - More TX.WTF admins come from the first admin's TX.WTF admin pages, or `txwtf group add-user root <name>`.
4. **NMDC clients** (P2 §4, ID-D3, #112) log in with the account's **own TX.WTF password**.
   - Every TX.WTF username is a registered nick, and the hub asks for its password over TLS
     (`nmdcs://`) only.
   - The hub logs in to TX.WTF as the user: `POST /user/login` over loopback, with the client's
     address in `X-Forwarded-For`, so TX.WTF's per-address limit counts the user. It keeps the
     session token in memory, for that connection only.
   - Roles come from `GET /user/`: a site admin is `admin`, and groups map through
     `SUBLEVELS_TXWTF_ROLES`.
   - The session lasts `SUBLEVELS_TXWTF_SESSION_SECONDS` (default 12 hours). It's checked every
     5 minutes, so a session revoked in TX.WTF, or a disabled account, disconnects within that. A
     user is disconnected when the session ends.
   - An account with email two-factor sign-in can't log in from a DC client; the bot says so.
   - **A DC client may save the password** in its favourites, and it's the account's TX.WTF
     password. Users who'd rather not can sign in with the sublevels app instead.
   - While TX.WTF is on, the hub's own accounts (`sublevels accounts`) are **inactive**. The hub
     names them in a warning at start, and `sublevels accounts list` marks them. A hub with
     `--no-txwtf` uses its own accounts: `sublevels accounts add NICK --role admin --generate`
     prints a password once, and `!reg`, `!unreg`, `!setrole` and `+passwd` manage them.
5. **Optional:** TX.WTF's invite-only mode closes sign-up to people with an invite.
6. **Optional: NMDC guests' private messages in TX.WTF** (DM3b, docs/CLIENT_DMS.md §2). The hub
   signs each NMDC guest in as a TX.WTF guest of its own for that session, through a service
   account that holds TX.WTF's `GuestLoginAsHub`.
   - Create an account for the hub. Give it `GuestLoginAsHub`: a site admin holds every
     permission, or use a group that grants just that one.
   - In the hub's environment, set `SUBLEVELS_TXWTF_HUB_ACCOUNT=<its username>` and
     `SUBLEVELS_TXWTF_HUB_PASSWORD_FILE=<a file only the hub can read>`, with the password as
     its first line (`SUBLEVELS_TXWTF_HUB_PASSWORD` works too, but a file keeps it out of the
     process environment). The password is never logged, nor in the repository.
   - The hub logs "NMDC guests are TX.WTF guests of their own for each session" at start, and a
     warning if the account can't log in. Without it, guests' private messages stay NMDC's.
   - §7c has these settings, the cap on guest sessions (`SUBLEVELS_TXWTF_GUESTS_MAX`), and why
     the password goes over `https://` or to loopback only.

## 7. The hub's settings and unit

Follow [DEPLOY.md](DEPLOY.md) §2, §3 and §5: `sublevels unit` writes the template, and
`/etc/sublevels/<hub>.env` holds the settings. For a public hub with everything above:

- in `SUBLEVELS_SERVE_ARGS`:
  - the relay on loopback (`--state-listen 127.0.0.1:7700`, `--media-listen 127.0.0.1:7701`,
    `--ws-listen 127.0.0.1:7702`), with `--room <hub>`;
  - `--nmdc 0.0.0.0:411 --nmdcs 0.0.0.0:4111 --http 127.0.0.1:8411`;
  - `--txwtf embedded --txwtf-listen 127.0.0.1:8086`;
  - `--hublist-mode` to be a hub list too;
- `SUBLEVELS_DETECT_TLS=1`, so 411 takes TLS as well;
- the hub's identity:
  - `SUBLEVELS_HUB_NAME`, `SUBLEVELS_HUB_DESCRIPTION`;
  - `SUBLEVELS_HUB_OWNER` (a contact address: it's the list entry's Email);
  - `SUBLEVELS_HUB_COUNTRY` (when there's no GeoIP database);
- the GeoIP database, `--geoip-db FILE` (`SUBLEVELS_GEOIP_DB`): a GeoLite2 City file from your
  own MaxMind account (ROADMAP D11). The embedded TX.WTF uses the same file
  (`GEOIP_DATABASE_PATH`, unless that's set) for its users' country rules on calls. It places
  an app user by the address Apache adds to `X-Forwarded-For` (§8). Without a database, TX.WTF
  takes every caller's country for unknown (`ZZ`);
- the addresses: `SUBLEVELS_PUBLIC_ADDRESS=HOST:411`, `SUBLEVELS_NMDCS_ADDRESS=nmdcs://HOST:411`;
- the hub's texts: `SUBLEVELS_MOTD_FILE`, `SUBLEVELS_RULES_FILE`;
- passwords (P2 §4): a TX.WTF account's password is taken over TLS only, always; on plain NMDC
  the hub sends the client to `SUBLEVELS_NMDCS_ADDRESS` (`$ForceMove`), so set it. The hub's own
  accounts (TX.WTF off) log in over plain NMDC too by default, and the bot then tells the user to
  connect over `nmdcs://`. For those accounts only, `SUBLEVELS_PASSWORD_REQUIRES_TLS=1` takes
  passwords over TLS only, and `SUBLEVELS_PLAIN_PASSWORD_WARNING` replaces the warning (`{nick}`
  and `{nmdcs}` are filled in; empty sends none). An admin can change both while the hub runs, in
  the console or with `sublevels client set password_requires_tls true`, and the change outlives a
  restart;
- `SUBLEVELS_HUBLISTS`, the push targets (§9), and `SUBLEVELS_HUBLIST_NAME`, `SUBLEVELS_HUBLIST_URL`
  for its own list;
- `SUBLEVELS_PUBLIC_LISTS`, the public lists the hub fetches and serves to clients (§9);
- the relay's public URLs for clients that find the hub by its NMDC address (§8's
  `/.well-known/sublevels`): §7e. Unset, it lists `wss://HOST/relay-ws`, and grpcs:// as well
  once the relay serves TLS on a public port;
- `SUBLEVELS_ADMIN_TOKEN_FILE`.

`systemctl enable --now sublevels@<hub>`. The data directory is `/var/lib/sublevels/<hub>`.

### 7a. The DC proxy (D20, P5 §6)

The hub runs a DC proxy for every signed-in account that uses the files view. It is listed to
NMDC users as an active user, downloads from them into the account's TX.WTF storage, and searches
for them. Guests never get one.

| Setting | Default | What |
|---|---|---|
| `SUBLEVELS_DC_PROXY` | `on` | the operator's switch; off drops every proxy (also in the admin console) |
| `SUBLEVELS_DC_PROXY_LISTEN` | `0.0.0.0:412` | one listener for every proxy: TCP, plain and TLS by the first byte, **and UDP on the same port number** for search results; `off` for none. `[::]:412` takes IPv4 and IPv6 (one dual-stack TCP socket, a UDP socket per family) |
| `SUBLEVELS_DC_PROXY_ADDRESS` | the host of `SUBLEVELS_PUBLIC_ADDRESS`, resolved for each family the listener takes, with the listener's port | the `ip:port` NMDC users connect and send results to; an IPv4 and an IPv6 one comma-separated (`203.0.113.5:412,[2001:db8::5]:412`), and users on IPv6 get the IPv6 one (in `$ConnectToMe` and in a proxy's searches). An address with no port (`203.0.113.5`, a bare `2001:db8::5`) takes the listener's |
| `SUBLEVELS_P2P_TLS` | `require` | TLS both ways between peers; `prefer` also takes plain |
| `SUBLEVELS_DC_PROXY_CHECK_ADDRESS` | `on` | a connection or a UDP result must come from its nick's hub address |
| `SUBLEVELS_DC_PROXY_SLOTS` | `3` | upload slots shown in each proxy's `$MyINFO` |
| `SUBLEVELS_DC_PROXY_DOWNLOADS` | `3` | files each account downloads at once (more wait in its queue) |
| `SUBLEVELS_DC_PROXY_CONNECTS` | `10` | connection requests each account sends a minute (more wait) |
| `SUBLEVELS_DC_PROXY_RATE` | `0` | bytes a second each account downloads; `0` is no cap |
| `SUBLEVELS_DC_PROXY_HASH_THREADS` | `0` | threads in each of the three hashing pools: resume checks, stored files' TTH checks, and share builds (FU4a); `0` is half the CPUs, 2 to 8. So the hub hashes on up to three times this many threads in all (24 at most with `0`) |
| `SUBLEVELS_DC_PROXY_PARTIALS_MAX` | `68719476736` (64 GiB) | bytes every account's unfinished downloads may hold on the hub's disk together (FILES §2.5); a download that would pass it waits; `0` is no cap |
| `SUBLEVELS_DC_PROXY_LIST_ENTRIES` | `300000` | entries (files and folders) every account's browsed file lists may hold in memory together (FU3a, about 200 bytes each, so about 60 MB); past it the least recently used list goes; one list larger than it can't be browsed on this hub. Read at start. Each fetch under way takes up to 64 MiB of list, plus its parse (up to this many entries), on top of the lists kept: one fetch at a time an account |

- **Ports.** Port 412 needs the same privilege as 411. Open it for **TCP and UDP**: without UDP
  the proxy's searches find only what comes back through the hub.
- **Settable while the hub runs** (the admin console, `sublevels.set`): `dc_proxy`,
  `dc_proxy_slots`, `dc_proxy_downloads`, `dc_proxy_rate`.
- **Its certificate** is the hub's NMDCS one (`SUBLEVELS_TLS_CERT`), else one it makes once in
  `<data dir>/dc`. Partial downloads go to `<data dir>/dc/partial` until checked by TTH and
  stored in TX.WTF.
- **Downloads into storage** need the embedded TX.WTF (§5) and a TX.WTF account. They count
  against the account's TX.WTF storage limit and TX.WTF's file size limit.
- **A proxy lives** while its client calls the hub, and goes 90 s after the last call, its
  downloads with it.
- **Sharing** (F2) is opt-in per account: only files under the share roots the user picks (TX.WTF
  tags, until TX.WTF has folders) are listed, and only the account's own, server-readable,
  undeleted files. Each is checked again in TX.WTF before every transfer. TTHs are cached in the
  hub's database (`share_files`), so each file is hashed once per content.
- **Storage backends.** TX.WTF's filesystem backend is read in place at offsets. Any other
  backend is read whole for each file, so a shared file there is limited to **64 MiB** (larger
  ones are answered "File Not Available" and logged) until TX.WTF streams (cy-pca/txwtf#44).

### 7b. The media relay (libcvc SH18b §8)

The browser app can't read another site's picture or video unless that site sends CORS headers,
and most don't. The hub fetches them for it instead, on its own origin, for signed-in TX.WTF users
only: `POST /media/ticket` with `{"url": ...}` and the user's TX.WTF session as its bearer gives a
ticket good for one link, one account and ten minutes, and `GET /media/fetch/<ticket>` (no header,
so a `<video>` can load it) streams the file back, with `Range` passed through so a video can
seek. It is not an open proxy (server/src/sublevels/media.py has the whole list):

| Setting | Default | What |
|---|---|---|
| `SUBLEVELS_MEDIA_RELAY` | `on` | the operator's switch; off, both routes answer 404 |
| `SUBLEVELS_MEDIA_RELAY_TICKET_SECONDS` | `600` | how long a ticket is good for |
| `SUBLEVELS_MEDIA_RELAY_TICKETS` | `10` | tickets each account gets a minute |
| `SUBLEVELS_MEDIA_RELAY_CONCURRENT` | `2` | fetches each account has at once |
| `SUBLEVELS_MEDIA_RELAY_HOURLY_BYTES` | `1073741824` (1 GiB) | bytes each account fetches an hour |
| `SUBLEVELS_MEDIA_RELAY_IMAGE_MAX` | `16777216` (16 MiB) | the largest picture |
| `SUBLEVELS_MEDIA_RELAY_VIDEO_MAX` | `268435456` (256 MiB) | the largest video |
| `SUBLEVELS_MEDIA_RELAY_TYPES` | `png,jpeg,gif,webp,mp4,webm` | what it passes, told from the bytes, not the site's `Content-Type` |
| `SUBLEVELS_MEDIA_RELAY_PORTS` | `80,443` | the ports it connects to |
| `SUBLEVELS_MEDIA_RELAY_REDIRECTS` | `3` | redirects it follows, each checked as the link was |
| `SUBLEVELS_MEDIA_RELAY_DENY` | none | networks (CIDR) it refuses, besides those it always refuses |

- **Settable while the hub runs**, every one: the admin console, `PUT /admin/settings` with
  `media_relay`, `media_relay_ticket_seconds`, `media_relay_tickets`, `media_relay_concurrent`,
  `media_relay_hourly_bytes`, `media_relay_image_max`, `media_relay_video_max`,
  `media_relay_types`, `media_relay_ports`, `media_relay_redirects` and `media_relay_deny`. A
  change applies to the next request.
- **Signed-in TX.WTF users only.** A guest gets 401. The hub's own accounts (no TX.WTF) get no
  tickets: without a TX.WTF the routes answer 404.
- **Always refused**, after the name is resolved and again at each redirect: loopback, private
  (RFC 1918, fc00::/7), link-local, multicast, reserved and shared (100.64/10) addresses, IPv6
  forms that carry an IPv4 address, and the hub's own: the addresses of `SUBLEVELS_PUBLIC_ADDRESS`,
  `SUBLEVELS_DC_PROXY_ADDRESS`, `SUBLEVELS_NMDCS_ADDRESS` and the host's name, looked up every
  5 minutes. A host with other public addresses lists them in `SUBLEVELS_MEDIA_RELAY_DENY`. The
  connection goes to the address that was checked, so a name that changes its answer gains nothing.
- **Over a limit:** 429 with `Retry-After`. Too large: 413 when the site says its size, else the
  transfer is cut off there and ends with an error. Not a picture or video: 415.
- **Tickets** are signed with a key the hub makes at start and keeps nowhere. After a restart an
  old ticket answers 410, and the page asks for a new one.
- **The log** (`sublevels.media`) has a line per fetch: the account, the host, the bytes and the
  outcome, and the path only as a hash. Apache's access log has the ticket, which holds the link
  in base64; leave `/media/fetch/` out of it if that matters
  (`SetEnvIf Request_URI "^/media/fetch/" nolog` and `env=!nolog` on the `CustomLog`).
- **A site that stalls** before its first bytes holds that fetch's slot for up to 30 seconds,
  even when the page has gone: nothing has been sent yet, so nothing hears it go.
- **The page uses it** through the `media-relay` line `client/web/build.sh` writes into
  `app.policy`: `media-relay https://HOST/media/ txwtf.HOST`, the page's origin's `/media/` with
  its TX.WTF sign-in (`--media-relay URL` names another, `none` writes none). arigl-web reads the
  line from 4.0.16 on (SH18b-3, the relay's client). An older one refuses a policy line it doesn't
  know and the page doesn't start, so with one build.sh writes no line and warns; the page then
  shows no picture or video from a site without CORS.

### 7c. NMDC guests in TX.WTF (DM3b, docs/CLIENT_DMS.md §2)

With a service account (§6 step 6), each NMDC guest is a TX.WTF guest of its own for its session.
These are read at start only.

| Setting | Default | What |
|---|---|---|
| `SUBLEVELS_TXWTF_HUB_ACCOUNT` | none (guests stay NMDC's) | the service account's username; it holds TX.WTF's `GuestLoginAsHub` |
| `SUBLEVELS_TXWTF_HUB_PASSWORD_FILE` | none | a file only the hub can read, the password its first line (or `SUBLEVELS_TXWTF_HUB_PASSWORD`). It's sent over `https://`, or plain `http://` to loopback only (an embedded TX.WTF): to another `http://` TX.WTF the account doesn't log in, and the hub says so once |
| `SUBLEVELS_TXWTF_GUESTS_MAX` | `200` | TX.WTF guest sessions at once. Each is a TX.WTF session, an event socket and its looks, on TX.WTF's per-address budgets. Past it a new guest stays NMDC's (logged once each time it's first reached), and a freed slot goes to the next guest who logs in |

### 7d. Calls (D21 C4, docs/CALLS.md)

The hub's relay is the embedded TX.WTF's call relay. TX.WTF rings and mints each member's call
token; the relay admits a link that brings one into the call's room (`call-<id>`). It's on by
default and needs nothing more than §5 and §8 already give:

- **The URL.** The call links go to `wss://HOST/relay-ws`, the route §8 gives the browser app, so
  no new Apache route is needed. bin/sublevels takes it from `TXWTF_LOCAL_DOMAIN` (§5). Give
  `--calls-url URL` (`SUBLEVELS_CALLS_URL`) when the relay is reached another way. It's also the
  tokens' audience, and the hub sets TX.WTF's `calls.relay_url` to it at start.
- **The issuer.** The tokens' issuer is TX.WTF's, `https://` and its local domain, so set
  `TXWTF_LOCAL_DOMAIN`, or give `--calls-issuer URL`. If TX.WTF's differs (its
  `federation.local_domain` setting wins over the variable), the hub turns calls off and logs
  `calls: off: TX.WTF's issuer is ...` with the flag to give.
- **The keys.** The hub writes TX.WTF's call key set to `<data-dir>/call-keys.json` at start and
  checks it every 30 s, and the relay reads the file again on the hub's SIGHUP. A rotation needs no
  restart. Run it as the hub's user with the hub's TX.WTF environment:
  `txwtf rotate-call-key --grace-hours 48 --prune`. The new key is published at once and signs an
  hour later.
- **Guests.** With `--no-guests` the hub also turns TX.WTF's `calls.allow_anonymous` off at
  start. Otherwise it's TX.WTF's admin's, on by default. Dropping `--no-guests` later doesn't
  turn it back on: set it back in TX.WTF's admin (`/admin/calls/settings`).
- **Off.** `--no-calls` gives the relay no call flags and clears `calls.relay_url`, so TX.WTF's
  calls are off. They're off as well when TX.WTF is elsewhere or off, or with no data directory.
- **The journal says** `calls: on, at wss://HOST/relay-ws`, then the relay's
  `[arisrv] calls: SIGHUP: N key(s) from .../call-keys.json`. `/healthz` gives `"calls": "on"`.

Who may call whom is TX.WTF's: its `/admin/calls/settings` for the site, and each user's
`/calls/policy` (the app's Calls tab).

### 7e. The relay for native clients: grpcs://, wss:// or both

A client that finds the hub by its NMDC address reads `/.well-known/sublevels` (§8), which lists
the relay's public URLs (docs/CLIENT_MULTIHUB.md §3). A browser joins the wss:// one. A native
client (sublevels-client, ari) dials grpcs://. It can't dial wss:// yet (transfix/libcvc#2093),
so without a grpcs:// URL it stays on NMDC.

**To publish grpcs://,** serve the relay's gRPC planes over TLS on a public state port:

- in `SUBLEVELS_SERVE_ARGS`: `--relay-tls` and `--state-listen 0.0.0.0:7700`.
  - The relay uses NMDCS's certificate (`--tls-cert`/`--tls-key`, else `SUBLEVELS_TLS_CERT` and
    `SUBLEVELS_TLS_KEY`), the copy §2's hook installs. It's the site's own, so clients verify it
    against their CA roots and the host name.
  - The media plane stays on loopback (`--media-listen 127.0.0.1:7701`). A document's relay link
    (ari, sublevels-client) carries its media on the state port.
  - The WebSocket plane stays plain on loopback, behind Apache's `/relay-ws`.
  - Once the state plane is TLS, nothing can dial it in the clear. A local client that dialed
    `grpc://127.0.0.1:7700` must dial `grpcs://HOST:7700` instead, the name the certificate
    carries.
- **7700/tcp open from outside**, through the host's firewall and any proxy or port forward in
  front of it (§1).
- **Nothing else:** the hub then lists `grpcs://<TXWTF_LOCAL_DOMAIN>:7700` first, with
  `wss://HOST/relay-ws` after it, and logs `discovery: the relay at grpcs://HOST:7700,
  wss://HOST/relay-ws`. Without TLS, or with the state plane on loopback, the line says why
  grpcs:// is missing.
- **The renewal needs a restart.** arisrv reads `--tls-cert` once, at start, until
  transfix/libcvc#1656 reloads it in place. When certbot renews, NMDCS takes the new copy at once,
  and the relay's gRPC planes keep the old certificate until the hub restarts.
  - thistledown's deploy hook (§2) ends with `systemctl try-restart sublevels@<hub>`. That drops
    connected users at each renewal, about every 60 days.
  - Without that line, restart the hub (an upgrade will do) within the 30 days Let's Encrypt
    leaves before expiry.
  - Check what the relay serves with
    `openssl s_client -connect HOST:7700 -servername HOST </dev/null | openssl x509 -noout -enddate`.

**The settings:**

- **`SUBLEVELS_RELAY_PUBLISH`:** which transports the document lists.
  - `auto` (the default): every TLS one the hub has a URL for, grpcs:// and wss://.
    - The plain ones (grpc://, ws://) carry sign-ins and tokens in the clear. `auto` lists them
      only when `SUBLEVELS_PUBLIC_ADDRESS` is a loopback or private address, a development hub.
    - On a public hub it leaves them out, and the start line names what it left out.
  - `grpcs` or `wss`: only that one.
  - `both`: grpcs:// and wss://.
  - `off`: none, so clients take the hub for a plain NMDC hub.
  - `grpc` and `ws`: the plain ones, named only for a LAN or test hub.
  - Any value but `auto` must have a URL for each transport it names, or the hub stops at start
    with a line saying which is missing.
  - The list is always TLS first, grpcs:// first: the order clients try them. Native clients
    use grpcs://, the default, and browsers use wss://. To send native clients to wss:// once
    libcvc#2093 ships, set `wss`.
- **`SUBLEVELS_RELAY_PUBLIC`:** the URLs themselves, comma-separated, when the hub can't derive
  them. Each one wins for its scheme. For example, give `grpcs://relay.HOST:443` when a proxy or
  NAT puts the state plane on another port. Otherwise:
  - grpcs:// is derived from `--relay-tls` and `--state-listen`, on `TXWTF_LOCAL_DOMAIN` (else
    `SUBLEVELS_PUBLIC_ADDRESS`'s host): the name the certificate must carry;
  - wss:// is the calls' relay URL while calls are on (§7d).

## 8. Apache and the browser app

In the HTTPS vhost, in this order (the first match wins):

```apache
ProxyPreserveHost On
RequestHeader set X-Forwarded-Proto "https"
ProxyPass        /.well-known/acme-challenge !
ProxyPassMatch   "^/$" !
ProxyPass        /index.html !
ProxyPassMatch   "^/(app\.ari|admin\.ari|admin_app\.ari|shell\.ari|apps\.json|sublevels_entry\.json|app\.policy|ariadne\.config\.json|cvc-[a-z0-9-]+\.js|hub\.html|LICENSE|THIRD_PARTY_NOTICES\.md)$" !
ProxyPassMatch   "^/arigl" !
ProxyPass        /components/ !
ProxyPass        /nicotina/ !
ProxyPassMatch   "^/(hublist(-[a-z]{2})?\.xml(\.bz2)?)$" "http://127.0.0.1:8411/$1"
ProxyPass        /media/ http://127.0.0.1:8411/media/
ProxyPassReverse /media/ http://127.0.0.1:8411/media/
ProxyPass        /relay-ws ws://127.0.0.1:7702/ upgrade=websocket
ProxyPassReverse /relay-ws ws://127.0.0.1:7702/
ProxyPass        /hublists http://127.0.0.1:8411/hublists
ProxyPass        /.well-known/sublevels http://127.0.0.1:8411/.well-known/sublevels
ProxyPass        / http://127.0.0.1:8086/ upgrade=websocket
ProxyPassReverse / http://127.0.0.1:8086/
```

- **Modules:** `headers`, `proxy`, `proxy_http` and `proxy_wstunnel`.
- **The rules:**
  - the app's files come from DocumentRoot: every file `client/web/build.sh` writes at OUT's top
    level must be in the list (since 0.3.12 the page is libcvc's shell: `shell.ari`, `apps.json`
    and `sublevels_entry.json` too; a missing one is a 404 from TX.WTF, and the page doesn't start),
    and one pattern covers libcvc's page helpers (`cvc-*.js`);
  - the hub list comes from the hub (never its `/admin`);
  - `/media/` goes to the hub's HTTP API too, the media relay (§7b): only that prefix. Leave it
    out of `mod_deflate` and `mod_cache` if the site turns them on: it streams, and passes `Range`;
  - `/relay-ws` goes to the relay, and passes `Sec-WebSocket-Protocol` through, which carries the
    sign-in token, and a call link's call token (§7d);
  - `/hublists` and `/.well-known/sublevels` go to the hub's HTTP API: public, read-only JSON for
    clients elsewhere (docs/CLIENT_MULTIHUB.md §3, §5.1). The first is the public lists of §9 by
    name; the second says where the hub's relay and TX.WTF are. Both must come before the last
    rule, and `/.well-known/sublevels` before any `/.well-known/` rule sending the rest to TX.WTF.
    Without them a native client takes the hub for a plain NMDC hub, and reads no lists from it;
  - everything else goes to TX.WTF.
- **`ProxyPass` matches whole path segments.** `ProxyPass /arigl !` doesn't cover `/arigl.wasm`, so
  prefixes like that need `ProxyPassMatch`.
- **libcvc's page helpers** are scripts `arigl.js` loads from beside itself. build.sh stages every
  one the arigl-web package has, and the `cvc-[a-z0-9-]+\.js` rule serves them all, a later
  release's too:
  - `cvc-audio-worklet.js`: a conference's mic and speaker (cyprty's conference features, in the
    shell);
  - `cvc-image-worker.js`: pictures decoded off the page's thread (transfix/libcvc#1775).
  - Each must come back as JavaScript. A 404 from TX.WTF makes the page fall back: a 3000x2250
    photo then takes about half a second of the page's thread, and the audio worklet loads from a
    `blob:` URL instead. A Content-Security-Policy or Permissions-Policy, if the site ever adds
    one, must still allow same-origin workers and worklets, the mic and the camera.
- **The app** ([client/README.md](../client/README.md)):

  ```sh
  cvcpkg install arigl-web --platform wasm --prefix W   # 4.0.16+: the media relay (§7b); 4.0.17+: NMDC users' DMs in Messages
  client/web/build.sh OUT --nicotina NICOTINA/share/nicotina --arigl-web W/share/arigl-web \
      --origin https://HOST --base / --room <hub> \
      --shell-doc P/share/libcvc/ariadne/components/shell.ari  # libcvc's shell, the page's document
  ```

  Serve OUT as the DocumentRoot. The page needs a browser with JSPI (current Chrome) and no
  cross-origin isolation headers.
- **Which nicotina:** NICOTINA is a checkout of cy-pca/nicotina at the commit CI tests,
  `NICOTINA_REF` in .github/workflows/ci.yml, not nicotina's main. nicotina moves on its own: its main
  can need a newer libcvc than this release pins.

## 9. Hub lists

- **Push targets** in `SUBLEVELS_HUBLISTS`: `hublist.te-home.net`, `hublist.pwiam.com:2501`,
  `reg.dchublist.org:2501`, and the network's own lists, for example `thistledown.sublevels.net`. The
  hub pushes every 15 minutes, and `GET /admin/hublists` shows each result.
- **A push alone doesn't list a new hub on te-home.net.** te-home's pinger never visited thistledown
  after 66 pushes. Add the hub once with its form (`https://www.te-home.net/?do=hublist&action=add`),
  then ask its operators (in `nmdcs://nemesis.te-home.net:411`) to put it in your network and show its
  TLS address. dchublist.biz has the same kind of form. Both have a CAPTCHA, so a person submits them.
- **Lists that need an account:** hublist.pwiam.com and dchublist.org.
- **DCNF's list** takes a GitHub issue ("Submit a Hub"), and also merges te-home and dchublist.org.
- **In hublist mode**, the site's own list lists the hub itself, at `dchub://` and at `nmdcs://` with
  the keyprint.
- **Public lists for clients** (`SUBLEVELS_PUBLIC_LISTS`, `name=url` entries, comma-separated): the
  hub fetches these itself, every 15 minutes at most, and serves them by name to the app (Public
  hubs) and to native clients (`GET /hublists`, §8). A client never names a URL. Each of these
  answered with a list in the expected format when fetched on 2026-12-19:

  ```sh
  SUBLEVELS_PUBLIC_LISTS=te-home=https://www.te-home.net/?do=hublist&get=hublist.xml.bz2,dcnf=https://dcnf.github.io/Hublist/hublist.xml.bz2,dchublist=https://dchublist.org/hublist.xml.bz2,dchublist-ru=https://dchublist.ru/hublist.xml.bz2,pwiam=https://hublist.pwiam.com/hublist.xml.bz2
  ```

  dchublist.org's `www.` host has a self-signed certificate (the bare name doesn't), and
  dchublist.biz's list answered 403. In hublist mode the hub's own list is added by itself.

## 10. Mail for TX.WTF

TX.WTF needs SMTP for verification and password resets. On the cluster this is the Mail-in-a-Box at
mx.xs.atxcf.sx, delegated a subdomain so it serves that name's mail records. The parent zone's own
mail is untouched.

1. On MIAB, add a mailbox `noreply@HOST`, which registers the domain, and set a custom A record for
   `HOST` to the hub's address. MIAB then serves A, MX, SPF, DKIM and DMARC for `HOST`. Check it with
   `dig @ns1.mx.xs.atxcf.sx HOST A/MX` before delegating.
2. In the parent zone, replace `HOST`'s A record with `NS ns1.mx.xs.atxcf.sx.` and `ns2…`. No glue
   is needed: the nameservers are outside the zone.
3. Point TX.WTF's email settings (its admin API, `PUT /email/settings`, as txwtf-fleet's
   `setup-mailbox.sh` does) at MIAB: SMTP 587 with STARTTLS, sender `noreply@HOST`. Then send a test.

## 11. Backups

A daily systemd timer on the host sends a `pg_dump -Fc` of `hubs` (both schemas) and a tar of the
hub's data and settings (without secrets) offsite. thistledown's version is in cy-pca/provisioning
`backups/thistledown/` and `docs/BACKUPS.md`. Restore one dump into a scratch database before
trusting it.

## 12. Checks before telling anyone

- From outside:
  - `$Lock` on 411, plain and TLS;
  - TLS on 4111;
  - the certificate verifies;
  - a real client (EiskaltDC++ from cvcpkg, `eiskaltdcpp-interop`) logs in, chats, sends a PM and
    finds a file by search.
- `https://HOST/`: the app loads its shell and sign-in. `/app` and `/health` answer.
  `/hublist.xml.bz2` lists the hub. `wss://HOST/relay-ws` upgrades (101).
- The media relay is reached and refuses a guest: `POST /media/ticket` with no bearer answers 401
  (from the hub, not TX.WTF's 404), and `GET /media/fetch/x.y` answers 410.
  `https://HOST/app.policy` has the line `media-relay https://HOST/media/ txwtf.HOST`.
- TX.WTF's `/user/` refuses a bogus token (401). That's the call the relay's hook makes.
- Calls (§7d): `https://HOST/calls/config` gives `"enabled": true` and
  `"relay_url": "wss://HOST/relay-ws"`, and `https://HOST/calls/keys` lists the keys in
  `<data-dir>/call-keys.json`.
- The operator's account is admin (§6), and nothing else exists that you didn't create.

## Running commands against a live hub (planned)

Joe, 2026-12-01: "ideally the sublevels client should also support these commands if the user logs in
as an admin, then it can execute these commands on the running server. perhaps the `sublevels`
command can invoke the client using a `client` subcommand then pass further arguments to the
sublevels client instance. Also lean on environment variables to pass the username/password, or a
token from an already logged in session".

- **`sublevels client <command> [args…]`** joins the hub's relay as the signed-in user, through the
  guest link (CLIENT_UI §1) or a credential join. It runs the command through the admin and
  operator room-calls the console already uses (`accounts`, `account_add`, `kick`, `ban`, `set`,
  `save_doc`, …), with the same role checks. Nothing reaches the server another way, and an `op`
  gets only what an op may do.
- **Credentials from the environment,** in this order:
  - `SUBLEVELS_TOKEN`: a session token from an already signed-in session. This is preferred: no
    password in the environment;
  - `SUBLEVELS_USERNAME` and `SUBLEVELS_PASSWORD`: a TX.WTF sign-in when TX.WTF is on, else a hub
    account.
  Neither is ever printed or logged. A password on the command line is not accepted.
- **Commands that open the database directly** (`sublevels db …`, `sublevels accounts …`) need the
  hub's own environment (`/etc/sublevels/<hub>.env`), so that they use its `SUBLEVELS_DB_URL`. They
  refuse to run when it isn't set, instead of quietly using a default SQLite file.
- **An unknown subcommand** is an error, never a second `serve`.

## Upgrades

1. Run the backup.
2. Stop the hub.
3. Install the new version with the pins (§3).
4. Delete the package's `__pycache__`.
5. `sublevels unit > /etc/systemd/system/sublevels@.service`, then `daemon-reload`.
6. Start it, then check that `/healthz` shows the new version.

Migrations run at start.

### What changes on upgrade

- **Next release: which relay URLs `/.well-known/sublevels` lists** (§7e).
  - `SUBLEVELS_RELAY_PUBLISH` is new, and defaults to `auto`. With `--relay-tls` and a public
    `--state-listen`, the hub now lists grpcs:// for native clients without being told.
  - `auto` lists plain grpc:// and ws:// URLs only on a hub at a loopback or private address. A
    public hub that listed a ws:// calls URL, or a plain URL in `SUBLEVELS_RELAY_PUBLIC`, lists it
    only when `SUBLEVELS_RELAY_PUBLISH` names it.
  - `SUBLEVELS_RELAY_PUBLIC` keeps its syntax. Each URL now wins only for its own scheme, so the
    calls' wss:// is listed beside a grpcs:// one given there.
  - `--relay-tls` takes `SUBLEVELS_TLS_CERT` and `SUBLEVELS_TLS_KEY` from the environment file when
    no flags give them.
  - A public hub with neither setting and a wss:// calls URL lists what it listed before.
- **Next release: the page on nicotina 61bb8d4** (`NICOTINA_REF`, cy-pca/nicotina#96). Build it with NICOTINA at that
  commit: nicotina no longer draws "TX.WTF", only the site's name or host, and its sign-in window is "Sign in" in the
  shell's Windows menu, where the app's line for a refused name points. Nothing to set.
- **0.3.18: back up first.** No migrations: the hub's database stays at 0009, and TX.WTF 0.7.5 adds none, so its
  database stays at `dm3c4a`.
- **0.3.18: TX.WTF 0.7.5, and the hub's prefix on libcvc 4.0.21** (#247). Install `txwtf-cp312==0.7.5` with libcvc
  4.0.21+cvc.2, arisrvx and pycvc-cp312 4.0.21+cvc.1 and the new version (§3). txwtf-full and txwtf-spa stay at 0.7.4,
  whose range admits 0.7.5.
  - The recipe asks for txwtf-cp312 0.7.5 or later, and arisrvx and pycvc-cp312 4.0.21 or later. TX.WTF 0.7.5 pins
    those three libcvc builds exactly (cy-pca/txwtf#105).
  - TX.WTF 0.7.5 also gives calls' member brief the caller's username, and sends `blocked_present` on a late join too
    (cy-pca/txwtf#102).
  - libcvc 4.0.21 carries calls' end-to-end encrypted media and call components (CR3, CR4). With it the hub's relay is
    on the libcvc the app and the page have used since 0.3.17. Relay streams stay refused (0.3.16).
  - The hub's code is otherwise unchanged: #260 only moves an import.
- **0.3.18: the page.** Build it with this release's build.sh: its `sublevels_entry.json` now says `"page": "1"`,
  which the app reads to say a browser can't connect to NMDC hubs (#256). arigl-web stays 4.0.21+cvc.1 and nicotina
  stays at 0deb408 (`NICOTINA_REF`). The `--shell-doc` (§8) can come from the hub's own prefix again, which is on
  4.0.21 now.
- **0.3.18: the app and plain NMDC hubs** (CLIENT_MULTIHUB S3, S4: #248, #249, #250, #251, #252, #253, #256).
  - The app speaks NMDC to any hub (`nmdc.ari`, spec P13): the login, a password asked for and never kept, redirects,
    private messages in memory only, and passive search, which Files' Search also sends to each plain hub online.
  - It can't reach one yet: its sockets wait for libcvc's `net-*` release (N5). Until then Connect says "This client
    can't connect to NMDC hubs until its libcvc update." natively, and "A browser can't connect to NMDC hubs." in the
    page, and Copy address leads.
  - Public hubs is a table sorted by users, with each hub's details, Connect, Copy address and Add to favorites. The
    app's views are a bar of buttons.
- **0.3.18: favorites stay on the device** (#255, #259). Older apps saved their favorite hubs with the device's guest
  settings at the hub (`guest:<client id>` in the `meta` table). This app reads that copy once and never writes one.
  The hub keeps the old copies; nothing removes them.
  - In the page, and natively in a shell with the hub's relay, favorites last until the app closes: libcvc 4.0.21
    keeps only the outermost document's `saved:` keys (transfix/libcvc#2030). The app says so.
- **0.3.18: the app sends its hub counts** (#254). Each `sublevels.hello` carries them, and the app sends it again when
  they change, at most once every 10 s, so the tag the hub gives an app user (`H:`, #241) counts that user's hubs.
- **0.3.18: a name refused for want of a sign-in offers Sign in** (#258). In the page and the shell, the line names
  nicotina's window by the site's host instead. Nothing to set.
- **0.3.18: the native launcher, with no sublevels hub or by a hub's site** (#261, #262, #263, #265,
  CLIENT_MULTIHUB §7).
  - `sublevels-client ADDRESS ...` runs the app alone on plain NMDC hubs, with no relay. With no address it opens
    Public hubs, from thistledown's public lists (`https://thistledown.sublevels.net/hublists`).
  - `sublevels-client https://HOST` reads the hub's `/.well-known/sublevels` (§8) and joins its relay and TX.WTF:
    - The relay must be a `grpcs://` URL: native libcvc 4.0.21 can't dial `wss://`. Name one in
      `SUBLEVELS_RELAY_PUBLIC` (§7) with the relay's public port open.
    - With only `wss://`, or no relay or TX.WTF named, the launcher joins the hub as a plain NMDC hub (`nmdcs://`
      pinned to its keyprint, else `dchub://`) and says what needs the relay.
  - Every relay URL, the TX.WTF site and the NMDC addresses the document names must be on the site's own host or a
    subdomain of it, or the launcher refuses the site. So give `SUBLEVELS_PUBLIC_ADDRESS`, `SUBLEVELS_NMDCS_ADDRESS`
    and `SUBLEVELS_RELAY_PUBLIC` the site's host name, not an IP address.
  - The launcher needs curl to read a site. Without `flock` (macOS), each launch stages its documents privately.
- **0.3.17: back up first.** No migrations: the hub's database stays at 0009, and TX.WTF stays at 0.7.4, whose
  database stays at `dm3c4a`. The hub's prefix stays on libcvc 4.0.17.
- **0.3.17: calls** (D21 C4: #236, #243, #244, #245; cy-pca/nicotina#94, #95). Upgrading turns them on (§7d).
  - **The relay is the embedded TX.WTF's call relay.** bin/sublevels gives arisrvx `--call-keys
    <data-dir>/call-keys.json --call-issuer --call-audience wss://HOST/relay-ws`, from `TXWTF_LOCAL_DOMAIN`.
    The call links use §8's existing `/relay-ws` route, so no new Apache route is needed.
    - The hub writes TX.WTF's call keys for the relay and sets TX.WTF's `calls.relay_url`.
    - The journal says `calls: on, at wss://HOST/relay-ws`, and `/healthz` gives `"calls": "on"`.
    - `--no-calls` keeps them off. `--no-guests` also turns TX.WTF's `calls.allow_anonymous` off.
  - **In the app:** Call and Video call sit beside Message, in the Users menu and the picked user's pane.
    - They're offered for a TX.WTF login's NMDC row and a relay row with an account, never an NMDC guest's.
    - The app mounts nicotina's calls component: the incoming-call dialog, and the call window, end-to-end
      encrypted with a safety code to compare.
    - A guest of the app signed in as a TX.WTF guest can call and be called.
  - **On NMDC,** which has no media, nobody takes a call:
    - a TX.WTF login is told of a call by a bot PM with a link to answer it at `https://HOST/app/messages/<id>`,
      then "The call from <name> ended." if nothing answered;
    - an NMDC guest's call is declined at once, and the bot says calls need the app.
  - **Country rules:** TX.WTF's users may refuse calls by the caller's country (their `/calls/policy`).
    - The embedded TX.WTF now places callers by the hub's own `--geoip-db` (`GEOIP_DATABASE_PATH`, unless that's
      set).
    - Without a database, every caller is unknown (`ZZ`) to those rules.
  - Who may call whom is TX.WTF's: `/admin/calls/settings` for the site, and each user's rules in the app's Calls
    tab.
  - Not yet: pausing the room's conference during a call waits for the app to mount one (C5, CALLS.md §7).
- **0.3.17: the app and the page on libcvc 4.0.21** (#243), for the call components.
  - sublevels-client needs ari and arigl 4.0.21 or later.
  - Build the page with arigl-web 4.0.21+cvc.1 and `--shell-doc` from a libcvc 4.0.21 prefix of its own (§8), apart
    from the hub's, which stays on 4.0.17.
  - Use nicotina at 0deb408 (`NICOTINA_REF`), which has the calls component.
- **0.3.17: the app's Hubs tab** (#240, #241, #242, CLIENT_MULTIHUB.md).
  - It lists the relay's hub with the hub counts.
  - Connecting to plain NMDC hubs waits for the client's NMDC adapter (CLIENT_MULTIHUB S3), so Quick connect does
    nothing yet.
  - The hub takes an app's hub counts in `sublevels.hello` for its tag's `H:` (#241). Today's app doesn't send them.
- **0.3.17: two vhost lines for clients elsewhere** (#238, §8). `/hublists` and
  `/.well-known/sublevels` go to the hub's HTTP API: the public lists by name, and where the hub's
  relay and TX.WTF are. Add them, after a backup of the vhost, then `configtest` and a graceful
  reload; the hub needs no restart for them. Set `SUBLEVELS_RELAY_PUBLIC` (§7e) so the discovery
  document names the relay; without it, it names the calls' relay URL when calls are on.
  Without the lines nothing breaks: native clients reach the hub as a plain NMDC hub.
- **0.3.16: back up first.** TX.WTF 0.7.4 migrates its own database at the upgrade: `lc2b` -> `dm3c4a` adds
  `conversation.bridged_at`, null for every existing conversation (cy-pca/txwtf#94). The hub's database stays at
  0009.
- **0.3.16: TX.WTF 0.7.4, and the hub's prefix on libcvc 4.0.17** (#234). Install `txwtf-full==0.7.4`,
  `txwtf-spa==0.7.4` and `txwtf-cp312==0.7.4` with libcvc 4.0.17+cvc.2, arisrvx and pycvc-cp312 4.0.17+cvc.1 and the
  new version (§3), using cvcpkg 2.5.18 or later.
  - The recipe asks for txwtf-full and txwtf-cp312 0.7.4 or later, and arisrvx and pycvc-cp312 4.0.17 or later.
    TX.WTF 0.7.4 pins those three libcvc builds exactly (cy-pca/txwtf#93).
  - TX.WTF 0.7.4 changes three things:
    - a conversation that reaches a Direct Connect hub can't be encrypted (#94); one with a hub guest in it counts;
    - an encrypted conversation takes no plaintext, and guests' conversations stay unencrypted (#96, with
      txwtf-spa's half);
    - a settings restore that takes revisions back is served at the next reconcile (#92), and `--restore-db` replaces
      the database in one transaction or changes nothing (#97).
  - The hub and the page are both on 4.0.17 now. The page's `--shell-doc` (§8) can come from the hub's own prefix.
- **0.3.16: relay byte streams are refused** (#234).
  - libcvc 4.0.17's relay carries byte streams between participants. arisrvx admits every one unless the program
    decides, which would let any two participants, guests included, stream through the hub.
  - The hub refuses each stream with "streams are off on this hub", until FU5 gives it streams of its own
    (CLIENT_FILES FU5).
  - Counted: `refusals{reason=streams_off}`, and for any stream that ends without being refused, `relay_streams` and
    `bytes.relay{mode=stream}`.
  - Nothing to set. A pycvc without the hooks (before 4.0.17) makes the hub log "this host has no stream hooks".
- **0.3.16: the app's guests message as TX.WTF guests** (DM3c item 5: #223, #225, cy-pca/nicotina#89).
  - The app signs a hub guest in as a TX.WTF guest of its own, by its device's key, when it first opens Messages.
  - The relay connection is linked to that guest, which keeps the name it chose. So its private messages are TX.WTF
    conversations, never encrypted (#96).
  - A TX.WTF guest has no Files and no staff functions. Nothing to set on the hub.
- **0.3.16: the Files tab's Browse page and share manager** (FU3b #224; FU4a #229 and FU4b #230; #228, #233).
  - **Browse:** a user's files, opened from search results, the Users row menu, or "Browse my share". It's built on
    0.3.15's hub side (FU3a).
  - **The share manager:** build progress, each root's counts and state, Refresh, the account's own file tags with
    counts, and the uploads under way.
    - The tags are read from the TX.WTF database the hub stores files in (§7a, the embedded TX.WTF). Elsewhere the
      tab says "your tags aren't listed on this hub: type one".
  - **Hashing:** share builds hash on a pool of their own. `SUBLEVELS_DC_PROXY_HASH_THREADS` now sizes three pools,
    not two, so the hub hashes on up to three times that many threads in all (24 at most with `0`; §7a).
  - A file tagged into two roots is hashed once a build (#228).
  - Another sublevels account isn't a download source yet. The hub refuses it in plain words (#233): "downloads from
    another sublevels account need both apps; not yet supported".
- **0.3.15: back up first.** No migrations: the hub's database stays at 0009, and TX.WTF 0.7.3 adds none.
- **0.3.15: TX.WTF 0.7.3** (txwtf-full 0.7.2 with txwtf-cp312 0.7.3). Install `txwtf-full==0.7.2` and
  `txwtf-cp312==0.7.3` with the new version (§3). The recipe now asks for txwtf-cp312 0.7.3 or later.
  - `/social/site-info` gives `logo_file_url` (cy-pca/txwtf#87), so nicotina's sign-in shows the hub's logo copy
    (below).
  - The DM list gives each conversation's own `unread_count` and `last_read_at` (cy-pca/txwtf#88); `+dms` and DM3b's
    counts at login read them.
  - A settings reload that a database reset overtakes no longer brings back the wiped values (cy-pca/txwtf#90).
  - The hub's prefix stays on libcvc 4.0.14+cvc.2, with arisrvx and pycvc-cp312 4.0.14+cvc.1: TX.WTF 0.7.3 pins those
    builds.
- **0.3.15: the app and the page on libcvc 4.0.17** (#218). NMDC users' private messages show in the app's Messages
  (DM2).
  - sublevels-client needs ari and arigl 4.0.17 or later.
  - Build the page with arigl-web 4.0.17+cvc.1 and `--shell-doc` from a libcvc 4.0.17 prefix of its own (§8). Keep that
    prefix apart from the hub's, which stays on 4.0.14.
- **0.3.15: NMDC private messages through TX.WTF** (DM3a, DM3b: #207, #210, #213, #217, #219).
  - **TX.WTF logins:** for a user logged in with a TX.WTF password, private messages with other accounts are their
    TX.WTF conversations, so TX.WTF's blocks and DM settings hold, and a refusal comes back as a bot line.
    - Each login's calls carry its own address (`X-Forwarded-For`), so TX.WTF counts each against its own limit.
      TX.WTF must trust the hub as its proxy; loopback is trusted by default.
    - `+dms` lists what came while the user was away (TX.WTF 0.7.3).
  - **NMDC guests:** with a service account holding `GuestLoginAsHub` (§6 step 6, §7c), each NMDC guest becomes a TX.WTF
    guest of its own for the session. Without the account, guests' private messages stay NMDC's.
    - New: `SUBLEVELS_TXWTF_HUB_ACCOUNT`, `SUBLEVELS_TXWTF_HUB_PASSWORD_FILE` (or `_PASSWORD`) and
      `SUBLEVELS_TXWTF_GUESTS_MAX` (default 200).
    - All three are read at start, from the unit's env file. They aren't in `admin.<h>.settings` and can't be changed
      while the hub runs.
    - To check after the upgrade: the hub logs "NMDC guests are TX.WTF guests of their own for each session", or a
      warning if the account can't log in.
- **0.3.15: searches, and what the published tree shows** (FU2c, #209, #211, #212).
  - A search's results arrive as they come in (`results_since`). With an authenticate hook (TX.WTF, or hub accounts),
    they're pushed to the searching account's own subtree, which only that account reads (`read_scope`). Without one,
    the client polls as before.
  - A relay guest (not signed in) reads the NMDC guest view: the server, the hub list and the hub's subtree, without
    users' TX.WTF ids. On a hub for registered users only (`allow_guests` off) it reads only the hub's name, topic,
    documents, NMDCS address, user count and series.
  - Users' TX.WTF ids move out of the user rows into `users.rows_accounts`, which only signed-in principals read, and
    which is written only where the relay scopes reads (otherwise the ids aren't published). A row's `country` follows
    `country_prefix`, as it does on NMDC.
  - `sublevels.server.txwtf.url` is published as `""` for a loopback TX.WTF, such as an embedded one.
- **0.3.15: browsing a user's files, the hub side** (FU3a, #221).
  - The hub answers `sublevels.files.list` and `files.list_find`, and the queue's `add_folder` downloads a folder.
    The app's Browse page comes later (FU3b), so nothing in the app changes yet.
  - An NMDC user's list is fetched by the caller's own proxy; another account's share, and the caller's own, are read
    from their index.
  - New: `SUBLEVELS_DC_PROXY_LIST_ENTRIES` (default 300,000), read at start (§7a). It caps every account's browsed
    lists together, about 60 MB at the default, plus up to 64 MiB for each fetch under way. It isn't in
    `admin.<h>.settings`.
- **0.3.15: an app guest keeps its own relay name** (#222). A guest whose relay entry the hub had listed as a
  conference client could be refused its own name, "taken by a user online". Nothing to set.
- **0.3.15: the hub's logo and icon from its own origin** (§5b, #215).
  - A `hub_logo_url` or `hub_icon_url` on another site is copied into TX.WTF's storage once, and
    becomes TX.WTF's uploaded logo file. `site_logo` stays the URL.
  - This changes 0.3.14's rule: a URL used to clear the uploaded file. There's nothing to set.
  - nicotina's sign-in shows the copy only with TX.WTF 0.7.3 or later, whose `/social/site-info`
    gives `logo_file_url`; 0.7.2's doesn't (cy-pca/txwtf#87).
  - To check after the upgrade: the hub logs `txwtf: the hub's logo copied from <host>`, and
    `/social/site-info`'s `logo_file_url` is an `/uploads/` path, which answers 200 without a sign-in.
- **0.3.14: back up first.** Two migrations run at start:
  - 0008 adds `dc_queue` and `dc_accounts`: each account's downloads and DC settings, keyed by TX.WTF user id (FU2a,
    #200);
  - 0009 adds the queue's priority, resume and report columns and `paused_at` (FU2b, #202).

  TX.WTF 0.7.2 migrates its own database too (below).
- **0.3.14: TX.WTF 0.7.2** (txwtf-full 0.7.2 with txwtf-cp312 0.7.2). Install `txwtf-full==0.7.2` and
  `txwtf-cp312==0.7.2` with the new version (§3): txwtf-full 0.7.2 accepts any txwtf-cp312 0.7.
  - TX.WTF's web app comes only from txwtf-spa, which txwtf-full installs into the prefix; the hub points
    `TXWTF_WEB_DIR` at it, so `/app` stays.
  - On its first start, TX.WTF 0.7.2 copies its settings into its new settings tree (cy-pca/txwtf LC2). It reads the
    old settings tables and doesn't change them. Its settings reads no longer write, so two first reads at once can't
    make duplicate setting rows (cy-pca/txwtf#82).
  - libcvc moves to 4.0.14 (#190): libcvc 4.0.14+cvc.2, and arisrvx and pycvc-cp312 4.0.14+cvc.1 (§3's pins). TX.WTF
    0.7.2 pins the same builds.
- **0.3.14: passwords (P2 §4, #198).**
  - A TX.WTF account's password is taken over TLS only. A plain NMDC login is sent to `SUBLEVELS_NMDCS_ADDRESS`
    (`$ForceMove`), so set it.
  - The hub's own accounts may now log in over plain NMDC, and the bot warns them. `password_requires_tls` now
    defaults off (it was on) and applies to those accounts only.
  - New: `SUBLEVELS_PLAIN_PASSWORD_WARNING` replaces the warning. Both it and `password_requires_tls` are in the state
    tree under `admin.<h>.settings.tls`. An admin can change either while the hub runs, from the console or with
    `sublevels client set` (§7). The change is kept in the hub's database and wins over the variable.
- **0.3.14: downloads into storage keep going** (FU2a/b, #200, #202, #204).
  - A download into a user's TX.WTF storage goes on while the user is away, and after a restart. While away, the
    account shares nothing.
  - Partial downloads stay in `<data dir>/dc/partial`, under the state directory, between attempts.
  - New (§7a): `SUBLEVELS_DC_PROXY_PARTIALS_MAX` caps every account's partial files together (default 64 GiB), and
    `SUBLEVELS_DC_PROXY_HASH_THREADS` sizes the hashing pools (`0`, the default, is half the CPUs). Both are read at
    start only. They're not in `admin.<h>.settings.dc_proxy` and can't be changed while the hub runs; set them in the
    unit's env file.
- **0.3.14: the media relay** (SH18b §8, #191, #201). `client/web/build.sh` writes the `media-relay` line into
  `app.policy`. It needs the `/media/` proxy rule (§8) and arigl-web 4.0.16 or later; with an older one, build.sh
  writes no line and warns.
- **0.3.14: the provider's name** (#203, #205). The hub and the shell name its TX.WTF by host. Set
  `TXWTF_LOCAL_DOMAIN` (§5); without it, the host comes from `SUBLEVELS_PUBLIC_ADDRESS`.
- **0.3.14: TX.WTF DMs in the hub app** (DM1, #195) need nothing new on the server.
- **0.3.14: IPv6 clients by /64** (P6 §3). This doesn't touch IPv4 clients, their client ids or their bans.
  - A stored `ip:` ban on an IPv6 address now covers that address's /64. To ban one address alone, replace it with
    `net:<address>/128`.
  - An IPv6 client's id is now a hash of its /64, so it changes once. `id:` bans, and `nick:` bans' recorded ids,
    made under the old per-address id still match a connection from that address. The connection log keeps the old
    id on old rows.
