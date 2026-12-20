# P13. The hub protocol as a client

Sources: [NMDC] §4.1, §4.1.1, §4.1.3, §4.2.1, §4.4.1-4.4.4, §4.4.6-4.4.8, §4.4.17-4.4.19, §4.4.23-4.4.32, §4.4.36-4.4.39, §4.5.1, §4.5.4, §4.5.5, §4.5.8, §4.5.9, §4.5.12, §4.5.17, §4.6.1, §4.6.3, §4.6.11, §4.6.16, §4.6.22, §5.1 (read again 2026-12-19, version 1.3); [ADC-EXT] §3.16 (KEYP); P1-P8 of this spec; [D-2], [D-8]; docs/CLIENT_MULTIHUB.md. Written from those only: from no client's or hub's source.

This item is what a client says to an NMDC hub, any hub, and what it must expect back. It is written for the sublevels client's vanilla adapter (docs/CLIENT_MULTIHUB.md §1), which speaks it from an Ariadne document over libcvc's sockets. MUST, SHOULD and MAY bind that client.

P1-P7 describe the same exchange from the sublevels hub's side. Where the hub's side settles a detail, this item cites it rather than repeating it. A sublevels hub is one of the hubs a client meets, and the strictest about some things (TLS for passwords, P2 §4). Other hubs (Verlihub, PtokaX, and others) differ in places, marked **To capture** until black-box runs settle them (spec/README.md).

**Out of scope:**
- client-to-client connections, transfers and file lists (P8);
- active mode, so listening sockets and UDP results;
- `ZPipe0` compression;
- `$UserCommand` menus;
- ADC;
- the browser's gateway (docs/CLIENT_MULTIHUB.md §9).

## 1. Addresses, connections and text

- **Addresses.**
  - `dchub://host[:port]` and `nmdc://host[:port]` are plain NMDC.
  - `nmdcs://host[:port]` is NMDC over TLS (P7 §1).
  - The default port is 411. [NMDC] §4.1 has clients try 412, 413 and so on after it; this client doesn't, since a hub list or a favorite names the port.
  - A `?kp=SHA256/<base32>` query on an `nmdcs://` address pins the hub's certificate ([ADC-EXT] §3.16).
  - A host may be an IPv6 literal in brackets.
  - `adc://` and `adcs://` are not NMDC. The client refuses them with a line saying so.
- **TLS** starts at once, before any NMDC byte (P7 §1).
  - **With a keyprint,** the certificate's SHA-256 (of its DER, base32 without padding) MUST equal it, or the client closes before reading anything, with "the hub's certificate isn't the one its address names".
  - **Without one,** the client pins the keyprint a verified discovery document names for the hub (§10), when it has one. Otherwise it accepts the certificate the hub presents, since hub certificates are often self-signed. It records the keyprint with the hub (its favorite, `hubs.<h>.keyprint`), and on a later connect it warns when the keyprint changed.
