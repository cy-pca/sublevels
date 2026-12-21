# C-S. The client's state model

Sources: docs/CLIENT_UI.md §3 (the decision: one state model, two adapters); spec/client/LAYOUT.md
(what each view shows); spec/nmdc/ P1-P10; [D-6], [D-9], [D-13], [D-14].

Every client view binds to a local state tree rooted at `sublevels.client`. Adapters write it, and
the views read it and send actions:
- the **native** adapter, for sublevels hubs over arisrvx;
- the **vanilla** adapter, for NMDC hubs over libcvc's client net engine;
- the **fake** adapter, from fixtures, for tests.

No view reads an adapter directly, so a view behaves the same whatever the hub.

**Hub roots** (2026-11-30, when C2 began). A hub's subtree (LAYOUT §2: `name` … `users`, `chat`,
`menus`) is defined by its **shape**, not by one path:
- **The view is given the root.** A hub view takes the hub's root as a mount argument, and binds
  every path under it.
- **The native adapter's root** is the hub's own published mirror, `sublevels.hubs.<h>`, which
  the hub writes in this shape (`users.rows`, `share_total` and so on). Nothing copies rows each
  frame, since a copy costs steps.
- **The vanilla adapter's root** (C4) is `sublevels.client.hubs.<h>`, which it writes in the same
  shape.
- **The rule that stays:** a view never reads anything outside the root it was given, and the
  fixtures (the fake adapter) are trees in the same shape. So a view still behaves the same
  whatever the hub.

## Conventions

- **Rows** are state arrays as libcvc's `list:` and the planned `table:` (U1) bind them: the count
  at the path, and row `i`'s fields at `<path>.<i>.<field>`, with `current` (the selected index, or
  `-1`) and `rev` (bumped on every change, the one leaf a view watches).
- **Sizes** are bytes, as decimal text. **Speeds** are bytes a second. **Times** are UTC ISO 8601.
  **Progress** is 0 to 1.
- **Ids.** `<h>` is a hub key, a state name made from the hub's address (as nicotina makes site keys:
  every character other than a letter or digit becomes `_`). `<u>` is a user key within a hub (the
  nick, made into a state name the same way, with the exact nick in the row).
- **Actions** are calls: `(sublevels-act "<verb>" args…)`, routed to the adapter that owns the hub.
  They are listed per section. An action's result, or its error, comes back as a write under
  `sublevels.client.events` (a ring of the last 64), which the status bar and notifications read.

## The tree

### Session and status

