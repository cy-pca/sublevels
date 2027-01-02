# The client on any hub, and on many hubs at once

Status: designed 2026-12-19. Built so far: the server's discovery document and lists (S2), the Hubs view on fixtures (S4), the discovery client without sockets (S5a), the relay's hub counts (S6), and the vanilla adapter against scripted hubs (S3, below), whose sockets wait for libcvc's N5 release. It builds on [CLIENT_UI.md](CLIENT_UI.md) §3's two adapters, [ROADMAP.md](ROADMAP.md) D2, and the vanilla root of [spec/client/STATE.md](../spec/client/STATE.md).

The sublevels client should be an ordinary multi-hub Direct Connect client as well as a sublevels one (Joe, 2026-12-19):

1. **Any hub works.** "use the native sublevels client as a regular NMDC client. If the hub it is connecting to isn't a sublevels hub with the txwtf backend, it should still work and just have those features disabled."
2. **Hub lists and favorites.** "list hubs in the common hub lists and our own on thistledown and connect to them, with hub favorites management etc."
3. **Many hubs at once.** "connect to multiple hubs at once like other clients."
4. **One sublevels instance, a nicotina per site.** "For each sublevels hub connection, lets have a separate nicotina instance. The sublevels client component itself can just be one instance connected to many nmdc hubs."
5. **The browser.** It "should auto connect to the server it's launched from … however the user may also connect to other hubs".
6. **The command line.** Native "should also support auto connecting to a hub (or hubs) specified on the command line."
7. **Hub counts.** "The client should report how many hubs it is connected to like other clients do."

**Decided (Joe, 2026-12-19):**
- **Where the NMDC client lives: "Keep D2: in libcvc".** It is written in the document, on generic libcvc host features, and no program runs beside the host.
- **The browser's way to other hubs: "Off by default, later (Recommended)".** That is D2's WebSocket-to-TCP gateway in the sublevels service, built after the native client works (§9).

## 1. The shape

- **One document holds every hub.** The sublevels app keeps each hub's connection under `hubs`, and each hub records how it is reached (`hubs.<h>.via`):
  - **`nmdc`: a plain NMDC hub**, through the vanilla adapter (`components/sublevels/nmdc.ari`). It speaks NMDC over libcvc's `net-*` sockets and writes `sublevels.client.hubs.<h>`.
  - **`relay`: a sublevels hub**, through the native adapter over its relay, as today. It binds `sublevels.hubs.<id>`.
  - Both roots have one shape (`users.rows`, `users.names`, `chat.lines` …), so the hub view (`sl_hub_view`) binds either, and no view knows which adapter it has.
- **One `on_tick` loop** polls every hub's socket and works through a share of each one's frames a tick (§10). The pump (`components/sublevels/nmdc_pump.ari`) moves the bytes:
  - **A close after its frames.** A hub that refuses writes its refusal and closes at once, so one poll can hold both: the frames waiting are read first, and the close ends the connection after them.
  - **Each closed socket is `net-close`d** at once: libcvc keeps a socket's handle, one of 64, until then.
  - **Each hub on its own.** A frame the client can't read is skipped, with a line in that hub's chat; a hub whose part fails says so in its status; neither ends the tick or the other hubs.
  - **Long frames.** A frame longer than a tick's 16 KiB slice is read whole (an op's `$UserIP` of every user on a big hub, a long MOTD). The connection's frame limit (`max_frame`) is 4 MiB, the same as what may wait; libcvc closes a socket whose frame passes it (`frame_too_long`: "The hub sent a message longer than 4 MiB."), and that is tried again later.
  - **The wait for the frames before a close** lasts while they are being read, however long a big user list takes, and ends after 5 s in which none was read. Meanwhile the hub's state is "closing" and its line says "Closing: the hub closed the connection; reading what it sent first.": the chat's and the hub's private messages' inputs aren't offered (a plain hub's are only while it is online), with that line in their place, and Messages refuses where the message was typed, keeping the draft. A search asked then fails with a line, a `$Hello` read then writes nothing, and the timers send nothing, so lines held past the flood limits go out after the reconnect.
  - **What waits is capped** at 4 MiB a hub: one that sends faster than it is read is closed, with a line, and tried again later.
  - **Each frame is decoded on its own**, so one outside the hub's code page doesn't garble the frames that came with it.
- **The transport is picked by `(has? "net-connect")`:**
  - natively, `net-connect tcp://host:port`, or `tcps://` with a keyprint pin;
  - in the browser, where there are no raw sockets, the gateway (§9).
