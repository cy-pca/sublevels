# Every client in one hub (D18)

Joe, 2026-11-30:

> we want all of these clients to represent in the nmdc world. Chats should work between the
> cyprty clients, sublevels/nmdc, etc. Nicotina DMs should work between clients that support DMs.
> You shouldn't need a full featured sublevels client to interact in this system.

A sublevels hub is one place, however people reach it:
- **NMDC clients:** EiskaltDC++, AirDC++, ncdc and DC++.
- **The sublevels app:** on the web, or native in `ari` and `arigl`.
- **Pure cyprty clients:** they join the hub's conference room as they would any Ariadne
  conference server.
- **nicotina:** TX.WTF accounts.

No client needs the others' features to take part. This page says what each one sees of the
others, and which parts are built and which wait on other work.

## 1. Everyone is visible, labelled by client

- **Every participant is in the NMDC user list** (P2 §6), whatever they connect with. That covers
  NMDC users, app users on the relay, and people in the conference room.
- **Every entry carries a client label,** a word appended to the description that every NMDC
  client shows:

  | Label | Who |
  |---|---|
  | `nmdc` | an NMDC or NMDCS connection |
  | `sublevels` | the sublevels app, web or native |
  | `cyprty` | a conference client in the hub's room |
  | `nicotina` | nicotina, joined through its shell |
  | `ariadne` | any other relay client |

  The wire form is in P2 §5. A label says which client someone uses. It doesn't prove who they
  are, and nothing trusts it.
- **Room users keep their own names.** Until now the bridge showed room users as `[room]name` to
  NMDC (P3 §5), so they couldn't be confused with hub users. That isn't needed any more:
  - a name is unique across the relay registry and the hub's NMDC nicks, ignoring case (D9);
  - TX.WTF account names are reserved for their owners on every path (P2 §3, #91), including
    conference guests' names;
  - the label says where someone is.

  Room users appear under their plain name, with the label `cyprty`.

## 2. Main chat is one conversation

- **One main chat, wherever a line is written.** A line typed in an NMDC client, in the app, or in
  the conference room's chat reaches everyone once: NMDC users as `<nick> text|`, app users in
  the hub's chat, and room users in the room's chat.
- **The bridge** (#17, M2) carries NMDC and the room both ways. App lines go to both.
- **Not twice:** a line is never echoed back to the side it came from.

## 3. Private messages

There is one set of DMs (D21's C-D5, [CALLS.md](CALLS.md) §4): TX.WTF's conversations are the
store, and every way of writing privately lands in them. [CLIENT_DMS.md](CLIENT_DMS.md) has the
phases.

| Between | How | State |
|---|---|---|
| NMDC and NMDC | `$To:` | works |
| NMDC and a room user (cyprty) | room DMs through the bridge (P3 §5) | works in the bridge today; the TX.WTF conversation in DM3 |
| an app user and an app or nicotina user, both signed in | the TX.WTF DM between their accounts (§4) | works (DM1): Message in the hub's Users tab, or the Messages tab |
| NMDC and an app user | room DMs to the app's connection (P3 §5), shown in the same Messages list, guests included; Message on an NMDC user's row (one with an account gets the TX.WTF DM while signed in, DM3a) | DM2: built, on with a libcvc that has the room and chat verbs on `relay:` documents (transfix/libcvc#1805, #1807); before that the app says it's off, and NMDC users get an honest bot answer |
| NMDC and anyone, kept | the hub bridges `$To:` to and from the TX.WTF DM between the same two identities (CALLS.md §3: an NMDC guest gets one too) | DM3a built for NMDC users logged in with their TX.WTF password; guests in DM3b and DM3c |
| an app user who joined the conference (§5) and anyone above | as a room user | follows from §5 |

## 4. TX.WTF DMs

TX.WTF DMs are the conversations of TX.WTF accounts: one to one, or a group, plaintext or end-to-end
encrypted. Since C-D5 they are *the* conversations, and NMDC private messages join them
(CU-D6 as amended, CLIENT_UI §4.3):
- **nicotina** reads and writes them in its own Messages.
- **The hub app** (DM1) reads and writes them in its Messages tab
  (`components/sublevels/messages.ari`), from the TX.WTF session it keeps with nicotina's
  `session.ari`, so it polls nothing of its own. Groups are shown as groups. A user row whose
  principal is a TX.WTF account carries that account's id (`account`, from the hub; a relay
  row's only from a verified device's single connection, CLIENT_DMS.md), visible to every relay
  client, and Message in the Users tab opens or starts the DM with it.
- **Encrypted ones** are the host's (the `e2ee-*` verbs, with `--e2ee-store`): natively the hub app
  reads and writes them with the keys nicotina keeps on that device (`bin/sublevels-client` passes
  nicotina's store); a browser keeps no keys yet, so the page says to open them in nicotina on a
  computer. A conversation with an NMDC member is never encrypted (Joe, 2026-12-11; DM3's guard).
- **NMDC users** take part from DM2 (app ↔ NMDC through room DMs) and DM3 (the hub bridges them
  to the TX.WTF conversation).

## 5. The conference in sublevels: audio, video and the world

- **Pure cyprty clients** connect to the hub like any Ariadne conference server: on thistledown,
  `grpcs://thistledown.sublevels.net:7700` (state) and `:7701` (media), room `thistledown`. They
  join as guests or accounts (IDENTITY §3), hear and see the room, and chat in it. Through the
  bridge they also appear in NMDC (§1) and chat with it (§2).
- **The sublevels app opts in.**
  - It joins the hub as a guest by default, with chat, users and documents.
  - **"Join the conference"** mounts cyprty's components on the same relay connection: the room's
    audio and video, avatars, and the world and holon views. "Leave" unmounts them and drops the
    media.
  - Nobody joins the conference without asking to.
- **Components, not copies.** The app uses cyprty's widgets and libcvc's base features as
  components (CU-D3, CU-D5). It reimplements none of them.
- **Opting in may unblock PMs.** A user in the conference uses room DMs (§3), if a mounted room
  component brings the room verbs that a plain `relay:` document lacks (transfix/libcvc#1655).
  This is unverified, and is the first thing to test once cyprty's components mount.
- **Scale.** The conference isn't yet rated for D7's 6000+ users. That comes later (Joe,
  2026-11-30), and nothing here waits on it.

## 6. Who does what

| Piece | Where | Waits on |
|---|---|---|
| client labels (P2 §5), room users' plain names, reserved names for room guests | sublevels | #91 (reserved nicks) |
| one main chat across the three sides (§2) | sublevels (bridge and `sublevels.say`) | nothing |
| a pure cyprty client against thistledown | test only | nothing: the relay is public over TLS |
| cyprty's conference components, mountable on the shell's relay link | cy-pca/cyprty (IDENTITY I4) | cyprty componentization, libcvc shell mounts |
| "Join the conference" in the app | sublevels | the row above |
| TX.WTF DMs in the hub app (DM1) | sublevels | nothing: built |
| app to NMDC private messages (DM2) | sublevels (built) | a libcvc release with transfix/libcvc#1805 and #1807, then sublevels' pins |
| NMDC PMs bridged to TX.WTF DMs (DM3) | sublevels, TX.WTF's guests (cy-pca/txwtf#61) | DM2 |
