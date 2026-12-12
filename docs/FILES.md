# Files: sharing, search and transfers (D20)

> **Status:** Decided (Joe, 2026-12-06): the recommendations on Q1-Q5 are taken, with Q2 widened
> (§2.6). The decisions are listed in §5.
> **Roadmap:** D20 in [ROADMAP.md](ROADMAP.md). This supersedes D2's browser gateway "for chat and
> search first" for transfers, and makes D6 (relay mode) concrete.

Joe (2026-12-06):

> "The sublevels client should be a pure ariadne client ideally. It should communicate with
> discovered sublevels clients natively. For nmdc clients, I want to just build the client from
> the ground up using an eiskaltdcpp-py cleanroom, but in particular the web clients should lean
> on the relay to communicate with nmdc clients and for nmdc clients that dont support relay
> transfers, the sublevels server should instantiate a proxy for each client to handle
> connecttome requests for passive connection requests for download. As far as the client
> download and share locations, they should be settings. for both native and web clients we
> should lean on storage provided by tx.wtf but for native clients we should allow
> saving/reading to/from the local filesystem."

## 1. Where things stand (2026-12-06, main 5d94104)

**Update, 2026-12-08:**
- F0, F1 and F2 are built: P8, P12 and the P5 §6 proxy; downloads into TX.WTF storage; sharing,
  file lists and search answers. Interop CI runs against ncdc, AirDC++ and EiskaltDC++. They
  ship in 0.3.12.
- F3 is designed in §2.8 and waits for libcvc X8 and X9 (transfix/libcvc#1780).
- The bullets below are the starting point, as of 2026-12-06.

- **The hub only relays signals between NMDC users.** It relays `$Search`, `$SR`, `$ConnectToMe`
  and `$RevConnectToMe` (P4, P5), and interop CI downloads between ncdc, AirDC++ and EiskaltDC++.
- **Native (relay) users look passive to NMDC users, with no share.** They are listed with `M:P`,
  share 0 and no address. An NMDC user's `$ConnectToMe`, `$RevConnectToMe` or `$SR` to a native user
  is dropped silently (hub.py `_remote`, `_sr`), and no search reaches them.
- **The client has no search, transfer, share or file-list code.**
- **P8, the client-to-client protocol, is reserved but not written.** Neither is the relay-mode
  signalling that P5 §6 promises. Tiger/TTH exists only in GPL code: eiskaltdcpp and AirDC++.
- **libcvc has some of the pieces.** It has the net engine's server side from Python (`host.net`:
  listeners, TLS, `raw(n)` framing), room-call carrying bytes (1 MiB results), and `file-pick`,
  `http-upload` (resumable) and `save-url`, all of which work in the browser. It lacks relay byte
  streams (X8), in-host stream E2EE (X9), host-held folders and writes at offsets (X5, X7), TTH
  (X6), outbound TCP and UDP (net engine N4), and a folder picker (U6).
- **TX.WTF stores files as `UserFile` rows.**
  - It has filesystem/S3/SFTP backends, resumable uploads, a per-user quota, a SHA-256 checksum,
    and HMAC-signed `/uploads` URLs for private files.
  - It has **no folders**, no streaming storage API and no Range on `/files/{id}/content`.
  - Its encryption is opt-in: the encrypted media store seals a per-file CEK to each user's identity
    key, with a 25 MiB single-shot AEAD limit, and it is used only in locked DMs. Plaintext files
    are not encrypted at rest.

## 2. The design

### 2.1 One client, three kinds of peer

| Peer | How a sublevels client reaches it |
|---|---|
| **Another sublevels client** (native or web) | **Relay mode (D6).** Signalling is room-calls through the hub. Bytes go over a relay stream between the two clients, end-to-end encrypted, and neither side learns the other's address. No NMDC is involved. |
| **An NMDC client** (EiskaltDC++, DC++, AirDC++, ncdc…) | **Through the client's DC proxy on the hub (2.3).** The proxy speaks NMDC client-to-client (P8) to the peer and relays the bytes to and from the client over the relay. |
| **Directly, peer to peer, encrypted (§2.7): native clients only** | The way DC++ does it. A native client speaks P8 itself, over TLS between clients, to NMDC peers, and connects directly over TLS to other native sublevels clients. The bytes never pass through the hub. On the web this isn't an option: web clients always use the proxy and the relay. |

