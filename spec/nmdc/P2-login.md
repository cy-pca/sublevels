# P2. Hub login, the user list and `$MyINFO`

Sources: [NMDC] §4.4.6–4.4.8, §4.4.17–4.4.19, §4.4.25–4.4.32, §4.4.37, §4.5.1, §4.5.4–4.5.5,
§4.5.8–4.5.9, §4.6.1, §4.6.3, §4.6.11, §5.1; [D-7], [D-9]; [CAP-ncdc-1.23.1], [CAP-airdcpp-2.14.0].

## 1. States

Each connection moves through these states. In each one the hub accepts only the messages listed
and ignores the rest (P1 §1).

| State | The hub is waiting for | Accepted |
|---|---|---|
| `lock` | the client's answer to `$Lock` | `$Supports`, `$Key` |
| `nick` | the nick | `$ValidateNick`, `$Supports`, `$Key` |
| `pass` | a password | `$MyPass` |
| `info` | the first `$MyINFO` | `$Version`, `$GetNickList`, `$MyINFO` |
| `online` | — | everything for online users (P3, P4, P5, and this item §5) |

- **Login timeout:** a connection not `online` within 30 s of connecting is closed.
- **Order tolerance.** Clients send `$Supports`, `$Key` and `$ValidateNick` together. Some send
  `$Version`, `$GetNickList` and `$MyINFO` together right after `$Hello`, before the hub's reply to
  them. The hub processes messages in order and never needs a round trip inside these groups.

## 2. The sequence

```
hub     $Lock EXTENDEDPROTOCOL_sublevels_… Pk=sublevels 0.1.0|$HubName <name>|
client  $Supports <features>|$Key <key>|$ValidateNick <nick>|
hub     $Supports <hub features>|
hub     $GetPass|                                  (only for a registered nick, §4)
client  $MyPass <password>|
hub     $Hello <nick>|
client  $Version 1,0091|$GetNickList|$MyINFO $ALL <nick> …|
hub     $LogedIn <nick>|                           (operators only)
hub     the user list (§6), $HubTopic, the message of the day (§7)
```

1. **On connect** the hub sends `$Lock` (P1 §4) and `$HubName <name>|`. Before that it checks the
   address against bans [D-9] and capacity; if either refuses, the hub sends one chat line from its
   bot saying why (P3 §4), then `$HubIsFull|` for capacity, and closes.
2. **`$Supports`** lists the client's features, separated by spaces. A trailing space before the
   `|` is allowed [NMDC] §4.5.9. The hub records the set; feature names are case-sensitive.
   - **The hub answers it at once with its own `$Supports`** (the line in step 4), before any
     `$Key` or `$ValidateNick`, as Verlihub does: it sends its `$Supports` in reply to the
     client's [OBS-VH].
   - **Why** (2026-11-30): te-home.net's pinger sends 161 bytes, its `$Supports` and `$Key`, and
     then waits for the hub's `$Supports` before its `$ValidateNick`. This is inferred from the
     byte counts and not yet captured.
     - thistledown sent nothing after its greeting, so every te-home check ended in a 30 s "Login
       timeout", on 0.1.0 to 0.3.1.
     - #104's any-order login didn't help, because the nick never came.
   - **Sent once** per connection. A client with no `$Supports` gets the hub's at step 4, as
     before.
3. **`$Key`** is checked as P1 §5 says.
   - **Order is not enforced** (2026-11-30). `$Supports` and `$Key` may come in either order, and
     either may be missing. `$ValidateNick` is accepted once `$Lock` is sent, whether or not
     `$Key` came first.
   - **A missing or late `$Key`** counts as `key_mismatch`, and is refused only with `strict_key`
     on. Verlihub also takes `$ValidateNick` without a `$Key` first [OBS-VH].
   - **Why:** te-home.net's pinger (from 5.252.102.106, nick `TEPinger_<random>`, hourly at about
     :47) sent 152-170 bytes after `$Lock` on all 24 of its checks of thistledown from
     2026-11-29 08:48 to 2026-11-30 07:48 UTC. The hub took it for a pinger, but never answered its
     nick, and closed it after 30 s with `login_timeout`. te-home showed thistledown "Offline: Login
     timeout".
   - **Cause, likely but not yet captured:** a `$ValidateNick` before `$Key`, which the hub dropped
     as out of state. The bytes themselves are still to be captured [To capture].