- **Framing** is P1 §1: a message is every byte up to and including the next `|`.
  - The client MUST buffer a partial message.
  - It closes the connection on a message longer than 64 KiB.
  - It accepts the empty message `|` and does nothing (P1 §1; [NMDC] doesn't mention it).
- **Text** is in the hub's code page (P1 §2), and never in UTF-8 unless the hub says so.
  - **Which page:** the client's per-hub setting, else the hub list's `Encoding`, else Windows-1252 ([D-8]).
  - **Decoding** maps every byte, an undefined one to the C1 control of the same value, so a nick decodes and encodes back to the same bytes (P1 §2).
  - **Encoding** writes a character the page lacks as `?`.
  - **Exceptions:** the `$Key` (§2), and the file-list and TTH data of P8, are binary and never go through the code page.
- **Escaping** is P1 §3.
  - In display text (chat, private messages, descriptions) the client reads `&#36;`, `&#124;` and `&amp;` as `$`, `|` and `&`.
  - It writes `$` as `&#36;`, `|` as `&#124;`, and `&` as `&amp;` where it starts one of those escapes.
  - Nicks and the other fields of commands are never unescaped.

## 2. Logging in

```
hub     $Lock <lock> Pk=<pk>|$HubName <name>|
client  $Supports <features>|$Key <key>|$ValidateNick <nick>|
hub     $Supports <features>|
hub     $GetPass|                                    (a registered nick only)
client  $MyPass <password>|
hub     $Hello <nick>|
client  $Version 1,0091|$GetNickList|$MyINFO $ALL <nick> …|
hub     $LogedIn <nick>|                             (an operator only)
hub     the user list, $HubName <name> - <topic>|, $HubTopic, the message of the day
```

1. **Wait for `$Lock`.** The hub speaks first (P1 §4). The client sends nothing until `$Lock` comes, and closes after 30 s without it.
   - **`Pk=`** names the hub's software (`Pk=Verlihub 1.7.0.0`, `Pk=sublevels 0.3.16`), and the client keeps it as `hubs.<h>.software`. A lock that begins `EXTENDEDPROTOCOL` means the hub takes `$Supports` [NMDC] §4.5.9.
   - **`Pk=sublevels <version>`** starts §10's detection, before anything else is sent.
2. **Answer in one write:** `$Supports`, then `$Key`, then `$ValidateNick`. `$Supports` MUST come before `$Key` [NMDC] §4.5.9, and [NMDC] §5.1's example has the three together.
   - To a lock without `EXTENDEDPROTOCOL`, leave out `$Supports`.
   - A sublevels hub takes them together, in any order (P2 §1, order tolerance). P2 §2 records a hub list's pinger that waits for the hub's `$Supports` before it sends its nick; a client need not, so this one never waits between them.
3. **`$Supports`**: `$Supports NoGetINFO NoHello UserIP2 HubTopic BotList|`.
   - **The meanings:**
     - `NoHello`: send me `$MyINFO`s, not `$Hello`s, for users arriving;
     - `NoGetINFO`: send me every `$MyINFO` without my asking;
     - `UserIP2`: tell me my own address;
     - `HubTopic`: send the topic as `$HubTopic`;
     - `BotList`: tell me which users are bots (P2 §6).
   - **Left out until the client has them:**
     - `ZPipe0` (no zlib yet);
     - `TLS` (it means the client's own listener speaks TLS, P7 §2, and there is no listener in passive mode);
     - `MCTo`, `QuickList` and `TTHSearch`.
   - **The hub's own `$Supports`** says which features it takes. The client records it, and changes nothing by it in this item.
4. **`$Key`** is P1 §5's computation from the lock's bytes before ` Pk=`, DCN-escaped. It is sent as bytes, not through the code page.
5. **`$ValidateNick <nick>`.** The nick is the favorite's, else `--nick`, else the client's setting. It is encoded in the hub's code page.
   - Nicks hold no space, `$`, `|`, `<` or `>` (P2 §3), and the client refuses to send one that does.
   - **`$ValidateDenide <nick>|`** means the nick is taken, reserved or invalid. The hub usually sends a chat line first saying why, and the client shows it. The client does not retry with another nick by itself: the user picks one.
6. **`$GetPass|`** means the nick is registered.
   - The client answers `$MyPass <password>|` with the favorite's password for this login. Passwords are never stored (docs/CLIENT_MULTIHUB.md §5), so it is the one the user types when asked.
   - The client asks the user at once, and the hub's login timer is running (P2 §1: 30 s on a sublevels hub). A password not given in time leaves the hub to close the connection, and the client says the hub asked for one.
   - **On a plain connection** the password crosses in clear. The client says so where it asks: "this hub takes the password without TLS".
   - **A sublevels hub** never asks for a TX.WTF account's password on a plain connection (P2 §4). It sends a chat line and `$ForceMove nmdcs://…` instead, which §8 follows.
   - **`$BadPass|`** means the password was wrong, and the hub closes the connection at once [NMDC] §4.4.17. The client shows it and does not reconnect by itself (§9).
   - **`$GetPass <salt>|`** (SaltPass [NMDC] §4.6.16, which a hub sends only to a client that listed `SaltPass`) is not supported, and not listed. A hub that sends it anyway is closed, with a line saying so.
7. **`$Hello <own nick>|`** means the hub has taken the nick, and the login is in its last step [NMDC] §4.4.27, §4.6.1. The client sends, in one write, `$Version 1,0091|`, `$GetNickList|` and its `$MyINFO` (§3).
   - The version is written with a comma, as [NMDC] §5.1's example has it; §4.4.28 says its separator follows the system's locale, and a sublevels hub ignores it (P2 §2).
   - **The hub counts from here** (§4).
   - **Other `$Hello`s.** A `$Hello` with another nick is a user arriving, from a hub that ignores `NoHello`. It is handled as in §5.
8. **`$LogedIn <own nick>|`** means the client is an operator on this hub (§4). [NMDC] §4.4.8 says it should go to operators only, and some hubs never send it, so our nick in `$OpList` (§5) means the same.
9. **Refusals during login:**
   - `$HubIsFull|`: the hub is full. The client closes, says so, and reconnects later (§9).
   - `$ForceMove <address>|`: a redirect (§8).
   - A chat line, then the connection closing: a ban, a location policy, or a hub rule such as a minimum share. The line is the reason, and the client shows it with the hub's name.
   - **To capture:** how Verlihub and PtokaX word and order these.
10. **Logged in.** The login is done when the client's own `$MyINFO` has been sent and the hub sends the user list (§5).
    - A hub that sends nothing within 60 s of `$Lock` is closed, and the client reconnects (§9).

## 3. The client's `$MyINFO`

```
$MyINFO $ALL <nick> <description><tag>$ $<connection><flag>$<email>$<share>$|
<tag> = <sublevels V:<version>,M:P,H:<normal>/<registered>/<op>,S:<slots>>
```

- **The fields** are P2 §5's. `<description>` and `<email>` are the user's, the favorite's override first, escaped as display text (§1). `<connection>` is the user's setting, a speed such as `100`.
- **The flag byte** is 0x01 (normal), with 0x02 while away. The TLS bit 0x10 is set only once the client's own listener speaks TLS (P8), so not in passive mode.
- **`<share>`** is the share's size in bytes, 0 with none.
- **The tag** names the client, `sublevels`, and its version:
  - `M:P` is passive mode;
  - `H:` is §4's counts;
  - `S:` is the upload slots, 0 with no share.
  - Hubs read the tag for their rules (P2 §5: mode, slots, hubs), and refuse or kick a client without one. So the client always sends it.
- **Sent again** on any change of a field: the description, away, the share, the slots, or the hub counts.
  - Changes are coalesced, at most once every 10 s a hub, as a sublevels hub allows (P2 §5).
  - A `$MyINFO` the same as the last one sent to that hub is not sent.

## 4. The hub counts (the tag's `H:`)

`H:<normal>/<registered>/<op>` counts the hubs the user is logged in to, by what the user is on each.

- **op:** the hub sent `$LogedIn` with our nick, or our nick is in its `$OpList`.
- **registered:** the hub asked for a password (`$GetPass`) and took it, and the user isn't an operator there.
- **normal:** any other hub the user is logged in to.

Every hub counts once, in one class, from its `$Hello` (§2 step 7) until the connection ends. So the first `$MyINFO` sent to a hub already counts that hub, and a client on one hub only, as a normal user, sends `H:1/0/0`.
- **Not counted:** hubs connecting, redirecting or reconnecting.
- **Relays count.** A sublevels hub reached over its relay counts too: its roles `op` or `admin` as op, a signed-in or linked account as registered, and a guest as normal. The relay hub gets the totals from `sublevels.hello` (docs/CLIENT_MULTIHUB.md §8).
- **A class change** (becoming an operator, a hub connecting or leaving) changes every hub's tag. The client sends `$MyINFO` again to each online hub, coalesced as §3 says.
- [NMDC] §4.4.25 defines the three numbers (hubs as a normal user, as a registered or VIP user, and as an operator) but not whether the hub being logged in to is counted.
- **To capture:** what reference clients do there. The rule above is our choice and a sublevels hub's (P2 §8's `H:1/0/0`). The black-box runs check it against others.

## 5. The user list

- **`$MyINFO $ALL <nick> …|`** adds the user, or replaces their row. It is parsed as P2 §5 parses it.
  - A tag that is missing or unparsable is allowed: the row keeps the description as written, and an unknown mode.
  - The client's own `$MyINFO` comes back too, and is its own row.
- **`$Quit <nick>|`** removes the user.
- **`$OpList <nick>$$<nick>$$…|`** is the whole set of operators each time it comes. It replaces the last one. `$OpList|` means none.
- **`$BotList <nick>$$…|`** is the whole set of bots, as `$OpList` is.
- **`$UserIP <nick> <ip>|`**: with the client's own nick, the address the hub sees for it, kept with the hub. With `UserIP2` a hub may send every user's address at login, as `$UserIP nick1 ip1$$nick2 ip2…|` ([NMDC] §4.5.5); a sublevels hub sends others' to operators only (P2 §6). Those go in their rows.
- **Hubs that ignore `NoHello` or `NoGetINFO`:**
  - `$Hello <nick>|` for another user means the user has arrived, and their `$MyINFO` follows.
  - `$NickList <nick>$$…|` lists users whose `$MyINFO`s may not come. For each nick that has no row after 10 s, the client sends `$GetINFO <nick> <own nick>|`, at most 50 a second.
  - **To capture:** which hubs do this.
- **Nicks** are compared exactly as the hub wrote them. A key for a row is made from the nick as STATE.md says.
- **A big hub's list** comes as a burst of thousands of messages. The client MUST parse it a share a tick (docs/CLIENT_MULTIHUB.md §10) and never block its views on it. Rows appear as they are parsed, and the user count says how many have come.

## 6. Chat and private messages

- **Main chat** is `<nick> text|` (P3 §1).
  - **Reading:** the nick is the text between `<` and the first `> `, and the message is the rest, unescaped.
  - **The hub's own text:** a line that doesn't start with `<` (some hubs send `* text` or bare text) is shown as the hub's.
  - **The hub's bot** (`$BotList`, or the `Pk`'s software in its tag) speaks for the hub. The message of the day is one such message, its lines joined by `\r\n` (P2 §7).
  - **Kicks:** a line with `is kicking` and `because:` is shown as a status line (P3 §4).
