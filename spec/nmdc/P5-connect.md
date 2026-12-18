# P5. Connection signalling

Sources: [NMDC] §4.2.1, §4.4.3, §4.4.4, §4.6.10, §4.6.18, §4.6.19; [ADC-EXT] §3.9 (NATT); [D-6]; [CAP-ncdc-1.23.1], [CAP-airdcpp-2.14.0].

The hub only passes connection requests between users. The connection itself, and every transfer,
is client to client (P8), or for native users relay mode [D-6].

## 1. `$ConnectToMe`

`$ConnectToMe <remote> <ip>:<port>[S]|`

The sender is listening on `ip:port` and asks `<remote>` to connect to it. An `S` after the port
means the listener speaks TLS (the `TLS` feature [NMDC] §4.6.19).

- **`<remote>`** MUST be an online user other than the sender, and not a bot. Otherwise the request
  is dropped.
- **The address** MUST be the sender's own [NMDC] §4.2.1. The hub replaces it with the address it
  sees for the connection, and keeps the port and suffix. A port that is not 1 to 65535 drops the
  request.
- **The suffix.** `S` is kept. Other single-letter suffixes are kept as they are, because clients
  use them for NAT traversal (To capture).
- The hub forwards the request, with the rewritten address, to `<remote>` only.
- **Older and newer forms.** [NMDC] records a form with the sender's nick before `<remote>`
  (`$ConnectToMe <sender> <remote> <ip>:<port>|`). The hub accepts it, checks that `<sender>` equals
  the connection's nick, and forwards it in the same form.

## 2. `$RevConnectToMe`

`$RevConnectToMe <sender> <remote>|`

A passive sender asks `<remote>` to send it a `$ConnectToMe`.

- `<sender>` MUST equal the connection's nick, and `<remote>` MUST be an online user other than the
  sender, and not a bot. Otherwise the request is dropped.
- **Both passive.** If both users' modes are passive (P2 §5), neither can accept a connection. The
  hub does not forward the request, and sends the sender one bot line saying the other user is also
  passive. The exception: if both users signal NAT traversal support (To capture), the hub forwards
  the request.
- Otherwise the hub forwards the request, unchanged, to `<remote>` only.

## 3. Limits

- A user may send at most 20 `$ConnectToMe` and `$RevConnectToMe` in 10 s, with at most 5 to the
  same remote user. Requests over the limit are dropped.
- These limits stop a user from flooding another; the address rewrite (§1) stops a user from aiming
  other clients at a third party [NMDC] §4.2.1.

## 4. IPv6 and the mode field

- With the `IP64` feature [NMDC] §4.6.18, a tag's mode is two characters, for IPv4 then IPv6, each
  `A`, `P`, `5`, or `N` (not supported).
- The hub's listeners take the families their listen address names. The defaults (`0.0.0.0:411`,
  `0.0.0.0:4111`, the proxy's `0.0.0.0:412`, the hub list's `0.0.0.0:2501`) are IPv4 only.
  `[::]:PORT` is IPv4 and IPv6 on that port (port 0 too): one dual-stack socket for the native
  engine and the DC proxy, one socket per family on the loop's own listeners and the hub list. Another IPv6 address is IPv6 only.
  An IPv4 peer on a dual-stack socket (`::ffff:a.b.c.d`) is taken as its IPv4 address.
- The address the hub writes into a request is the family of the sender's hub connection.
  Translating between families for dual-stack users, as [NMDC] describes, is not done in M1.
- The DC proxy (§6.4) gives a user on IPv6 its IPv6 address, when it has one, in `$ConnectToMe`
  and in the proxy's own searches, and answers an IPv6 searcher's active search by UDP over IPv6.
- `[::]` on a host whose kernel has no IPv6 listens on IPv4 alone.
- Limits, bans, client ids and clone groups count an IPv6 address as its /64 (P6 §3).

## 5. `$CTM` and `$RCTM`

The ACTM extension [NMDC] §4.6.10 replaces these commands with `$CTM` and `$RCTM`, which carry a
request id. Clients that use it must still answer the classic commands. The hub does not
advertise or forward ACTM in M1.

