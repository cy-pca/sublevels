# DMs in the hub app (DM1 to DM4)

Status: AGREED (Joe, 2026-12-11). DM1 BUILT (2026-12-11, its "As built" in §2). DM2 BUILT, on with
a libcvc that has the room and chat verbs on a relay, off before (its "As built" in §2). DM3a BUILT
(its "As built" in §2); the rest of DM3, and DM4, not started. Joe, 2026-12-10: "We need to support DMs in the sublevels client." The target is
D21's C-D5 ([CALLS.md](CALLS.md) §4): one set of DMs. In the sublevels and NMDC context, nicotina
and TX.WTF DMs are the same conversations as sublevels DMs and NMDC private messages, and TX.WTF's
conversations are the source of truth. This plan comes from a survey of cy-pca/sublevels main at
ea3029c, nicotina 36f14df, cy-pca/txwtf 311755c and transfix/libcvc 327c15a.

## 1. What exists

- **The hub app has no DMs** (before DM1). The Hub tab says "Private messages aren't available in
  this client yet", and the Messages tab only points to nicotina.
  `components/sublevels/conversations.ari` is orphaned: nothing imports it, and it reads the state
  of a `dm.ari` mount that was removed.
- **TX.WTF DMs already reach the app.** Its copy of nicotina's `session.ari` polls
  `GET /social/dm/conversations` for a signed-in user, so `sessions.site.dm.{rows,unread,count}`
  is filled; nothing shows it.
- **nicotina's `dm.ari`** has the conversation list, the thread, plaintext DMs everywhere, and
  E2EE natively with `--e2ee-store` (not in a browser). Group DMs are listed but opened as if 1:1,
  and can't be created there.