- **Sending** is `<own nick> text|`, the text escaped.
  - Hubs send the line back to its sender (P3 §1), and the client shows its own line when it comes back, not when it is sent.
  - A hub that drops a line (a flood limit, a rule) usually says so in a chat line, which the client shows.
- **`/me text`** is not in [NMDC]. This client sends it as written, `<own nick> /me text|`, and shows a received line whose text starts `/me ` as `* nick text`.
- **Private messages** are `$To: <target> From: <sender> $<<sender>> text|` (P3 §2). Received ones are shown in the conversation with `<sender>` on that hub, and sent ones use the same form.
  - A sublevels hub may answer one to someone offline with a private message from its bot, and the client shows it in that conversation.
  - On a hub without TX.WTF these conversations are the client's alone, kept in memory (docs/CLIENT_MULTIHUB.md §4).
- **Not sent:** `$MCTo` (not in our `$Supports`). A received one is shown as a private message.
- **Limits:** the client sends no faster than a sublevels hub allows (P3 §1: 5 lines in 10 s, and 10 private messages in 10 s). It holds what is typed beyond that rather than send it to be dropped.

## 7. Search, passive

- **Sending:** `$Search Hub:<own nick> <query>|`, with the query as P4 §1 writes it: the size fields, the type, and the pattern with each space as `$`, or `TTH:` and a hash.
  - **Results** come back through the hub as `$SR` messages (P4 §2), without the final target field, and go into the search's rows by hub. A responder sends a passive searcher at most 5 [NMDC] §4.4.24, and the hub's address in a result leaves out the port when it is 411.
  - **Rate:** at most one search every 10 s a hub (P4 §1). A search across hubs is sent to each, one after another.