4. **`$ValidateNick <nick>|`**. The hub checks the nick (§3). On refusal it sends
   `$ValidateDenide <nick>|` and closes. On success it sends its own `$Supports`, unless step 2
   already did:

   `$Supports NoGetINFO NoHello UserIP2 BotList HubTopic|`

   Features are added to this line only when the hub implements them: `UserCommand` (P6),
   `ZPipe0` (P7), `HubINFO` (P9), `MCTo` (P3), `TLS` (P7).
5. **Registered nicks** go to `pass` (§4). Others go straight to step 6.
6. **`$Hello <nick>|`** accepts the nick. The connection is now in `info`.
7. **`$Version`** is accepted and ignored. Its argument is usually `1,0091` or `1.0091`.
8. **`$GetNickList|`** before the first `$MyINFO` is remembered and answered when the user goes
   online.
9. **The first valid `$MyINFO`** (§5) puts the user online. The hub then:
   - sends `$LogedIn <nick>|` if the user is an operator;
   - sends the user list (§6);
   - announces the user to everyone else (§6);
   - sends `$HubTopic <topic>|` to clients that listed `HubTopic`, and the message of the day (§7).

## 3. Nicks

- **Allowed:** 1 to 64 characters after decoding. Not allowed: space, `$`, `|`, `<`, `>`, control
  characters, and leading or trailing dots. Configurable lists can reserve more.
- **Unique:** no two online users, bots included, share a nick case-insensitively (P1 §2).
- **Reserved:** a registered nick (§4), a bot nick, and any nick on the hub's reserved list. A
  user who logs in with a registered nick must give its password.
- **Every TX.WTF account's username is a registered nick** (Joe, 2026-11-30: "We should reject
  users that try to change their name to a registered user").
  - **Which accounts:** the hub's TX.WTF, embedded or configured. Without TX.WTF, the hub's own
    accounts (§4) are the registered nicks instead. A guest, on NMDC or in the app, may not take
    one.
  - **Comparison:** case-insensitive, after Unicode NFKC and case folding, so `TFX` and a
    full-width `ｔｆｘ` both match `tfx`.
  - **Where it is checked:** at `$ValidateNick`, and at every rename. A rename is an app guest's
    `sublevels.nick`, or an NMDC user's new nick on reconnect.
  - **Until hub passwords exist (§4),** an NMDC login with such a nick is refused: one bot line, `The
    nick <nick> belongs to a registered account. Choose another nick, or sign in on the sublevels
    app.`, then `$ValidateDenide <nick>|` and the close. Once §4's hub passwords exist, the hub
    sends `$GetPass` instead.
  - **App renames** are refused with the same text as the call's error.
  - **A signed-in app user linked to an account** is shown under that account's username, which only
    they may use.
    - **Interim, with libcvc 4.0.11** (D18, cy-pca/sublevels#97). Registry records carry no
      principal, and a call's context doesn't say which connection made it. So the hub can't tie a
      relay entry to the account that linked it.
    - **What the hub does until then:**
      - a linked user keeps their relay name in the NMDC user list, and the account name appears
        only where the hub knows the caller (their chat lines);
      - a relay entry holding an account's name is hidden from NMDC, and logged;
      - `sublevels.nick` also refuses the relay name of a listed conference client.
    - **What closes the gap:** transfix/libcvc#1657 (`ctx.client`, a username verdict hook, and
      program-side rename and kick).
    - **`ctx.client` (libcvc 4.0.14)** is the relay's record of the caller. A record is a device's,
      not a connection's, and its client id is an identifier, not a credential (a client with no
      device id is hashed on its addresses).
      - DM1 uses it for one thing: a relay row's `account`, the TX.WTF user id a whoami or hello
        acts as (signed in or linked), for the app's Message. It counts only from a verified
        record with exactly one open connection, kept to that connection's pid
        (docs/CLIENT_DMS.md).
      - Names and labels are unchanged.
      - A pid on the call's context (transfix/libcvc#1653) would tie a call to its connection
        outright.
  - **The list of usernames** is read from TX.WTF without blocking the hub (D17): cached, refreshed
    at least every 5 minutes and when the hub's embedded TX.WTF creates or renames an account.
  - **A failed refresh** keeps the last list. With no list at all, logins go ahead unchecked, and
    the hub logs a warning.
  - **Nicks taken earlier.** A guest who held a nick before its account was created keeps it until
    they disconnect. An op can kick them (P6).