- **App ↔ NMDC private messages** need libcvc's room and chat verbs on `relay:` documents
  (libcvc#1655). That's transfix/libcvc#1807 (CR2a), open and being rebased.
  - The hub side is mostly there: `bridge.py` turns a participant's room DM into `$To:` and back.
  - `Hub._to` routes an NMDC user's PM only to `cyprty`-labelled participants. `sublevels` and
    `nicotina` users get "can't receive private messages yet".
- **The bridge to TX.WTF DMs (C4) isn't started.** No sublevels code calls `/social/dm`,
  `/guest/login/hub` or `GuestLoginAsHub`. TX.WTF's side has the guest accounts (C1a,
  cy-pca/txwtf#61, merged): device-key guests, `/guest/login/hub` for a hub's own NMDC guests,
  `dms.guests`, and blocks on DMs (#63).
- **Docs disagree.** EVERY_CLIENT §4 and CU-D6 say TX.WTF DMs stay separate from NMDC PMs, and P3
  §5 specifies ephemeral room DMs with history only in the app. Both predate C-D5, which overrides
  them; DM1 updates those docs.

## 2. Phases

1. **DM1: TX.WTF DMs in the hub app, for signed-in users** (client, plus one hub field).
   - A Messages tab built on `sessions.site.dm.*`:
     - the conversation list with unread marks (and a count on the tab's menu label);
     - the thread, with send and read (`/social/dm/conversations/<id>/messages`, `…/read`);
     - group DMs shown as groups.
     It reuses nicotina's dm views where they fit, without the duplicate polling and the
     browser's optional-verb warnings that loading `dm.ari` whole brings.
   - The hub publishes each user row's TX.WTF account id (`account`, for `txwtf:` principals
     only), beside the rows (`users.rows_accounts.<i>`), to signed-in connections only. "Message" in the Users context menu then opens or creates the 1:1
     (`POST /social/dm/conversations?other_user_id=`).
   - `notify` for a new DM while the tab isn't showing.
   - Encrypted conversations show "encrypted: open in nicotina" in the browser, as nicotina does,
     and work natively once the launcher passes `--e2ee-store` (a launcher change in this phase).
   - Update EVERY_CLIENT §3-§4, P3 §5, spec/client/STATE.md and CLIENT_UI §4.3 to C-D5.
   - **As built (2026-12-11).**
     - **The tab:** `client/components/sublevels/messages.ari` (it replaces the orphaned
       `conversations.ari`). It reads the app's session at `sessions.site` and asks TX.WTF only
       for what that doesn't keep: who a conversation is with (`/user/profile/<id>`), a group's
       name and members (`/social/dm/conversations` once a conversation is new to it,
       `…/participants` once a run), and a thread when it is opened. It never polls: the list
       follows the session's own looks, and after a send or a new conversation it asks the
       session for one (`session.cmd news`).
     - **Unread:** the session's own marks (`dm.unread`, `dm.count`). Opening a conversation posts
       `…/read`, clears its mark and reads its notifications. Views › Messages shows the count
       (a read-lane label, so `string.join`, not `str-concat`).
     - **`notify`:** a new message while the tab isn't shown, as "Message from <user>[ in
       <group>]: <text>". A click opens it. Only when the app runs alone: in the shell (the
       launcher and the page) nicotina's app already notifies the same DMs.
     - **`account`:** NMDC TX.WTF logins carry it from their own `GET /user/`, and DC proxies
       from their principal. A relay row carries it from that connection's own `sublevels.whoami`
       or `sublevels.hello`, with care:
       - `ctx.client` (libcvc 4.0.14, ID4c) is the relay's record of the caller, but a record is a
         device's, not a connection's, and its client id is an identifier, not a credential. A
         client with no device id is hashed on its addresses, so before DM1 every page behind the
         site's proxy shared one. One device may also hold several connections.
       - So the hub takes it only from a verified record (its device proved its key) with exactly
         one open relay connection, which must then be the caller's, and keeps that connection's
         pid. The row shows it only while that pid is still the record's newest and only
         connection, verified, and heard from within 120 s.
       - It goes when the connection's calls act as a guest or a hub account, at once when the
         record leaves the registry, and at the 120 s expiry, which publishes the rows again.
         An account holds at most 8 client ids, and a full map takes no more.
       - The page now has a device identity of its own (`"device_identity": true`, a device id and
         key in localStorage), so each browser is its own record.
       - The lasting fix is libcvc saying which connection made a call (a pid on the call's
         context, transfix/libcvc#1653): then the hub keys it by connection.
       - **Visible to every relay client:** a signed-in user's row, even one named guest-<hex> or
         a guest name, shows their TX.WTF user id.
     - **Message:** in the Users tab's context menu and as a button in the picked-user pane. It is
       offered while the app's TX.WTF session is in, and hidden for rows without an account and
       for the session's own (`sessions.site.me.id`). Not signed in, it says so and does nothing.
     - **Names:** from each conversation's participants (`…/participants`, which any member may
       read), never `GET /user/profile/<id>` (UserListRead or a shared group, and a counted view).
       An unknown one shows as "user <id>".
     - **Read:** a conversation is marked read once its messages were shown. A plaintext one is
       marked once it has loaded. An encrypted one is marked when the fragment opened something
       in it (or it is empty), never while it stays locked.
     - **Encrypted conversations:** a fragment of their own, `dm_e2ee.ari`, loaded beside the
       session with its own `requires:`. An imported library's `requires:` aren't the importing
       document's, so its `e2ee-*` verbs would have been the app's, and the page's warnings.
       - It reads and writes with the keys the store holds (nicotina's handle,
         `txwtf.<host>.<user id>`). It never makes, publishes, backs up or replaces them: nicotina
         does that, and the tab says to.
       - In an encrypted group it reads but doesn't write yet (`e2ee-seal-group` is DM4's).
       - `client/web/build.sh` stages `dm_e2ee_web.ari` in its place, which declares no verb and
         says to open the conversation in nicotina on a computer.
     - **The launcher** passes `--e2ee-store` (nicotina's `<config>/nicotina/e2ee`, for a host
       that has the flag; `--e2ee-store` and `SUBLEVELS_E2EE=0` change it).
       - **The lock:** in its shell the hub app and nicotina's app are both `local` and share the
         one store. A nicotina run on its own at the same time finds it in use, and its encrypted
         conversations stay locked, saying why.
     - **Known limits:**
       - In the shell, nicotina's app and the hub app each keep a session, so reading in one
         doesn't clear the other's unread mark.
       - A relay client that never calls `sublevels.whoami` (a cyprty client, a plain document)
         has no `account` on its row.
       - Making a group DM isn't in DM1.