- **Other users' searches.** The client receives every active user's search on a hub that sends them to passive users. With no share it has nothing to answer, and drops each on its first bytes (`$Search `).
  - Answering from a share is P8's and P4's, and comes with sharing.
- **Connection requests.** A `$ConnectToMe` to the client asks it to connect to a peer, and a `$RevConnectToMe` asks it for one (P5). Both need P8.
  - Until then the client ignores them.
  - It sends neither: two passive users can't connect (P5 §2).

## 8. Redirects

- **`$ForceMove <address>|`** asks the client to connect to another hub, usually with a chat line or a private message saying why [NMDC] §4.4.36.
  - The client closes this connection and shows the line.
  - It follows the redirect at once when the address is the same host over `nmdcs://` (a hub moving the client to TLS, P2 §4, P7 §1), or when the user's setting says to follow redirects.
  - That setting is off by default, and the client then offers the address as a link to connect to. [NMDC] says to connect. This client asks first, because a redirect followed by every user of a hub aims them all at an address that need not be a hub.
- **`$FailOver`** (alternative addresses, [NMDC] §4.6.22) is not in our `$Supports`, and is ignored.
- **What a redirect replaces.** A redirect followed replaces that hub's connection, so its views, favorite and counts move with it. Nothing else changes.
- **Never followed:**
  - more than 3 redirects in a row;
  - an address the policy refuses (a private address not named, docs/CLIENT_MULTIHUB.md §2);
  - a scheme other than `dchub://`, `nmdc://` and `nmdcs://`.