The client stays a pure Ariadne document. Every peer protocol runs either in the hub (Python, the
proxy) or in libcvc host features. Nothing NMDC-specific runs in the document.

### 2.2 The clean room for NMDC client-to-client (P8)

We use the same rule as for the hub (CLEANROOM.md).
- **The spec writer** reads eiskaltdcpp and eiskaltdcpp-py (GPL), observes them as black boxes
  (captures against `eiskaltdcpp-daemon`, ncdc and AirDC++ in interop CI), and writes the spec.
- **Implementers** code only from spec/. eiskaltdcpp-py's feature areas are the coverage checklist,
  not the code to copy: search, queue and segments, file lists, share and hashing, slots, connection
  modes, and TLS.

New spec items:
- **P8 `spec/nmdc/P8-client.md`:**
  - the handshake: `$MyNick`, `$Lock`/`$Key`, `$Supports`, `$Direction` with its random number
    and tie-break;
  - `$ADCGET`/`$ADCSND` for `file` (by TTH), `tthl` and `list`, with ZL1;
  - the legacy `$Get`, `$MaxedOut` and `$Error`;
  - `files.xml.bz2`;
  - slots, mini-slots and segments;
  - client-to-client TLS and keyprints;
  - active and passive `$SR` over UDP.
- **P12 `spec/nmdc/P12-tth.md`:** Tiger, THEX and the Tiger Tree Hash (1024-byte leaves, base32).
  This comes from the public Tiger paper and the THEX draft, not from GPL code.
  - The implementation is **RHash's librhash** (0BSD: `tth.c` and `tiger.c`), packaged for cvcpkg.
    It is C, so the same code serves the hub (Python, through a binding) and libcvc (X6, native and
    wasm). That gives the browser TTH as well.
- **P5 §6, filled in:** relay-mode signalling between sublevels clients:
  - search and results as room-calls;
  - a request names a TTH and a range;
  - the relay stream id;
  - the stream's E2EE handshake.

### 2.3 The DC proxy: a hub-side NMDC peer for each sublevels client

For every signed-in sublevels client (accounts only, as ID-D6 says), the hub runs a **DC proxy**
object. To NMDC users, the client looks like an active DC client: `$MyINFO` with `M:A`, its slots
and share size, and the TLS flag. The proxy does everything the client can't do from a browser.

- **Listening.** One TCP+TLS listener serves every proxy: `host.net.listen`, a configured port,
  for example 412. An inbound connection is routed to its proxy by the remote's `$MyNick` and the
  `$ConnectToMe` the hub just sent for that client.
  - While a request to one remote nick is pending, a second proxy's request to the same nick waits,
    so the routing is never ambiguous.
  - A per-proxy port remains an option if this proves fragile.
