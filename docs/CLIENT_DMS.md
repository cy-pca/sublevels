# DMs in the hub app (DM1 to DM4)

Status: PROPOSED (2026-12-10), nothing built. Joe, 2026-12-10: "We need to support DMs in the
sublevels client." The target is D21's C-D5 ([CALLS.md](CALLS.md) §4): one set of DMs. In the
sublevels and NMDC context, nicotina and TX.WTF DMs are the same conversations as sublevels DMs and
NMDC private messages, and TX.WTF's conversations are the source of truth. This plan comes from a
survey of cy-pca/sublevels main at ea3029c, nicotina 36f14df, cy-pca/txwtf 311755c and
transfix/libcvc 327c15a.

## 1. What exists

- **The hub app has no DMs.** The Hub tab says "Private messages aren't available in this client
  yet", and the Messages tab only points to nicotina. `components/sublevels/conversations.ari` is
  orphaned: nothing imports it, and it reads the state of a `dm.ari` mount that was removed.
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
     only). "Message" in the Users context menu then opens or creates the 1:1
     (`POST /social/dm/conversations?other_user_id=`).
   - `notify` for a new DM while the tab isn't showing.
   - Encrypted conversations show "encrypted: open in nicotina" in the browser, as nicotina does,
     and work natively once the launcher passes `--e2ee-store` (a launcher change in this phase).
   - Update EVERY_CLIENT §3-§4, P3 §5, spec/client/STATE.md and CLIENT_UI §4.3 to C-D5.
2. **DM2: app ↔ NMDC private messages** (once a libcvc release carries #1805 and #1807).
   - The app does `room-join`, posts with `chat-post` to an NMDC user's bridged pid
     (`_nmdc_<escaped nick>`), and reads with `chat-channels` and `chat-messages`.
   - These conversations show in the same Messages list, marked as NMDC users.
   - The hub routes NMDC PMs to `sublevels` and `nicotina` participants through `bridge.dm_to`,
     not only `cyprty` (`hub.py` `_pm_participant`, `is_app_user`).
   - A stopgap: history lives in the relay's memory, as P3 §5 says, until DM3.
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
     side "this conversation is encrypted; read it in the app". Proposed: the first (Q2).
   - DM2's relay-memory history becomes the TX.WTF conversation.
4. **DM4: later.**
   - Group DMs reaching NMDC as chatroom bots (CALLS.md §6).
   - Browser E2EE (libcvc IDBFS) and multi-device sealing (nicotina N8).
   - Calls from a DM (D21 C3/C4).

DM1 needs no libcvc release and fixes the "no DMs at all" problem for signed-in users, so it goes
first. DM2 follows the next libcvc release, and DM3 builds on both.

## 3. Questions

- **Q1: NMDC PM history before DM3.** Proposed: relay memory only, as P3 §5 already says. The
  alternative waits for DM3 and skips DM2's stopgap.
- **Q2: the E2EE guard.** Proposed: TX.WTF refuses to encrypt a conversation that has a bridged
  (NMDC) member, and says why. The alternative lets it encrypt and has the hub tell the NMDC side
  to read it in the app.