## 9. Keeping the connection, and reconnecting

- **Keepalive.** [NMDC] names no keepalive or timeout; P1 §1's empty message is the one hubs take. After 120 s with nothing sent on a hub, the client sends `|`. A hub that has sent nothing for 10 minutes, and whose connection the socket still holds, is closed and reconnected.
- **Reconnecting after a lost connection,** to a hub it was connected to (as [NMDC] §4.2.1 asks):
  - 10 s, then twice as long each time up to 5 minutes, with up to 20% random jitter;
  - after 10 minutes online, the delay starts again at 10 s.
- **Not reconnected by itself** (the user does it):
  - after `$ValidateDenide`, `$BadPass` or a SaltPass request;
  - after a ban line;
  - after the user disconnected.
- **After a kick** (a kick line, then the close), the first try waits at least 60 s.
- **After `$HubIsFull`,** the delay starts at 60 s.

## 10. A sublevels hub

- **`$Lock` with `Pk=sublevels <version>`** marks a sublevels hub. Before sending `$Supports` (§2 step 2), the client reads `https://<hub host>/.well-known/sublevels`, which the hub serves (docs/CLIENT_MULTIHUB.md §3). It names the hub's relay and its TX.WTF site, and the hub's keyprint.
- **The discovery fetch keeps the client's network rules,** since its host is whatever a hub list or a user named:
  - https only, the host's certificate verified against the system's roots;
  - the address rule of §8 and docs/CLIENT_MULTIHUB.md §2: a public address, or a private one only when it is named;
  - no redirects followed;
  - at most 16 KiB read;
  - an answer within 5 s.
  - Anything else, or an answer that isn't the document's JSON, is no answer: the hub is a plain NMDC hub to the client.
- **The keyprint it names** pins the hub's `nmdcs://` connections that carry no `?kp=` (§1). It comes over verified https, so it is better than a certificate accepted as presented.
- **What the client does with the answer:**
  - **A relay the client can join:** the client closes this connection without sending its nick, so the user is never listed twice, and reaches the hub over its relay.
  - **Otherwise** (no relay named, the site not allowed by the policy, no valid answer, or a second sublevels hub before libcvc's relay links): the login goes on as §2, and the hub is a plain NMDC hub to the client.
- **What a sublevels hub does that others may not:**
  - it sends `$ForceMove` to `nmdcs://` for a TX.WTF account on a plain connection (P2 §4);
  - it lists app users and relay users as ordinary users, with tags like `<sublevels V:…,M:P,H:1/0/0,S:0>` (P2 §8);
  - its bot carries the hub's tag (P3 §4).

## 11. Many hubs at once

- **One connection per hub address.** Connecting to an address that is already open opens its view instead.
- **The same nick everywhere,** unless a favorite gives another. Each hub's refusal is its own.
- **Spread out.** Connects at start (the arguments and the favorites marked to connect) go a second apart. Each hub's user list gets its own share of each tick (§5).
- **One hub's failure** (a refusal, a lost connection, a malformed message) closes or reconnects that hub only. The others, and the counts' other hubs, go on.

## 12. Limits the client keeps

| Limit | Value |
|---|---|
| A message's length | 64 KiB (then close) |
| `$Lock`'s wait | 30 s |
| The login, `$Lock` to the user list | 60 s |
| Redirects in a row | 3 |
| `$MyINFO` to a hub | once every 10 s at most |
| Searches | one every 10 s a hub |
| Chat and private messages | as P3 §1-§2 allow, held rather than dropped |

## To capture

Behaviour of hubs other than sublevels, settled by black-box runs (spec/README.md), in their own PR:
- what Verlihub and PtokaX send for a nick refused, a full hub, a ban, a minimum share and a missing tag, and in what order;
- whether either sends `$Hello` or `$NickList` to a `NoHello`, `NoGetINFO` client;
- how reference clients count the hub being logged in to in `H:`;
- whether hubs accept `$Supports`, `$Key` and `$ValidateNick` in one write before their own `$Supports`;
- whether Verlihub and PtokaX accept §9's empty keepalive message `|` from a client.