2. **DM2: app ↔ NMDC private messages** (once a libcvc release carries #1805 and #1807).
   - The app does `room-join`, posts with `chat-post` to an NMDC user's bridged pid
     (`_nmdc_<escaped nick>`), and reads with `chat-channels` and `chat-messages`.
   - These conversations show in the same Messages list, marked as NMDC users.
   - The hub routes NMDC PMs to `sublevels` and `nicotina` participants through `bridge.dm_to`,
     not only `cyprty` (`hub.py` `_pm_participant`, `is_app_user`).
   - A stopgap: history lives in the relay's memory, as P3 §5 says, until DM3.
   - **As built (2026-12-11), on with a libcvc that has the room and chat verbs.** It needs those
     verbs on a `relay:` document (transfix/libcvc#1807, stacked on #1805). Built and tested
     against a local build of #1807's head (8c6290004) beside arisrvx 4.0.14, which needs nothing
     new.
     - **Off before that** (Joe, 2026-12-13: "Dormant on 4.0.14"): the verbs are optional
       requirements of `dm_nmdc.ari`. On libcvc 4.0.14 to 4.0.16 the app loads with a warning for
       each, and `dm_nmdc.ari` touches none of them (`dn-able`, its `(has? ...)` guard). It sets
       `dms.nmdc_off`, which Messages shows ("NMDC users' private messages need a newer libcvc
       than this app runs on"), and no hello says the app reads room DMs. So the hub keeps telling
       NMDC users that it can't receive them yet. It turns on by itself on a libcvc with the verbs;
       sublevels' pins (CI's `LIBCVC`, `install.sh`, `ARIGL_WEB`) move to that release then.
     - **The client:** `client/components/sublevels/dm_nmdc.ari`, a fragment the app loads (its
       own `requires:`: a document with no relay has no room verbs, so `messages.ari`, which the
       tests run alone, holds none). It links the app's `relay`, `conf` (the room the relay sends;
       a mounted app sees it only through the link), `dms` and `ui`.
       - It joins the hub's room on the app's own relay once that has joined (`room-join`: a post
         needs a present participant), the room's name copied from the hub's mirror into
         `dms.nroom_name` by `messages.ari`.
       - On each push (`chat-rev`) it reads the direct conversations with bridged users
         (`chat-conversations`, `chat-messages`) into the list's NMDC rows ("zed · NMDC", their
         unread marks, "not on the hub" for one who left), which `messages.ari` puts after the
         TX.WTF ones; Views › Messages counts both.
       - The conversation shown is drawn and read; a message from them while Messages isn't
         shown is a notification, when the app runs alone (as DM1's). The first look takes the
         conversations as they are; one that starts later is new from its first message.
       - **Guests too:** NMDC users' private messages need no TX.WTF, so the list shows signed
         out, and only the TX.WTF rows wait for a sign-in.
       - **Message** on an NMDC user's row (the hub's new `via: "nmdc"` on their rows) opens the
         conversation with their bridged pid (from `room-roster ... "bridged"`), for anyone, once
         the room is joined. An NMDC user whose row has a TX.WTF account (they logged in with its
         password) gets the TX.WTF conversation instead while the app is signed in, since DM3a
         bridges it to their DC client. Signed out, it's the room DM.
     - **The hub:** an app connection says it reads room DMs in `sublevels.hello`'s new third
       argument ("dm", once Messages has joined the room), kept for its record's one open
       connection, as `account` is (`Hub.note_reader`). An NMDC user's PM to it is then a room
       DM through the bridge (`bridge.dm_to`). An older app, nicotina or a plain document still
       gets the bot's "can't receive private messages yet", so nothing is sent where it can't be
       read. A reply to an app user who wrote first already went back through the bridge.
     - **Not encrypted:** NMDC carries plaintext, and the relay keeps the history in memory (1000
       messages a conversation), so a restart of the hub loses it until DM3.
     - **Tested:**
       - `client/tests/nmdc_dms.py` runs a hub with its bridge, an NMDC client (zed) and
         `client/tests/messages_nmdc.ari`, from app.sh. zed's PM arrives as a room DM, the list
         shows it unread, Message on zed's row opens it, and the reply reaches zed as `$To:`.
       - In the launcher's shell (the hub app mounted beside nicotina's), a guest gets an NMDC
         user's PM in Messages.
       - The hub's routing has unit tests.
