# The sublevels client UI: plan

Status: decided (Joe, 2026-11-26: "go with the recommended decisions"). This plans the Ariadne
client in `client/` (roadmap M3 and M4) as a set of components. It does not change the roadmap's
decisions.

## 1. What it is

The sublevels client is the Direct Connect part of the Ariadne desktop and terminal apps:

- **P2P file sharing:** search, downloads, uploads, the queue, finished transfers, and share
  folders with hashing;
- **file lists:** download and browse another user's list, and queue files or folders from it;
- **chat:** a hub's main chat, the user list, and private messages;
- **admin:** for operators, the NMDC hub's server-side settings and tools (§4.9).

It is its own app, **built on** two other component sets:

- **nicotina's TX.WTF components** (cy-pca/nicotina: sign-in, profiles, the feed and posts, TX.WTF
  DMs);
- **cyprty's conference components** (cy-pca/cyprty: rooms, audio and video, avatars).

**The dependency runs one way** (Joe, 2026-11-26: "nicotina is really just meant to communicate
with txwtf, sublevels-client should build on that"):
- sublevels-client depends on nicotina's and cyprty's components;
- nicotina depends on nothing from sublevels, and stays a TX.WTF client with no Direct Connect
  code and no DC host features (raw sockets, share folders, `--net-allow` for hub ports).

A user of the sublevels app sees one app. **Signing in is optional** (Joe, 2026-11-30):
- a guest joins the hub, chats, sends private messages and changes nick without any TX.WTF
  credential;
- the guest is named by default after its client id (`guest-<4 hex>`, as libcvc's client registry
  names one), and keeps that name, or the one it chose, across visits;
- signing in once with TX.WTF upgrades the same session to an account, which is needed for admin;
- a missing credential is never an error. The app shows a Sign in action instead.

**How the upgrade works for now** (libcvc 4.0.11). A relay join's principal is fixed when it is
admitted, so the app always joins as a guest, and signing in links the account to that connection:
1. **Joining and renaming.** The app joins with no credential. A rename goes through
   `sublevels.nick` (P2 §3's rules: no registered nick), then `server.set {username, unique}`.
2. **Starting the link.** After nicotina's sign-in, the app room-calls `sublevels.link_begin`. The
   hub answers with a nonce: at least 128 random bits, used once, expiring after 60 s, and bound
   to this connection and client id.
3. **The link.** The app POSTs `{TX.WTF}/sublevels/link {nonce}` with `auth: txwtf.<host>`. The host
   sends the bearer, and the document never sees it. The hub's embedded TX.WTF verifies the
   session and links the connection to the account. A nonce that was already used or has expired,
   or whose connection has gone, is refused. The route is rate-limited.
4. **What a link changes.** Staff and admin calls check the linked principal in the hub, in one
   check that fails closed, never trusting what the document sends. Sign-out, session expiry and
   disconnect unlink. A link sets the account on the connection's D13 row, and is in the operator
   log for op and admin accounts.

This needs TX.WTF embedded in the hub, as on thistledown. Without it, admin uses a credential launch
(`--sign-in`). Two libcvc features would replace the interim:
- re-authenticating a guest join once a credential holds a token;
- document storage that lasts across runs.

The client's own settings (nick, open views, layout, chat preferences) persist per device, in the
browser's storage on the web and in the host's settings natively. Tokens never do: they stay
host-held. Until libcvc keeps documents across runs, the hub keeps a guest's settings per client id
(in D17's database) and the app reads them back when it joins. A hub user who has a TX.WTF account links to their
nicotina profile, and a hub's main chat can be bridged to a conference room (#17).

nicotina's rules apply here too:

- **documents only:** no custom host and no compiled-in widget. Every widget or host feature the
  client needs is a generic libcvc feature (§5, and roadmap X1-X9);
- **the terminal is first-class:** every view works in `ari` with FTXUI and tvision, as well as in
  `arigl` and the browser, and a feature is done only when an `ari snapshot` test covers it.

## 2. Layout reference: eiskaltdcpp-qt6, through the clean room

Joe asked to base the layout on eiskaltdcpp's Qt 6 client, which is in Joe's fork and now packaged
on cvcpkg (transfix/eiskaltdcpp#13). Two facts shape how:

- eiskaltdcpp is GPL-3.0, and `client/` is MIT and clean-room (CLEANROOM.md, roadmap D5);
- the client is the half that clean-rooms eiskaltdcpp (D5).

So the layout comes in through the same door as the protocol:

1. **The spec writer** runs eiskaltdcpp-qt6 as a black box and writes `spec/client/LAYOUT.md` in
   their own words. It lists the windows and panes, what each shows (the columns, and what a row
   holds), the actions (menus, context menus, double clicks, shortcuts), and how the views connect.
   Screenshots stay in the private notes archive (transfix/nmdc-dev). The spec cites them; it
   doesn't contain them.
2. **The implementers** build original Ariadne documents from that spec and from §4. They do not
   open eiskaltdcpp's source, its `.ui` files or its screenshots.
3. **cyconv** (cy-pca/cyconv, LGPL-2.1; still at the planning stage) helps in two ways:
   - Its **Qt-to-Ariadne widget mapping and its list of widgets libcvc lacks** (its PLAN.md) are
     the starting point for §5. The table, the tree, the status bar, the toolbar, docks, modals and
     the file dialog are missing for both projects, so they are shared libcvc work.
   - Its converter (`ui2ari`, or the live `QWidget` probe) may be run on eiskaltdcpp only on the
     spec side, to give the spec writer a structural outline to describe. Converted output is never
     committed to cy-pca/sublevels. This needs cyconv's M1 (the IR and `ui2ari`). The client doesn't
     wait for it: step 1 works from the running program.

An alternative reference, if a second one helps: AirDC++'s Web UI, whose layout already fits a
browser and a narrow window. Its licence must be checked before anyone reads its source; until then,
it too is used only as a black box.

## 3. One state model, two backends

Every view binds to one local client state tree, `sublevels.client.*`, whatever the hub is:

| Path | Holds |
|---|---|
| `hubs.<h>.{name, topic, address, tls, keyprint, state, motd, rules}` | each hub connection |
| `hubs.<h>.users` (rows) | nick, share, description, client tag, mode, TLS, country, op, bot, account |
| `hubs.<h>.chat` | the main chat, paged as libcvc's ARIADNE_CHAT pages a room's |
| `pms.<conversation>` | private messages, with their source (§4.3) |
| `search.<s>.{query, results}` | searches and their results, grouped by TTH |
| `queue`, `transfers`, `finished` (rows) | the downloads and uploads |
| `filelists.<user>` | a browsed file list (a tree) |
| `share.{roots, hashing}` | the user's own share |
| `admin.<h>.*` | for operators: a hub's settings and logs (§4.9) |

Two adapters fill it:

- **Native, sublevels hubs (M3):** the hub's published `sublevels.hubs.<id>.*` subtree, its
  room-call functions, and relay-mode transfers (D6, X8/X9). Under libcvc this needs nothing new
  except X8/X9.
- **Vanilla NMDC hubs (M4):** the client side of the protocol over libcvc's net engine on the
  client (X1-X7: N4's client sockets, then N5's document verbs), from `spec/nmdc/` P1-P8 and P13.
  The design, with many hubs at once: [CLIENT_MULTIHUB.md](CLIENT_MULTIHUB.md).

The views never know which adapter a hub uses. That keeps the UI testable with a fake adapter that
writes the tree from fixtures, and it is how the `ari snapshot` tests run without a network.

## 4. Views

Each is a component in `client/` (`cvc://components/sublevels/<name>`), with a window as a `unit:`
and its logic as `functions:`, so the sublevels app, or another app, can mount it.

1. **The shell.** The sublevels app's window: nicotina's and cyprty's views mounted beside its own, with
   the Direct Connect views in tabs or a side list:
   Hubs, Search, Transfers, Queue, Finished, File lists, Share, Public hubs, Admin (operators only)
   and Settings. A status bar shows the hubs connected, upload and download speed, and the share
   size and hashing progress.
2. **Hubs and a hub:**
   - the hub list: favorites, connected hubs, and connect by address, including `nmdcs://` with a
     keyprint;
   - a hub view: a header (name, topic, users, share, TLS and keyprint, MOTD and rules), the main
     chat (`text_view:` and `message_input:`), and the user list beside it in a resizable split;
   - the user list is a table (§5): nick, share, description, client, mode, TLS, country (D13), and
     the op and bot marks. Its context menu: private message, get file list, match queue, user
     info, the TX.WTF profile when the user has an account, and for operators the P6 actions
     (kick, redirect, ban, info);
   - a bridged hub shows the conference room's people and a "join the room" action into cyprty's
     components.
3. **Conversations.** One list of private conversations, and since D21's C-D5 one set of them
   ([CALLS.md](CALLS.md) §4): TX.WTF's conversations are the store, and NMDC private messages and
   conference DMs join them ([CLIENT_DMS.md](CLIENT_DMS.md)). The app's Messages tab:
   - **DM1 (built):** the signed-in user's TX.WTF DMs (`components/sublevels/messages.ari`), from
     the session the app keeps with nicotina's `session.ari` (`sessions.site.dm.*`, so it polls
     nothing of its own): the list with unread marks and their count on Views › Messages, a thread
     with its box to write in, read marks sent back, and groups shown as groups. A new message
     while the tab isn't shown is a notification (`notify`) when the app runs alone; in the shell
     nicotina's app notifies it. The Users tab's Message (its context menu, and the picked-user
     pane) opens or starts the 1:1 with a user whose row carries a TX.WTF account (`account`,
     published by the hub for `txwtf:` principals only, a relay row's from a verified device's
     single connection), while signed in to TX.WTF and never for yourself.
     Encrypted conversations are a fragment of their own (`dm_e2ee.ari`, the host's `e2ee-*`
     verbs and nicotina's keys, natively); the page stages `dm_e2ee_web.ari` in its place, which
     says to open them in nicotina on a computer, so the page declares no verb it lacks.
   - **DM2 (built; on with a libcvc that has transfix/libcvc#1807, off and saying so before):**
     an NMDC user's private messages in the same list, marked "· NMDC", over room DMs, for guests
     too (`components/sublevels/dm_nmdc.ari`, a fragment for the room verbs, which it lists as
     optional). Message on an NMDC user's row (the hub's `via: "nmdc"`) opens one; the unread
     count on Views › Messages counts both kinds.
   - **DM3a (built):** an NMDC user logged in with their TX.WTF password has their private
     messages in TX.WTF, which the hub bridges to their DC client. So Message on any row with an
     account opens the TX.WTF conversation while the app is signed in, theirs included, and a
     room DM is for NMDC users without one.
   - **DM3:** the hub bridges them to the TX.WTF conversation, so one person is one conversation
     (CU-D6 as amended by C-D5: merging is the hub's bridge, between the same two identities, not
     a guess from names). A conversation with an NMDC member is never encrypted.
4. **Search:** the query (terms, size, type, TTH), the hubs to search, and a results table grouped
   by TTH (file, size, users, slots, hub, TTH), with download, download to, and get file list.
5. **Transfers, Queue and Finished:** tables with progress and speed cells:
   - transfers: user, file, direction, progress, speed, remaining time, mode (active, passive or
     relay);
   - the queue: priority, sources, and folders as bundles;
   - finished: open, open folder, and remove.
6. **File lists:** a tree of folders beside a table of files, with search in the list, download a
   file or a folder, and match queue.
7. **Share:** roots (from host-held folder handles, X5), hashing progress (X6), refresh, and the
   share size.
8. **Public hubs:** loads the hub lists of P10 §4 (`hublist.xml.bz2`) from the configured lists,
   sublevels' own hublist mode among them, into a sortable and filterable table (name, address,
   users, share, country, min share and slots, reliability, TLS), with connect and favorite.
9. **Admin**, for operators and admins on a sublevels hub, over the admin API and room-call
   functions:
   - the hub's name, topic and description, and the MOTD and rules editors (#31);
   - limits, TLS and its keyprint, and the transport in use;
   - hub-list targets and their results (P9);
   - the location policy (D12);
   - bans, with add, edit and remove, and the operator log (P6);
   - the connection log with geolocation (D13);
   - analytics charts (D14, libcvc's `chart:`);
   - the users online, with kick, redirect and ban.

   Settings the server owns are shown read-only to operators and editable by admins.
10. **Settings,** the client's own: nick, description, email, connection mode (active, passive or
    relay, D6), ports (X2), TLS, download folder (X7), slots and speed limits, and notifications.

## 5. libcvc widgets the client needs

Generic Ariadne features, all in libcvc, each in ImGui and both terminal backends. Most match
cyconv's list of missing widgets, so one implementation serves both projects.

| # | Feature | Needed by |
|---|---|---|
| U1 | A data `table:` bound to state rows: columns with formats (text, size, speed, time, progress bar, icon or flag), sorting by column, resizable and hideable columns, single and multiple selection, a row context menu, a double-click action, and virtualized rows (100 000-row search results and file lists). A terminal draws it as aligned columns. | the user list, search, transfers, queue, finished, file lists, public hubs, admin |
| U2 | A `tree:` bound to nested state, with lazy expansion (a node's children loaded when it opens), selection and a context menu | file lists, share |
| U3 | A status bar: segments at the window's foot | the shell |
| U4 | A toolbar: a row of icon buttons with tooltips | the hub view, search |
| U5 | Modals and message boxes (confirm a ban, enter a reason) | admin, P6 actions |
| U6 | A folder picker that hands the document a host-held folder (beside `file-pick`), for share roots and the download folder | share, settings (X5, X7) |
| U7 | Notifications: the tray's icon and a system notification for a private message or a finished download | the shell |

Splits that resize already exist (§5.8's row-split panes), and so do `tabs:`, `list:`,
`text_view:`, `message_input:`, context menus, the menu bar, the tray and `chart:`.

## 6. Order

- **C0, spec and gaps.** The spec writer writes `spec/client/LAYOUT.md` from eiskaltdcpp-qt6, as a
  black box. U1-U7 are filed as libcvc work, coordinated with cyconv. The state model (§3) is
  written down in `spec/client/STATE.md`.
- **C1, the admin console** (§4.9) against today's hub. The server side is merged (#27, #29, #30,
  #31, #34), so operators get value first and it exercises U1 and U5.
- **C2, native hubs:** the hub list, the hub view, chat, the user list, conversations, and MOTD and
  rules. M3's core, over the native adapter.
- **C3, native search and relay transfers:** search, transfers, the queue and finished, with relay
  mode (D6; libcvc X8/X9).
- **C4, vanilla hubs** (M4): the vanilla adapter on N4/N5, plus file lists (U2), share (U6, X5/X6)
  and active-mode listeners.
- **C5, public hubs and polish:** the hub-list browser, notifications, and favorites.

Every step ships `ari snapshot` tests in FTXUI and tvision, plus `arigl`, with the fake adapter.

**A layout pass** (noted 2026-11-30, from #99): for admins, the admin console window opens over the
app's other windows (Messages, Public hubs). The windows need arranging as LAYOUT §1 describes:
views in the central area switched through a views panel, not stacked windows.
- **Related:** mounts only run while shown in libcvc 4.0.11 (transfix/libcvc#1658), so a views
  panel must keep a mount that has work to do shown until that is fixed.

**Reacting to nicotina's sign-in** (Joe, 2026-11-30):
- **Today** the app links a guest's connection to its account (§1) by watching nicotina's
  `sessions.site.state` go to `in`, and unlinks when it leaves.
- **Next, nicotina N5b (cy-pca/nicotina#59):** nicotina documents sign-in events as the contract for outer apps,
  `sessions.<key>.event = {kind, user, host, seq}`, with kind `signed_in`, `restored`, `switched`,
  `signed_out` or `expired`. The app moves to that, links on `signed_in` and `switched` only, and
  unlinks on `signed_out` and `expired`.
- **Open, not planned:** an outer app replacing the sign-in component's own behaviour, by passing an
  action name as a mount argument (`on_signed_in: "sublevels.link"`). Two things decide whether it
  is needed:
  - whether N5b's events already cover every case;
  - whether libcvc's application shell can run an action named in a mount argument. That is
    unverified, and would be a libcvc ask.

## 8. On libcvc's application shell, with nicotina's full app (Joe, 2026-12-02)

Joe: the web app's windows, sign-in among them, "don't work at all"; "do the proper fix … use the
shell application also".

### 8.1 What the live site does today (thistledown, 0.3.3 from 8f621f2)

Checked read-only in the desktop app's browser pane (arigl-web) on 2026-12-01 at 22:48Z, posting
nothing:

- **The hub header and chat bind.** "Hub: sublevels cybernetic imperium // thistledown", 4 users,
  79.8 GiB shared, the chat's last lines, the side list of nicks. The Users tab shows #121's
  columns. The empty header the spec writer saw earlier was not reproduced. Leading guess, not yet
  confirmed: a frame drawn after "relay: joined" but before the mirror's first copy of
  `sublevels.hubs.main` arrived. The app shows nothing for that wait. **Fix:** say "Waiting for the
  hub…" while `sublevels.hubs.main.name` is null, and have the smoke test (8.4) wait on the name.
- **"You are: test-client"** is a name saved in that browser profile's storage, which several agent
  sessions share. Someone in it chose the name and posted "mic check" as test-client at 05:16Z. It
  is not baked into the build: no file in sublevels, nicotina or libcvc has the string. **Fix:**
  none in the client. Agent sessions should clear the site's storage before testing as a guest.
- **The browser pane's clicks.** The pane presses and releases in one frame, and ImGui drops that,
  so a tab or button "highlights but does nothing". A press held over two frames (a short drag)
  works. A real mouse spans frames, so this is not what users hit. Touch input still has to be
  checked in real Chrome and Safari (8.4).
- **Sign in:** not exercised live. The auto-mode guard refuses clicking it on the production site.
  From the code (`share/sublevels-client/app.ari`), these could make it look dead:
  - its window opens at `pos: [0, 24]`, on top of the sublevels window's own spot, with no focus
    or raise;
  - it is a `visible_when` window holding a `load:` of nicotina's signin.ari, whose init has run
    while hidden. libcvc#1658 says hidden *mounts* don't run, so whether a `load:` behaves the same
    is to be checked;
  - nicotina's e2ee verbs are absent on arigl-web (11 "optional requirement … not available"
    warnings in the console). They're optional, so not the cause, but they show nicotina's DM
    only half works on the web.

  This is to be reproduced against a local hub in arigl-web (8.4) before changing anything.
- **nicotina is only partly there:** the app loads nicotina's session, signin and dm components,
  not nicotina's app (feed, profile, notifications). So TX.WTF itself is missing from the web app.

### 8.2 The design

The client becomes **two applications in libcvc's shell** (`cvc://components/shell.ari`,
ARIADNE_SHELL §4.1–4.13), side by side as in nicotina's golden (SH15):

- **nicotina, its full app,** as one `mounts:` entry: feed, profile, DMs and its own sign-in. It
  keeps the TX.WTF session under the credential name it uses today (`txwtf.<host>`). Signing in
  happens once, there.
- **The sublevels hub app,** as another entry: the hub view, public hubs and conversations. Its
  admin console stays a nested mount, shown for admins. It follows nicotina's sign-in events
  (§6, N5b: `signed_in`, `switched`, `signed_out`, `expired`) to link and unlink its relay
  connection, as it does now from `sessions.site.state`.
- **cyprty** joins as a third entry once it is componentized (D18 §5). Nothing in the shell
  document is specific to it.
- **The shell owns** the menubar (an Apps menu with the three, a Windows menu), the tray, the
  shared notification feed and the settings across runs (SH16). These replace the app's own
  `menubar`, its `ui.*_open` flags and its hand-placed windows. That also settles §6's layout pass:
  each application is a scene window the shell places, not windows stacked at `[0, 24]`.
- **Nothing is shared between them but the credential** `txwtf.<host>` (step 3). sublevels never
  reads nicotina's state.
- **How the hub app hears nicotina's sign-in (decided 2026-12-02, with the nicotina session):**
  each app keeps its own copy of nicotina's `components/session.ari`, which watches the shared
  credential (nicotina N7b, G4). Nothing is shared between the apps.
  - On each tick it checks `net-auth-has? <credential> <origin>`. That is local: no network, no
    polling of TX.WTF.
  - When the credential appears, it fetches `GET /user/` once, sets state `in`, and writes
    `event.kind` `signed_in`, or `switched` when the user differs from the last one.
  - When the credential goes, it writes `signed_out`. A 401 on this copy's own requests writes
    `expired`.
  - The hub app watches its own `sessions.site.event` for exactly N5b's kinds (§6). It links on
    `signed_in` and `switched`, and unlinks on `signed_out` and `expired`.
  - Limits in 4.0.11, which has only `net-auth-has?`, `-forget` and `-clear`:
    - a peer can't tell expiry from sign-out; nicotina forgets the credential on a 401, so this
      copy sees `signed_out`;
    - a token replaced within one tick wouldn't show. nicotina's own switch forgets the credential
      and waits a frame before binding the new one, so a switch is always seen.
  - Not used: `shares:` (SH9, after 4.0.11, and it exposes the shell's settings, not another app's
    state); app-to-app broadcast (none in 4.0.11; `notify` goes to the bell); a hand-written
    `GET /user/` poll in the hub app.
- **DMs are nicotina's own.** The app's direct load of nicotina's dm.ari goes: it caused the 11
  e2ee warnings on the web, and nicotina as a catalog app has none. The Messages window keeps the
  NMDC conversations alone (CU-D6's badge stays for when they meet again).
  - **Since DM1 (2026-12-11):** the Messages tab shows the TX.WTF DMs again, from the app's own
    session and its own small views (§4.3), not nicotina's dm.ari, so the page has neither the
    warnings nor a second poll.
- **Native and terminal** run the same shell document; `sublevels-client`'s launcher starts
  `shell.ari` with a catalog naming the two (three) entries. The web build stages nicotina's full
  `share/nicotina` beside the components.

**As built on libcvc 4.0.11 (2026-12-03, spiked natively and in arigl-web):** the hub app can't be
one of shell.ari's catalog applications yet. Mounted, it gets no relay: `relay.status` stays empty,
nothing is mirrored, and its `relay:` block is ignored. The relay and `room-call` belong to the
top-level document. So the hub app stays the top-level document, and it is a shell itself (its
`mounts: apps` slot, which already holds the admin console):
- with `--nicotina_app 1` (the web page passes it) it mounts nicotina's full app, `nicotina/main.ari`,
  as the `local` principal. That gives nicotina's menus, tray, feed, DMs and sign-in, and it shares
  the credential, so the app's own session copy sees nicotina's sign-in (N7b);
- in that mode the app's own Sign in button and window step aside for nicotina's.

shell.ari as the page's `src` waits for libcvc to give a mounted application the relay. That gap is
filed as transfix/libcvc#1683. The page recipe in 8.3 stays the target.

### 8.3 Order

1. **The live bugs, small and first** (one PR):
   - the "Waiting for the hub…" line;
   - the Sign in window placed clear of the sublevels window, and raised when it opens;
   - whatever the local reproduction (8.4) finds about sign-in.
2. **The shell catalog and entries:** a `client/share/sublevels-client/catalog.json` and the hub
   app as a shell entry. Its `menubar` and window flags move into the shell's Apps and Windows
   menus.
3. **nicotina as an entry.** Its contract (the nicotina session, 2026-12-02):
   - the catalog entry is document `nicotina/main.ari`, staged as share/nicotina beside the app,
     with argv `--instance {origin}` and the page's flags allowing `{origin}`;
   - sign-in is shared through the credential `txwtf.<host>` (`txwtf` for a host with a port),
     which the hub app binds too. Every catalog entry runs as the `local` principal (ARIADNE_SHELL
     4.8, 4.12), so the two share it. A document opened from a link would not, so **both must be
     catalog entries**;
   - no other state is shared between the two;
   - the e2ee warnings are libcvc's (absent optional requirements still warn), with a small libcvc
     fix proposed;
   - **arigl-web runs the shell (nicotina's spike S0, 2026-12-02, libcvc 4.0.11).** nicotina ran as
     a catalog app, and a sibling catalog app's request with the shared credential came back 200
     as the signed-in user. The page recipe for `client/web/build.sh`:
     - 4.0.11 has no `--shell`, so stage v4.0.11's `src/cvc/ariadne/components/shell.ari` as a file
       and make it the page's `src`, with `args: ["--catalog", "apps.json", "--open", "<slugs>"]`;
     - `preload` lists `apps.json` and every document the apps use: nicotina's share/nicotina
       `.ari` files and `fleet.policy`, and this app's;
     - `apps.json` is `{"demos": [{slug, title, desc, doc}, …]}`, one entry for nicotina and one
       for the hub app;
     - 4.0.11 gives catalog apps no argv (libcvc 4.0.12 will), so the catalog entry stays
       `nicotina/main.ari` and main.ari reads `nicotina/shell_entry.json` itself
       (`{"instance": "<origin>"}`; `sites`, `start` and `user` optional). build.sh writes that
       file beside main.ari and preloads it. Run with no arguments, main.ari takes each missing
       one from the file, then from its defaults (instance https://tx.wtf, start feed). Run with
       arguments, it ignores the file. There's no wrapper document: in 4.0.11 a document that
       `load:`s main.ari warns that "the fragment's args: is ignored";
     - the credential name is `txwtf.` plus the host, with `:` and other non-name characters made
       `-` (hashed past 64 characters): `localhost:8765` is `txwtf.localhost-8765`. So a host with
       a port has a name. build.sh's comment saying otherwise is out of date.
4. **Sign-in events (N5b)** from the app's own session.ari copy (8.2), replacing the
   `sessions.site.state` watch, and the direct dm.ari load removed. This needs nicotina N7b, and
   main.ari reading `shell_entry.json`.
5. **The release;** the deploy is Joe's word in the deploy session.

Shell gaps found on arigl-web go to ws:libcvc as issues (the shell owners), not worked around in
sublevels.

### 8.5 Mounted apps get their own relay (transfix/libcvc#1715, for 0.3.8)

Through 0.3.7 the hub view had to be the shell's own window. In libcvc 4.0.11 and 4.0.12 a mounted
app can't read the relay's mirror (client/README.md). transfix/libcvc#1715, which fixes #1683,
removes that limit. Joe chose the real shell for 0.3.8 (2026-12-04), so steps 2–4 of 8.3 go ahead
once a libcvc and arigl-web release carries it.

**What the libcvc fix provides:**
- A `mounts:` entry or catalog app's own `relay:` block is honoured. Its mirrors are linked
  read-only under `includes.<as>`, and `relay.status` and `relay.joins` are written at
  `includes.<as>.relay`, which reads `not joined` after the app closes.
- A `local` app (every catalog entry) **shares** a connection when the relay, room, CA, token or
  credential, and its principal's network all match. Otherwise it gets its own. A sandboxed app
  (`file:`, `remote:`) always gets its own, and `env:`, `file:` and `password:` tokens refuse its
  mount.
- `room-call` goes through the calling app's own connection, and answers `unavailable` while that
  connection isn't joined. It never falls back to the host's. An app with no `relay:` block uses
  the document's.
- The shell's Windows menu lists a repeated mount's windows per instance ("tx.wtf: Sign in"), and
  picking one opens and raises it.

**What changes in sublevels-client:**
- **The hub app is a catalog entry** with its own `relay:` block (room, path, origin as today). Its
  views bind `includes.<as>.sublevels.hubs.main.*` (or the app's own scope, whichever libcvc
  documents as what the app sees), not the document's mirror. Its "Waiting for the hub…" line keys
  on `relay.status` in its own scope.
- **The admin console** keeps needing room-call only. It must call through the hub app's
  connection. Either give it the hub app's `relay:` block, so the connection is shared because
  everything matches, or show that a nested mount with no block uses its parent app's connection
  rather than the shell document's, which has none. Tested either way, as an admin and as a
  non-admin.
- **#135's workaround goes:** nicotina's windows raised for its first 3 s, and Views › TX.WTF. The
  shell's Windows menu replaces them. nicotina's `--nicotina_app` nested mount and
  `nicotina/shell_entry.json` go too: nicotina becomes a sibling catalog entry (8.3 step 3).
- **Sign-in stays one:** the hub app joins as a guest. It watches `txwtf.<host>` (8.2) to link and
  unlink, as today. Its relay block carries no credential, so it never waits for a sign-in, and
  nicotina's sign-in never moves the hub app's connection.
- **The pins:** the `sublevels-client` recipe and `client/web/build.sh` require the libcvc and
  arigl-web release carrying #1715 (4.0.13 or a `+cvc` build; named when it is cut). The 4.0.11
  `shell.ari` staging and the N7b wrapper go once that release gives catalog apps argv and
  `--shell`.

**Limits to keep in mind** (from #1715):
- Two relays whose rooms share a name meet at `conf.rooms.<room>`.
- When a shared link adds a namespace it redials once, which ends calls in flight on it as
  `unavailable`. The admin console retries its first read once.

**Tests:** 8.4 as written, plus:
- `relay.status` for the hub app reaching `joined` while nicotina's entry has no relay;
- the admin console's room-call working after nicotina signs in and out;
- the Windows menu raising nicotina's Sign in window over the hub app's.

**As built** (2026-12-05, against a build of #1715's branch, 647b9d9, whose CMakeLists says 4.0.12;
the merge, master a576e4d, carries the same change, and master and the release with it are
**4.0.13**. The pins and `shell_apps.ari`'s `min_libcvc` move to 4.0.13 when it is published):
- The hub app is a catalog entry and **shares the shell's connection** (`sublevels shares …,
  mirroring sublevels`). Inside it the mirror and `relay.status` sit at its own root, so its views
  are unchanged (`sublevels.hubs.main.*`).
- **The catalog still passes no argv**, and a mount's published `args.*` are read-only. app.ari
  copies its effective arguments into `cfg.*`: an argument, else `sublevels_entry.json`'s
  (`instance`, `shell`, `open_admin`). That libcvc now publishes `args:` defaults to a mount, so
  nicotina's main.ari needed `shell_entry.json` to win whenever no argv arrives (nicotina's
  `fix/shell-entry-argv`).
- **The admin console** calls through the hub app's connection, which is the shell's. Tested as an
  admin, a user and a guest (`client/tests/shell_apps.ari`). It was first a nested mount with no
  `relay:` block (admin_app.ari); since #150 it is a window of the hub app's own (the admin
  components), so it is no application and the menu bar has no "Hub admin" title.
  It now opens on demand: Hub admin (header button and Views menu item) shows only for ops and
  admins.
- **The page's src must be a staged `shell.ari`** (`build.sh --shell-doc`). With
  `cvc://components/shell.ari` as the src, arigl-web fetches none of the page's files, `app.policy`
  included.
- **A mounted app's `print` reaches the browser console** (web_smoke reads it), but not `ari
  snapshot`'s output: shell tests use `ari test` on the mounts' state.
- **Gone:** #135's raise workaround and Views › TX.WTF (the shell's Windows menu lists nicotina's
  windows per site), `--nicotina_app`, the direct dm.ari load and its DM test, and the maximized
  central window (in the shell it would cover nicotina's).
- **The native launcher runs the shell too** (`sublevels-client app`, Joe 2026-12-05): it copies the
  apps into a work tree, nicotina's included (its `shell_entry.json` sits beside main.ari, since a
  document's data: files resolve beside its real path), writes the catalog and both entry files, and
  runs the installed `PREFIX/share/libcvc/ariadne/components/shell.ari` (`--shell-doc` to name
  another). `ari` can't open `cvc://components/shell.ari` directly.
- **CI until 4.0.13:** no published arigl-web or libcvc carries #1715 yet (v4.0.12 is the commit
  before it). The client job's `ARIGL_WEB` names the arigl-web; below 4.0.13 web_smoke is skipped
  with a warning annotation, and app.sh skips the shell and launcher checks (their `ari` fails
  shell_apps.ari's `min_libcvc`). **Green CI there doesn't mean a working page:** deployed with
  4.0.11 or 4.0.12, the hub app gets no relay. Pinning 4.0.13 (`ARIGL_WEB`, the deps, the recipes,
  `min_libcvc`) turns the checks back on.
- **The shell's menus from libcvc 4.0.14 (SH19, transfix/libcvc#1732):** the bar is Apps, Settings,
  Help, Windows.
  - Each running application is a submenu of Apps. The hub app's Views menu is `role: app`, so
    Apps › sublevels holds Hub, Public hubs, Files and Messages (and Hub admin for ops and admins)
    straight in it, then the shell's Bring to front, Permissions..., Restart, Quit and Close
    sublevels. Run alone, the hub app's bar is still Views.
  - The hub app has no Quit of its own, so it has none to hide while mounted (`ariadne.mounted`).
    nicotina hides its own (nicotina#83).
  - The Windows menu groups windows per application, under a header: the shell's own, then
    sublevels (sublevels, Sign in, Hub admin), then nicotina's per site
    (`nicotina › <site>`: nicotina, Sign in, Site, …: its windows' labels, nicotina#96; with
    transfix/libcvc#2197 their titles, such as "Sign in to <site> (<host>)"). The hub app's line for
    a name refused for want of a sign-in points at "Sign in", which both start with.
  - app.sh checks Apps › sublevels natively (FTXUI). web_smoke walks the Windows menu half a row
    at a time to reach nicotina's Sign in. arigl-web's page report of the menus it drew
    (`ariadneWeb.watchUi`, transfix/libcvc#1779) came after 4.0.14.

### 8.4 Tests

- **An arigl-web smoke** against a real local hub with embedded TX.WTF (`guesthub.sh`), headless
  Chrome:
  - the header shows the hub's name;
  - Sign in opens, takes the stub user's password and links the relay connection ("You are" changes
    to the account);
  - nicotina's feed renders its first post.

  Clicks are held over two frames, and the test waits out the loading overlay, which lingers a
  few seconds after load and eats the first clicks.
- **`ari snapshot`** of the shell layout (FTXUI and tvision), with the two entries open.
- **nicotina's `tests/shell.sh`** form, from their side, unchanged.
- The current `tests/run.sh` and `tests/app.sh` keep passing through step 1; steps 2–4 move them to
  start the shell.

### 8.5 The layout pass (§6), now that nicotina runs beside the hub

LAYOUT §1 wants one central area that shows one view at a time, with the open views in a views
panel (a tab bar or a side list), not stacked windows. On libcvc 4.0.11 that splits in two:

- **The hub app's own views become tabs of one central window.** That covers the hub (today's hub
  view), Public hubs and Messages (the NMDC conversations).
  - The `sublevels` window fills the work area under the menu bar: `pos: [0, 0]`, the work area's
    size, no title-bar stacking.
  - Its first row is the views panel, a tab group with one tab per view.
  - Public hubs and Messages stop being `visible_when` windows at `[80-120, 50-90]`. Their
    buttons in the header select the tab instead (`view.tab`), and the menu bar gets a **Views**
    menu listing the same tabs (LAYOUT §1's Views menu).
  - The Messages tab label carries an unread count when the conversations index has one.
  - The header (Hub connection, You are, the name editor) shrinks to one line above the tabs.
- **Applications stay windows.** nicotina's windows (sign-in, feed, DMs) and the admin console are
  mounted applications. A host can't put another application's window into its own tab: §4.4 moves
  only scenes between a window and the main view. So:
  - they keep their own windows, listed in the menu bar under their application menus (nicotina,
    Hub admin), with the shell's Windows menu to raise them;
  - the hub app gives nicotina a starting place clear of the central area's chat, the right third
    (`apps.nicotina` window placement, if 4.0.11 honours one; else nicotina's own `pos:`);
  - the admin console opens maximized over the central area when an admin picks Hub admin, and
    closes back to it, rather than floating at its own corner.
- **The mount-runs-only-while-shown rule (libcvc#1658)** doesn't touch the tabs, which are this
  app's own widgets. Messages' TX.WTF part goes with the direct dm.ari load (§8.3 step 4), since
  nicotina's own DMs replace it.
- **Later, not in this pass:** the transfers panel and the status bar (LAYOUT §1) come with C3's
  transfers. The tools toolbar comes with search.

**Shape of the shell:** unchanged. The hub app stays the top-level document holding nicotina and
the admin console as applications (8.2). The pass is within its own windows.

**Asks of libcvc** (filed only if the pass needs them):
- a placement for a mounted application's first window (a `pos`/`size` hint on the mount);
- tab labels bound to state, for the unread mark. If the pass finds labels static, the mark goes in
  the tab's first line instead.

**Tests:**
- `ari snapshot` of the central window with each tab (Hub, Public hubs, Messages), in FTXUI and
  tvision;
- the app tests keep their checks, now through the tabs;
- web_smoke.py's sign-in positions are re-measured if nicotina's window moves.

## 7. Decisions (Joe, 2026-11-26)

All taken as proposed.

| # | Question | Decided |
|---|---|---|
| CU-D1 | The layout reference | eiskaltdcpp-qt6, through a black-box layout spec (§2). Nothing converted from its source enters sublevels. |
| CU-D2 | cyconv's part | its widget gap list drives U1-U7 as shared libcvc work. Its converter runs only on the spec side, when it exists. The client doesn't wait for it. |
| CU-D3 | Where the components live | `client/` in cy-pca/sublevels, as `cvc://components/sublevels/*`, shipped by the `sublevels-client` cvcpkg package with its own launcher. **It depends on nicotina's and cyprty's component packages, never the reverse** (Joe's correction, 2026-11-26). This needs nicotina and cyprty to ship their views as mountable components, which is a follow-up in their repos. |
| CU-D4 | Order | C1 (the admin console) first, then the native hub views |
| CU-D5 | Composition | the sublevels app mounts nicotina's TX.WTF views and cyprty's conference views beside its own, through libcvc's app shell (the mounts work under way in libcvc, "SH1") |
| CU-D6 | Conversations | one list with a source badge on each conversation; no automatic merging of a person's NMDC and TX.WTF conversations. **Amended by D21's C-D5 (2026-12-09):** one set of DMs, TX.WTF's conversations the store; the hub bridges an NMDC user's PMs to the TX.WTF DM between the same two identities (DM3), which is the only merging. §4.3 |
| CU-D7 | Naming the site a user signs in to (Joe, 2026-12-12) | by its host, never "TX.WTF": "Signed in to thistledown.sublevels.net as tfx". The app takes it from the session's own site (`sessions.site.host`, nicotina's session.ari), so a federated sign-in names its home site and, before a sign-in, the site it goes to. The hub's lines (the bot's, the admin console's) name its own TX.WTF by `TXWTF_LOCAL_DOMAIN`, else a separate one's URL host, else the host of `SUBLEVELS_PUBLIC_ADDRESS` (P2 §4). With no host, a line says "your account's site" or names none. In the shell, nicotina's app is titled by its site's host too (Apps › thistledown.sublevels.net; build.sh, bin/sublevels-client). Code, docs and settings keep the name TX.WTF. |
