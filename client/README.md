# The sublevels client

The Direct Connect part of the Ariadne apps (docs/CLIENT_UI.md), as Ariadne documents: no custom
host and no compiled widget. Every view runs in a terminal (`ari`, with FTXUI or tvision) and in a
window (`arigl`). It builds on nicotina's TX.WTF components and cyprty's conference components,
never the other way round (CU-D3).

This is C1: the **admin console** (docs/CLIENT_UI.md §4.9, spec/client/LAYOUT.md §12).

| Path | What |
|---|---|
| `components/sublevels/core.ari` | hub keys, rows, ISO times, the events ring (spec/client/STATE.md) |
| `components/sublevels/act.ari` | `(sublevels-act VERB H ...)`, routed to the adapter that owns hub H |
| `components/sublevels/admin_common.ari` | writing `admin.<h>` and the editors, for both adapters |
| `components/sublevels/admin_native.ari` | the native adapter's admin part: the hub's HTTP admin API |
| `components/sublevels/admin_fake.ari` | the fake adapter's: fixtures, and actions played on a copy |
| `components/sublevels/tables.ari` | the console's tables, over `type: table`; U1 replaces only this file |
| `components/sublevels/admin.ari` | the admin view: `sl_admin` (a window) and `sl_admin_view` (a group) |
| `share/sublevels-client/admin.ari` | the admin console as an app |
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
- **Roles.** The admin API's token is an admin's, so the console shows its edits. An op's view (P6
  §6's room-call functions, once sublevels has the authenticate hook, S5) shows the server's
  settings read-only.
- **One hub per app.** The app holds one hub, under the key `hub`. A unit's args are text
  substituted at load, so the window can't take a key made at run time. The shell (C2) mounts one
  view per hub.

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
