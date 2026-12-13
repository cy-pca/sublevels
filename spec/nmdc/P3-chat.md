# P3. Main chat and private messages

Sources: [NMDC] §4.1.1, §4.4.1, §4.4.2, §4.5.12, §4.5.11 (DND); [D-9]; [CAP-ncdc-1.23.1], [CAP-airdcpp-2.14.0].

## 1. Main chat

`<nick> text|`

- From an online user, `<nick>` MUST equal the connection's nick. Otherwise the hub drops the
  line, counts it, and after 3 such lines closes the connection.
- The hub sends the line to every online user, **the sender included**: clients show their own
  messages when the hub echoes them, not when they send them.
- The text is display text (P1 §3). Some implementations allow spaces in nicks, and clients find
  the nick by the first `> `; the hub's nicks have no spaces (P2 §3).
- **Limits** (hub settings): text up to 2048 bytes by default; at most 5 lines in 10 s per user,
  with a burst of 3. Over the limit, the line is dropped and the sender gets one bot line saying
  so.
- **Commands.** A line whose text starts with `+` (users) or `!` (operators) is a hub command.
  The hub answers the sender with bot lines (§4) and does not broadcast it. M1 has `+help`,
  `+motd` and `+rules` [D-9]. The operator commands are P6.

## 2. Private messages

`$To: <target> From: <sender> $<<sender>> text|`

- `<sender>` and the nick inside `<…>` MUST both equal the connection's nick; otherwise the hub
  drops the message, as in §1.
- `<target>` MUST be an online user or a bot. If not, the hub answers the sender with a private
  message from the hub bot saying the user is not online.
- The hub sends the message, unchanged, to `<target>` only.
- **Limits:** text up to 2048 bytes; at most 10 private messages in 10 s per user.
- **Do not disturb.** A target whose status says do-not-disturb (the `$IN` status bit 7 in [NMDC]
  §4.5.11; no `$MyINFO` equivalent) is not supported in M1. The hub delivers all private messages.
- **Private messages to the hub bot** are commands, as in §1, answered by private message.

## 3. `$MCTo`

`$MCTo: <target> $<sender> text|` [NMDC] §4.5.12

A private message the target's client shows in main chat. The hub accepts it from clients that
listed `MCTo` and forwards it only to targets that listed it, with the same checks as `$To`. To a
target without `MCTo`, the hub sends it as a `$To`. The hub advertises `MCTo` only once this is
built (P2 §2).

## 4. Hub text

- The hub speaks through a bot user, by default named `sublevels` and described `the hub`. The
  bot is in the user list (P2 §6), in `$BotList`, and in `$OpList` so that clients treat its
  messages as trusted.
- **The bot's `$MyINFO` carries the hub's software tag,** as Verlihub's bots do
  [CAP-verlihub-paladin]:
  `$MyINFO $ALL <bot> <description><sublevels V:<version>,M:A,H:0/0/1,S:0>$ $<flag>$$0$|`.
  paladin's bot is `<Verlihub V:1.7.0.0,M:A,H:0/0/1,S:0>`. DC clients show it in the client column,
  and hub lists may read it too (P9 §2).