- **Downloads from an NMDC peer P:**
  - **P is passive** (Joe's case): the hub sends P `$ConnectToMe <P> <hub public address>:<port>[S]`
    for the client, and P connects in.
  - **P is active:** the same, or the proxy sends `$RevConnectToMe` and connects out to P's address.
    Outbound connects use asyncio until net engine N4 exists.
  - The proxy requests the file by TTH, segmented, and writes it to the client's download location
    (2.4). That is either the client's TX.WTF storage directly, or the client itself over the relay
    (native local downloads).
- **Uploads to an NMDC peer P:**
  - P sends `$ConnectToMe`: the proxy connects out to P.
  - P sends `$RevConnectToMe`: the hub answers with a `$ConnectToMe` to the proxy's address.
  - The proxy serves `$ADCGET list` (a `files.xml.bz2` built from the client's share index), `tthl`
    and file ranges. It reads them from TX.WTF storage, or from the client over the relay (2.5).
- **Search:**
  - The proxy joins the hub's search groups for its client and answers from the client's share
    index: passive `$SR` through the hub, active `$SR` over UDP from the proxy.
  - The client's own searches go out as the proxy's **active** searches (`$Search <proxy
    address>:<port> …`, with results by UDP to the proxy's port; P5 §6.3), and results come back to the
    client over the relay.
- **Safety:**
  - Outbound connects go only to addresses the hub itself rewrote to the sender's IP (P5). They
    never go to private, loopback or metadata ranges, and the #92 SSRF rules apply.
  - Rate, slot and bandwidth limits are per account. A proxy lives while its client's hub session
    does, and longer while a download into the account's TX.WTF storage is still to do (FU2,
    CLIENT_FILES Q1). Its queue and settings are kept in the hub's database by TX.WTF user id (two
    TX.WTF accounts can fold to one nick), and it is started again at startup for such a download.
  - **A proxy without its client** ("away", FU2) only finishes those downloads:
    - It shares nothing (Joe, 2026-12-11: "no sharing while offline"). Its roots stay kept with
      the account and are shared again when its client opens or touches the proxy. Going away,
      or the proxy stopping, lets the answer already being sent finish. After that, a connection
      still open is refused everything, its file list and partial lists too, and new
      connections get an empty share.
    - Its account is checked when it starts and every minute: the TX.WTF user exists, is enabled
      and still has that username, and the nick isn't banned here. On a failure the proxy is
      dropped and its downloads fail.
    - At most 32 proxies are away at once, with 4 downloads among them hub-wide. Each free slot
      goes to the away proxy served least recently, so one account can't keep them all. A proxy
      whose client leaves when there's no room is stopped. Its downloads go on once there is
      room (the hub looks every 5 minutes), or when its client is back.
    - A restored proxy waits 2 minutes before its first try, for the NMDC users to reconnect. A
      download still to do after 7 days fails, whether or not a slot was free.
    - At startup the restore runs beside the service, not before it. It stops at the first
      account TX.WTF can't answer for, and tries again next round.
    - While one account's proxy is away, another TX.WTF account whose name differs only in case
      ("Joe" and "joe" fold to one nick) is refused a DC proxy until it's gone, for up to the 7
      days its downloads may wait. That's the safe failure: neither ever gets the other's.
  - It isn't a general TCP tunnel. It speaks only P8.
- **Analytics (D14):** the bytes go into `bytes.relay` with `mode=proxy`, plus transfers and
  failures.

Everything the proxy speaks is P8, written once in Python in the hub. The same code is the test
peer for interop CI against eiskaltdcpp, ncdc and AirDC++, both ways and in both modes.

### 2.4 Download and share locations are settings

- **`downloads.location` and `share.roots[]`.** Each is a **location**:
  - `{kind: txwtf, folder: <path>}`: the user's TX.WTF storage. This works for every client.
  - `{kind: local, path: <host-held folder>}`: **native clients only.** It needs libcvc X5/X7 and
    the U6 folder picker, and the document never sees the path.
- **Defaults:** `txwtf:/Downloads` and no share. On a native client, the first run offers a local
  Downloads folder.
- **TX.WTF has no folders today.** sublevels needs a generic **virtual path** on `UserFile`: an
  indexed `path`, with list-by-prefix and move. That is useful to the SPA and to nicotina too (Q3).
- **The share index** is per client: names, sizes and TTH for every file under `share.roots`.
  - It is kept on the hub, in the proxy's memory and in the hub database, for search and the file
    list. It is never the file contents.
  - It is rebuilt when a root changes. For TX.WTF roots, TTH is stored per file (2.6).

### 2.4a Interim, until TX.WTF has folders, streaming and content hashes (F2, 2026-12-07)

Until cy-pca/txwtf#43 (`UserFile.path`), #44 (streaming and Range) and #45 (content hashes) land:

- **A TX.WTF share root is a tag:** `{kind: txwtf, tag: <TX.WTF tag>}`, plus `sublevels:downloads`
  if the user shares their downloads.
  - A file's place under the root is the path in its `blob_metadata` if it has one (sublevels'
    downloads do), otherwise `<root>/<original name>`. Names are de-duplicated as in P8 §6.2.
