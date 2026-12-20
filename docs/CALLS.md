# Calls, DMs and conference rooms (D21)

Status: DECIDED in outline (2026-12-09). Joe's decisions are in §1 and §8, and the phases are in §9.

> "Through the nicotina UI we can call users like we can DM them, or we can do group DMs and call the
> group. Nicotina/txwtf DMs should be integrated with sublevels DMs in the sublevels/NMDC context."
> — Joe, 2026-12-09 (all of it is quoted in §1)

## 1. What Joe asked for (2026-12-09)

| # | Decision |
|---|---|
| C-D1 | **Private calls come first:** 1:1 and small groups, with ringing, accept/decline, and "in a call" shown to others. A general conference for everyone in the room comes after. |
| C-D2 | **End-to-end encrypted from the start.** The relay, and so the hub or TX.WTF server, never sees call audio or video. |
| C-D3 | **Any app or cyprty user can call, guests included.** NMDC clients can't: NMDC has no media. |
| C-D4 | **Calls work in nicotina alone**, with no sublevels and no NMDC. You call people the way you DM them, and a group DM can be called as a group. With sublevels, calls are part of the hub server and the hub app. |
| C-D5 | **One set of DMs.** In the sublevels and NMDC context, nicotina and TX.WTF DMs are the same conversations as sublevels DMs and NMDC private messages. |
| C-D6 | **Anonymous logins.** TX.WTF accepts a login by the client's hash id, which gives an ephemeral guest account. Non-logged-in NMDC and sublevels guests use it, and so can nicotina users browsing posts anonymously. A user can sign in at any time. |
| C-D7 | **Policy.** Admins can block anonymous calls; they're allowed by default for now. Users can block anonymous calls, calls from specific users, or calls by geolocation or other filters. |
| C-D8 | **A general conference** for whoever is in the room, which you can see into before joining: who's there. |
| C-D9 | **Later: arbitrary conference rooms and holons**, run by users IRC-style. Each room has chat bridged to NMDC, and possibly a scene, in the main window or in its own viewer window. How NMDC clients take part (chats besides main chat) is part of the design (§6). |

## 2. Where things stand (survey, 2026-12-09)

- **cyprty** is one document over libcvc's `cvc://components/conference.ari` (libcvc#1422):
  - users, chat, audio, and a camera window per peer;
  - live at cyberpcangel.com/cyprty on libcvc 4.0.9.
- **Audio:**
  - Opus at 32 kbit/s, 20 ms, 48 kHz mono.
  - Browser capture runs through AudioWorklets (`cvc-audio-worklet.js`), with the browser's echo cancellation; native has none.
  - Mixing happens in the client.
- **Video:** MJPEG, 320×240 at 15 fps, about 0.6 Mbit/s per receiver. Native and browser both work, default devices only.
- **Transport:**
  - Every media frame goes over the client's one relay connection. The relay fans it out to everyone in the room, shaped by distance tiers and per-viewer re-encoded rungs.
  - The relay never mixes.
  - The WebRTC media lane exists but is off.
