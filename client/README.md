# The sublevels client

The Direct Connect part of the Ariadne apps (docs/CLIENT_UI.md), as Ariadne documents: no custom
host and no compiled widget. Every view runs in a terminal (`ari`, with FTXUI or tvision) and in a
window (`arigl`). It builds on nicotina's TX.WTF components and cyprty's conference components,
never the other way round (CU-D3).

This is C1, the **admin console** (docs/CLIENT_UI.md §4.9, spec/client/LAYOUT.md §12), and v0 of
**the sublevels app** (`share/sublevels-client/app.ari`): a shell document (libcvc's ARIADNE_SHELL)
for testing, admin and general chat, signed in with the hub's TX.WTF.

| Path | What |
|---|---|
| `components/sublevels/core.ari` | hub keys, rows, ISO times, the events ring (spec/client/STATE.md) |
| `components/sublevels/act.ari` | `(sublevels-act VERB H ...)`, routed to the adapter that owns hub H |
| `components/sublevels/admin_common.ari` | writing `admin.<h>` and the editors, for both adapters |
| `components/sublevels/admin_native.ari` | the native adapter's admin part: the hub's HTTP admin API |
| `components/sublevels/admin_rpc.ari` | the same over room-call, for a TX.WTF admin (no token) |
| `components/sublevels/hub.ari` | a minimal hub view (C2's beginning): header, main chat and users, from the hub's published tree, speaking with `sublevels.say` |
| `components/sublevels/admin_fake.ari` | the fake adapter's: fixtures, and actions played on a copy |
| `components/sublevels/tables.ari` | the console's tables, over `type: table`; U1 replaces only this file |
| `components/sublevels/admin.ari` | the admin view: `sl_admin` (a window) and `sl_admin_view` (a group) |
| `share/sublevels-client/admin.ari` | the admin console as an app |
| `components/sublevels/hubs.ari` | many hubs at once (docs/CLIENT_MULTIHUB.md §4): the Hubs view (Quick connect, the hubs as a table), the hub counts the tag sends as `H:`, each plain NMDC hub's kind line with what the hub waits on the user for (the password it asks for, masked and emptied once sent; a redirect to follow or not), a plain hub's private messages in a pane under its view (in memory only), and the hub view's actions on a plain hub, as commands for the vanilla adapter (`sublevels.client.cmds`) |
| `components/sublevels/hublists.ari` | Public hubs: the lists of the sublevels hub you're on, or thistledown's public ones; a list picked by name, a filter, its hubs by users a page at a time, the selected one's details, and Connect (Enter), Copy address and Add to favorites |
| `components/sublevels/discovery.ari` | whether a hub is a sublevels hub, and where its relay and TX.WTF are: its `/.well-known/sublevels`, read under P13 §10's rules (https, the policy's origins only, no redirects, 16 KiB, 5 s), checked and parsed |
| `components/sublevels/nmdc.ari` | the vanilla adapter (P13): any NMDC hub, many at once, written at `sublevels.client.hubs.<h>` in the hub view's shape. It takes `sublevels.client.cmds` and gives back what a pump does with the hub's socket (connect, send, close, discover), so it opens none itself. Search is passive, one every 10 s a hub, its results at `hubs.<h>.search.rows`. Needs libcvc's code pages and bit operations (LA) |
| `components/sublevels/nmdc_pump.ari` | the app's pump for the vanilla adapter: libcvc's `net-*` sockets (N5, 4.0.24) between `nmdc.ari` and the plain hubs, natively (a browser has no sockets). It carries the adapter's effects out in its order, hands each socket's events back, fetches a hub's own `https://<host>/.well-known/sublevels` and nothing else in the background, and sets `sublevels.client.nmdc_ready`. Tests: `tests/nmdc_pump.ari` (offline), `tests/pump_no_sockets.ari` (a host with no sockets, as the web page) and `tests/pump_live.ari` with `tests/nmdc_peer.py` (a real hub, in app.sh) |
| `components/sublevels/me.ari` | who this client is in the hub's chat: a guest's name, and renaming |
| `components/sublevels/files.ari` | Files (CLIENT_FILES FU1): sub-tabs Search, Transfers, Finished and Share over other people's files, downloaded into TX.WTF storage through the hub's DC proxy (`sublevels.files.*`), the finished ones read from TX.WTF. Search also asks each plain NMDC hub online (the vanilla adapter's search), whose files join the results by file hash; those aren't downloadable yet |
| `share/sublevels-client/app.ari` | the sublevels app: the hub view for guests and accounts, nicotina's sign-in, the admin console (a window of its own) for ops and admins |
| `web/stage.sh` | lays the app out with nicotina's components (every load relative, for the browser too) |
| `web/build.sh` | the app as a web page: the staged app beside arigl-web's page, with its config and policy |
| `bin/sublevels-client` | the launcher |
| `tests/` | `ari test` documents, the view's snapshot document, fixtures, and `run.sh` |

## Running it

```sh
cvcpkg install sublevels-client --prefix P
P/bin/sublevels-client admin --hub http://127.0.0.1:8411 --token-file ~/.config/sublevels/admin.token
P/bin/sublevels-client admin --hub http://127.0.0.1:8411 --token-env SUBLEVELS_ADMIN_TOKEN --window
```

`--hub` is the hub's HTTP API (the server's `--http`). The token is the hub's admin token (its
`--admin-token-file`). The launcher gives the host that one origin and hands it the token as
credential `sublevels-admin`, bound to that origin. The document never holds the token, no other
origin is sent it, and it never appears on a command line.