- **One client in both builds.** Everything above the transport is the same DSL client in both: the framing, the code page, the login and `$Key`, the user list, chat, private messages, passive search, redirects and the hub counts. Its protocol is P13 in [spec/nmdc/](../spec/nmdc/), the hub protocol from the client's side (to be written, from the public protocol documentation and P1-P8).
- **Text.** Frames arrive as bytes. Each is decoded with the hub's code page, and what is sent is encoded with it:
  - the code page comes from the favorite's encoding, else the hub list's `Encoding`, else cp1252 ([D8](ROADMAP.md));
  - each hub can override it.
- **Passive mode first** (`M:P`): no listening sockets, no `ZPipe0` in the client's `$Supports`, and no share.
  - A hub that requires a minimum share or slots refuses the client, and its reason is shown as it sends it.
  - Downloads and file lists on plain hubs come with libcvc's X2-X7 (ROADMAP).

## 2. What libcvc adds

These are generic host features, each a transfix/libcvc issue.

**For the first chat line on a plain hub:**
- **transfix/libcvc#1980** (in transfix/libcvc#1986): code pages in `bytes.decode` and `string.encode` (latin-1, cp1250, cp1251, cp1252), `bytes.from-list` and `bytes.to-list`, and the integer bit operations. Without `bytes.from-list` no document can send a byte above 127.
- **transfix/libcvc#1981, N4:** client connections in the net engine. TCP, and TLS with SNI, verification and a keyprint pin.
- **transfix/libcvc#1982, N5:** `net-connect`, `net-poll`, `net-recv`, `net-send`, `net-close`, `net-status` and `net-set-framing` for documents, in the shape of the `ws-*` verbs.
  - The policy is `tcp://` and `tcps://` origins.
  - `allow tcp://*` allows public addresses only. A private one, a LAN hub, is allowed only by naming its host and port.
  - The verbs are absent in wasm.

**Later:**
- **transfix/libcvc#1983, L1:** relay links that mirror a server namespace and carry `room-call`, so one document can be a client of several sublevels hubs' relays.
- **transfix/libcvc#1984, LW:** binary messages from `ws-send`, for the gateway.

## 3. Is it a sublevels hub with TX.WTF?

1. **The probe.** The client connects and reads `$Lock`, which every hub sends first.
   - sublevels sends `Pk=sublevels <version>` (P1 §4).
   - With any other `Pk`, the client logs in on that connection.
2. **Discovery.** With `Pk=sublevels`, the client reads `https://<hub host>/.well-known/sublevels`. It answers:

   ```json
   {"sublevels": "0.3.17",
    "hub": {"name": "...", "nmdc": "dchub://host:411", "nmdcs": "nmdcs://host:411/?kp=SHA256/...",
            "keyprint": "SHA256/..."},
    "relay": {"urls": ["grpcs://host:7700", "wss://host/relay-ws"], "room": "thistledown"},
    "txwtf": "https://host"}
   ```

   - `relay` is null without public relay URLs, and `txwtf` is null without a TX.WTF clients can reach.
   - `urls` is TLS first, grpcs:// first, the order clients try them. A native client takes grpcs://, and a browser takes wss://.
   - Which ones are listed is the operator's `SUBLEVELS_RELAY_PUBLISH` ([SERVER_SETUP.md](SERVER_SETUP.md) §7e).
     - `auto`, the default, lists the TLS ones the hub has: grpcs:// when the relay serves TLS on a public port, and wss:// for the browser. Plain grpc:// and ws:// are listed only on a hub at a loopback or private address.
     - `grpcs`, `wss` or `both` list only those, and `off` lists none.
   - It is public, cached for five minutes, and readable from any origin ([SERVER_SETUP.md](SERVER_SETUP.md) §8).
3. **A relay the client can use.** The client closes the probe before `$ValidateNick`, so the user is never listed twice, and joins the relay.
   - Until L1, only one sublevels hub can be on a relay. A second one stays on NMDC, and says which of its features wait: room DMs, Files through the hub's proxy, and Hub admin.
4. **Favorites remember the verdict.**
5. **No sublevels, or no TX.WTF.** Each TX.WTF feature is hidden or greyed, with one plain line: Messages from accounts, calls, and TX.WTF storage.
   - For example: "hub.example is an NMDC hub with no TX.WTF site: Messages from accounts, calls and TX.WTF storage are off there."
   - Chat, private messages, the user list and search work on every hub.