- **Sharing rules:**
  - **Opt-in only:** nothing is shared unless the user names it as a share root. The client says
    that shared files become downloadable by anyone on the hub.
  - **Only the account's own files** (`UserFile.user_id`), never group-shared or global files owned
    by others.
  - **Never soft-deleted or encrypted files.** End-to-end share roots (§2.6) come later. Both are
    checked when the index is built and again when serving, so a file deleted in TX.WTF stops being
    served at once.
- **Range reads:**
  - On the filesystem backend, files are read in place at offsets. The resolved path must stay under
    the storage base, and is opened read-only.
  - Other backends read the whole file, with a 64 MiB cap and a small cache per proxy. Above the cap
    the file is answered "File Not Available" (P8 §4.6).
- **TTH cache:** in the hub's database, keyed by (user id, file id, sha256).

### 2.5 Where the bytes come from and go to

| Client's location | NMDC peer downloads (an upload from us) | We download from an NMDC peer |
|---|---|---|
| TX.WTF, server-readable | The proxy reads ranges from TX.WTF storage. The client may be idle. | The proxy writes into TX.WTF storage. |
| TX.WTF, end-to-end encrypted (2.6) | The client decrypts and streams the requested ranges to the proxy over the relay. | The proxy encrypts as it writes, with a fresh per-file key **sealed to the user's public key**. The hub sees plaintext only in transit. |
| Local (native) | Directly to the peer over TLS (§2.7). Otherwise the client streams the ranges to the proxy over the relay. | The proxy streams to the client over the relay, which writes at offsets (X7). |

Between sublevels clients, the bytes go client to client over the relay in every case, except that the hub copies end-to-end encrypted files' ciphertext into TX.WTF storage (§2.8, Q6).

**A download into TX.WTF storage on its way** (FU2b):
- **The partial file.** It is written at its offsets into a partial file on the hub's disk,
  `<data_dir>/dc/partial/<user id>-<TTH>.part`, with the file's tree beside it (`.tthl`). Both are
  kept between attempts and over a restart.
- **Resuming.** The next attempt hashes the blocks already there against their leaves and fetches
  only the rest. One whose blocks are all there is stored without asking any source.
- **Bounds** (#202 review, B2):
  - An account's partial files count against its TX.WTF storage: a download starts only if its
    size fits beside what the account's other unfinished downloads hold (those under way at their
    whole size).
  - When it doesn't fit, now or when it is stored, it waits until the user frees some space,
    and its partial file is kept: a download already whole on disk is then stored without asking
    any source. Each wait costs none of its tries, and the 7-day age is the limit. One that could
    never fit, larger than the file size limit or than the account's whole storage, fails.
  - Every account's partial files together stay under `dc_proxy_partials_max` (64 GiB by
    default), and the hub's disk keeps 64 MiB free. A download that would pass either waits and
    is tried again, using none of its tries and keeping its partial file, for as long as its age
    allows.
- **When it goes.** The partial file is removed:
  - once the file is stored;
  - when the download is removed, fails for good, or expires: 7 days after it was queued, or for
    a paused one, after it was last paused (checked every 5 minutes, whether or not its account
    has a proxy);
  - when its account fails the check that runs at startup and every 5 minutes (gone, disabled,
    renamed or banned). That includes an account whose downloads are all paused: it gets no proxy,
    but it is still checked.
  At startup the hub removes the partial files no kept download owns.