## The app

```sh
sublevels-client app --txwtf https://thistledown.sublevels.net --relay grpcs://thistledown.sublevels.net:7700 \
  --room thistledown --nicotina ~/src/nicotina/share/nicotina
```

Plain NMDC hubs, with no sublevels hub, are bare addresses (docs/CLIENT_MULTIHUB.md §7):

```sh
sublevels-client dchub://hub.example.net nmdcs://tls.example.org:4111 --nick joe --nicotina ~/src/nicotina/share/nicotina
```

That runs the app alone. The hubs connect at start, then the favorites marked to connect (not
with `--no-autoconnect`), and the run starts on the first hub. With no address, it starts on
Public hubs. What needs a sublevels hub's relay (Change name, Sign in, Hub admin, NMDC users'
private messages, Files' downloads) is off, and the app says so. ADC addresses, a sublevels hub's
`https://` site (until discovery) and a password in an address are refused.

The launcher stages the documents in `${XDG_CACHE_HOME:-~/.cache}/sublevels-client/stage`, the
same place every run, under a `flock` lock. A second launch while one runs stages privately. Where
there is no `flock` (macOS, some Git Bash builds), every launch stages privately: it runs the same,
but a shell can't find an application's kept record by the same document URI there
(transfix/libcvc#2030).

1. **Guests first** (Joe, 2026-11-30). The app joins the relay at once, with no sign-in. The relay
   names it `guest-<first 4 hex of its client id>`, and a returning client id keeps its last name,
   so a guest's name survives a reload or a new run. **Change name** asks the hub
   (`sublevels.nick`: P2 §3's nick rules, never a registered account's or an online user's nick)
   and then the relay (`server.set`). A guest chats under that name.
2. **Sign in** is optional: nicotina's sign-in, which the host keeps as nicotina's credential
   (`txwtf.<host>`), bound to TX.WTF's origin and the relay's. With `--sign-in`, the relay join
   presents it instead (it waits for one), and the hub's authenticate hook
   (server/src/sublevels/identity.py, docs/IDENTITY.md §3) gives the connection the account and
   its roles, which the admin console needs. libcvc 4.0.11 can't move a joined guest to a
   credential, so for now it's a choice made at launch.
3. **Chat.** The hub view binds what the relay mirrors (`sublevels.hubs.main.*`: the chat as lines,
   the users as names). `sublevels.say` speaks in the main chat as `[room]<name>`, through the
   room bridge.
4. **Admin.** `sublevels.whoami` says who the hub thinks the user is. An op or an admin is
   offered Hub admin, which opens the admin console (`components/sublevels/admin.ari`, a window of
   the app's own) over room-call. Everyone else's admin calls are refused by the hub.
5. **The conference.** `--conference DOC` mounts a conference application beside the hub view:
   cyprty's, once it is componentized.

What libcvc 4.0.11's shell allows, and so how it is laid out:
- **Mounts:** a mounted app can call room-call through its shell's relay, but can't read the
  relay's mirror or load `data:`, and its `args` are text substitutions. So the hub view is the
  shell's own window, and the admin console, which needs only room-call, is a mount.
- **Paths:** every load is relative, so the staged tree works from disk and over https.

`client/tests/app.sh` covers it:
- with `--sign-in`: signed out, and signed in (nicotina's stub TX.WTF) as an admin and not, in
  FTXUI and tvision;
- a real hub under arisrvx with TX.WTF embedded:
  - a TX.WTF admin's session admitted by the hook, and the admin console reading the hub over
    room-call;
  - a guest joined at once as `guest-<hex>`, with Sign in offered and no credential waited for;
  - a guest renaming under the hub's rules and chatting (`tests/app_guest.ari`), and a second run
    keeping its name;
  - `sublevels-client app` from the checkout, every import resolved.

A native host joins a relay with no token at its load, so `sublevels-client app` fails at start
when the relay can't be reached (a browser page joins from its frames and says so instead).
`grpcs://` is the native transport: libcvc's native client has no `wss://` yet.

## In a browser

```sh
cvcpkg install arigl-web --platform wasm --prefix W      # 4.0.14+; 4.0.16+ for the media relay
sublevels-client web OUT --nicotina NICOTINA/share/nicotina --arigl-web W/share/arigl-web \
  --origin https://thistledown.sublevels.net --room thistledown   # serve OUT at /apps/sublevels/
```

**The site.** It serves OUT at `--base` (`/apps/sublevels/`), TX.WTF at its origin, and proxies
`--relay-path` (`/relay-ws`) to the relay's `--ws-listen`, passing `Sec-WebSocket-Protocol`
through, which carries the token.

**The media relay.** A picture or video from a site that sends no CORS headers comes through the
hub (docs/SERVER_SETUP.md §7b): `app.policy` gets `media-relay <origin>/media/ txwtf.<host>`, the
site's `/media/` proxied to the hub, sent with the TX.WTF sign-in. `--media-relay URL` names
another, `none` writes none. An arigl-web before 4.0.16 can't read the line, so build.sh writes
none for one and warns.

**libcvc's page helpers.** OUT gets every `cvc-*.js` the arigl-web package has, beside `arigl.js`,
which loads them from there. The site must serve each one as JavaScript (docs/SERVER_SETUP.md §8):
- `cvc-audio-worklet.js` (arigl-web 4.0.12+) is a conference's mic and speaker: cyprty's
  conference features, which come to this page through libcvc's shell. Without it the module
  loads its own copy from a `blob:` URL, which a Content-Security-Policy without `blob:` refuses,
  and then falls back to SDL's audio.
- `cvc-image-worker.js` (transfix/libcvc#1775) decodes pictures, such as nicotina's feed's, off
  the page's thread. Without it, each one is decoded on the page's thread, about half a second for
  a 3000x2250 photo.

Each is optional, so an older package still builds. build.sh warns when `arigl.js` names a helper
the package lacks.

**The page** (`ariadne.config.json`):
- runs `app.ari` with the relay at `{ws_origin}/relay-ws`, joined as a guest; `--sign-in` adds
  `--relay-credential txwtf.<host>`, nicotina's credential, as the app's `--sign-in` does;
- `app.policy` binds that credential to the site's origin;
- every document is preloaded.

**The sign-in** lives in the page's memory: a browser has no credential store, so a reload
signs out.

**No port.** nicotina's credential name can't hold a port, so the TX.WTF must be at a host with
none, as a site's is.

**Checked in Chrome 152 against a local hub with TX.WTF embedded:**
- the page loads, joins as a guest at once (`guest-<hex>`), and stays steady; Sign in opens
  nicotina's sign-in (2026-11-30);
- given a TX.WTF admin's token as its relay token, it joined over WebSocket, and the hub's hook
  admitted it as that user with `admin, op`;
- the admin console mounted and read the hub, and an edit reached the hub as that user;
- an interactive sign-in can only be checked on a host with no port, the site itself.

## How it works

- **One subtree.** The hub serves the console's whole subtree in spec/client/STATE.md's shape at
  `GET /admin/console` (server/src/sublevels/nmdc/console.py). The native adapter writes it with one
  `state-set-tree`, keeping each table's selected row. A document's action has a budget of 5000
  steps, so the mapping is done on the hub, in Python, not row by row in the DSL.
- **Actions.** The view calls `(sublevels-act "kick" h nick reason)` and the others. The native
  adapter sends each one to the admin API (`/admin/kick`, `/admin/redirect`, `/admin/bans`,
  `/admin/settings`, `/admin/documents/<name>`, `/admin/hublists/register`), then refreshes.
- **Results.** Each result or error goes to `events` (a ring of 64), and the last one is shown
  under the Refresh button.
- **People and places.** Two more tabs read the connection log on demand:
  - **People:** everyone seen, online or not. A person is an account once they log in, or a
    guest's client id (its client hash). For each, their logins, their machines (an account's
    client ids) and their addresses.
  - **Geography:** users online by country and city, and the logins, people and bytes of the last
    N days by country, region and city.

  The hub shapes them (`GET /admin/console/{people,person,geo}`, or the room-calls
  `sublevels.console_*` for ops and admins), and they're written beside `admin.<h>` as
  `admin_people.<h>`, `admin_person.<h>` and `admin_geo.<h>`.
- **Roles.** The admin API's token is an admin's, so the console shows its edits. An op's view (P6
  §6's room-call functions, once sublevels has the authenticate hook, S5) shows the server's
  settings read-only.
- **Hubs.** The admin console holds one hub, under the key `hub`. The app holds the relay's hub
  (`sublevels.hubs.main`) and any number of plain NMDC hubs (`sublevels.client.hubs.<h>`,
  docs/CLIENT_MULTIHUB.md). A unit's args are text substituted at load, so a plain hub's view is
  one instance of a `repeat: {children: sublevels.client.hubs}` group (libcvc 4.0.12+), whose
  `{key}` fills the view's root and keys; the Hub tab shows the one picked (`ui.hub`, from the
  Hubs view's Open). A tab bar can't do that picking: with a computed `options:`, its `values:` is
  ignored and its key holds the option's label (libcvc's ARIADNE_SPEC, `combo:`).

## Tests

```sh
client/tests/run.sh P          # P: a prefix with ari (and arigl, for the window)
ARISRVX=P/bin/arisrvx DISPLAY=:99 client/tests/run.sh P
```

1. **The logic.** `ari test` runs `tests/core.ari` and `tests/admin_actions.ari`, with the fake
   adapter over `tests/fixtures/admin_main.json`.
2. **The terminal views.** `ari snapshot` draws every tab in FTXUI and in tvision, and the runner
   checks what each must show, and that an op's view is read-only.
3. **The window.** `arigl snapshot` draws the same in a window.
4. **A real hub.** With `ARISRVX` set, the runner starts a real hub under arisrvx. It runs the
   native adapter's actions against it (`tests/admin_native.ari`), and draws the app against it.

The fixture is made by the hub's own code (`server/tools/make_console_fixture.py`), and
`server/tests/test_console.py` fails when it no longer has `GET /admin/console`'s shape.