| Path | Holds |
|---|---|
| `me.{nick, description, email, mode, away, away_message}` | the user's own settings (mode: `active`, `passive` or `relay`, D6) |
| `me.{signed_in, account, guest_name, client_id}` | `signed_in` is `0` for a guest (who can chat, message and rename) and `1` once signed in to TX.WTF; `guest_name` is the default `guest-<4 hex>` from the client id |
| `status.{hubs_normal, hubs_registered, hubs_op, up_speed, down_speed, up_total, down_total, free_space, hashing}` | the status bar (LAYOUT §1). The three hub counts are every online hub's `my_class` summed, relay hubs included, and are what the client's tag says as `H:` (docs/CLIENT_MULTIHUB.md §8) |
| `views` (rows: `kind, key, title, unread`) | the open views (LAYOUT §1's views panel), with `current` |
| `events` (rows: `time, level, text, view`) | results, errors and notices |

### Hubs (LAYOUT §2)

| Path | Holds |
|---|---|
| `hubs` (rows: `key, address, name, state`) | connected and connecting hubs |
| `hubs.<h>.{address, name, topic, users_count, share_total, tls, keyprint, state, last_status, my_state}` | one hub. `state`: `connecting`, `login`, `online`, `redirect`, `disconnected` |
| `hubs.<h>.{via, software, encoding, my_class}` | how the hub is reached: `relay` (a sublevels hub's relay, the native adapter) or `nmdc` (the vanilla adapter); the hub's software from its `$Lock`'s `Pk`; the code page in use; and this user's class there, `normal`, `registered` or `op` (docs/CLIENT_MULTIHUB.md §8) |
| `hubs.<h>.sublevels.{version, relay, room, txwtf}` | for a hub whose `$Lock` says `Pk=sublevels`: what its `/.well-known/sublevels` says (docs/CLIENT_MULTIHUB.md §3); absent for any other hub, whose TX.WTF features are then off |
| `hubs.<h>.{motd, rules}` | the hub's documents (D9) |
| `<root>.users` (rows; the native root binds `sublevels.hubs.<h>.users.rows`) | `nick, description, tag, client, version, connection, email, share, ip, country, mode, tls, op, bot, account, via, away` |
| `hubs.<h>.chat` | the main chat, paged as libcvc's ARIADNE_CHAT pages a room's: `head`, `first`, and `m.<seq>` = `{seq, time, nick, text, kind}`, with kind `chat`, `me`, `status` or `bot` |
| `hubs.<h>.menus` (rows: `context, title, command`) | the hub's `$UserCommand` items (P6 §5) |
| `hubs.<h>.bridge.{room, people}` | the conference room a bridged hub joins (#17), for "join the room" |

**As the vanilla adapter writes it** (S3, `components/sublevels/nmdc.ari`, P13):
- **The row:** `nick, description, tag, software, mode, slots, hubs, connection, email, share, share_exact, tls, op` (op: `op`, `bot` or empty). A node costs, so no more (docs/CLIENT_MULTIHUB.md §10).
- **The chat** is `chat.lines` alone, the last 100, as the hub view binds it.
- **Besides the hub's fields:**

| Path | Holds |
|---|---|
| `hubs.<h>.{asks_password, password_note}` | `"1"` while the hub waits for a password (P13 §2 step 6), and the line to show where it is asked |
| `hubs.<h>.redirect_to` | where a redirect not yet followed points (`state` is `redirect`) |
| `hubs.<h>.my_ip` | the address the hub sees for this client (`$UserIP`) |
| `hubs.<h>.pms.c.<k>.{nick, lines, unread, last}`, `hubs.<h>.pms.rows` (`key, nick, unread, last`), `pms.current` | the hub's private messages, in memory only, by a key from the nick |
| `hubs.<h>.search.{id, query, state, count, error}`, `hubs.<h>.search.rows` (`nick, file, path, size, size_exact, tth, kind, free_slots, total_slots`) | the hub's last search (P13 §7): its id (the search command's), P4 §1's query as sent, `waiting` or `sent`, and each `$SR` as a row, up to 1000; `kind` is `file` or `folder`, `path` its folder with `\` |

What only the adapter reads is at `sublevels.client.nmdc.<h>`.

Actions:
- `connect address [kp]`, `disconnect h`, `reconnect h`, `follow_redirect h`;
- `say h text`, `me h text`;
- `user_menu h u command`.

### Conversations (LAYOUT §3)

One set of DMs (D21's C-D5, docs/CALLS.md §4): TX.WTF's conversations are the store, and every other
way of writing privately joins them (docs/CLIENT_DMS.md). So a conversation's key is its TX.WTF
conversation id, and `source` says how its other side takes part: `txwtf` (an account, through
TX.WTF), `nmdc` (an NMDC user, through room DMs: DM2) or `conference`. From DM3 an NMDC user's
conversation is the TX.WTF one the hub bridges, and keeps `source: nmdc` as its mark.

| Path | Holds |
|---|---|
| `conversations` (rows: `key, source, peer, title, unread, last_time`) | every conversation. `source`: `nmdc`, `txwtf` or `conference` |
| `conversations.<c>` | the messages, paged as chat is, plus `{peer, hub, e2ee, group}` (`e2ee` only for `txwtf`, and never with an NMDC member) |

**As built (DM1, the hub app's Messages tab, `components/sublevels/messages.ari`):** the TX.WTF
conversations, from the session the app keeps with nicotina's `session.ari` at `sessions.site`
(its `dm.rows`, `dm.unread`, `dm.count` and `news.items`, COMPONENTS.md 3.2 there), into:

| Path | Holds |
|---|---|
| `dms.rows` (rows: `id, mark, title, at`) | the conversations, the latest first: `mark` is `●` for an unread one, `title` the person (`username (name)`) or `Group: <name> (<members>)` |
| `dms.head` | how many, and how many unread |
| `dms.conv.{id, peer, username, group, encrypted, title, sub, can_send, note}` | the conversation shown |
| `dms.thread` | its messages, oldest first, as lines |
| `dms.who.<user id>.{username, name}`, `dms.convs.<id>.{group, name, peer, encrypted, members}` | what TX.WTF said of each, asked once a run |
| `dms.e2ee.{line, cmd, id, text}` | the encrypted conversations' fragment (`dm_e2ee.ari`): what this host does with them, and what it is asked |
| `dms.cmd`, `dms.arg` | a widget's ask: `open` (a conversation id, `n:<pid>` for an NMDC user's, or `p:<hub>:<key>` for a plain hub's: the vanilla adapter's `hubs.<h>.pms`, in `dms.rows` as "<nick> · <hub>"), `send`, `with` (a TX.WTF user id: the 1:1, made if need be), `nwith` (an NMDC user's nick), `refresh`, `back` |
| `dms.count` | the unread conversations of both kinds, which Views › Messages shows |
| `dms.nrows` (rows: `id, mark, title, at`), `dms.nunread`, `dms.nrev` | NMDC users' conversations (DM2, `dm_nmdc.ari`): `id` is `n:<their bridged pid>`, `title` "<nick> · NMDC" |
| `dms.nroom`, `dms.nroom_name`, `dms.nmdc_ready` | the room-join handle on the app's relay, the hub's room, and `"1"` once joined |
| `dms.nseen.<pid>`, `dms.nknown.<pid>`, `dms.nname.<pid>` | per NMDC conversation: the last seq read here, the last taken for a notification, the nick |
| `dms.ncmd`, `dms.narg`, `dms.ntext` | what `messages.ari` hands `dm_nmdc.ari`: `open`, `with`, `send` |

A user row's `account` (above) is the TX.WTF user id the hub publishes for a `txwtf:` principal
only. A native client reads it beside the rows, at `sublevels.hubs.<h>.users.rows_accounts.<i>`
(row `i`'s), which the relay sends signed-in connections only (server/src/sublevels/scope.py), and
which the hub writes only where the relay scopes reads; an older hub put it in the row. It is
published for:
- a TX.WTF login over NMDC;
- a DC proxy;
- a relay connection whose own whoami acts as one. It counts only when the relay's record of it
  (`ctx.client`, a device's, not a connection's) is verified and has that one connection open
  (docs/CLIENT_DMS.md, DM1 as built).

It is left out for a guest and a hub account. Every relay client sees it, a signed-in user's
guest-named row included. The Users tab's Message takes it. An NMDC user's row also carries `via:
"nmdc"` (DM2): Message writes to them over room DMs instead.

An NMDC conversation with a hub's user arrives over room DMs (P3 §5). The adapter shows it as
source `nmdc`, with the NMDC nick that the bridge carries as `peer`, and no `[room]` prefix. Until
DM3 the app keeps those messages itself; the hub keeps none.

An NMDC hub reached by the vanilla adapter has no TX.WTF to keep its private messages: they are
conversations of source `nmdc` with their `hub`, kept in memory only (a local log, off by default,
is later; docs/CLIENT_MULTIHUB.md §4).

Actions: `pm h u text` (NMDC), and `dm c text`, which routes by the conversation's source. TX.WTF
DMs are read and written by the app itself (DM1), with the session's credential.

### Search (LAYOUT §4)

| Path | Holds |
|---|---|
| `searches` (rows: `key, terms, type, state, results_count`) | open searches |
| `searches.<s>.query.{terms, type, size, size_unit, size_mode, free_slots_only, hubs}` | the query |
| `searches.<s>.results` (rows) | `tth, count, file, ext, size, path, nick, hub, free_slots, total_slots, ip, host`. Rows of one TTH are consecutive, and `count` is set on the first row of a group |

Actions: `search s`, `stop s`, `clear s`, `download s i [to]`, `download_folder s i`, `get_list s i`,
`alternates s i`.

### File lists (LAYOUT §5)

| Path | Holds |
|---|---|
| `filelists` (rows: `key, nick, hub, state, size`) | browsed lists. `state`: `queued`, `downloading`, `loaded`, `error` |
| `filelists.<f>.tree` | the folders, nested: `name`, `size`, `files_count`, and `children` (rows), loaded as a node opens (U2) |
| `filelists.<f>.files` (rows) | the selected folder's files: `name, size, tth, bitrate, resolution, video, audio, downloaded, shared` |
| `filelists.<f>.{path, history}` | navigation |

Actions: `open_folder f path`, `download_file f i [to]`, `download_dir f path [to]`, `match f`.

### Transfers, queue and finished (LAYOUT §6-§8)

| Path | Holds |
|---|---|
| `transfers` (rows) | `id, direction, user, hub, file, size, progress, speed, time_left, status, flags, host, ip, encryption, mode` |
| `queue` (rows, nested by target folder) | `target, name, status, size, downloaded, priority, sources, errors, added` |
| `queue_users` (rows) | `nick, hub, files, waiting_since` |
| `finished.{downloads, uploads}` (rows) | `file, path, size, user, time, speed, checksum` |

Actions: `force t`, `close t`, `priority q p`, `move q to`, `remove q`, `add_source q h u`,
`remove_source q u`, `open_finished x`, `clear_finished kind`.

### Share (CLIENT_UI §4.7)

| Path | Holds |
|---|---|
| `share.roots` (rows: `name, folder, size, files`) | the share folders, as host-held folder handles (U6, X5) |
| `share.{size, files, hashing.{file, done, total, speed}}` | totals and hashing progress (X6) |

Actions: `add_root`, `remove_root r`, `rename_root r name`, `refresh`.

### Hub lists and favorites (LAYOUT §9)

| Path | Holds |
|---|---|
| `hublists.sources` (rows: `url, name, state, fetched, count`) | the configured lists (P10 §4's XML) |
| `hublists.hubs` (rows) | `name, description, users, address, country, shared, minshare, minslots, maxhubs, maxusers, reliability, rating, tls, kp, source` |
| `hublists.res` (a paged table: `sort`, `offset`, `count`, `total`, `rows.<i>`, `all`), `hublists.sel`, `hublists.d.*`, `hublists.line`, `hublists.count_line`, `hublists.titles` | as built (`hublists.ari`): the shown list's hubs a page at a time, sorted by users (`users_n`), each row's `key` its link; the selected hub and its details; where the lists come from and when the list was fetched; "3 of 412 hubs"; the lists' titles for the pick |
| `favorites.hubs` (rows) | `autoconnect, name, description, address, nick, asks_password, my_description, encoding, via, relay, txwtf` (`via`, `relay` and `txwtf`: how the hub was last reached, §3 of docs/CLIENT_MULTIHUB.md). A password is never kept, in state, settings or a log: libcvc has no host-held store for one, so a favorite that needs one asks at each connect (`asks_password`) |
| `favorites.kept`, `favorites.count`, `favorites.note` | as built (`hubs.ari`): the favorites' JSON, which the app's `saved:` keeps (the rows are drawn from it), their number, and the last add's line. Each favorite: `name, address, description, nick, encoding, autoconnect, asks_password` |
| `favorites.users` (rows) | `nick, hub, last_seen, description` |

Actions: `fetch_lists`, `connect_listed i`, `favorite_listed i`, `favorite_save i`,
`favorite_remove i`.

### The app's views (as built: `nav.ari`, `app.ari`)

| Path | Holds |
|---|---|
| `ui.view` | the view shown: `Hub`, `Hubs`, `Public hubs`, `Files` or `Messages`. The view bar, the Views menu and the start-view rule set it |
| `ui.hub` | the hub the Hub view shows: `""` for the relay's, else a plain hub's key |
| `view.<hub>.tab` | a hub view's own: `Chat` (also when unset), `Users`, `Message of the day` or `Rules` |
| `ui.icons` | `"1"` where the window draws emoji and isn't a terminal: the bars and some actions are emoji with their words as tooltips. Elsewhere they are words |
| `ui.admin_want` | the bar's Hub admin, for the app to open its console (an op's or an admin's only) |
| `cfg.no_relay`, `ui.relay_why`, `ui.relay_line`, `me.was_joined` | no sublevels hub's relay this run (the launcher's `--no_relay 1`); why what needs the relay is off ("needs a sublevels hub's relay", or "the hub's relay isn't connected" once a joined one is lost), for the controls' tooltips; the same in words; whether the relay was ever joined |
| `cfg.nick`, `me.nick` | the launcher's `--nick`: a plain hub's nick where no favorite gives one |

The lists come from a sublevels hub (`GET /hublists`, `/hublists/<name>.json`: by name, never a
URL), the page's own in a browser and a setting natively (thistledown by default), until the DSL
reads `hublist.xml.bz2` itself (libcvc X3, X4).

### Admin (CLIENT_UI §4.9, sublevels hubs only)

`admin.<h>`, written only for a user with the `op` or `admin` role on hub `<h>`, from the hub's
admin API and room-call functions (P6 §6):

| Path | Holds |
|---|---|
| `admin.<h>.settings.*` | name, topic, description, `bot_nick`, `bot_description` (P3 §4), limits, TLS and keyprint, transport; editable by `admin` only |
| `admin.<h>.docs.{motd, rules}` | the documents' text, for the editors |
| `admin.<h>.hublists` (rows) | P9's targets and their last results |
| `admin.<h>.policy.*` | the location policy (D12) |
| `admin.<h>.bans` (rows) | `target, start, end, reason, by` (P6 §4) |
| `admin.<h>.oplog` (rows) | P6 §7's log |
| `admin.<h>.connections` (rows) | D13's connection log, paged |
| `admin.<h>.stats` | D14's series, as `chart:` binds them |
| `admin.<h>.online` (rows) | the users online, with the `users` columns and `client_id` |

Actions (role-gated, as P6 §6): `kick h u reason`, `redirect h u address reason`,
`ban h target duration reason`, `unban h target`, `set h key value`, `save_doc h which text`,
`register_lists h`.

**People and geography** (P11 §6.3-§6.5; built in cy-pca/sublevels#68). These sit beside
`admin.<h>`, so refreshing the console's subtree leaves them alone. Every field is text, and times are
ISO 8601. A person is `account:<name>` once logged in, otherwise `id:<client id>` (a guest is its
client id). An account's machines are its client ids. Operators and admins both see addresses.

| Path | Holds |
|---|---|
| `admin_people.<h>.{query, kept}` and `.rows` | a people search: `key, kind (account or guest), online, nick, account, client_id, address, country, city, client, logins, machines, addresses, first_seen, last_seen` |
| `admin_person.<h>.{key, total, offset}` | one person, and the page of their history shown |
| `admin_person.<h>.online` (rows) | that person's live connections |
| `admin_person.<h>.history` (rows) | `opened, closed, nick, account, client_id, address, country, city, client, version, protocol, close_reason` |
| `admin_person.<h>.{machines, addresses, nicks, accounts}` (rows) | `value, logins, first_seen, last_seen, country, client` |
| `admin_geo.<h>.{days, attribution}` | the window in days, and the GeoLite2 attribution line |
| `admin_geo.<h>.online.{users, countries, cities}` | now: users, `countries` rows (`country, users`), `cities` rows (`country, region, city, users`) |
| `admin_geo.<h>.online.asns` (rows) | `asn, asn_org, users`. Absent without the ASN database (P11 §6.5) |
| `admin_geo.<h>.history.{logins, people, countries, regions, cities}` | over the window: totals, and rows of `country, region, city, logins, people, bytes` |
| `admin_geo.<h>.history.asns` (rows) | `asn, asn_org, logins, people, client_ids, bytes`. Absent without the ASN database, or with no ASN rows in the log |

**Live snapshots** (P11 §6.1; built in #69), every field text:

| Path | Holds |
|---|---|
| `admin.<h>.stats.live.totals` | `users, max_users, ops, bots, share, average_share, name, uptime` |
| `admin.<h>.stats.live.share` | `total, mean, median, max, max_nick, min, zero` |
| `admin.<h>.stats.live.modes` | `active, passive, socks5, unknown, relay` |
| `admin.<h>.stats.live.{country_count, clone_groups, asn}` | counts, and `asn` = `on` or `off` (whether the ASN database is installed) |
| `admin.<h>.stats.live.{countries, regions, cities, asns}` (rows) | `key, users, share`; an unknown key is `(unknown)`; `asns` is absent without the ASN database |
| `admin.<h>.stats.live.addresses` (rows) | `address, users, nicks, clone` (`clone` or empty) |

The hub serves the public part (totals, share, country_count, and `live` and `countries` in TX.WTF's
`/stats/public` shape, P11 §6.6) at `GET /stats/live`, and the full set to operators at `GET /admin/stats/live`. The ASN database is set with
`--geoip-asn-db` / `SUBLEVELS_GEOIP_ASN_DB`.

Actions: `people h TEXT` (search), `person h KEY` (`account:`, `id:`, `ip:` or `nick:`),
`geo h DAYS`.

## The fake adapter

`client/tests/fixtures/*.json` hold trees in this shape, and the fake adapter writes them, then
answers actions from a script. Each view's `ari snapshot` test loads a fixture, so views are tested
in the terminal and in `arigl` with no hub, network or host features.