6. **The policy.** Natively, the policy must allow the hub's site for the discovery request.
   - The launcher allows the sites it is given and thistledown's.
   - A sublevels hub found on another site stays on NMDC, with a line saying how to start the client with its site.

## 4. The views

- **Hubs:**
  - Quick connect, taking `dchub://`, `nmdc://`, `nmdcs://…?kp=` and `https://` (a sublevels hub's site);
  - the connected hubs: name, address, kind (sublevels, or NMDC with `Pk`'s software), state, users, your class there (normal, registered or op), and the TX.WTF site;
  - actions: open, disconnect, reconnect, add to favorites.
- **One hub view per hub,** in the views panel (LAYOUT §1), with unread marks. The header says what the hub is.
- **Messages:** one list across hubs, with each conversation's source and hub.
  - A plain hub's private messages are kept in memory only.
  - **As built:** a plain hub's private messages are in Messages' one list, each titled with its hub as a badge ("zed · Verli Example"), signed in or not (`messages.ari`'s `p:<hub>:<key>` conversations). They're also in a pane under that hub's view (`hubs.ari`'s `sl_hub_pms`), where its users' Message opens them.
  - A local log, off by default, is later.
- **Files:** per hub. On a plain hub, search only until X2-X7.
  - **As built so far:** Files' Search also sends its search to each plain hub online, and their files join its results by file hash, under "On other hubs". A file only plain hubs have says it can't be downloaded yet.
- **The status bar:** "Hubs: 3 (2 normal, 1 registered, 0 op)", from `status.hubs_*`.

## 5. Hub lists, favorites and passwords

**Hub lists.** They come from a sublevels hub, as JSON, until the DSL can read `hublist.xml.bz2` itself (X3 and X4):
- `GET /hublists` gives the configured lists, and `GET /hublists/<name>.json?q=` their hubs.
- Both are public, by name only, cached, and limited to 60 requests a minute from one address ([api.py](../server/src/sublevels/api.py), [SERVER_SETUP.md](SERVER_SETUP.md) §9).
- Natively, they come from thistledown by default, and a setting changes it. In the browser, from the page's own hub.

**The default lists** were each fetched once on 2026-12-19 and found in the expected format:
- thistledown's own;
- te-home.net;
- DCNF's;
- dchublist.org (its bare name; `www.` has a self-signed certificate);
- dchublist.ru;
- hublist.pwiam.com.
- dchublist.biz answered 403.

**Favorites:**
- **Columns:** STATE.md's, plus how the hub was last reached.
- **Actions:** add, edit, remove, and connect. Autoconnect runs at start.
- **Where they're kept:** on this device only, in the client's own settings, natively and in the browser. Never at a hub: a user's favorites list the other hubs they use, and a copy at a sublevels hub would tell its operator every one.
- **As built** (`hubs.ari`'s favorites, shown in the Hubs tab and in Public hubs):
  - **Fields:** name, address, description, nick, code page, Connect at start, and "asks for a password", learnt when the hub last asked. Never the password.
  - **Where:** they are the app's `saved:` `favorites.kept`: a file in the user's config directory natively, the page's storage in a browser. Nothing is written to a hub.
    - An older client kept a copy with this device's guest settings at the relay's hub. It is read once, into `favorites.kept`, when there is none here yet, and never read again after that.
    - The copy at the hub is left as it is; removing it would be a server change.
    - **Mounted in a shell** (natively with a sublevels hub's relay, and the web page), they are kept across runs too: libcvc 4.0.24 keeps a mounted application's own `saved:` keys in its record in the shell's saved settings (`saved.mounted`, transfix/libcvc#2030), where 4.0.21 kept only the outermost document's. The launcher stages in one place every run (§7), so that record's document URI holds. The line that said they lasted one run is gone, with app.ari's `min_libcvc` at 4.0.24.
  - **Adding:** + on a Public hubs row, or Favorite on an open hub in the Hubs table. Each address is a favorite once.
  - **Editing:** Edit checks the address, the nick and the code page.
  - **Connect:** a favorite's Connect gives the adapter its nick and code page.
  - **At start:** the favorites marked Connect at start connect one a second, unless `cfg.no_autoconnect` is set.
  - **Public hubs:** a row's Connect gives its link to the adapter. This hub's own row shows the hub instead.

**Connecting from a list, as built** (Joe, 2026-12-20: "make sure that when the sublevels client runs on native, it is clear to the user how to connect to a hub from the hublist. Focus on UX principles"). The walkthrough that led to it is in the shared notes, client-hublist-ux.md.
- **Public hubs, in order:**
  - **On opening the tab:** the lists load, and the first is shown.
  - **The source line:** "Lists from <the hub you're on>, fetched 12 min ago". On no sublevels hub, thistledown's public `/hublists`, and the line says so.
  - **Picking a list:** from the lists' titles (their source's host).
  - **The filter** matches name, description and address: "3 of 412 hubs".
  - **The table** shows name, users and description, sorted by users with the most first, a page at a time, the first hub selected. Its line says "Select a hub and press Enter, or Connect, to join it".
  - **Under the table:** the selected hub's details, and Connect, Copy address and Add to favorites.
- **Connect** (Enter, a favorite's, or Quick connect) shows that hub's view at once, as DC clients open a hub window.
  - The view says "Connecting as <nick>…", then "Logging in as <nick>…" (a command line's hub "Waiting to connect as <nick>…" first).
  - A password ask and a redirect are there.
  - **A redirect sends nothing held for the hub left.** Chat and private messages held past a hub's flood limits, a waiting search and the `$GetINFO`s are dropped when a hub's address changes (a redirect followed, Follow, a site's NMDC address): a `$To: bob` written for one hub's bob never reaches another's.
  - After a refusal, it shows the hub's own words, whether it will try again, and Reconnect with Change nick, or Edit favorite.
  - **Disconnect and Reconnect:** Disconnect on a hub still waiting in the start queue takes it out of the queue ("Taken out of the start queue."), and Reconnect connects it anew.
  - A hub already open is shown, not connected twice. This hub's own row shows the Hub tab.
- **The Hubs tab** is the overview.
  - Every row shows its state and the hub's last line. A row is selected, and Enter or Open shows it.
  - With no hubs: "No other hubs yet", with Public hubs and Quick connect.
  - A hub waiting for the user while another view is shown is named in the header, with Show. It is counted beside Hubs in the view bar ("(1 waiting)") and in Views › Hubs ("Hubs (1 waiting)").
- **The views are a bar of buttons** (`nav.ari`; Joe, 2026-12-20: "instead of radio buttons please lean on Icons with tooltips (like we did for nicotina buttons- showing them pressed when selected and raised when unselected)").
  - The bar has Hub, Hubs, Public hubs, Files, Messages, and Hub admin for an op or an admin. The view shown is pressed in and the others are raised. A hub view's Chat, Users, Message of the day and Rules are the same kind of bar.
  - **Where the window draws emoji** (`ui.icons`, as nicotina's `session.caps.icons`), each button is an emoji with its word as a tooltip: 🏠 Hub, 📡 Hubs, 🌍 Public hubs, 📁 Files, 📩 Messages, 🛠 Hub admin; 💬 Chat, 👥 Users, 📜 Message of the day, 📃 Rules. The list and hub actions are 📋 Copy address and ⭐ Add to favorites, and Connect keeps its word beside 🔌.
  - **In a terminal** they are words: `[>Hub<][ Hubs ][ Public hubs ][ Files ][ Messages ]`. Hubs waiting for the user and unread messages are counted beside their buttons.
  - **The bar fits 80 columns** with every button and both counts. In words, Hub admin is "Admin" (its tooltip and the Views menu keep "Hub admin"). Ten or more hubs waiting show as "(12)", without "waiting", since the header's line names them.
- **Until the client can reach a plain hub,** Connect says why at the button, and Copy address leads.
  - Natively, the line comes off when the vanilla adapter's pump sets `sublevels.client.nmdc_ready`.
  - In a browser it stays (`cfg.page`, from the page's `sublevels_entry.json`).
- **The view a run starts on:**
  - the launch sublevels hub's;
  - else the command line's first hub (`cfg.hubs`);
  - else Hubs, when favorites connect at start;
  - else Public hubs.
  - Connecting at start never moves the user after that. The command line's addresses connect first, then the favorites, each once, one a second.
- **The launcher** takes bare addresses and runs with no sublevels hub (§7, as built).
  - On no sublevels hub, the public lists are asked by a process of their own (5 s at most), so nothing waits for them. The tab says "Loading lists from thistledown.sublevels.net…" meanwhile.

**Passwords are never stored.**
- libcvc keeps only bearer tokens captured from HTTP replies, and its settings are plain text. So there is no safe place for a hub password.
- A favorite that needs one shows "asks for a password", and the client asks when the hub sends `$GetPass`.
- What is typed sits in state only while it is typed, as nicotina's sign-in does, and is cleared when `$MyPass` goes out.
- A host-held secret field, with credential values in `net-send`, would let a password be remembered. That is a later libcvc issue.

## 6. A nicotina per sublevels hub

- **One nicotina application per sublevels hub's site.** The app mounts `nicotina/main.ari` once per site, from its own `mounts:` slot, as `nic_<site>`, with `--instance https://<site>` as its argv and `catalog: 1`.
  - Two hubs on one TX.WTF site share it, since a credential is a site's.
  - A spike on libcvc 4.0.16 showed one document mounted twice from a slot, with different ids and argv, as two separate applications, each with its own arguments.
- **The app's own session per site.** It keeps one `session.ari` per site, at `sessions.<h>`, for Messages, Files and the account link.
- **In the browser:** the launch site's nicotina only.

## 7. The command line

```
sublevels-client [app] [ADDRESS ...] [options]
  ADDRESS  dchub://host[:port]   nmdc://host[:port]   nmdcs://host[:port][/?kp=SHA256/…]
           https://host          a sublevels hub's site: its relay and TX.WTF from discovery (§3)
  --hub ADDRESS                  the same as a positional address; repeats
  --nick NAME                    the nick for hubs without a favorite
  --no-autoconnect               leave the favorites' autoconnect off for this run
  (as today) --txwtf URL --relay URL --room NAME  a sublevels hub given directly; --window, --sign-in, …
```

- **Bare addresses mean `app`.**
- **The order:** the launch sublevels hub, then the addresses in the order given, then the favorites, each once.
- **`adc://` and `adcs://`** are refused, with a plain line.
- **No password** goes on the command line.
- **The policy.** The launcher's policy allows `tcp://*` (public addresses only) for the addresses users type.

**As built** (`client/bin/sublevels-client`, 2026-12-20):
- **Addresses:**
  - `dchub://`, `nmdc://`, `nmdcs://` or a bare `host[:port]`, positional or `--hub`, in the order given. They go to the app as `cfg.hubs`, so they connect at start before the favorites, and the run starts on the first.
  - Refused, each with a line and exit 2:
    - `adc://` and `adcs://`;
    - `http://` (a site is `https://` only);
    - a user or password in an address;
    - a nick with a space, `$`, `|`, `<` or `>`.
- **A sublevels hub's site,** `https://host[:port]`, positional or `--hub`, one a run (one relay before L1). The launcher reads `https://host/.well-known/sublevels` (§3) before anything starts.
  - **The fetch:** `curl -q --proto =https --max-redirs 0`, at most 64 KiB in 10 s, with no credentials, no redirect and no curlrc, to that origin alone.
  - **A relay it can dial, and a TX.WTF:** they become `--relay`, `--room` and `--txwtf`, and the run is the shell, as when they're given directly. The relay is the first `grpcs://host:port`; then `wss://host[:port][/path]`, where the host dials it natively (transfix/libcvc#2093: the capability `relay.wss` in its `host-info --json`, or, on a host with no `host-info`, its `--help`'s `--relay` entry naming `wss://`); then `grpc://` or `ws://`, only on this machine's own addresses (a test hub's). The TX.WTF site is `https://`, or `http://` on them. `--relay` takes `wss://` (with a path) too.
  - **No relay it can dial, or no TX.WTF:** the hub's own address, `nmdcs://` pinned to its keyprint (else `dchub://`), goes first among the plain hubs, with a line saying why and what needs the relay, in the no-relay views' words: "thistledown.sublevels.net: its relay is only reachable from a browser (wss://), so this client joins it over NMDC at nmdcs://thistledown.sublevels.net:411, pinned to its keyprint; Change name, Sign in, direct messages and Files' downloads need its relay." Native libcvc 4.0.21 can't dial `wss://` (its relay's WebSocket transport has no TLS), and thistledown publishes only `wss://…/relay-ws`, so `sublevels-client https://thistledown.sublevels.net` is thistledown as a plain NMDC hub until either changes: a release with transfix/libcvc#2093, or thistledown publishing a `grpcs://` relay URL (both under way, on Joe's word).
  - **Its own host only:** every relay URL, the TX.WTF site and the hub's addresses that the answer names are on the site's host or a subdomain of it (this machine's addresses count as one host). The relay is handed the sign-in and a plain hub may ask for a password, so an answer naming another host is refused: "its discovery names a relay on another host, other.example; this client joins only the site's own".
  - **Refused**, with a line and exit 2: not a sublevels hub (no `sublevels` in the answer, or not a 200), an answer that isn't JSON or is malformed, anything named on another host, a site that doesn't answer, two sites, a site beside `--txwtf` or `--relay`, and a site with a path or a user.
  - **The policy** allows the site's origin, so the app's own discovery of the hub can read it, and never gives it a credential.
  - **The keyprint** pins the hub's `nmdcs://` connection (§2), in the address the launcher passes on. ari has no keyprint pin for a relay, only `--relay-ca`.
- **`--nick`** is the app's `me.nick`, a plain hub's nick where no favorite gives one. **`--no-autoconnect`** is `cfg.no_autoconnect`.
- **A plain hub's nick,** where no favorite names one: `--nick`; else a signed-in account's name; else the kept nick; else a new one (the spec writer's decisions, 2026-12-31 and 2027-01-02).
  - **A signed-in account's name** is `me.name` while `me.account` is "1": the hub's `sublevels.whoami` said the connection is no guest's (`guest` false), whether it signed in at the relay (`--sign-in`, `--relay-credential`) or was linked to the account. A TX.WTF guest's link is still a guest's. Each link and unlink clears it until whoami answers again, so the tick a link is made gives no name.
  - **Only the account nicotina says is signed in.** `me.account` is "1" only while nicotina's session is "in" and whoami's name is its user (`sessions.site.me.username`, case aside). A connection that joined as the account keeps its credential until it joins again, whatever the session does after, so after a switch to another account the connection's old name isn't given.
  - **After a sign-out** (nicotina's `signed_out` or `expired`), whoami doesn't set it again until an account signs in again (`signed_in`, `switched`, `restored`); a TX.WTF guest's `guest_in` doesn't count.
  - **A connection that joined as the account** (whoami: no guest, not linked, whatever nicotina's session says yet) has nothing to link (the hub links a guest's only), so no link is asked for it, and the "this connection is not a guest's" line doesn't show. Change name there, as on a linked connection, leaves the relay's name and the hub's kept nick for the client id alone: those are the guest's.
  - **Never a guest's name at the relay,** which can be `guest-` and the first 4 hex digits of the client id: third-party hubs could tie a user's visits together by it.
  - **In a relay run,** the start queue waits, 10 s at most, until there is an account's name to pick or there won't be one: no relay (`relay.status` "none"), one the host couldn't reach ("unreachable: …"), or one joined whose hub has answered whoami (`me.whoami_seen`) and then either an account's connection, or nicotina's session "out" or a TX.WTF guest's ("guest", "guest-in"), or "in" with its event seen and no link still to make (or one the hub refused). libcvc 4.0.24 joins before init, so "joined" alone says nothing.
  - **Without a random source** (a host with no `random-token`), no nick is kept: one is made for the run alone (`me.nick_run`, not saved), from the time and the client id.
  - **The kept nick** is `guest-` and 4 random hex digits, picked once, the first run without one, and kept in the app's `saved:` (`me.nick_default`), so it is the same every run. It is random, not taken from the client id, so the hubs a user visits can't tie their visits together by it. The app alone and a shell keep it in separate stores, so each picks its own.
  - **It is shown.** The hub's line reads "Connecting as guest-3f9a…", with Change nick beside it. The run in which it is first used, the line adds "(a name picked for you; change it any time)" (`me.nick_picked`, kept in `saved:` until then).
  - **Change nick** keeps the new nick from then on. While the hub is connecting, logging in or waiting to try again, it gives that attempt up and connects as the new nick.
  - **The note** shows until a hub connects with the kept nick, and for the rest of that run; a line that only shows it (a queued hub a sign-in then takes over) doesn't use it up.
  - **A hub that refuses a nick** (taken, invalid, registered only) gets the refusal line with Change nick focused, and nothing connects again until the user acts. That holds for `$ValidateDenide`, and for a refusal the hub says in a line and then closes while the login is under way (this project's hub for registered users only: "This hub is for registered users only.").
  - **A password refused in the clear** (this project's hub, for a registered nick, with no TLS address to move the login to: "… Log in over TLS (nmdcs://): this hub does not take passwords in the clear.") isn't tried again either, and the line adds "Connect to the hub's nmdcs:// address to log in with the password."
  - **A hub that takes TLS connections only** and names no address to move to (this project's hub: "This hub takes TLS connections only (nmdcs://).") isn't tried again over plain NMDC, and the line adds "Connect to the hub's nmdcs:// address instead."
  - **Change nick mid-attempt** keeps what the hub connects with besides the nick: a favorite's code page and its redirects setting.
- **The command line's hubs are listed from the first frame,** "queued" ("Waiting to connect as …"), while the start queue connects them one a second; each connect then only changes that status.
- **A sublevels hub** is `--txwtf URL` and `--relay URL` together, one without the other refused. With them, it's the shell, as before; the app's arguments go in its `sublevels_entry.json`.
- **With neither**, it's app.ari alone, as the outermost document, so its favorites are kept. A bare `sublevels-client` starts on Public hubs, over thistledown's public lists.
  - **An optional relay block.** app.ari's `relay:` block says `optional: true` (libcvc 4.0.24, transfix/libcvc#2031): given no relay, the host runs it with `relay.status` "none" from the load, and the staged copy is app.ari as it is (the launcher no longer strips the block).
  - **`relay.status` "none" tells the app** there is no relay, as `--no_relay 1` (kept for tests) does: what needs one is off. The run starts on Public hubs or the command line's hub, not on the relay's. An optional block whose relay can't be reached reads otherwise and is tried again.
  - **What needs the relay is disabled, with the reason as its tooltip and a line saying so:** Change name, Sign in, Hub admin, NMDC users' private messages and Files' downloads.
    - With no relay: "needs a sublevels hub's relay".
    - Once a joined relay is lost: "the hub's relay isn't connected".
    - Files searches the plain hubs alone. Messages says which messages need the relay.
- **The policy:** thistledown's public lists, then, where the host takes each kind of line (`ari check --net-policy` asks it first; libcvc 4.0.24 does, with N5, transfix/libcvc#1989):
  - `allow tcp://*` and `allow tcps://*`, so the app reaches any public hub, a favorite's or a list's: libcvc lets a wildcard reach public addresses only.
  - A line for each address given, `tcp://host:port` (`tcps://` for an `nmdcs://` one), which allows a private one, a LAN hub.
  - In a run of the app alone, `allow https://*` too, for a hub's own `https://<its host>/.well-known/sublevels` (§3): the pump fetches that URL alone (nmdc_pump.ari refuses any other before the fetch, and a reply from another URL, a redirect), with no credential. It isn't written in the shell, where nicotina would have it too.
- **The stage:** `${XDG_CACHE_HOME:-~/.cache}/sublevels-client/stage`, replaced in place each run, so a shell finds an application's kept record by the same document URI (#2030). Its lock is a kernel lock, `flock` on `stage.flock` beside it, held while the launcher or the host it runs lives. The host inherits the descriptor, so a killed launcher doesn't free a stage still in use, and a crash leaves nothing stale. A launch that finds it held stages privately and removes that copy; so does every launch where there is no `flock` (macOS, some Git Bash builds).

## 8. Hub counts (the tag's H:)

- **The classes:**
  - **op:** after `$LogedIn`, or once your nick is in `$OpList`;
  - **registered:** after a `$GetPass` answered and accepted;
  - **normal:** otherwise.
  - On a sublevels hub's relay: op or admin roles count as op, an account as registered, and a guest as normal.
- **A hub counts from its `$Hello`,** so the first `$MyINFO` sent there counts that hub too. Every hub counts, those on a relay included.
- **The tag:** `<sublevels V:<version>,M:P,H:<normal>/<registered>/<op>,S:<slots>>`.
- **When the counts change,** `$MyINFO` is sent again to every online NMDC hub, at most once every 10 seconds a hub (P2 §5).
- **A sublevels hub's relay** learns the counts from the app's `sublevels.hello`, and writes them into the tag it gives the app's user (the hub's half in #241). The app sends them in each hello, and sends the hello again when they change, at most once every 10 s (`me.ari`'s `sl-me-hello-counts`).

## 9. The browser: the gateway (off by default, later)

- **Auto-connect:** the page joins its own hub's relay, as today.
- **Other hubs:** only through that hub's gateway, built after the native client works. The page runs the same DSL client, over `ws-open` to the gateway.
- **The gateway is a byte tunnel.** It doesn't read NMDC, but it decides where the bytes go and how many:
  - **Who:** signed-in accounts only. The page sends the TX.WTF credential in its first message, filled in by the host, so the page never holds the token.
  - **Where:** only addresses in the hub's configured public lists. Each is resolved and checked public, as `public.fetch_checked` does.
    - For `nmdcs://`, the gateway does the TLS, pinned to the list's keyprint.
  - **Caps:** 5 sessions per user, 50 on the hub, and 3 per remote hub.
  - **Rates:**
    - 6 new sessions a minute per user;
    - 64 KiB/s from the remote hub and 8 KiB/s to it, per session;
    - a budget for the whole hub;
    - an idle timeout.
  - **Counted** in D14's analytics.
  - **Off by default.** An operator turns it on for accounts.
- **What it costs the operator:**
  - each session's bytes, including the remote hub's whole broadcast stream;
  - their address on every remote hub, where clone limits and bans apply to everyone behind it.
- **What the browser gets on plain hubs:** chat, private messages, the user list and passive search. No transfers: the gateway reaches listed hubs, never peers.

## 10. What a big login costs

Measured on libcvc 4.0.16 natively. 3000 synthetic `$MyINFO` lines (264 KB) were parsed in an `on_tick` resident, a chunk a tick, each read from state and written as a row with one `state-set-tree`:

| Parser | Steps a line | CPU for 3000 | Longest tick, at 10 / 25 / 100 lines a tick |
|---|---|---|---|
| all fields, the tag split | 485 | 1.10-1.16 s | 5-8 / 12-14 / 40-52 ms |
| lean: the tag kept as text | 155 | 0.47-0.52 s | 2 / 5-7 / 18-20 ms |

**What follows:**
- **Not in an action.** An action (5,000 steps) parses about 11 lines.
- **The plan:**
  - the lean parse at about 60 lines a tick (about 10 ms of a frame), so a 3000-user login is rows in about 50 ticks;
  - the derived fields filled in during idle ticks;
  - hubs started a second apart, with the per-tick allowance shared between them.
- **`$Key`** costs 11,257 steps once a connection with the bit operations, against 61,367 with arithmetic XOR.
- **Not measured yet:** the browser.

**As built (S3, `components/sublevels/nmdc.ari`), measured on LA's libcvc build, natively:**
- **A `$MyINFO` costs about 0.7 ms** for a new user and 0.5 ms for an update. Of that:
  - the parse is about 0.3 ms (the DSL is about 2.5 µs an operation);
  - the row is 13 nodes, the fields the views read, and making a node costs about 12 µs (writing one that exists, under 2 µs).
- **So the share a tick is time, not lines:** 8 ms of parsing a tick (`sublevels.client.nmdc_budget_ms`), shared between the hubs with lines waiting, the time checked after each line.
  - 1500 users take some 135 ticks, and no tick runs past 15 ms; 3000 take about 330 ticks, about 5 s at 60 frames a second.
  - Rows appear as they are parsed.
- **The names beside the chat** are kept one node a user, operators apart. They are rebuilt by one read, a sort and a join, at most every `max(2, users / 500)` seconds and once the list is in: about 13 ms for 3000.
  - A case-blind sort would cost a DSL step a name (some 20 ms more), so each part is in code-point order.
- **The `$Key`** uses a table of the 256 nibble-swapped and escaped values, written out in nmdc.ari (building it took over 2500 steps): a few hundred steps a key.
- **Later: a big `$UserIP`.** An op's `$UserIP` of every user is one frame, parsed in one tick: about 0.5-0.7 s for 10,000 users. Splitting it across ticks is still to do.
- **What would make a big list cheaper** is libcvc's, not this document's: a cheaper node, or a bulk write of rows.

## 11. Tests

- **The client against P13**, with `ari test` and the network on:
  - scripted fake hubs, one per scenario, started by the test runner: plain and TLS with a pin, passwords, refusals, redirects, cp1252, a 3000-user burst under the tick budget, and the hub counts across three hubs;
  - and this repository's hub with TX.WTF off.
  - Third-party hubs, as black boxes, come later.
- **The views:** `ari snapshot` in FTXUI, tvision and `arigl`, from fixtures: two hubs, the "no TX.WTF" lines, Public hubs and favorites.
- **The launcher:** its addresses and autoconnect (`client/tests/app.sh`).
- **The server:** the discovery document and the public lists (`server/tests/test_discovery.py`), and `sublevels.hello`'s counts.
- **The gateway:** its refusals, caps and rates, and a page through it to a fake hub.

## 12. Order

The libcvc parts (§2) come first, then the sublevels parts, then the gateway.

**Can go at once:**
- P13, the client-side spec;
- this document;
- the server's public lists and discovery document;
- libcvc's LA and N4.

**Then:**
- N5, then a libcvc release with LA, N4 and N5;
- the client (`nmdc.ari`, which also waits for P13), the multi-hub views, detection, and the hub counts on relays;
- later, L1, for several sublevels hubs on their relays with a nicotina per site;
- last, LW and the gateway.