3. **DM3: one set of DMs (C4)** (hub and TX.WTF).
   - The hub bridges `$To:` to and from the TX.WTF conversation between the same two identities:
     - NMDC account users through the session token the hub already holds for them;
     - NMDC guests through a hub service account with `GuestLoginAsHub`, as `hub:<client id>`
       guests;
     - app guests as device-key TX.WTF guests (`device-sign-challenge`, in #1807), linked to their
       relay connection.
   - The hub hears new DMs for its NMDC identities over `/ws/events` (or polls), and turns
     refusals (`dms.guests`, blocks) into bot PMs.
   - **E2EE guard:** an encrypted conversation can't be bridged to NMDC, which is plaintext.
     TX.WTF refuses to encrypt a conversation with a bridged identity, or the hub tells the NMDC
     side "this conversation is encrypted; read it in the app". Decided: the first (Q2).
   - DM2's relay-memory history becomes the TX.WTF conversation.
   - **DM3a as built (2026-12-12): NMDC users logged in with their TX.WTF password**
     (`server/src/sublevels/nmdc/txwtf_dms.py`), the first of DM3's three identities. It needs no
     new TX.WTF route and no secret: the hub already holds each such login's session (P2 §4),
     memory only, and acts with it as that user.
     - **Out:** a `$To:` from such a login goes into the TX.WTF conversation with the target. The
       target is an NMDC login, a relay client acting as an account (its row's `account`), a DC
       proxy, or an account not on the hub (`GET /user/by-username/`).
       - The hub asks TX.WTF about any name it would otherwise call not online. So an account the
         hub's list of usernames doesn't hold yet still gets it: one made a moment ago (the list
         is read 2 s after an account is made), or any account on an external TX.WTF that gives
         the hub no list.
       - An NMDC recipient online gets the `$To:` once TX.WTF has taken it, so TX.WTF's blocks and
         DM settings hold on NMDC too. Any 4xx is a refusal: a bot line instead, and nothing is
         delivered (a 403 is a block or the recipient's DM settings, a 422 an empty message).
       - A 401 is the sender's session, not a refusal. The hub asks again, as the accounts'
         re-check does (`GET /user/`), and a session that ended closes the login the same way.
       - An app user reads it in Messages (DM1), not as a room DM.
       - One not on the hub gets it in TX.WTF, and the sender is told so, once.
     - **In:** every 5 s each such login's conversations are read. New messages from anyone but
       them come to their DC client as `$To:`, from the name the hub lists the sender by (a
       nick, a relay name) or their TX.WTF username.
       - The first look is at the login, and it takes them as they are. What came while they
         were away stays in the app, and what comes after the login reaches them.
       - A conversation counts as read only once its messages are in hand. One that couldn't be
         read (a 429, a 5xx, no answer) is read again at the next look, and the hub logs the
         status.
     - **A reply goes to whoever wrote.** Each name a `From:` showed a login is kept with the
       account behind it, and a `$To:` to that name goes to that account first. TX.WTF doesn't
       check a username's characters, so one that isn't a nick is shown changed (`a b` as
       `a_b`), and a guest may hold the changed name: the guest gets nothing.
     - **Not twice:** the hub keeps the ids it posted, which the recipient's own look skips. A
       look that reads a conversation while the hub's post into it is under way leaves it for the
       next look.
     - **Encrypted conversations are never bridged** (Q2's guard, until TX.WTF refuses to encrypt
       a bridged one). A post into one is refused: an online NMDC recipient still gets the
       `$To:` (NMDC is plaintext anyway), unkept, and the bot says so once. A message that comes
       in one is only announced, "read it in the app".
     - **Groups aren't bridged** (DM4).
     - **TX.WTF away** (no answer, or a 5xx): it goes as before DM3, unkept.
     - **The app:** Message on a row with an account opens the TX.WTF conversation while signed
       in (DM1), an NMDC login's included, which the hub now bridges to their DC client.
     - **Left for DM3b and DM3c:** the hub's NMDC guests (a hub service account and `hub:<client
       id>` guests), app guests (device-key TX.WTF guests), TX.WTF's encrypt refusal for a
       bridged conversation, `/ws/events` instead of the poll, and what came while away.
     - **Known limit: every login's DMs share one rate-limit budget.**
       - TX.WTF 0.7.2 limits HTTP requests by address (its `ip:` bucket). Reads get 300 a minute
         and 60 per 10 s; writes get 120 a minute and 20 per 10 s.
       - It trusts `X-Forwarded-For` only from loopback and private addresses. The hub sends that
         header only on `POST /user/login`, so its DM calls and its `GET /user/` re-checks are
         all charged to the hub's own address: 127.0.0.1 with an embedded TX.WTF, or the hub's
         address with a remote one.
       - Each TX.WTF login costs a conversations read every 5 s, plus a read for each
         conversation that changed. A few dozen logins use up the read burst.
       - After that, a look that gets a 429 is read again at the next one, so messages come late.
         A post that gets a 429 is refused ("Message to X not sent: …"). Other calls the hub
         makes to TX.WTF from that address are squeezed too.
       - Any one of these fixes lifts it:
         - the hub sends each login's own address in `X-Forwarded-For` on its DM calls and
           re-checks, as it already does on login. This needs only sublevels, and works while
           TX.WTF trusts the hub's address as a proxy, which loopback is by default;
         - TX.WTF charges authenticated requests to a per-user bucket;
         - TX.WTF exempts the hub as a trusted local caller (`TXWTF_RATE_LIMIT_EXEMPT_IPS`);
         - fewer requests: a look per login only when something changed, driven by TX.WTF's
           events (`/ws/events`, already on the DM3b/DM3c list).
       - Meanwhile, a post that gets a 429 could be tried again for up to about 10 s (its
         `Retry-After`, else a second) before the bot says the site is busy. It would never be
         delivered unkept.
     - **Tested:**
       - `server/tests/test_txwtf_dms.py`:
         - two logins: kept, delivered once, and the answer;
         - a block holding on NMDC, in a new conversation and in one they already have;
         - an empty message and a 429 refused, not delivered, and a 503 delivered unkept;
         - a 401: the session still holds, and the session ended (the login closes);
         - a reply to a changed name going to whoever wrote, not to a guest holding the name;
         - a look while the hub's post is under way;
         - the first look at the login, and a first look that fails;
         - a conversation whose messages got a 429, read at the next look;
         - an account not on the hub, and one the hub's list of usernames doesn't hold yet;
         - an encrypted conversation;
         - an app user with an account;
         - TX.WTF away, and guests as before;
         - a login that leaves, and a look under way when it left.
       - app.sh against the embedded TX.WTF: hubadmin over NMDCS writes to dmone, the message is
         in their conversation, and dmone's answer from TX.WTF reaches hubadmin as a `$To:`.
4. **DM4: later.**
   - Group DMs reaching NMDC as chatroom bots (CALLS.md §6).
   - Browser E2EE (libcvc IDBFS) and multi-device sealing (nicotina N8).
   - Calls from a DM (D21 C3/C4).

DM1 needs no libcvc release and fixes the "no DMs at all" problem for signed-in users, so it goes
first. DM2 follows the next libcvc release, and DM3 builds on both.

## 3. Questions

- **Q1, decided (Joe, 2026-12-11: "continue with DM2"): relay memory only,** as P3 §5 already
  says, as DM2's stopgap until DM3 (the alternative was to skip DM2 and wait for DM3).
- **Q2, decided (Joe, 2026-12-11): refuse to encrypt.** TX.WTF refuses to encrypt a
  conversation that has a bridged (NMDC) member, and says why. The conversation stays readable on
  both sides.