## 6. Native users: the DC proxy and relay mode (D20, docs/FILES.md)

**Status:** Draft (F0, 2026-12-06).

### 6.1 How NMDC users see a native user

- **Accounts:** a signed-in native user (an account, ID-D6) has a **DC proxy** on the hub (FILES
  §2.3). The proxy is **its own entry in the NMDC user list**, under the account's username. It is
  not the relay participant's entry, because the hub can't yet tie a registry entry to an account
  (transfix/libcvc#1657).
  - **Lifetime:** the proxy is created on the client's first `sublevels.files.*` call, and dropped
    90 s after the client's last call. `sublevels.whoami` and the files calls count as calls.
    While a download into the account's TX.WTF storage is still to do, it stays "away" instead
    (FU2, CLIENT_FILES Q1; the rules are in FILES §2.3):
    - It shares nothing until its client is back (Joe, 2026-12-11: "no sharing while
      offline"); it still downloads into TX.WTF storage (Q1).
    - Its account is checked every minute.
    - At most 32 proxies are away at once, with 4 downloads among them.
    - At startup the hub starts one for each account with such a download.
  - **One account's:** a proxy is one TX.WTF user id's. A principal of another user never gets it,
    even when its username folds to the same nick (TX.WTF's `Joe` and `joe`); while one is listed,
    the other's call is refused.
  - **In `$MyINFO`** (P2 §5) it is **active**:
  - tag `M:A`;
    - its slots, from the client's settings (`S:` in the tag);
    - its share size, from its share index (0 until F2);
    - flag 0x01, plus 0x10 for TLS when the proxy listener has TLS.
- **Guests, or proxy off** (Q4): passive with share 0, as before (P2 §8).
- **`$UserIP`** for a native user gives the hub's public address (`listed_address`), never the
  client's.

### 6.2 Signals to a native user

| From an NMDC user | The hub does |
|---|---|
| `$ConnectToMe <native> <ip>:<port>[S]` | Hands it to the native user's proxy. The proxy connects out to `<ip>:<port>`, over TLS with `S`, and speaks P8 as that user. The address has already been rewritten to the sender's IP (§1). The proxy never connects to private, loopback or link-local ranges, nor to metadata addresses. |
| `$RevConnectToMe <nmdc> <native>` | Answers on the native user's behalf: `$ConnectToMe <nmdc> <hub public address>:<proxy port>[S]`. The NMDC user connects in, and the proxy listener routes the connection (§6.3). |
| `$SR … <native>` (a result for a native user's search) | Passed to the native user's proxy, which forwards it to the client. |
| `$Search` | The native user's proxy is in the search groups. It answers from the client's share index: passive `$SR` through the hub, and active `$SR` over UDP from the hub's address. |

Limits (§3) apply to signals to and from a proxy as to any user. A proxy also has a per-account
connection cap and bandwidth cap that the operator can set (Q4).

### 6.3 Signals from a native user

- **The client asks its proxy, over the relay, for a download** (a TTH and a size, plus the source
  nick or several).
- **The proxy sends `$ConnectToMe <source> <proxy address>:<proxy port>[S]` to every source**,
  active or passive, and the source connects in (P8 §9.1). It doesn't connect out to download.
  - **`<proxy address>`** is `SUBLEVELS_DC_PROXY_ADDRESS`, or else the host of the hub's
    `public_address`, resolved.
  - Outbound connects happen only to answer an NMDC user's `$ConnectToMe` (§6.2), and only to
    addresses the hub rewrote.
- **The client's own searches** go out as the proxy's **active** `$Search <proxy address>:<port>
  <query>` (decided 2026-12-07). A passive search would reach only active users: a passive responder
  never answers a passive search (P8 §7.1), and P4 sends passive searches only to active users. The
  proxy is active, so it searches actively and finds files held by passive users too.
  - **Results:** active users and passive users both send `$SR` by UDP to the proxy's address and
    port, the **same port number as the TCP listener** (`SUBLEVELS_DC_PROXY_LISTEN`), and the proxy
    listens there for UDP. Results that come through the hub (a passive responder that sends via
    the hub) are accepted too.
  - **Routing a UDP `$SR` to its proxy:** match the result to the proxy that searched for those
    terms in the last 30 s, by the query and the responder's nick. If two proxies searched the same
    terms, both get it.
  - **Ops:** the proxy's port must be open for **UDP** as well as TCP on the hub's host.
  - **The hub's rewrite** (P4) doesn't apply to the proxy's own searches: their address is the
    proxy's.

### 6.4 The proxy listener

- **One TCP listener for every proxy, with TLS detected from the first byte (P7).** The port is
  configured, for example `SUBLEVELS_DC_PROXY_PORT`, default 412.
- **Routing an inbound connection to its proxy:**
  - read the remote's `$MyNick <nick>` (P8 §2);
  - match it against the `$ConnectToMe` the hub sent for a proxy to that nick in the last 60 s;
  - a proxy's pending request to a nick blocks a second proxy's request to the same nick until it
    is matched or expires, so a match is never ambiguous;
  - no match means the connection is closed after `$MyNick`.
- **Bytes:**
  - between the proxy and the client: over relay streams (libcvc X8);
  - between the proxy and TX.WTF storage, for server-readable locations: directly (FILES §2.5).

### 6.4a Settings

| Setting | Meaning | Default |
|---|---|---|
| `SUBLEVELS_DC_PROXY` | the proxy on or off (Q4); the operator can change it while the hub runs | on |
| `SUBLEVELS_DC_PROXY_LISTEN` | the listener's address and port; `[::]:412` for IPv4 and IPv6 (§4) | `0.0.0.0:412` |
| `SUBLEVELS_DC_PROXY_ADDRESS` | the address peers are told to connect to, or an IPv4 and an IPv6 one, comma-separated (`a.b.c.d:412,[v6]:412`); one without a port takes the listener's | the host of `public_address`, resolved for each family the listener takes |
| `SUBLEVELS_P2P_TLS` | `require` or `prefer` (P8 §10) | `require` |
| `SUBLEVELS_DC_PROXY_CHECK_ADDRESS` | an inbound peer must come from its hub address (P8 §2.2) | on |
| `SUBLEVELS_DC_PROXY_SLOTS`, `…_DOWNLOADS`, `…_CONNECTS`, `…_RATE` | per-account caps (Q4) | see SERVER_SETUP |
| `SUBLEVELS_DC_PROXY_ALLOW_PRIVATE` | tests and interop only: allow private and loopback peers; metadata addresses stay refused | off |

### 6.5 Between sublevels clients: relay mode

These are room-calls through the hub (relay mode, D6). The hub routes them and never carries the
bytes.

| Call | From | Args | The hub does |
|---|---|---|---|
| `sublevels.files.search` | client | `{query, type, size, tth?}` | Routes it to every online participant who shares, through that participant's proxy index, and to NMDC users as the proxy's active `$Search` (§6.3). Answers `{id}`; the results are read with `sublevels.files.results`. Ids come from one hub-wide counter that starts at a random point each run. Where the relay scopes reads (an authenticate hook: TX.WTF, or hub accounts), it answers `{id, path}` too, and pushes the search's results to `path`, `sublevels.files.<key>.search`, which only the caller's account's connections read (FU2c part 2, CLIENT_FILES): `id`; `n`, the batches so far; `batch.<i>`, each a JSON `{seq, rows}` of the rows changed since the last, whole, at most 100 and at most 4 batches a second, `seq` being `sublevels.files.results`'s cursor after them; `done` once the search's window is over; `full` after 200 batches, when the rest is read with `sublevels.files.results` from the last batch's `seq`. The next search replaces it, and it is cleared when the proxy goes. |
| `sublevels.files.results` | client | `search_id, since?, limit?` | That search's results, one row per TTH with every user who has it (FU2c). They are kept for the caller's own 4 latest searches, until 10 minutes after each one's last result: at most 1000 files a search and 50 users a file, in memory only. Without `since`, the whole set as `results`, the most shared first. With `since`, a cursor: only the rows changed after it, whole, the oldest change first, at most `limit` (at most 500), as `rows`. The answer also gives `seq` (the cursor to send next), `more` (the limit cut it), `done` (the search's 30 s window is over), `reset` (`since` isn't this search's: start again from these rows) and `expired` (no results kept for that id: search again). |
| `sublevels.files.list` | client | `{user, base?}` | From a participant: their `files.xml.bz2` from the share index. From an NMDC user: fetched by the proxy (P8 `list`). |
| `sublevels.files.offer` | client | `{to, tth, start, length, type?}` | Checks that the holder is online and shares that TTH, and that the caller may download. Answers `{offer, expires}` (60 s), and sends the holder an event `{offer, from, tth, start, length, type}`. The holder then opens an X8 relay stream to the caller, tagged with `offer`, and the hub's `@stream_admit` lets only that stream through. `type` is `file` (the default) or `tthl`. Under §2.7, a direct offer is `{candidates, keyprint}` instead, address candidates for a TLS connection keyed to the device. FILES §2.8. |
| `sublevels.files.queue` | client | `{op, …}` | Downloads that the proxy runs (NMDC sources). They are kept with the account in the hub's database, and a download into TX.WTF storage goes on while the client is away and after a restart (FU2, CLIENT_FILES Q1). The ops are `list`, `add`, `remove`, `retry`, (FU2b) `pause`, `resume`, `priority {id, priority: low\|normal\|high}` and `move {id, folder, name?}`, and (FU3a) `add_folder {user, path, folder}`: every file under PATH in USER's list (which the caller's proxy holds: `files.list` first), with USER as its source, into FOLDER/<PATH's own name>/<the folders below it>. Each name from the list is cleaned as a single file's is (no `/`, `\`, NUL or control characters, 255 bytes, no empty, `.` or `..` part, 512 characters and 32 parts a folder), names that clean alike are told apart (`name (2)`), and every destination lies under FOLDER. At most 2000 new files a call (those queued already are skipped and counted; the folder is gone through in a thread, stopping there), the queue's own limits on top; the answer gives `queued`, `already` (queued before) and `left_out` (`over_cap`, `queue_full`, `too_deep`, `bad`). Move works only on a download that isn't running or done. Another sublevels account's proxy is no source yet: between sublevels clients the bytes go client to client (FILES §2.5, Q6), which needs both apps and isn't built (FU5). `add` leaves such sources out and, with nothing else left, is refused in plain words ("downloads from another sublevels account need both apps; not yet supported"), as is `add_folder` from that account's list; a download queued earlier fails them as `account`, not tried again. Each item reports `done` (bytes verified, resumed ones included), `rate`, `started_at`, `finished_at` and `priority`; a running one also gives `active` (the sources sending now), `stage` (`checking`, `downloading` or `storing`) and `resumed`. |
| `sublevels.files.share` | client | `get`, `set [{tag, name}]`, `refresh` or `tags` | The account's share roots: a tag at most 128 characters, a name at most 255. They are kept with the TX.WTF account and shared again whenever its client opens its proxy, and only while the client is there (FU2). Each root comes with its `files`, `size`, `skipped` (why left out, how many) and `state` (`ready`, `indexing`, `waiting`; FU4a). While the share is built the answer has `progress` (`total`, `done`, `hashed`, `root`, `current`: the file's path in the share), and where reads are scoped it names `push`, the account's own `sublevels.files.<key>.share` (`state`, the counts, `current`, `at`), pushed at most once a second. `refresh` builds it again now: one build at a time (refused while one runs) and once a minute. `tags` answers the account's own file tags, `[{tag, files, size}]`, the most files first, at most 500, from the TX.WTF database the hub stores in (deleted and encrypted files left out; the account is the caller's own); a hub without one says so, and a tag is typed. |
| `sublevels.files.uploads` | client | | The account's uploads (FU4a): those under way (`nick`, `path`: the file's path in the share or "file list", `size`, `sent`, `rate`, `seconds`), the last 20 finished or broken (`outcome`, `ago`), its `slots` (`used`, `total`, `mini_used`, `mini_total`), how many are `waiting` for one, and the bytes `sent` this run. A downloader is its nick alone, never an address, a client id or an account. Where reads are scoped, `push` names `sublevels.files.<key>.uploads` (`json`, `at`), pushed at most once a second, and at once when one begins or ends. |
| `sublevels.files.list` | client | `user, path?, offset?, limit?, refresh?` | One folder of USER's file list (FU3a; `""` the caller's own share), which the caller's proxy gets and keeps: an NMDC user's fetched over P2P (`file files.xml.bz2`, full lists only), another account's proxy's and the caller's own read from their index. `state` is `fetching` (`bytes` so far), `ready` (`age` in seconds, `all_files` and `all_size` in the whole list) or `failed` (`error`, held 30 s); the first call starts the fetch and answers at once. PATH is the folder's names, a list (or `/`-separated). The page holds its subfolders, `{name, size, files, dirs}` with the totals below each, then its files, `{name, size, tth}`, each by name, from `offset`, at most `limit` (1000), with `total` and `more`. Lists are the account's own (never another's copy): at most 2, each until 10 minutes unused, every account's together at most `dc_proxy_list_entries` entries (start-only, 300,000), the least recently used going first; one list larger than that fails, "too large to browse on this hub". An account fetches one list at a time and at most 10 a minute. The state is pushed to `sublevels.files.<key>.browse` (`user, state, bytes, error, at`) where the relay scopes reads (FU2c part 2), and then the answer names it, `push`, for the client to read instead of asking again. The list is parsed, each folder sorted and its totals counted once, in a thread, so a page is a slice, off the hub's loop. |
| `sublevels.files.list_find` | client | `user, query, offset?, limit?` | The files in USER's list (got with `files.list`) whose path holds every term of QUERY, case-insensitively, each with its folder's names (`path`), paged; at most 5000 matches (`capped`). It reads the list in a thread, one find at a time an account (a second is refused in plain words). The names are for finding and going there; a destination built from them goes through `files.queue`'s cleaning. |
| `sublevels.files.settings` | client | `get`, or `set {downloads_folder}` | The TX.WTF account's other proxy settings, the same on every device (FU2). `kept` says whether it has any yet; `ok: false` while the hub can't read what it keeps. |

**End-to-end encryption.** Each stream is end-to-end encrypted (X9, transfix/libcvc
docs/roadmap/RELAY_STREAMS.md):
- The relay publishes each participant's verified device key in the room tree.
- Each end signs an ephemeral X25519 key with its device key.
- `crypto_kx` gives the session keys, and `crypto_secretstream` carries the bytes.

The hub never holds a key. It attests the device keys, so a hub that lies about them could sit in
the middle unless the users compare fingerprints (FILES §2.8).

## Captured in M1

Black-box captures from M1's interop and transfer runs (2026-11-16): ncdc 1.23.1 (Ubuntu package)
and the AirDC++ web client 2.14.0 (portable build), against the sublevels hub.

- **`$ConnectToMe`.** Both clients use the two-argument form, `$ConnectToMe <remote> <ip>:<port>S|`
  [CAP-ncdc-1.23.1] [CAP-airdcpp-2.14.0]. The `S` suffix appears whenever both users list `TLS`, even on a plain-NMDC hub.
  The client-to-client connection then runs over TLS through the hub's rewritten address.
- **`$RevConnectToMe`.** `$RevConnectToMe ncdcC ncdcA|`, the passive user first [CAP-ncdc-1.23.1]. The active
  user answers with `$ConnectToMe <requester> <ip>:<port>S|`.
- **NAT traversal.** No suffix other than `S`, no extra argument and no `$Supports` feature for it
  was seen [CAP-ncdc-1.23.1] [CAP-airdcpp-2.14.0].
- **Over NMDCS.** Transfers in both modes used the `S` suffix and the rewritten addresses through a
  TLS-only hub [CAP-ncdc-1.23.1] [CAP-airdcpp-2.14.0].

## To capture

- What NAT traversal DC++ and EiskaltDC++ send in NMDC, if any. [ADC-EXT] §3.9 (NATT) describes
  the ADC form.
- Whether any client sends `$ConnectToMe` to a remote user it learned of from another hub.