- **What's missing:**
  - **One room per relay.** There are no private calls, invites, ringing, "in a call" state, or limits on who receives whose media.
  - **No media E2EE.** The SFrame plan, ARIADNE_WORLDS §13 E3, isn't started.
  - **Conference media runs only in arigl's process-wide session**, started from `CVC_ARIADNE_RELAY`. A mounted app's `relay:` link (#1715) has room-calls but no media, and room verbs for `relay:` documents are libcvc#1655, still open.
- **Usable now:**
  - libcvc's relay byte streams (X8a, #1782 and #1783) and the X9 stream encryption being built: device keys published by the relay, device-key-signed X25519, libsodium in every build including wasm.
  - TX.WTF's DMs, groups and E2EE (X3DH plus Double Ratchet). E2EE.md says the E2EE store doesn't open in a browser yet.

## 3. Identities: accounts and ephemeral guests (C-D6)

- **Two kinds of user**, both TX.WTF identities:
  - an **account**;
  - an **ephemeral guest account**, keyed by the client's hash id.
- **The hash id:**
  - It's what libcvc's client registry already uses (ARISRV_IDENTITY ID1): a salted hash of the client's device id, plus proof of its Ed25519 device key.
  - **nicotina alone** gets it from TX.WTF: nicotina signs a TX.WTF challenge with its device key (`CVC_DEVICE_KEY` in the browser). TX.WTF derives `guest:<hash(server salt, device public key)>`.
  - **With sublevels**, the hub's relay registry id maps to the same guest record in the hub's embedded TX.WTF. An NMDC guest, who has no device key, gets the registry's fallback id: a salted hash of their addresses, weaker, as D9 says.
- **What a guest can do:**
  - read public posts (anonymous browsing);
  - DM and call where policy allows (§5);
  - be blocked.
- **What a guest can't do:** post publicly, own groups, or have storage, the DC proxy or files.
- **Guest lifetime:** a guest account and its DMs expire after inactivity (default 30 days, Q3).
- **Signing in at any time** switches the client to the account. Whether TX.WTF offers to carry the guest's DMs and blocks over is an admin setting (Q3).
- **Display:** guests show as `guest-<4 hex>` with a "guest" badge everywhere, NMDC included, as today's hub guests do.

## 4. One set of DMs (C-D5)

- **TX.WTF conversations are the source of truth:** a DM between two identities, or a group DM.
- nicotina, the hub app and cyprty all read and write them.
- **With sublevels:**
  - every NMDC user, account or guest, has a TX.WTF identity (§3);
  - the hub bridges NMDC private messages (`$To:`) to and from the TX.WTF DM between the same two identities;
  - room DMs (EVERY_CLIENT §3) land in the same conversation;
  - an NMDC client sees one PM window per person, whatever client the other person uses.
- **Group DMs reach NMDC as a chatroom bot** (§6): a pseudo-user named after the group. A PM to it goes to every member; the group's messages arrive as PMs from it, prefixed `<nick>`.
- **E2EE conversations** can't be bridged to NMDC, which carries plaintext. Such a conversation says so, and NMDC members aren't offered it.

## 5. Calls (C-D1 to C-D4, C-D7)

### 5.1 The model

- A **call** belongs to a conversation (a DM or a group DM). It has an id, members, and a state: ringing, active, ended.
- **TX.WTF signals it:**
  - `POST /calls {conversation, video}` starts a call;
  - each member's devices get a `call.ringing` event on `/ws/events`;
  - `accept`, `decline` and `leave` change the call's state;
  - it times out after 45 s of ringing;
  - "in a call" is a presence flag the member's contacts can see.
- **The policy check happens here,** before anyone rings (§5.4).
- **Media goes over an arisrv relay.**
  - TX.WTF gives each member that accepts a short-lived **call token**: relay URL, call id, member list, expiry, signed by TX.WTF.
  - The relay admits exactly the token's members into a **call room**, an ephemeral room on that relay, and routes their media only among themselves.
  - With sublevels, the relay is the hub's own. For nicotina alone, it's an arisrv deployed beside each TX.WTF (Q2). tx.wtf gets one.
- **Size:** up to 8 members at first (Q4). Every member sends one stream to the relay, and the relay forwards it to each other member. There's no SFU re-encoding: the frames are ciphertext (§5.3).

### 5.2 What libcvc needs

- **Call rooms on a relay:**
  - ephemeral rooms created on a valid call token and dropped when empty;
  - media fan-out limited to the room's members (part of RM1, "many rooms on one relay", ARIADNE_WORLDS §15);
  - a token check, as a relay admission hook.
- **Conference media per relay connection**, not process-wide: a mounted app or a `relay:` document can publish and receive media on its own link. This closes the gap in §2, alongside libcvc#1655.
- **Encrypted media frames** (§5.3).
- **Call components** in `cvc://components/`, shared by nicotina, the hub app and cyprty:
  - the incoming-call dialog: accept with audio, accept with video, decline;
  - the call window: tiles, mute, camera off, hang up, and the safety code (§5.3).

### 5.3 End-to-end encryption (C-D2)

- **Keys:**
  - In the call room, each member makes an ephemeral X25519 key and signs it with its device key, as X9 does (RELAY_STREAMS §2.2). The relay publishes members' device keys.
  - Each member then generates a **sender key** and sends it to every other member, encrypted pairwise with crypto_kx-derived keys.
- **Frames:**
  - Each media frame's payload is XChaCha20-Poly1305 under the sender's key.
  - A small clear header carries the key id and a counter, SFrame-style. The relay forwards it opaque.
  - Rekeying happens when a member joins or leaves, so a leaver can't decrypt later frames.
- **Trust,** as Joe decided for X9:
  - Device keys are attested by the relay.
  - The call window shows a short **safety code** of all members' device keys, for members who want to compare.
  - Accounts can later bind their device keys through TX.WTF's identity keys, which would also cover the hub (ARIADNE_WORLDS §13 E0).
- **Not used:** TX.WTF's E2EE store isn't needed, so guests and browsers are covered.
- **The relay sees only** who is in which call, the sizes and the timing.

### 5.4 Policy (C-D7)

- **Admin:** `calls.allow_anonymous` (default on) and `calls.enabled` (default on), per TX.WTF instance or hub.
- **User settings**, enforced by TX.WTF at ring time:
  - allow calls from everyone, accounts only, or my contacts and DM partners;
  - block anonymous calls;
  - a block list of users and guests;
  - a geolocation filter: refuse calls from listed countries, or allow only listed ones. It uses the geo TX.WTF and the hub already compute (D11).
  - Other filters can be added the same way later.
- **A blocked call never rings.** The caller sees "unavailable", without the reason.
- **Rate limits:** per caller, and per guest more strictly.

## 6. NMDC and chats besides main chat (C-D9)

- **NMDC has no channels.** The usual hub answer, Verlihub's and PtokaX's chatrooms, is a **chatroom bot**: a pseudo-user in the user list (`#lounge`).
  - A PM to it is broadcast to the room's members as PMs from the bot, prefixed `<nick>`.
  - `+join #lounge` and `+part #lounge` (or the hub's commands) manage membership.
  - DC++, AirDC++, EiskaltDC++ and ncdc all handle this with no client change.
- **sublevels uses this for:**
  - group DMs (§4);
  - conference rooms' chat (§7);
  - the general conference's chat.
- **The NMDC side of calls:** NMDC users can't place or join calls. A TX.WTF login on NMDC is told of a call to them by a bot PM, with where to answer it, and an NMDC guest's calls are declined (§9, C4's 3). In C4 they don't see "in a call" (Q5).
- **ADC** (M5) has no channels either, so the same bots apply.

## 7. The general conference and conference rooms (C-D8, C-D9)

- **The general conference** is the hub room's conference, cyprty's model: opt-in, with audio, video and the world, shaped by distance.
  - **Before joining,** anyone sees who is in it: presence is readable without media.
  - **Joining** mounts the conference components on the client's relay link (§5.2).
  - **Its chat** is the hub's main chat, already bridged to NMDC.
  - **Encryption:** relay-routed like main chat, not end-to-end encrypted (Q1).
  - **During a private call:** when the app mounts the room's conference (C5), a live call pauses
    the conference's playback and mic and restores them when it ends, and the call window says
    "Room audio is paused". Every relay link's voices mix to one output (libcvc ARIADNE.md
    §9.8.11), so without the pause the room would play over the call. C4 left it to C5, since
    the app mounts no conference yet. For it, C5 must expose to the app that mounts it:
    - **mic mute:** a way to mute the conference's mic and unmute it again, and to read whether
      the user had muted it, so the end of a call doesn't unmute a mic the user muted;
    - **room playback:** a way to silence every member's voice in the room and restore them, the
      same way;
    - **a line on the call window:** libcvc 4.0.21's `call_window` has no line an app can set (its
      status line is `call-step`'s own). That's a small libcvc ask for when C5 starts, like
      `call_incoming`'s `ID.warn`.
- **Conference rooms and holons (later):**
  - any number of rooms on a relay (RM1), each with a name, a topic, owners and ops (IRC-style +o), bans, invite-only, and an optional key;
  - presence and a preview before joining;
  - chat, bridged to NMDC through a chatroom bot named after the room;
  - media under the room's policy;
  - optionally a scene (a holon or a world), shown in the main window or in its own viewer window.
  - Room administration uses the same admin-call pattern as the hub (ID3), scoped to the room.

## 8. Decisions on the open questions (Joe, 2026-12-09)

- **Q1, decided: the general conference is relay-routed, not E2EE.** It's public within the hub like main chat, and keeping the relay's distance shaping and re-encoded rungs lets it scale. Private calls stay end-to-end encrypted.
- **Q2, decided: an arisrv beside each TX.WTF instance.** It's deployed with that instance, and TX.WTF signs call tokens for its own relay. tx.wtf gets one, and sublevels hubs already have one.
- **Q3, decided: offer to merge, as an admin setting.**
  - When a guest signs in to an account, TX.WTF offers to move the guest's DMs, blocks and call settings into the account.
  - Whether that offer is made at all is an admin setting, `guests.offer_merge_on_signin`, on by default.
  - If the offer is off or declined, the guest stays separate and expires after 30 days idle.
- **Q4, decided: up to 8 members per call at first.** Larger calls need simulcast or an encrypted-SFU design later.
- **Q5, decided for C4 (2026-12-18): no "in a call" on NMDC.** It's presence the user didn't choose to broadcast to NMDC.

## 9. Phases

1. **C0, specs:** this document; libcvc's call-room and encrypted-media protocol (a libcvc roadmap doc); TX.WTF's guest, call and policy API (a txwtf roadmap doc).
2. **C1, TX.WTF:** guest accounts by device-key challenge; group DMs, checked against what's there; call signalling and events; policy settings; call tokens.
3. **C2, libcvc:** call rooms and token admission; conference media per relay connection (#1655 and the media half); encrypted media frames; the call components.
4. **C3, nicotina:** Call in DMs and group DMs; the incoming-call dialog and call window; anonymous browsing; call settings and blocks.
5. **C4, sublevels:** the hub's relay as the call relay; NMDC PMs bridged to TX.WTF DMs; hub guests as TX.WTF guests; Call in the user list; chatroom bots for group DMs.
6. **C5, the general conference:** the preview and joining from the app and nicotina (cyprty's components mounted, IDENTITY I4). A live call pauses the conference's playback and mic, restores them when it ends, and the call window says "Room audio is paused" (§7, "During a private call").
7. **C6, conference rooms and holons:** RM1 rooms, IRC-style administration, chatroom bots, the scene viewer.

C1 and C2 can run in parallel once C0 is agreed. C3 and C4 need both.

**C4 status (2026-12-20).** Four PRs, from the C3/C4 design note's §3, in this order; 1 to 3 are
merged (cy-pca/sublevels#236, #243, #244), 4 is in review:

1. **The relay as the call relay.**
   - bin/sublevels gives arisrvx `--call-keys <data-dir>/call-keys.json --call-issuer
     --call-audience wss://HOST/relay-ws`, with `--calls/--no-calls` (on by default).
   - The hub writes the embedded TX.WTF's call key set into that file, tells the relay (SIGHUP),
     and keeps it current through rotations.
   - It sets TX.WTF's `calls.relay_url`, and `calls.allow_anonymous` off with `--no-guests`.
   - Call links never become participants (SERVER_SETUP §7d).
2. **Call in the user list.**
   - Call and Video call sit beside Message, in the Users menu and the picked-user pane. They
     go to a TX.WTF login's NMDC row, or a relay row with an account, and never to an NMDC
     guest's row, which is marked beside the accounts (`users.rows_nmdc_guests`): no app answers
     for it.
   - The app mounts nicotina's calls component (`components/calls.ari`, cy-pca/nicotina#95),
     which brings the dialog and the call window.
   - A TX.WTF guest, or a guest connection linked to one, reads the rows' accounts (the design
     note's option (a)). A plain relay guest still reads none.
   - Message takes `guest-in` too.
   - The client's libcvc is 4.0.21 for the call components.
3. **NMDC** (`server/src/sublevels/nmdc/txwtf_dms.py`). NMDC has no media, so no call is taken
   there.
   - Each login's event socket (DM3b) holds `events.user.<id>` beside `notifications.user.<id>`:
     TX.WTF rings each member of a call on their own `events.user.<id>`.
   - A TX.WTF login's `call.ringing` is a bot PM: "<name> is calling you (video). Answer in the
     sublevels app or on HOST: https://HOST/app/messages/<conversation>". It never declines,
     since the account may answer on another device. `call.answered_elsewhere` for a decline on
     another device, or `call.ended`, then says "The call from <name> ended." when no device
     answered, and nothing when one did.
   - An NMDC guest's TX.WTF guest is that NMDC session's alone, so no app can answer for it. The
     hub declines its call at once (`POST /calls/{id}/decline` with the guest's session), so the
     caller isn't left ringing, and PMs "<name> tried to call you. Calls need the app; sign in
     there to take them."
   - The caller is named as a DM's sender is: their nick on the hub, else their username (the
     call's brief has it from TX.WTF 0.7.5, and 0.7.4's conversation participants otherwise),
     else the brief's display name, else "Someone". A `$To:` to that name reaches them.
   - A ring that came while the socket was down isn't seen.
4. **The caller's country for C-D7's rules** (`server/src/sublevels/txwtf_service.py`).
   - TX.WTF's users may refuse calls by the caller's country (`/calls/policy`'s
     `countries_mode` and `countries`). TX.WTF places a caller with its own GeoIP reader, which
     reads `GEOIP_DATABASE_PATH`, else a few fixed paths. The hub never gave it its own
     `--geoip-db`, so every caller was `ZZ`, unknown, to those rules.
   - The hub now sets `GEOIP_DATABASE_PATH` for an embedded TX.WTF from `--geoip-db`
     (`SUBLEVELS_GEOIP_DB`), unless it's set already.
   - The address it places:
     - **An app user** reaches TX.WTF through Apache (SERVER_SETUP §8), which appends the
       client's address to `X-Forwarded-For`. TX.WTF takes the right-most address that isn't a
       trusted proxy, and trusts loopback and private addresses.
     - **An NMDC login or guest** is the hub's to forward. Every TX.WTF request the hub makes
       for one carries its own address in `X-Forwarded-For`: its login, its re-checks, its
       DMs, its event socket, a guest's sign-in and a declined call. NMDC users never place
       calls, so calls' country rules never see them as callers.
   - The conference's pause during a call moved to C5 (§7, "During a private call"): the app
     mounts no conference yet.