- **Hashing** (the blocks a resume finds on disk, a stored file's TTH) runs off the hub's loop in
  two pools of threads, one for each, so neither waits on the other: `dc_proxy_hash_threads`
  each, half the CPUs (2 to 8) by default. librhash runs without Python's lock, so they hash in
  parallel.
- **Only the file's bytes are stored.**
  - An attempt that ends (done, failed, paused, removed) cancels and waits for every source
    connection it had open, and its file refuses writes once closed.
  - Attempts at one file run one at a time.
  - Storing hashes what it stores against the TTH: a file that doesn't match is never stored, its
    partial file goes, and it is tried again.
- **No duplicates.** Before an attempt, the account's storage is looked at for the file at the
  same path with the same TTH, and still the bytes it was stored with (the checksum kept in its
  metadata). Such a file, stored by an attempt whose "done" was never written (a crash), makes
  the download done, not a second copy.
- **Pause** keeps the partial file. A paused download doesn't keep a proxy without its client
  alive.

### 2.6 TTH and encrypted storage

- **TTH** is computed over the plaintext.
  - For server-readable TX.WTF files, the hub computes it when it indexes the share.
  - For encrypted and local files, the client computes it with libcvc X6 (librhash, native and
    wasm).
- **TX.WTF stores it** as an indexed per-file content hash, `{algo: tth, value}`, readable by the
  owner and by the owner's proxy. Publishing a TTH is inherent to DC sharing: it reveals which file
  this is, not its bytes.
- **Sharing from encrypted storage (Q2, decided):** each share root has a mode.
  - **Server-readable** (the default for share roots): the file is stored readable by the hub,
    protected by TX.WTF's access control as private files are today. The proxy reads ranges from
    storage itself. The user must still be in the hub, since a proxy exists only while its client's
    session does, but the client doesn't take part in transfers.
  - **End-to-end encrypted** (available on request): the file is stored as ciphertext, and the hub
    can't read it.
    - **Caveat: the client must stay connected and serve every request.** Each range a peer asks
      for is decrypted by the client. In a direct transfer (§2.7) the client sends it straight to
      the peer, as any DC++ client does. When it has to go through the proxy (web clients to NMDC
      peers, or no direct path), it is streamed to the proxy over the relay, so it uses the
      client's bandwidth and the hub's.
    - If the client goes away mid-transfer, the proxy answers the peer `$MaxedOut` (or `$Error`),
      and the peer tries again later as with any busy DC user.
    - The client says this when a user picks the mode for a share root.
  - **Downloads** go to the download location's own mode. A server-readable location is written in
    the clear. An encrypted one is written with a per-file key sealed to the user (§2.5).
  - **TTH and names** of an encrypted share root reach the hub only as the share index the client
    publishes while connected, which is needed for search and file lists. They aren't stored in
    clear in TX.WTF.

### 2.7 Direct encrypted peer-to-peer transfers (Joe, 2026-12-06)

"We still want to also support encrypted p2p transfers like traditional DC++ nmdc clients."

The proxy and the relay make every client work everywhere, but every byte goes through the hub. So
transfers also go **directly between peers and encrypted**, as in DC++, wherever the two ends can
connect:

- **Native client ↔ NMDC peer: P8 over TLS between clients, from the client itself.**
  - It follows DC++: the `S` suffix on `$ConnectToMe` addresses, the TLS flag in `$MyINFO`, and
    keyprints (P7 §2).
  - The client is active when it can listen (a configured port, UPnP/NAT-PMP later) and passive
    otherwise, exactly as NMDC defines.
  - It needs libcvc's net engine N4/N5 for outbound TCP and client TLS, listeners, UDP `$SR`
    (`--net-allow tcp,udp`), plus X5–X7 for local folders.
  - **P8 is implemented once, in Python, in the hub**, for the proxy and as the interop CI peer.
    The native client needs it in libcvc's host instead: C++, written from the same spec (P8, P12)
    under the same clean-room rule. Q1 now has two parts: the proxy first, then the native
    implementation.
- **Native sublevels ↔ native sublevels: a direct connection, end-to-end encrypted, keyed to the
  device.**
  - TCP + TLS, authenticated with each side's Ed25519 device key (ARISRV_IDENTITY ID1), not with
    certificate authorities.
  - The relay carries the offer (address candidates and keyprint), as `$ConnectToMe` does for NMDC.
  - If no direct path works (both ends unable to accept a connection), relay mode (D6) carries the
    stream, still end-to-end encrypted.
- **Web clients: not an option** (Joe, 2026-12-06). A browser has no TCP, so a web client always
  transfers through the relay (to sublevels peers) or its proxy (to NMDC peers).
- **End-to-end encrypted share roots (§2.6) work best this way, on native clients.** The client
  decrypts and sends directly to the peer, so the hub carries nothing. Staying connected while sharing is then the same
  condition every DC++ user already lives with. The extra hub bandwidth applies only when the proxy
  or relay is used.
- **What the hub still does:** signalling (`$ConnectToMe`/`$RevConnectToMe`, relay offers), search
  routing, and the fallback paths. It never sees the bytes or keys of a direct transfer.
- **The order a client tries:**
  1. a direct encrypted connection;
  2. then, for NMDC peers, the proxy, and for sublevels peers, the relay.

  A setting lets a user forbid the fallbacks ("direct only") or prefer them, for privacy of the
  user's address.

### 2.8 F3: between sublevels clients over the relay (proposed, 2026-12-08)

**What libcvc must add first:** X8 (relay byte streams) and X9 (their end-to-end encryption), as
proposed in transfix/libcvc docs/roadmap/RELAY_STREAMS.md (transfix/libcvc#1780).
- Today a client can't address another participant: only the relay unicasts.
- Room-calls go client to relay only, with results capped at 1 MiB.
- Relay connections have no flow control.
- Device keys are checked at join but not published.

So F3 waits on X8a, X8b and X9a.

**The flow.** A downloader D wants a range of a file that holder H shares.
1. **D asks the hub:** `sublevels.files.offer {to: H, tth, start, length}`. The hub checks:
   - H is online and shares a file with that TTH (H's share index, or the roots H's client says it
     holds);
   - D may download, as for any proxy download (§2.3, Q4).

   It answers D with `{offer, expires}` (60 s), and sends H an event:
   `{offer, from: D, tth, start, length}`.
2. **H opens an X8 stream to D** with the offer id as the plain admission tag. The hub's
   `@stream_admit` lets it through only if a live offer from H to D has that id. H then sends, as the
   stream's first encrypted message, `{tth, start, length}`. Then come the bytes.
3. **D checks** that the first message matches what it asked for, and checks every block against
   the file's Tiger tree:
   - from the hub's stored leaves when the file is server-readable TX.WTF storage (F2);
   - otherwise from a `tthl` stream H sends first (the same flow, with `type: tthl`).

   A mismatch ends the transfer and drops H as a source for that file.
4. **Ranges and resume** work as in P8 (§2.3, P8 §4): segments of the same sizes, and a broken stream
   resumed by a new offer at the next offset.
5. **Analytics:** `@stream_closed` adds the bytes to `bytes.relay` with `mode=stream`.

**Where the bytes come from and go to** (§2.5's table, for sublevels peers):

| H's file is in | H's client reads it from | D's location is | D's client writes to |
|---|---|---|---|
| TX.WTF, server-readable | TX.WTF storage, by range (any client) | TX.WTF | TX.WTF storage: web through `http-upload`, native the same |
| TX.WTF, end-to-end encrypted | storage, decrypting (§2.6) | Local (native) | the folder, at offsets (X7) |
| Local (native) | the folder (X5) | | |

The relay carries ciphertext only. Per X9's trust limit, a hub that lies about device keys could
sit in the middle unless the two users compare fingerprints. The client shows those
(`room-stream-fingerprint`) in the transfer's details.

**Q6, decided (Joe, 2026-12-08): the hub copies only what it can't read.**
- **End-to-end encrypted files** (§2.6), when D saves into TX.WTF storage, are copied by the hub. It
  copies H's ciphertext into D's storage, a blob it can't read.
  - H's client re-seals the file's key (its CEK) to D's identity key, and sends that small sealed key
    to D over an X8 stream from the same offer.
  - D's client stores it with the copy, the way TX.WTF's encrypted media store keeps a CEK per user.
  - D checks the TTH over the plaintext as it first decrypts. H must be online only for the key.
- **Server-readable files keep the rule** under §2.5's table: client to client over the relay,
  end-to-end encrypted, even though the hub could copy them.
- When D saves to a local folder, the bytes go client to client in every case: X8 and X9, or a direct
  connection (§2.7).

**X9's trust limit, decided (Joe, 2026-12-08):** ship with relay-attested device keys and
fingerprints. A key directory that doesn't depend on the relay comes later, with no change to the
stream format.

## 3. What each project needs

**sublevels:**
- the P8, P12 and P5 §6 specs (above), and a DC-proxy section in P5;
- the hub:
  - the proxy;
  - participants' `$MyINFO` showing `M:A`, slots and share;
  - `_remote` and `_sr` resolving participants;
  - participants joining the search groups;
  - the share-index tables;
  - relay-mode room-calls;
- the client:
  - search, queue, transfers, finished and file lists (LAYOUT §4-8, STATE);
  - the location settings;
  - the share manager.

**libcvc:**
- X8, relay byte streams addressed by participant, with backpressure and resume;
- X9, stream E2EE, including in the browser (libsodium in wasm);
- X6, TTH (librhash);
- the U6 folder picker;
- X5/X7, host-held folders and writes at offsets;
- a range read of a host-held or picked file;
- for direct transfers (§2.7):
  - N4/N5: outbound TCP, client TLS, listeners and UDP from documents (`--net-allow`);
  - P8 and P12 in the host (C++, clean room from the spec);
  - TLS authenticated by device key.

**TX.WTF** (generic features; nothing in TX.WTF knows about sublevels):
- `UserFile.path` (virtual folders);
- a streaming storage API, and Range on `/files/{id}/content` and the encrypted endpoints;
- a per-file content-hash table;
- scoped delegated access for the hub, so a proxy can read and write a user's files:
  - an OIDC client with files scopes (ID-D8);
  - for federated users, at their home server, which comes later;
- the attachment encryption roadmap (TX.WTF `docs/roadmap/ENCRYPTED_ATTACHMENTS.md`).

**cvcpkg:** a `rhash` recipe (0BSD) with Python bindings.

## 4. Phases

1. **F0, specs:** P8, P12 and P5 §6 plus the proxy, from captures and the eiskaltdcpp checklist.
   Also the TX.WTF requirements as issues there.
2. **F1, downloads from NMDC peers into TX.WTF storage, for every client:**
   - the proxy (download side, active and passive peers);
   - search out;
   - the client's search, queue and transfers;
   - `txwtf` download locations;
   - interop CI (eiskaltdcpp, ncdc, AirDC++).
3. **F2, sharing from TX.WTF storage:**
   - TTH (librhash);
   - the share index, file lists and the proxy's upload side;
   - search answers;
   - `$MyINFO` share and slots.
4. **F3, sublevels to sublevels over the relay** (libcvc X8/X9, P5 §6).
5. **F4, native local folders** (X5/X7/U6, range reads).
6. **F5, direct encrypted peer-to-peer (§2.7):**
   - P8 over TLS between clients in libcvc's host for native clients (N4/N5);
   - direct native sublevels↔sublevels connections over TLS keyed to the device;
   - fallback to the proxy and relay;
   - the "direct only" setting.
7. **In parallel, TX.WTF:** virtual paths, Range/streaming and content hashes first (they unblock
   F1/F2), then the attachment encryption phases.

## 5. Decisions (Joe, 2026-12-06)

| # | Question | Decided |
|---|---|---|
| Q1 | How clients reach peers | The proxy (NMDC) and the relay (sublevels) first, so every client works. Then **direct encrypted peer-to-peer for native clients** (§2.7, Joe 2026-12-06): P8 over TLS between clients to NMDC peers, and device-keyed TLS to other native sublevels clients, with the proxy and relay as fallbacks. Not on the web: web clients always use the proxy and relay. |
| Q2 | Sharing from encrypted storage | Each share root has a mode: server-readable (the default; the proxy reads storage) or end-to-end encrypted (available, with the documented caveat that the client must stay connected and serve every request), §2.6. |
| Q3 | Folders in TX.WTF | A real virtual path on `UserFile`: an indexed `path`, with list-by-prefix and move. |
| Q4 | Proxy policy | On for accounts, off for guests, with caps the hub operator can set: bandwidth, slots, and on/off. |
| Q5 | Federated users | Local accounts first. Federated users follow once D19's OIDC sign-in exists, with a delegated token at their home TX.WTF. |