- **`@` is for accounts from federated servers** (Joe, 2026-12-05, D19). TX.WTF names the local
  account it creates for someone who signs in from a peer server `<user>@<home domain>` (a
  shadow account). So `tfx@social.sublevels.net` must never be a name anyone can take.
  - **Refused:** a nick containing `@` that isn't a registered nick. That covers a guest's
    `$ValidateNick` and rename, an app guest's `sublevels.nick`, and a hub-local `!reg` (P6). It
    gets one bot line, `Nicks with @ are for accounts from federated servers. Choose another
    nick.`, then `$ValidateDenide <nick>|` and the close (on the app, the same text as the call's
    error). A refusal is logged like a reserved-nick refusal.
  - **A shadow account's name** is a registered nick like any other TX.WTF username, so only its
    owner may use it. On NMDC its login still ends in `$BadPass` (§4: TX.WTF takes no password for a
    shadow account) until federated NMDC login exists (D19). In the app it is reached through
    federated sign-in at the hub's TX.WTF (D19).
  - **The list of usernames** (above) is also refreshed when the embedded TX.WTF creates a shadow
    account: a successful `GET /federation/auth/callback` (TX.WTF 0.6.0's federated sign-in redirect)
    or `POST /user/login/oidc`, as well as `/user*`
    writes.
- **Taken by a live connection:** if the nick belongs to a registered account, and the newcomer
  gives the right password, the hub closes the old connection (the user reconnecting) and lets the
  new one in. Otherwise the newcomer is refused with `$ValidateDenide`.

## 4. Passwords

- `$GetPass|` asks for the account's password. The client answers `$MyPass <password>|`. The
  password is sent in clear inside the connection, so it is safe only over TLS (P7).
- **A TX.WTF account's password always goes over TLS** (Joe, 2026-12-11: "TX.WTF accounts stay
  TLS"). It is the account's website password too, so it never crosses unencrypted, and no setting
  changes that. Such a nick on a plain connection gets no `$GetPass`: the hub bot says to log in
  over TLS, then the hub sends `$ForceMove <nmdcs address>|` (with its keyprint, as for a TLS-only
  hub, P7 §1) and closes the connection, so a client that follows it, EiskaltDC++ among them,
  moves to `nmdcs://` itself rather than reconnecting over plain NMDC. Without an NMDCS address
  there is no `$ForceMove`, and the bot line says `nmdcs://`.
- **The hub's own accounts** (§4's hub-only case, with TX.WTF off) may log in over plain NMDC, since
  a regular client's favorite is often a plain `dchub://` address (Joe, 2026-12-11). Two settings
  govern them, and only them:
  - `plain_password_warning`: once such a user is in over plain NMDC, the hub bot tells them, last,
    to connect over TLS. `{nick}` and `{nmdcs}` (the hub's `nmdcs://` address with its keyprint)
    are filled in. It is sent only when the hub has an NMDCS address; "" says nothing.
  - `password_requires_tls` (default off): takes their passwords over TLS only, refusing them on a
    plain connection as a TX.WTF account's is refused above.
  - An admin changes either setting while the hub runs (`sublevels client set`, the admin console),
    and the change is kept with the documents over a restart.
- **A wrong password:** `$BadPass|`, then close. Repeated failures from one address or identity
  hash are rate-limited (5 per 10 minutes by default), and further attempts are refused before
  `$GetPass`.
- **Where accounts come from** (Joe, 2026-11-30: "I want to make sure it keeps working without
  tx.wtf and still supports hub passwords, but when tx.wtf is enabled we should use it's
  accounts"). There is one source at a time, chosen by whether the hub has a TX.WTF (embedded or
  configured).
  - **With TX.WTF,** accounts are TX.WTF accounts, and the hub logs in to TX.WTF as the user (Joe,
    2026-12-01: TX.WTF must stay unaware of the hub, with no hub features in it and no circular
    dependency).
    - **No hub code in TX.WTF.** The hub only calls TX.WTF's existing HTTP API, over loopback when
      it is embedded, and imports nothing from it.
    - **A registered nick is a TX.WTF username** (§3). The hub learns this from its cached list
      (#94), or else from `GET /.well-known/webfinger?resource=acct:<nick>@<TX.WTF domain>` (public:
      200 is an account, 404 is not).
    - **A login with such a nick needs a password, over TLS.** The hub sends `$GetPass` over TLS
      only, whatever `password_requires_tls` says; on plain NMDC, the bot line and `$ForceMove`
      above.
    - **The username as TX.WTF spells it.** TX.WTF matches a username exactly, while the hub folds
      nicks (§3), so the hub logs in with the account's own spelling from its list (`TFX` logs in
      as `tfx`). Where two accounts fold to one nick, it uses the nick as typed.
    - **On `$MyPass`,** the hub calls `POST /user/login` with `{username, password, expire_delta}`,
      off the hub loop, sending `X-Forwarded-For: <client address>` so that TX.WTF's per-address
      login limit counts the user, not the hub.
      - **Success** gives a session token: the user is in.
      - **Any error** (wrong password, unknown or disabled account, a federated shadow account) gives
        `$BadPass` and a close. The error is passed on as it is: one generic line, with no detail
        about which part was wrong.
      - **TX.WTF asks for email two-factor:** the user is refused with a bot line, "This account
        uses email two-factor sign-in, which DC clients can't answer. Use the sublevels app, or turn
        it off at <host>.", then `$BadPass`.
    - **The token** is held in memory for that connection only: never written to disk, the
      database, a log or a capture.
      - **Roles** come from `GET /user/` with it: TX.WTF site admin gives `admin`, and groups map to
        `op` through `txwtf_roles`.
      - **That same `GET /user/` is repeated every 5 minutes.** A 401 (session revoked or expired,
        or the account disabled) closes the login with a bot line: "Your session on <host> ended.
        Reconnect to sign in again."
      - **The session's length** is `txwtf_session_seconds` (default 12 hours). There's no renewal
        without the password, so when it ends, the user is disconnected the same way.
      - **When the connection closes,** the hub calls `POST /user/logout` with the token.
    - **`<host>`** in these lines is the host the hub's TX.WTF goes by (Joe, 2026-12-12: the lines
      name the site the user signs in to by its host, never "TX.WTF"): `TXWTF_LOCAL_DOMAIN`, else a
      separate TX.WTF's URL host, else, embedded, the host of `SUBLEVELS_PUBLIC_ADDRESS`. With none
      of them, a line names no host ("Your sign-in ended.", "turn it off.").
    - **The password** passes through the hub only to TX.WTF. It is never stored, logged or
      captured (`$MyPass` is redacted). It is the account's own TX.WTF password, so it travels only
      over NMDCS. A DC client may save it in its favourites, and docs/SERVER_SETUP.md says so.
    The hub's own accounts are not used. If any exist, the hub logs a warning at start naming them,
    and `sublevels accounts list` shows them as inactive.
  - **Without TX.WTF,** accounts are the hub's own, in D17's database, managed by admins:
    - `!reg <nick> [role]` (P6 §3), the console, or `sublevels accounts add <nick> [--role]` creates
      one with a one-time password. It is shown once, only to the admin who made it (by PM, or on the
      CLI's stdout), and never logged;
    - the user changes it with `+passwd <new>` after logging in over NMDCS;
    - `!unreg <nick>` removes an account, and `!setrole <nick> <role>` changes its role;
    - passwords are stored hashed (argon2id), and compared in constant time;
    - the registered nicks are these accounts' names.
  - **In both cases:**
    - `$GetPass` and `$MyPass` go over TLS for a TX.WTF account; for the hub's own accounts,
      over plain NMDC with a warning, or over TLS only (`plain_password_warning`,
      `password_requires_tls`);
    - the rate limit below applies;
    - the hub never logs a password;
    - the account is recorded on the login (connection log, registry).
- **Accounts are optional** [D-9]. A user without an account logs in with any free, unreserved
  nick, and is identified by their client id: for an NMDC connection, the registry's fallback id
  from its addresses (roadmap D9). Nicks are also checked against the registry's usernames, so a
  native user's name is never available to an NMDC login.
- **`SaltPass`** (`$GetPass <salt>|`, answered with a hash of password and salt [NMDC] §4.6.16)
  avoids the clear password, but needs the Tiger hash. It is deferred to M2.

## 5. `$MyINFO`

`$MyINFO $ALL <nick> <description><tag>$ $<connection><flag>$<email>$<share>$|`

| Field | Meaning |
|---|---|
| `<nick>` | MUST equal the connection's nick; otherwise the hub drops the message, and during login closes |
| `<description>` | free text, possibly empty |
| `<tag>` | optional, at the end of the description: `<client V:version,M:mode,H:n/r/o,S:slots[,O:n]…>`, the angle brackets literal |
| `<connection>` | free text, a speed or link type |
| `<flag>` | one byte, bit flags (below) |
| `<email>` | free text, possibly empty |
| `<share>` | bytes shared, decimal |

- **Parsing.** The fields between `$ALL <nick> ` and the final `$|` are split on `$`. The literal
  ` $` (the space and empty field after the description) is part of the format. The last byte of
  the connection field is the flag. The hub parses the fields it uses:
  - the **mode** `M:` from the tag: `A` active, `P` passive, `5` SOCKS5; with IPv6, two characters
    (P5 §4);
  - **slots** `S:` and **hubs** `H:` for hub rules (later);
  - the **share** size;
  - the **flag** bits.
  A missing or unparsable tag is allowed. The user's mode is then "unknown", treated as active for
  forwarding (P4, P5).
- **The flag byte** is read as bits [NMDC] §4.4.25: 0x01 normal, 0x02 away, 0x04 server, 0x08
  fireball, 0x10 TLS, 0x20 NAT traversal (as EiskaltDC++ and AirDC++ use it; [NMDC] §4.4.25's
  older reading is "TLS upload", P8 §2.6), 0x40 IPv4, 0x80 IPv6. The hub only reads it, and never
  infers TLS from 0x20.
- **Kept verbatim.** The hub keeps the exact bytes of the user's latest `$MyINFO` and sends those
  bytes to others, so nothing a client wrote is changed by passing through the hub. The one
  exception is hub policy that rewrites a field.
- **The client label** (D18, docs/EVERY_CLIENT.md §1) is such a rewrite. The setting
  `client_labels` is on by default.
  - **On:** every participant's description, as others receive it, ends with ` [<label>]`, placed
    before the tag. The label is `nmdc`, `sublevels`, `cyprty`, `nicotina` or `ariadne`.
  - **NMDC users:** the hub appends ` [nmdc]` to the description in the `$MyINFO` it sends to
    others, and leaves every other byte as written. It keeps the original for the byte-identical
    check.
  - **Relay and room users:** the hub writes their `$MyINFO` itself, with the label and a tag
    `<<label> V:<version>,M:<mode>,H:1/0/0,S:0>`, so DC clients' client column shows the client
    too. The label comes from what the client declares when it joins (the app's `sublevels.hello`,
    or the relay's client metadata where libcvc provides it). It is `cyprty` for a room participant
    that declares nothing, and `ariadne` for any other relay connection.
  - **Their `H:`** is `1/0/0`, this hub alone, unless the app declares its hub counts:
    `sublevels.hello`'s fourth argument, `normal/registered/op` (each 0 to 999, at least one hub;
    docs/CLIENT_MULTIHUB.md §8, P13 §4). Then the tag carries those, and so does the user row's
    `hubs`.
    - A malformed or empty value leaves the last counts.
    - A change of counts alone sends the user's `$MyINFO` again, at most once every
      `myinfo_interval` (10 s), as an NMDC user's update is (above). The newest is sent when the
      interval ends.
    - A DC proxy's entry (P5 §6.1) is the hub's own and stays `1/0/0`.
  - **Order with D13's country:** `[CC]` goes first, then the description, then the label:
    `[GB] hello [cyprty]<cyprty V:…>`.
  - **A label is informational.** The hub trusts nothing by it.
- **Updates.** An online user sends `$MyINFO` again on any change. The hub broadcasts it to all
  online users, unless it is byte-identical to the previous one. A user may update at most once
  every 10 s by default; within that, the hub keeps only the newest and sends it when the interval
  ends.
- **`$GetINFO <other> <me>|`** (from clients without `NoGetINFO`) is answered with `<other>`'s kept
  `$MyINFO`, to the asker only.

## 6. The user list and its changes

**For the newcomer, when they go online:**

- To a client with `NoHello`: the kept `$MyINFO` of every online user and bot, including the
  newcomer's own.
- To a client without `NoHello`: `$NickList <nick>$$<nick>$$…|` with every online user and bot.
  The client then asks for `$MyINFO`s with `$GetINFO`, unless it also has `NoGetINFO`, in which
  case the hub sends them all as for `NoHello`.
- Then `$OpList <nick>$$…$$|` with the online operators and the bots that act as operators. With
  no operators, `$OpList|`.
- To a client with `BotList`: `$BotList <nick>$$…$$|`.
- To a client with `UserIP2`: `$UserIP <nick> <ip>|` with the newcomer's own address as the hub sees
  it. Clients use it to learn their public address. Other users' addresses go only to operators
  (`$UserIP nick1 ip1$$nick2 ip2…|`), because NMDC users' addresses are personal data, and native
  users in relay mode never have one shown [D-6].

**For everyone else, when a user goes online:** the user's `$MyINFO`; to clients without
`NoHello`, first `$Hello <nick>|`; and if the user is an operator, the updated `$OpList`. Operators
with `UserIP2` also get `$UserIP <nick> <ip>|`.

**When a user leaves:** the hub closes or loses the connection, and sends `$Quit <nick>|` to all
online users. A client that wants to leave just closes; it does not send `$Quit` [NMDC] §4.4.37.

**List order and batching.** Large lists (thousands of users [D-7]) are written as a run of
messages without waiting. The hub SHOULD write them in pieces, so the newcomer's list does not
delay other connections' traffic.

## 7. Hub text after login

- **`$HubName <name> - <topic>|`** to every client, and to `HubTopic` clients also
  **`$HubTopic <topic>|`**. With no topic set, the hub's description takes its place. Verlihub
  does the same, sending both after login [CAP-verlihub-paladin].
  - **Why the ` - ` is always there:** EiskaltDC++ splits `$HubName` at the first ` - `, the part
    before it being the hub's name. When there is no ` - `, it takes only the **first word** as the
    name and the rest as the description. thistledown's `$HubName sublevels cybernetic imperium //
    thistledown` showed in its hub list as "sublevels" [OBS-EI] (Joe, 2026-11-30).
  - **The `$HubName` sent with `$Lock`** (§1, step 1) is the name alone, `$HubName <name>|`, as
    Verlihub sends it [CAP-verlihub-paladin]. Only the one after login (§7) carries ` - <topic>`.
    Hub lists read the first one as the hub's name:
    - te-home.net listed paladin as "sublevels.net hub resurrection // paladin";
    - it listed thistledown as "sublevels cybernetic imperium // thistledown - hub with
      experimental services" while thistledown sent the topic form at `$Lock` [OBS-TEHOME]
      (Joe, 2026-11-30).
    EiskaltDC++ takes the later `$HubName`, so it still shows the full name.
  - **A hub name containing ` - `** is shown cut short by those clients. The admin console warns
    when an admin sets one.
- **The message of the day** is sent as **one** main-chat message from the hub bot (P3 §4), as
  Verlihub sends it [CAP-verlihub-paladin]:

  ```
  <bot> \r\n<line 1>\r\n<line 2>\r\n…\r\n<last line>\r\n|
  ```

  The bot's nick appears once, a line break follows it, so the text starts on its own line, and the
  lines are joined with `\r\n`. Clients show it as one block, with no nick on each line. The
  pointer to the rules (`+rules`) is one more line at the end of that message, not a message of
  its own [D-9]. Both documents are kept by the hub and shown to
  native clients as documents.

## 8. Native users in the NMDC view

Users who connect natively over arisrvx appear to NMDC users as ordinary users. The hub writes a
`$MyINFO` for each, with the tag `<sublevels V:<version>,M:P,H:<hubs>,S:0>` until native sharing
exists (M3, M4), where `<hubs>` is the app's declared counts or `1/0/0` (§5). They take part in chat (P3) and search (P4) through the hub. Relay-mode
transfers are between native clients only [D-6].

## Captured in M1

Black-box captures from M1's interop and transfer runs (2026-11-16): ncdc 1.23.1 (Ubuntu package)
and the AirDC++ web client 2.14.0 (portable build), against the sublevels hub.

- **Login bursts.** Both clients send `$Supports`, `$Key`, `$ValidateNick` and `$Version 1,0091`
  together, before `$Hello`, so §1's order tolerance is needed. After `$Hello`, the two differ:
  - ncdc sends `$MyINFO`, then `$GetNickList` [CAP-ncdc-1.23.1];
  - AirDC++ sends `$GetNickList`, then `$MyINFO` [CAP-airdcpp-2.14.0]. §2 step 8, answering an early
    `$GetNickList` once the user is online, is what makes this work.
- **Features.**
  - ncdc: `$Supports NoGetINFO NoHello UserIP2 TLS|` [CAP-ncdc-1.23.1].
  - AirDC++: `$Supports UserCommand NoGetINFO NoHello UserIP2 TTHSearch ZPipe0 TLS |`, with the
    trailing space §2 allows [CAP-airdcpp-2.14.0].

  Both have `NoHello` and `NoGetINFO`. Both log in on the hub's `$Hello` with their own `$MyINFO`
  in the list (§6).
- **`$MyINFO`.**
  - ncdc: `$MyINFO $ALL ncdcA <ncdc V:1.23.1,M:A,H:1/0/0,S:10>$ $0.005<0x11>$$2560$` [CAP-ncdc-1.23.1].
    The description is empty, so the tag is all of it. The connection field is a bare number in
    Mbit/s. The flag 0x11 is normal plus TLS. The email is empty.
  - AirDC++: `$MyINFO $ALL airdcpp <AirDC++w V:2.14.0,M:A,H:1/0/0,S:2>$ $0.1S$$2688$` [CAP-airdcpp-2.14.0]. The
    flag byte is `S` (0x53): normal, away, TLS and IPv4. The headless web client reports itself
    away, and answers private messages with an automatic away reply, which the hub forwards like
    any `$To`.

  §5's parser handles both. Hub policy that reads the connection field must accept a bare number.

## To capture

- The login bursts of DC++ and EiskaltDC++.
- What each client shows for `$HubIsFull`, `$ValidateDenide` and `$BadPass`, and whether it retries.
- How clients react to a `$UserIP` that lists only themselves.