- **The bot is configurable** (Joe, 2026-11-30). Its nick and its description are hub settings,
  `bot_nick` and `bot_description`:
  - **Who:** they are set at deploy time, and an `admin` changes them at run time (P6 §3:
    `!bot nick`, `!bot description`, or the admin console's hub settings).
  - **Storage:** they are kept in D17's database and survive restarts, and a stored value wins
    over the deploy-time default.
  - **A new nick** passes P2 §3's checks: it is valid, not held by an online user, and not a
    registered nick. It is refused with a bot line if not.
  - **A rename, live:** the hub sends everyone `$Quit <old>|`, then the bot's new `$MyINFO`,
    `$OpList` and, to `BotList` clients, `$BotList`. The old nick is then free, and every later bot
    line (the MOTD, ban refusals, answers) uses the new one.
  - **A new description** is sent to everyone as the bot's new `$MyINFO`.
  - **Records:** both changes go in the operator log (P6 §7).
- **Multi-line text** (the MOTD, the rules, `+help`, a command's answer) is one message with its
  lines joined by `\r\n`, never one message per line (P2 §7).
- **To one user** the hub uses a private message from the bot, or a main-chat line that only that
  user receives (`<sublevels> text|` written to their connection alone). Replies to commands and
  refusals during login use main-chat lines, because a client may not open private-message
  windows before login.
- **To everyone:** a main-chat line from the bot.
- **Kicks shown by clients.** Clients show a main-chat line containing both `is kicking` and
  `because:` as a status message, for example
  `<sublevels> sublevels is kicking <nick> because: <reason>|` [NMDC] §4.1.1. The hub uses this
  form for kicks (P6). A line in this form from a user is not a kick: it is ordinary chat.

## 5. Native and bridged chat

- **Native users** (over arisrvx) post and receive main chat through the service. Their lines go to
  NMDC users as `<nick> text|` and their private messages as `$To:`, encoded in the hub's code page
  (P1 §2), so characters it cannot hold arrive as `?`.
- **Text from NMDC users** reaches native clients decoded and unescaped (P1 §3).
- **The bridge to a conference room** (M2) carries main chat both ways.
  - **Room users** appear in NMDC under their plain names, with the client label (P2 §5).
  - **No `[room]` prefix any more** (D18, 2026-11-30): names are unique across the relay registry
    and the hub's nicks (D9), and TX.WTF account names are reserved on every path (P2 §3).
- **One main chat** (docs/EVERY_CLIENT.md §2): a line from NMDC, from the app or from the room's
  chat reaches every side once, and is never echoed back to its own side.
- **Private messages between app users and NMDC users** (2026-11-30, C2) go as **libcvc room DMs**,
  addressed to the participant's pid. App users include guests and linked accounts on the relay.
  - **NMDC to app:** an NMDC `$To: <nick> From: <sender> $<<sender>> text|` to an app user's nick
    becomes a room DM from the bridge to that nick's current pid, carrying the NMDC sender's nick.
  - **App to NMDC:** the app sends a room DM to the bridge naming the NMDC nick, and the hub writes
    the `$To:` from the app user's nick.
  - **No one there:** a nick with no current pid gets §2's "not online" answer.
  - **Why room DMs:** they are libcvc's existing private, per-connection path, so nothing new is
    trusted. The hub publishes no message text in shared state, and keeps no history. A pid
    belongs to one connection, so a later connection that reuses a guest's principal (see the
    guest link, docs/CLIENT_UI.md §1) never receives earlier messages.
  - **History** lives only in the app, per device (STATE `conversations`), until DM3 below.
  - **Not chosen:** state scoped per principal, which would be readable by a reused principal and
    needs a new scope mechanism, and polling, which is slow.
  - **Blocked in libcvc 4.0.11.** A `relay:` document has no room or chat verbs in any host (`ari`,
    `arigl` terminal and window, arigl-web). This waits for transfix/libcvc#1655, now
    transfix/libcvc#1805 and #1807 (CR2a: the room and chat verbs on `relay:` documents), in a
    release.
  - **Until then:**
    - an NMDC private message to an app user's nick gets a bot answer saying that user is on the
      sublevels app and can't receive private messages yet, not "not online", because they are
      online;
    - the app's Messages tab holds the signed-in user's TX.WTF DMs (below), and NMDC private
      messages aren't in it yet;
    - main chat works both ways as before.
  - **Built in DM2 (2026-12-11), for the libcvc release that carries #1807:**
    - The app joins the room on its own relay (`room-join`) and says so in `sublevels.hello`
      (its third argument, `reads`: "dm"). The hub then routes an NMDC user's PM to that
      connection as a room DM through the bridge, and only to it. It is kept for the relay
      record's one open connection: two open, or a newer one since, and the bot answers as
      before. A connection that never said so (an older app, nicotina, a plain document) also
      keeps the bot's answer.
    - The app writes to an NMDC user by room DM to their bridged pid (`_nmdc_<escaped nick>`,
      from the room's bridged roster). The hub writes the `$To:` from the app user's name as NMDC
      lists it (its relay name), as before.
    - An NMDC user's row in the hub's published users carries `via: "nmdc"`, so the app's Message
      writes to them this way, guests included.
- **One set of DMs** (D21's C-D5, docs/CALLS.md §4; docs/CLIENT_DMS.md). TX.WTF's conversations are
  the store of every private conversation, and the room DMs above are a way into them, not a
  second store:
  - **DM1 (built):** the app shows and writes the signed-in user's TX.WTF DMs (its Messages tab),
    and the hub publishes each TX.WTF account's id on its user row (`account`) for the app's
    Message. That id is visible to every relay client, so it ties a signed-in user's row (even a
    guest-named one) to their TX.WTF account. A relay row has it only from a verified device's
    single connection (docs/CLIENT_DMS.md). NMDC users aren't in them yet.
  - **DM2 (built; it ships with the libcvc release that carries #1805 and #1807):** the room DMs
    above, in the same Messages list, marked as NMDC users, guests included. The hub routes an
    NMDC user's PM as a room DM to an app connection that said it reads them (above), as to a
    `cyprty` one. The history is the relay's, in memory, until DM3.
  - **DM3a (built):** for an NMDC user logged in with their TX.WTF password, a `$To:` to a TX.WTF
    account goes into their TX.WTF conversation (an online NMDC recipient gets it once TX.WTF has
    taken it, so TX.WTF's blocks hold), and new messages there come to their DC client as `$To:`
    (looked for every 5 s). Encrypted conversations aren't bridged, only announced.
    docs/CLIENT_DMS.md has the rules.
  - **DM3:** the hub bridges `$To:` to and from the TX.WTF DM between the same two identities: an
    NMDC account through the session the hub holds for its login (P2 §4), an NMDC guest as a hub
    guest of TX.WTF's (`/guest/login/hub`, cy-pca/txwtf#61). The hub then keeps no history of its
    own: the conversation is TX.WTF's. A conversation with an NMDC member is never end-to-end
    encrypted (Joe, 2026-12-11): NMDC carries plaintext.

## Captured in M1

Black-box captures from M1's interop and transfer runs (2026-11-16): ncdc 1.23.1 (Ubuntu package)
and the AirDC++ web client 2.14.0 (portable build), against the sublevels hub.

- **`/me`.** Both clients send it literally as main chat, `<nick> /me text|` [CAP-ncdc-1.23.1] [CAP-airdcpp-2.14.0]. The hub
  forwards it unchanged. A native client that shows it as an action does so itself.
- **Private messages.** A `$To` that arrives while the user is online opens a private-message tab
  named after the sender, in ncdc (`~observer` for the test's observer) [CAP-ncdc-1.23.1] and in AirDC++
  (`/private_chat`) [CAP-airdcpp-2.14.0].
- **Away replies.** AirDC++'s web client, which reports itself away, answers a private message
  with an automatic reply [CAP-airdcpp-2.14.0]. The hub's rate limit (§2) counts it like any other.

## To capture

- How DC++ and EiskaltDC++ send `/me`.
- Whether any target client relies on the hub not echoing main chat back to the sender.
- Whether each client opens a private-message window for a `$To` that arrives during login.
- How each client shows bot private messages from a nick in `$OpList` and `$BotList`.
