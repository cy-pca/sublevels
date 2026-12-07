# P8. The client-to-client protocol

Sources: [NMDC] §4.1, §4.1.2, §4.1.4, §4.2.1–4.2.4, §4.4.3, §4.4.4, §4.4.9–4.4.16, §4.4.20–4.4.25,
§4.4.38, §4.4.39, §4.5.2, §4.5.3, §4.5.9, §4.5.18–4.5.22, §4.6.5–4.6.10, §4.6.12, §4.6.13, §4.6.19,
§4.6.21, §5.2; [ADC] §3.1, §4.1, §4.2, §5.1, §5.3.1, §5.3.7, §5.3.13, §5.3.15; [ADC-EXT] §3.1.2,
§3.2, §3.3.2, §3.9, §3.11, §3.12, §3.16, §3.28–3.30; [NCDC-DOC]; [OBS-EI] (EiskaltDC++ 2.6.x: the
transfix fork at v2.6.3, leaving out its NMDCpb additions); [OBS-AIR]; [D-6], [D-14], [D-20]
(docs/FILES.md); [CAP-ncdc-1.23.1], [CAP-airdcpp-2.14.0], [CAP-eiskaltdcpp-2.6.2] (indirect only;
see "Captured in").

New source tags for spec/README.md:

| Tag | Source |
|---|---|
| [ADC] | *ADC Protocol*, version 1.0.4 (May 2025). https://adc.sourceforge.io/ADC.html, read 2026-12-06 |
| [OBS-AIR] | Behaviour of the AirDC++ core (airdcpp-webclient source), observed by the spec writer and stated here as behaviour only |
| [NCDC-DOC] | ncdc's public manual, FAQ and changelog, https://dev.yorhel.nl/ncdc (version 1.25, 2025-03-04), read 2026-12-06 |

[ADC-EXT] was read again on 2026-12-06 at version 1.0.9. Its section numbers above are that
version's.

P8 is what two NMDC peers speak to each other over a direct TCP connection, or TLS over TCP: the
handshake, file requests and the data. The hub only passes the request that starts the connection
(P5). In sublevels, P8 is implemented twice from this item [D-20]:

- in Python, by the hub's **DC proxy**, one per signed-in sublevels client (FILES §2.3);
- later in C++, in libcvc's host, by **native clients in direct mode** (FILES §2.7).

Below, **a P8 peer** means either of those sublevels implementations, and **the peer** means the
other end: any NMDC client (EiskaltDC++, DC++, AirDC++, ncdc and others). MUST, SHOULD and MAY bind
a P8 peer. Where a sentence says what "clients" or a named client does, it reports observed
behaviour that a P8 peer has to live with.

## 1. Roles, framing and text

- **The connecting side** opens the TCP connection. **The accepting side** listens and accepts it.
  Which side is which follows from the request that started the connection (§2.1).
- **The downloader** requests data and **the uploader** sends it. `$Direction` decides which side is
  which (§3.6), independently of who connected. A connection keeps the same downloader and uploader
  for its whole life.
- **Framing** is P1 §1: every message ends with `|`, and names are case-sensitive. There are two
  differences on client connections:
  - **Binary data.** After `$ADCSND` (§4.2), and after `$Send` in the legacy flow (§4.7), the
    stated number of bytes follows raw. Then the stream returns to messages.
  - **No empty messages.** A P8 peer MUST NOT send a bare `|` keepalive on a client connection.
    EiskaltDC++ and AirDC++ treat any message shorter than two bytes as invalid and close the
    connection [OBS-EI] [OBS-AIR].
- **Commands only.** Every message on a client connection starts with `$`. There are no chat lines.
  A first message that doesn't start with `$` closes the connection.
- **Text.** Two encodings meet on one connection:
  - `$MyNick`, and the path in the legacy `$Get`, are in the code page of the hub where the request
    was made (P1 §2);
  - `$ADCGET`/`$ADCSND` identifiers (§4.2) and file lists (§6) are always UTF-8, whatever the hub's
    code page [OBS-EI] [OBS-AIR].

## 2. Connection setup

### 2.1 Who connects to whom

A connection always starts with a `$ConnectToMe` through the hub (P5 §1). The side that sends
`$ConnectToMe` listens, and the side that receives it connects.

| Downloader | Uploader | Signalling through the hub (P5) | Who connects |
|---|---|---|---|
| active | active | the downloader sends `$ConnectToMe <uploader> <its ip>:<port>` | the uploader, to the downloader |
| active | passive | the same | the uploader, to the downloader |
| passive | active | the downloader sends `$RevConnectToMe <downloader> <uploader>`; the uploader answers with `$ConnectToMe <downloader> <its ip>:<port>` | the downloader, to the uploader |
| passive | passive | none: the hub drops the request (P5 §2) | nobody, except by NAT traversal (§2.6) |

- **An active client always uses `$ConnectToMe`**, never `$RevConnectToMe`, even when it wants to
  download from an active peer [OBS-EI] [OBS-AIR].
- **Uploads can start from the uploader.** When a user grants a slot (§5), the uploader opens the
  connection itself, with the same requests, and `$Direction` makes it the uploader.
- **Both passive.** A passive client that gets `$RevConnectToMe` from another passive client marks
  that peer passive and sends one `$RevConnectToMe` back, so that the other side learns it too. It
  sends no more after that [OBS-EI] [OBS-AIR].
- **The port.** [NMDC] §4.1 gives 412 as the usual client port, but every client lets the user pick
  it. The `$ConnectToMe` carries it.

### 2.2 The accepting side: expected connections

- **Remember each request.** When a P8 peer sends `$ConnectToMe <nick> …`, it records `<nick>`, the
  hub, and its own nick on that hub as an **expected connection**.
- **Match on `$MyNick`.** A connection that arrives at the listener is matched by the nick in its
  first message, `$MyNick` (§3.3), against the expected connections:
  - **It matches:** the entry is used up, and the handshake goes on.
  - **It doesn't match:** the P8 peer closes the connection without sending anything.

  EiskaltDC++, AirDC++ and ncdc behave the same way: they accept no unexpected incoming connections
  [OBS-EI] [OBS-AIR] [NCDC-DOC] (1.1).
- **Lifetime.** An expected connection lasts 60 s. A peer that never connects leaves nothing behind.
- **One entry per nick.** A second `$ConnectToMe` to the same nick while one is pending reuses the
  entry and restarts its 60 s.
- **The source address** SHOULD equal the address the hub has for that nick, where the P8 peer knows
  it:
  - **The DC proxy** always knows it: it is the user's hub connection.
  - **A native client** knows it only when the hub sends it (`UserIP2` for operators).

  A mismatch is logged and counted. By default it also closes the connection; a setting relaxes this
  for networks that give one user several public addresses.
- **Nothing before `$MyNick`.** The accepting side sends nothing until the connecting side's
  `$MyNick` has matched [OBS-EI] [OBS-AIR].

### 2.3 The connecting side: connecting, timeouts and retries

- **On `$ConnectToMe <own nick> <ip>:<port>[S]`** from the hub, the receiver connects to
  `<ip>:<port>`, with TLS when the suffix is `S` (§2.4).
  - **The DC proxy** connects out only to an address that the hub itself rewrote to the sender's
    address (P5 §1). It never connects to private, loopback, link-local or metadata ranges (#92).
  - **A native client** connects wherever the request says, as every NMDC client does. The hub's
    rewrite (P5 §1) keeps that to the sender's own address.
- **Timeouts.**
  - A TCP connect that hasn't completed in 30 s fails. EiskaltDC++ uses the same 30 s
    [OBS-EI].
  - A TLS handshake that hasn't completed in 30 s fails, on either side.
- **Retries** are the downloader's business. After a failed connection or a refusal, a downloader
  waits before it asks the hub again:
  - **What clients do.** EiskaltDC++ counts an attempt as failed when no connection is ready 50 s
    after the request. It then waits 60 s times the number of consecutive failures [OBS-EI].
  - **What a P8 peer does:** it waits at least 60 s, doubling after each consecutive failure, up to
    10 minutes. A `$MaxedOut` counts as a failure for this purpose.

### 2.4 TLS between clients

- **The `S` suffix.** `$ConnectToMe … <ip>:<port>S` means the listener at that port speaks TLS
  [NMDC] §4.6.19 (P5 §1, P7 §2).
  - **The connecting side** is the TLS client, and starts the handshake at once.
  - **The accepting side** is the TLS server.
  - **No P8 message** is sent before the TLS handshake completes.
- **Who asks for TLS.**
  - **How clients decide.** EiskaltDC++ and AirDC++ append `S` when they have TLS themselves and the
    remote user's `$MyINFO` flag byte has bit 0x10 set [OBS-EI] [OBS-AIR]. On receiving `S` they
    connect with TLS if they have it. If they don't, they connect in clear, which then fails.
  - **How a P8 peer decides.** It appends `S` exactly when the peer's flag has 0x10 set. It sets
    0x10 in its own `$MyINFO` (P2 §5) whenever TLS is available to it.
- **Ports.**
  - **Separate ports.** EiskaltDC++, DC++ and AirDC++ listen for TLS on a second port and put that
    port in `S` requests [OBS-EI] [OBS-AIR].
  - **One port.** ncdc takes plain and TLS connections on one port, since 1.11 [NCDC-DOC]. A P8
    listener SHOULD do the same: since the connecting side always speaks first (§3.2), the
    listener tells TLS from plain by the first byte (0x16 starts a TLS record, `$` a plain
    message), with no wait. This also tolerates a peer that ignores the `S` and connects in clear.
- **When TLS is required.**
  - **EiskaltDC++.** Since 2019 its setting that requires TLS is on by default, and it also covers
    NMDC client connections. With it on, EiskaltDC++ refuses an unencrypted connection in both
    directions, after the handshake, with `$Error Secure connection required!|`. As downloader it
    also drops the peer as a source [OBS-EI]. **So a P8 peer MUST support TLS to transfer with a
    default EiskaltDC++.**
  - **AirDC++** requires TLS only on ADC [OBS-AIR].
  - **ncdc** has `tls_policy` `disabled`, `allow`, `prefer` or `force` (the last since 1.23), on by
    default since 1.15 [NCDC-DOC].
  - **A P8 peer** has the setting `p2p_tls`:
    - **`require`** (the default) refuses plain connections both ways. It doesn't send
      `$ConnectToMe` without `S`, it doesn't follow a `$ConnectToMe` without `S`, and it closes a
      plain inbound connection after `$Error Secure connection required!|`.
    - **`prefer`** uses TLS whenever the peer sets 0x10, and plain otherwise.
    - The default is open (§10).
- **Versions.** TLS 1.2 and 1.3, as P7 §1. A P8 peer refuses anything older than 1.2.
  - EiskaltDC++ allows TLS 1.0 and up [OBS-EI].
  - AirDC++ requires 1.2 or later [OBS-AIR].
  - No SNI is needed, since peers are addressed by IP.
  - ALPN is not required. ncdc added ALPN in 1.22 [NCDC-DOC]. What it offers on client connections
    is To capture.
- **Certificates.**
  - **Clients use self-signed certificates** that they generate themselves, and by default accept a
    peer's untrusted certificate [OBS-EI] [OBS-AIR].
  - **The accepting side may ask for one.**
    - EiskaltDC++'s accepting side doesn't ask the connecting side for a certificate [OBS-EI].
    - AirDC++'s does, and fails the TLS handshake if none comes. It accepts any certificate while its
      settings allow untrusted client certificates, the default [OBS-AIR].
  - **A P8 peer:**
    - as the connecting side, MUST present its certificate when asked;
    - as the accepting side, doesn't ask for one;
    - MUST NOT require a CA-signed certificate from a peer.
  - **The DC proxy** presents a certificate of the hub's. It MAY be the hub's own NMDCS certificate
    (P7 §1).
  - **A native client** presents a self-signed certificate made per device.
- **No downgrade.** If a TLS handshake fails, a P8 peer doesn't retry the same request in clear.

### 2.5 Keyprints

- **NMDC has no way to publish a client's keyprint.**
  - [ADC-EXT] §3.16 (KEYP) carries it in ADC's `INF` (`KP`), and the side that starts TLS checks it.
  - NMDC's `$MyINFO` has no such field. EiskaltDC++ and AirDC++ check keyprints on ADC connections
    only [OBS-EI] [OBS-AIR].
- **So TLS between NMDC clients is unauthenticated.** It hides the transfer from passive observers.
  It does not stop an active man in the middle. Captures can rely on this (see "To capture").
- **A P8 peer** records the peer certificate's keyprint (`SHA256/` and the unpadded base32 SHA-256
  of its DER, as P7 computes the hub's) in its connection log. It does not refuse a connection
  because a keyprint changed: clients regenerate their certificates.
- **Between two sublevels clients,** authentication comes from the device keys of FILES §2.7,
  outside P8.

### 2.6 NAT traversal (observed, not used by P8)

EiskaltDC++ and AirDC++ can connect two passive users by TCP hole punching [OBS-EI] [OBS-AIR]. This
is the NMDC counterpart of [ADC-EXT] §3.9 (NATT). [NMDC] doesn't describe it.

- **The flag.** A passive client with NAT traversal on sets bit **0x20** in its `$MyINFO` flag.
  [NMDC] §4.4.25 and P2 §5 call 0x20 "TLS upload", but these clients use it for NAT traversal
  (§10).
- **The exchange.**
  1. Passive X gets `$RevConnectToMe Y X` from passive Y, whose flag has 0x20.
  2. X sends `$ConnectToMe Y <X's ip>:<port>N X|`, or `NS` for TLS, with the sender's nick as a third
     argument. The port is the local port of X's own hub connection.
  3. Y connects from its own hub connection's local port to X's address, and answers
     `$ConnectToMe X <Y's ip>:<port>R|` (or `RS`).
  4. X connects from its local port to Y's. The two connects meet as a TCP simultaneous open.
  5. The receiver of `R` takes the TLS server role. Both sides then open with `$MyNick` and `$Lock`,
     as connecting sides do.
- **P8 doesn't use it.**
  - The DC proxy is always active.
  - A native passive client MAY add it later.
  - A P8 peer never sets 0x20, and ignores `$ConnectToMe` with an `N` or `R` suffix.
- ncdc doesn't support NAT traversal [NCDC-DOC]. Whether the hub forwards the three-argument form
  is P5's question (§10).

## 3. Handshake

### 3.1 Messages

| Message | Sent by | Meaning |
|---|---|---|
| `$MyNick <nick>\|` | both | the sender's nick on the hub where the request was made |
| `$Lock <lock> Pk=<pk>\|` | both | the lock to compute `$Key` from (P1 §4, §5) [NMDC] §4.4.38 |
| `$Supports <feature> …\|` | both, if the peer's lock begins with `EXTENDEDPROTOCOL` | client features (§3.5) [NMDC] §4.5.9 |
| `$Direction <Upload\|Download> <number>\|` | both | what the sender wants, and a number for the tie-break (§3.6) [NMDC] §4.4.14 |
| `$Key <key>\|` | both | the key for the peer's lock (P1 §5) [NMDC] §4.4.39 |

[NMDC] gives `$MyNick` no section of its own. Its form is shown in §4.4.38, §4.6.10 and §5.2.

### 3.2 Order

```
connecting side (C)                              accepting side (A)
-- TCP connect, then TLS if S --
C: $MyNick <C>|$Lock <lock C> Pk=<pk C>|
                                                 A matches <C> (§2.2)
                                                 A: $MyNick <A>|$Lock <lock A> Pk=<pk A>|
                                                 A: $Supports …|$Direction … <n A>|$Key <key of lock C>|
C: $Supports …|$Direction … <n C>|$Key <key of lock A>|
-- handshake done: the downloader sends its first request (§4) --
```

- **The connecting side speaks first**, with `$MyNick` and `$Lock` in one write [OBS-EI]
  [OBS-AIR].
- **The accepting side answers in two steps.**
  - It answers `$MyNick` with its own `$MyNick` and `$Lock`.
  - It answers the connecting side's `$Lock` with `$Supports`, `$Direction` and `$Key`.
  - Since both of the connecting side's messages arrive together, the accepting side usually sends
    all five at once.
- **The connecting side** answers the accepting side's `$Lock` with `$Supports`, `$Direction` and
  `$Key`.
- **Each side's order** is `$Supports`, then `$Direction`, then `$Key`, as [NMDC] §4.5.9 and
  §4.4.14 require. Each side sends its `$Direction` before it has seen the other's.
- [NMDC] §5.2 shows the same sequence, but its web rendering lost which side sent each line.
- **The handshake is done** for a side once it has sent its `$Key` and received the peer's.
  - Each side processes the peer's `$Supports` and `$Direction` before acting on its `$Key`.
  - The downloader then sends its first request at once (§4.1). The uploader waits for it.
- **P8 peers depend only on this order of messages, never on how they are split into TCP
  segments.**

### 3.3 `$MyNick`

- **The nick** is the sender's own nick on the hub where the connection was requested, in that
  hub's code page (P1 §2).
- **On the accepting side,** it is matched against the expected connections (§2.2).
- **On the connecting side,** the accepting side's `$MyNick` is the first time the connecting side
  learns who asked. The two-argument `$ConnectToMe` doesn't name its sender (P5 §1).
  - The connecting side checks that the nick is online on that hub, and closes the connection
    otherwise [OBS-EI] [OBS-AIR].
  - The DC proxy also checks that the nick is not its own client's.
- **A second `$MyNick`** on the same connection is ignored.
- **The DC proxy** sends its client's nick as the hub lists it.

### 3.4 `$Lock` and `$Key`

- **The lock MUST begin with `EXTENDEDPROTOCOL`.** Peers send `$Supports` only to a peer whose lock
  begins with it [NMDC] §4.5.9 [OBS-EI] [OBS-AIR], and without `$Supports` there is no `$ADCGET`.
  - A P8 peer's lock is P1 §4's form: `EXTENDEDPROTOCOL_sublevels_` and 24 random characters from
    `A-Z a-z 0-9`, chosen afresh for each connection.
  - The DC++ family sends the constant lock `EXTENDEDPROTOCOLABCABCABCABCABCABC` [OBS-EI]
    [OBS-AIR] [NMDC] §4.1.2.
- **`Pk=`.**
  - **What clients send.**
    - The DC++ family sends `Pk=DCPLUSPLUS<version>`.
    - On the connecting side it appends the hub's address directly, with no separator: for example
      `Pk=DCPLUSPLUS2.6.3Ref=hub.example.org:411`. This is the "reference to hub" of [NMDC] §4.1.2,
      which §4.2.1 asks clients to send so that a listener can tell which hub sent a connection its
      way.
  - **What a P8 peer sends.**
    - It writes `Pk=sublevels-<version>`. Unlike P1 §4, there is no space, as in every client's own
      `Pk=`. Whether a space would matter to any client is To capture.
    - On the connecting side, it appends `Ref=<hub host>:<port>`.
  - **What a P8 peer reads.** It MUST NOT depend on the peer's `Pk=`. EiskaltDC++ and AirDC++
    ignore it [OBS-EI] [OBS-AIR]. A lock with no ` Pk=` at all is taken up to its first space, as
    those clients do.
- **`$Key`** is computed from the peer's lock as P1 §5 says.
  - The DC++ family does not check the key it receives [OBS-EI] [OBS-AIR].
  - A P8 peer computes the key it expects, compares, logs and counts a mismatch, and goes on.
- **A second `$Lock`** on the same connection is ignored.

### 3.5 `$Supports`

**What clients send.** The DC++ family sends this, with a trailing space and with `ZLIG` only while
its compression setting is on (the default) [OBS-EI] [OBS-AIR] [NMDC] §5.2:

`$Supports MiniSlots XmlBZList ADCGet TTHL TTHF ZLIG |`

ncdc lists `MiniSlots XmlBZList ADCGet TTHL TTHF` on NMDC, with no `ZLIG` [NCDC-DOC]. Feature names
are case-sensitive.

**What a P8 peer sends:**

`$Supports MiniSlots XmlBZList ADCGet TTHL TTHF ZLIG|`

| Feature | Meaning | P8 sends | P8 requires of the peer |
|---|---|---|---|
| `ADCGet` | `$ADCGET`/`$ADCSND` [NMDC] §4.5.2–4.5.3 | yes | yes, to download from it |
| `TTHF` | files requested as `TTH/<root>` [NMDC] §4.6.8 | yes | yes, to download from it |
| `TTHL` | the `tthl` type: a file's tree leaves [NMDC] §4.6.7 | yes | no; without it, no segmenting (§4.8) |
| `XmlBZList` | `files.xml.bz2` [NMDC] §4.6.5 | yes | no; without it, `files.xml` |
| `MiniSlots` | the peer understands mini-slots (§5) [NMDC] §4.6.6 | yes | no; without it, no mini-slot |
| `ZLIG` | the `ZL1` flag: zlib-compressed responses [NMDC] §4.6.9 [ADC-EXT] §3.3.2 | yes | no |

- **What these clients refuse.** EiskaltDC++ and AirDC++ won't download from a peer that lacks
  `ADCGet` or `TTHF`. They treat it as too old, remove it as a source and close [OBS-EI]
  [OBS-AIR]. A P8 peer does the same.
- **`XmlBZList` without `$UGetBlock`.** [NMDC] §4.6.5 says `XmlBZList` once implied the `$UGetBlock`
  commands. DC++ dropped those in 0.696 but kept listing `XmlBZList`, and so does every client since.
  A P8 peer lists it in the same sense: it serves `files.xml.bz2` through `$ADCGET`.
- **Features a P8 peer doesn't implement**, and ignores when listed: `BZList` and `MyList.bz2`
  (§6.6); `GetZBlock`, `GetTestZBlock` and the `$UGetBlock` family [NMDC] §4.5.18–4.5.22; `CHUNK`
  [NMDC] §4.6.13; ACTM's `$CTM`/`$RCTM` [NMDC] §4.6.10 (P5 §5).
- **`TLS`** is a hub feature (P7 §2), never listed on a client connection.
- **Unknown features are ignored.** A second `$Supports` replaces the first.

### 3.6 `$Direction`

`$Direction Upload <n>|` or `$Direction Download <n>|`

- **`Download`** means the sender wants to download from the peer on this connection. **`Upload`**
  means it doesn't.
  - **How clients decide.** A client says `Download` when it has files queued from that user and is
    waiting for a connection to them. Otherwise it says `Upload` [OBS-EI] [OBS-AIR].
  - **What a P8 peer does:** the same.
- **`<n>`** is the tie-break number.
  - [NMDC] §4.4.14 says it is random and "typically between 1 and 32767". Values above 32767 break
    the original client.
  - EiskaltDC++ and AirDC++ send values from 0 to 32767, not chosen at random [OBS-EI] [OBS-AIR].
  - A P8 peer sends a fresh random value from 1 to 32767 on each connection.
- **The outcome**, as each side works it out from its own `$Direction` and the peer's:

  | Ours | Theirs | Result |
  |---|---|---|
  | `Download` | `Upload` | we download |
  | `Upload` | `Download` | we upload |
  | `Upload` | `Upload` | close: nobody wants anything |
  | `Download` | `Download` | the higher number downloads and the other uploads; equal numbers close |

  The `Download`/`Download` rule is [NMDC] §4.4.14's. The whole table is what EiskaltDC++ and
  AirDC++ do [OBS-EI] [OBS-AIR].
- **The loser of a tie** keeps its download queued and asks for a connection again later
  (§2.3).
  - [NMDC] §4.4.14 suggests a client that lost could send a high number next time, so that it wins
    once.
  - A P8 peer MAY send 32767 on its next connection to the same peer after losing.
- **A `$Direction` with a missing or non-numeric number** closes the connection. A second
  `$Direction` is ignored.

### 3.7 Handshake errors and limits

| Case | What a P8 peer does |
|---|---|
| First message isn't `$MyNick` | close |
| `$MyNick` matches no expected connection (accepting side) | close, sending nothing (§2.2) |
| The nick isn't online on that hub (connecting side) | close |
| The peer's lock lacks `EXTENDEDPROTOCOL` | the peer sends no `$Supports`. As downloader, close. As uploader, go on: the peer can only send legacy commands (§4.7) |
| `$Supports` lacks `ADCGet` or `TTHF` | as downloader, close and drop the peer as a source; as uploader, go on |
| Both `Upload`, or both `Download` with equal numbers | close |
| Wrong `$Key` | log, count, go on |
| A handshake message repeated | ignore it |
| An unknown command | ignore it, and count it as malformed (P1 §6). The DC++ family closes on any command it doesn't know [OBS-EI] [OBS-AIR], so a P8 peer never sends one |
| Handshake not done within 30 s of the TCP or TLS connection being up | close |
| Data arriving before the handshake is done | close |

## 4. Transfers

### 4.1 After the handshake

| State | Downloader | Uploader |
|---|---|---|
| idle | sends `$ADCGET` | waits for `$ADCGET` |
| requested | waits for `$ADCSND`, `$MaxedOut` or `$Error` | answers within 30 s |
| data | reads exactly the announced bytes | sends exactly the announced bytes |

- **One request at a time.** A downloader sends its next `$ADCGET` only after the previous data has
  fully arrived, or after an error. No client pipelines requests [OBS-EI] [OBS-AIR]. A request that
  arrives while the uploader is sending data is a protocol error, and closes the connection.
- **The connection stays open after each response.** The downloader asks for its next item at once.
  The uploader keeps any slot it gave (§5) until the connection closes.
- **When the downloader has nothing more** from this peer:
  - EiskaltDC++ and AirDC++ leave the connection idle. They close their own idle connections only
    after 180 s without activity [OBS-EI] [OBS-AIR].
  - A P8 downloader closes the connection as soon as it has nothing more to fetch, to free the
    peer's slot.
  - A P8 uploader closes a connection that has been idle for 60 s (§8).

### 4.2 `$ADCGET` and `$ADCSND`

```
$ADCGET <type> <identifier> <start> <bytes>[ <flag>…]|
$ADCSND <type> <identifier> <start> <bytes>[ ZL1]|
```

These are [ADC] §5.3.13 (GET) and §5.3.15 (SND) carried over NMDC [NMDC] §4.5.2–4.5.3.

- **Parameters** are separated by single spaces. `<start>` and `<bytes>` are decimal.
- **Flags** follow the four parameters. Each is two letters and a value: `ZL1` (§4.5), `RE1` (§4.3).
  Unknown flags are ignored, and a response never echoes them.
- **Escaping inside a parameter.** [NMDC] says nothing about it. [ADC] §3.1 writes a space as `\s`,
  a newline as `\n` and a backslash as `\\`.
  - **What the DC++ family writes** on NMDC connections: a backslash before the character, so a
    space is `\ ` and a backslash is `\\`. It reads `\s`, `\n`, `\\` and `\ ` [OBS-EI] [OBS-AIR].
  - **What a P8 peer writes and reads:** it writes `\ ` and `\\` as they do, and reads all four
    forms.
  - **Where this matters.** Escapes appear only in path identifiers (partial lists, path
    requests); `TTH/` identifiers and list names contain no spaces.
  - **Names that can't be requested.** A `|` cannot be carried at all, so a name containing `|` is
    never shared (§6.2).
- **`$ADCSND`** echoes the request's type and identifier exactly, and gives the start and the number
  of bytes that follow (§4.4). Then the data follows at once: exactly `<bytes>` bytes, or with `ZL1`
  a zlib stream that inflates to exactly `<bytes>` bytes (§4.5). After the data, the stream returns
  to messages.
- **The downloader checks the `$ADCSND`.**
  - The type MUST equal the request's. A different type closes the connection, as EiskaltDC++
    does [OBS-EI].
  - When the request gave a byte count, `<start>` and `<bytes>` MUST equal it. EiskaltDC++ fails the
    download as a mismatched response [OBS-EI].
  - A P8 downloader also checks the identifier.

### 4.3 Types and identifiers

| Type | Identifier | Response | Used by |
|---|---|---|---|
| `file` | `TTH/<root>`: the 39-character base32 TTH root (P12) [NMDC] §4.6.8 [ADC-EXT] §3.1.2 | the file's bytes | every downloader, for every file [OBS-EI] [OBS-AIR] |
| `file` | `/<share root>/<dir>/…/<name>`: a path in the share, `/`-separated, starting with a share root's name [ADC] §4.1 | the file's bytes | older and path-based requesters; uploaders SHOULD accept it |
| `file` | `files.xml.bz2` | the full file list, bzip2-compressed (§6) [ADC-EXT] §3.2 | every downloader of lists, as `0 -1` [OBS-EI] [OBS-AIR] [NMDC] §5.2 |
| `file` | `files.xml` | the full file list, uncompressed | downloaders whose peer lacks `XmlBZList`; uploaders SHOULD serve it |
| `tthl` | `TTH/<root>` | the tree's leaf hashes (below) [ADC-EXT] §3.1.2 | downloaders before segmenting (§4.8), always as `0 -1` |
| `list` | `/<dir>/…/`: a directory path that starts and ends with `/`; `/` alone is the top | a partial file list, uncompressed XML (§6.4) [ADC] §5.3.13 | AirDC++ when browsing partially [OBS-AIR]; EiskaltDC++ only serves it [OBS-EI] |

- **`list`** takes `RE1` to ask for the directory's whole subtree [ADC] §5.3.13.
  - The uploader MAY send less than the whole subtree if it is large. It then marks the unexpanded
    directories `Incomplete="1"` (§6.4).
  - AirDC++ has a `TL1` flag on `list` that asks for a list of TTHs instead [OBS-AIR]. [ADC] and
    [ADC-EXT] don't define it, and AirDC++ uses it for its ADC upload bundles. Whether it ever
    reaches an NMDC peer is To capture. A P8 uploader ignores `TL1` and serves the XML, without
    `TL1` in its `$ADCSND`.
- **The full list is type `file`**, not `list`.
- **`tthl` data** is the leaf hashes of the file's Tiger tree at one level, 24 bytes each,
  concatenated in file order. P12 defines the tree.
  - **The level** is the uploader's choice. [ADC-EXT] §3.1.2 asks for at least 7 levels, or 64 KiB
    blocks. EiskaltDC++ serves blocks of at least 64 KiB, with at most 512 leaves [OBS-EI].
  - **The downloader works out the block size** from the file size and the number of leaves. P12
    says how. It then rebuilds the root and MUST compare it with the file's TTH. A mismatch drops the
    peer as a source for that file, as EiskaltDC++ does [OBS-EI].
  - **A file of one block or less** has a single leaf, which is the root itself. Downloaders don't
    ask for its `tthl` [OBS-EI].
- **Identifiers are UTF-8** (§1), and compared byte for byte.
  - A share root's name is matched case-insensitively.
  - Other path components are matched exactly. They MAY also be matched case-insensitively when
    that is unambiguous.

### 4.4 Start, bytes and `-1`

- **`<start>`** is a 0-based byte offset [ADC] §5.3.13. It MUST be 0 for `tthl` and `list`.
- **`<bytes>`** is a count of uncompressed bytes. `-1` means "from `<start>` to the end", and the
  uploader's `$ADCSND` replaces it with the real count [ADC] §5.3.15 [NMDC] §4.5.3.
  - A downloader uses `-1` for `tthl`, `list` and the file lists, whose sizes it doesn't know.
  - For file data it uses an explicit count.
- **Invalid requests.**
  - **Malformed:** a `<start>` below 0, a `<bytes>` of 0 or below -1, an empty identifier, or a
    request with fewer than four parameters. The uploader answers `$Error Invalid request|`.
    EiskaltDC++ and AirDC++ send the same text [OBS-EI] [OBS-AIR].
  - **Past the end of the file:** a range with `<start>` + `<bytes>` beyond the file's size gets
    `$Error File Not Available|` [OBS-EI].
  - **At the end of the file:** `<start>` equal to the size with `-1` is answered with `<bytes>` 0
    and no data.

### 4.5 Compression: `ZL1`

[ADC-EXT] §3.3.2 (ZLIG):

- **The downloader asks** for compression with `ZL1` on its `$ADCGET`, and only when the peer
  listed `ZLIG`.
- **The uploader announces** compression with `ZL1` on its `$ADCSND`. It MAY ignore a request for
  compression, and send `$ADCSND` without `ZL1` and the data uncompressed.
- **The downloader goes by the `$ADCSND`'s flag**, not by what it asked for.
- **The compressed data** is one zlib stream (RFC 1950) of the whole response. `<bytes>`, in both
  messages, counts uncompressed bytes.
  - The downloader inflates until the stream ends.
  - Fewer or more than `<bytes>` once inflated, or bytes after the stream's end, are a protocol
    error, and close the connection.
- **What clients do.**
  - EiskaltDC++, with its default settings, asks for `ZL1` on every request to a peer that lists
    `ZLIG`, file data and `files.xml.bz2` included. It compresses whatever it is asked to. After the
    first 64 KiB, it stops compressing if that hasn't shrunk the data by at least 5% [OBS-EI].
  - The eiskaltdcpp-interop driver turns compression off, so the M2 runs never used `ZL1`.
  - ncdc doesn't list `ZLIG` on NMDC [NCDC-DOC].
- **What a P8 peer does.**
  - **As downloader,** it asks for `ZL1` only for `list` and `files.xml`. File data is usually
    compressed already. A setting turns it on for file data.
  - **As uploader:**
    - The DC proxy compresses only `list` and `files.xml` responses, to spare the hub's CPU. To
      other requests with `ZL1` it answers uncompressed.
    - A native client compresses when asked, but MAY stop, as EiskaltDC++ does, when the data
      doesn't shrink. It can only stop by switching the zlib stream to stored blocks, since the
      `$ADCSND` has already said `ZL1`.

### 4.6 Refusals: `$MaxedOut`, `$Error` and `$Failed`

An uploader answers a request with one of these instead of `$ADCSND`.

| Message | Meaning | The uploader then | The downloader then |
|---|---|---|---|
| `$MaxedOut\|` or `$MaxedOut <position>\|` | no slot (§5) [NMDC] §4.4.20, §4.6.21 | closes the connection | ends this attempt, and retries later (§2.3) |
| `$Error File Not Available\|` | this item isn't available from this peer [NMDC] §4.4.22 | keeps the connection, and waits for the next request | drops this peer as a source for this item only, and goes on with other items |
| `$Error <other text>\|` | any other refusal | MAY close | treats the connection as failed (below) |

- **The queue position** is the 1-based place of the downloader in the uploader's waiting list.
  - AirDC++ sends it. EiskaltDC++ sends `$MaxedOut|` without one [OBS-AIR] [OBS-EI].
  - Captured (#176): AirDC++ 2.14.0 sent `$MaxedOut 1|`. ncdc 1.23.1 sent `$MaxedOut|` with no
    position, to a second and a third downloader alike.
  - [NMDC] §4.6.21 defines the form, and says no feature announces it.
  - A downloader MUST accept both forms. A P8 uploader sends the position (§5.5).
- **File Not Available.**
  - EiskaltDC++ and AirDC++ recognise it case-insensitively. They also recognise any text ending in
    ` no more exists` [OBS-EI] [OBS-AIR].
  - For a `tthl` request, they mark the peer as having no tree for that file, and download it without
    one (§4.8).
- **Any other `$Error` text is fatal to the downloader.**
  - EiskaltDC++ and AirDC++ treat it as a protocol error. They close, and don't connect to that peer
    again until the user forces it [OBS-EI] [OBS-AIR].
  - **So a P8 uploader uses `File Not Available` for every per-item refusal:** not found, not shared,
    outside the share, unreadable, or a TTH that is no longer indexed.
  - **It uses other text only to refuse the connection:** `Invalid request`, `Secure connection
    required!`, or a legacy command (§4.7).
- **The source is away.** Sometimes a P8 uploader can't serve a request it would normally serve.
  - For example, the DC proxy's client, needed for an encrypted share root, is away (FILES §2.6).
  - The uploader then answers `$MaxedOut` (temporary, so the peer retries), not `$Error File Not
    Available` (which would drop it as a source).
  - It sends `$ADCSND` only once it can produce the first bytes.
- **Failures in the middle of data.** Once the data has started, no message can be sent. An uploader
  that can't finish closes the connection. The downloader keeps the blocks it has verified, and asks
  again later.
- **`$Failed <text>|`** [NMDC] §4.4.21 belongs to the `$GetZBlock` family.
  - No current client sends it, and EiskaltDC++ treats it as invalid data [OBS-EI].
  - A P8 peer never sends it, and treats one received like `$Error` with other text.
- **`$Cancel` and `$Canceled`** [NMDC] §4.4.15–4.4.16 were NMDC 1.x only, and had no `|`. Nobody
  sends them. A downloader that wants to stop closes the connection.

### 4.7 Legacy commands: `$Get`, `$Send`, `$FileLength`, `$GetListLen`

- **The old flow** [NMDC] §4.4.9–4.4.13:
  1. `$Get <path>$<offset>|`, where the path is `\`-separated in the hub's code page, and the offset
     is 1-based;
  2. `$FileLength <n>|`;
  3. `$Send|`;
  4. the data.

  `$GetListLen|` and `$ListLen <n>|` asked for the list's size.
- **Current clients never download this way.** EiskaltDC++ and AirDC++ require `ADCGet` and `TTHF`
  of any peer they download from (§3.5).
- **Some still upload this way.**
  - EiskaltDC++ and AirDC++ still answer `$Get` as uploaders, and answer `$GetListLen` with
    `$Error GetListLength not supported|` and a close [OBS-EI] [OBS-AIR].
  - ncdc supports none of it [NCDC-DOC].
- **A P8 peer** never sends any of these.
  - As uploader, it answers `$Get`, `$GetListLen`, `$UGetBlock`, `$UGetZBlock` and `$GetZBlock` with
    `$Error <name> not supported|`, where `<name>` is the command without its `$` (for example
    `$Error Get not supported|`), and closes.
  - Whether to implement `$Get` uploads for old clients is open (§10).

### 4.8 Segmented downloading (downloader behaviour)

How peers download decides what an uploader sees. How a P8 peer downloads decides how fast it is.
Neither changes the wire.

**What the peers do:**

- **Tree first.** To download a file larger than 64 KiB, EiskaltDC++ first asks for its `tthl`, if
  it doesn't hold the tree and the peer lists `TTHL`. It segments only with a tree [OBS-EI].
- **Without a tree**, the whole file is one range, from one source, checked against the root at the
  end [OBS-EI].
- **Boundaries.** Segments start and end on the tree's block boundaries, except at the end of the
  file.
- **Sizes.** EiskaltDC++ adapts each connection's request size to its speed.
  - It aims at about two minutes per request, and never asks for less than 64 KiB.
  - Fast transfers make the size grow, and slow ones make it shrink.
  - Requests get smaller toward the end of the file [OBS-EI].
- **Ranges.** It takes the first range that is neither done nor being fetched from another source.
- **Overlap.** When no free range is left, a faster source may be asked for the unfinished tail of a
  slow source's range. The first copy to arrive wins [OBS-EI].
- **Sources.** Each source is a different user, on its own connection (§8: one download connection
  per user).
- **Verification.** Every block is checked against the tree as it arrives. A block that fails
  fails that request [OBS-EI].
- **Dropping slow sources.** By default, EiskaltDC++ drops a source slower than 1 KiB/s after 15 s,
  when at least two sources are online [OBS-EI]. A P8 uploader that relays from somewhere slow (FILES
  §2.5) has to stay above that.
- **Other clients.** AirDC++ has its own minimum segment size [OBS-AIR]. ncdc has segmented since
  1.18, with a minimum segment size, `download_segment` [NCDC-DOC].

**What a P8 downloader does:**

1. **For a file larger than 64 KiB:**
   - it gets the tree first, with `tthl`, from a source that lists `TTHL`;
   - without any tree, it downloads the file whole from one source.
2. **It verifies** every block against the tree as it arrives, and the whole file against its root
   (P12).
   - **A block that fails** is thrown away, and the source is dropped for that file.
   - **A file with no tree that fails** is thrown away whole.
3. **It requests** ranges that are multiples of the block size, except at the end of the file.
   - **The first request** to a source is 1 MiB, rounded up to a whole block.
   - **After that,** each request aims at about 60 s at that source's measured rate, between 1 MiB
     and 64 MiB.
4. **It fetches from up to 4 sources at once per file**, one range each.
   - When no unclaimed range is left, a source MAY re-request the unfinished tail of another
     source's range, from its last whole block, if it is at least twice as fast. The slower copy is
     then cancelled by closing its connection.
5. **It writes each range** to the download location at its offset. For the proxy, that is TX.WTF
   storage or the client over the relay (FILES §2.4–2.5). A range is recorded as done only once it
   is verified and written.
6. **It downloads at most `download_slots` files at once** (default 3, as EiskaltDC++'s default
   [OBS-EI]). For the proxy, that is per account (FILES §5, Q4).

### 4.9 What an uploader must serve, and may refuse

| Request | A P8 uploader |
|---|---|
| `file TTH/<root>` for a shared, hashed file, any valid range | MUST serve it |
| `file files.xml.bz2` | MUST serve it |
| `tthl TTH/<root>` for a shared file | MUST serve it |
| `list /…/`, with or without `RE1` | MUST serve it, for a directory in the share |
| `file files.xml` | SHOULD serve it |
| `file /<path>` | SHOULD serve it, resolved through the share index (§8) |
| any of the above with `ZL1` | MAY compress (§4.5) |
| `file TTH/<root>` for a file that is queued or downloaded but not shared | MUST refuse: `$Error File Not Available` (§8, partial file sharing) |
| `file MyList.DcLst`, `file MyList.bz2` | refuse: `$Error File Not Available` (§6.6) |
| a range past the end of the file | refuse: `$Error File Not Available` |
| an unknown type | refuse: `$Error File Not Available` |
| a malformed request (§4.4) | refuse: `$Error Invalid request`, then MAY close |
| any request when no slot is free (§5) | `$MaxedOut <position>`, then close |
| a request before the handshake is done, or while sending | protocol error: close |

A P8 downloader MUST accept:

- `$ADCSND` with or without `ZL1`;
- `$MaxedOut` with or without a position;
- `$Error File Not Available`, and the ` no more exists` form;
- a zero-byte response.

## 5. Slots

An uploader limits how many peers it serves at once. A **slot** is permission to be served, held by
a connection.

### 5.1 Normal slots

- **The count.** An uploader has `slots` normal slots.
  - EiskaltDC++'s default is 5 [OBS-EI].
  - It advertises them as `S:<n>` in its `$MyINFO` tag (P2 §5), and as free/total in its `$SR`s (§7).
- **Taking one.** A connection takes a normal slot at its first request, if one is free.
- **Keeping it.** The connection keeps the slot for every later request, until the connection closes
  [OBS-EI] [OBS-AIR].
- **Freeing it.** An idle downloader therefore holds a slot. A P8 uploader closes idle connections
  after 60 s (§8) to free it.
- **The DC proxy's count** is capped per account by the hub operator (FILES §5, Q4).

### 5.2 Mini-slots

- **What they are.** A request that is cheap to serve may use a **mini-slot** when no normal slot is
  free [NMDC] §4.6.6.
- **Which requests count as cheap:**
  - the file lists (`files.xml.bz2`, `files.xml`, `list`);
  - `tthl`;
  - files no larger than 64 KiB. That is EiskaltDC++'s default limit; AirDC++ uses 65,792 bytes, and
    ncdc's `minislot_size` is a setting [OBS-EI] [OBS-AIR] [NCDC-DOC].
- **Who gets one.** Only peers that listed `MiniSlots` (§3.5).
- **How many.** EiskaltDC++ has 3. Operators get one even when all 3 are taken [OBS-EI]. ncdc's
  `minislots` is a setting [NCDC-DOC].
- **A P8 uploader** has `minislots` (default 3), for requests of at most `minislot_size` (default
  64 KiB), and gives them to operators as EiskaltDC++ does.
- **Moving between kinds.** A connection holding a mini-slot that asks for something larger needs a
  normal slot. If none is free, it gets `$MaxedOut`.

### 5.3 Granted slots

- **What a grant is.** A user may grant a slot to a named peer [NCDC-DOC] (`/grant`) [OBS-EI].
- **Using it.** The grantee may take a normal slot even when none is free. The grant is used up by
  that, or it expires.
- **The uploader opens the connection.** When a slot is granted, the uploader asks for a connection
  to the grantee itself (§2.1). EiskaltDC++ does this [OBS-EI].
- **ncdc** keeps grants per hub, across restarts [NCDC-DOC].
- **A P8 peer** keeps a grant until it is used, revoked, or expired. Grants last 10 minutes by
  default, and the user can pick a longer time.

### 5.4 Other slot rules seen in clients (not used by P8)

- **Automatic extra slots.** EiskaltDC++ can add a slot while its total upload rate is below a
  threshold, at most one every 30 s. This is off by default [OBS-EI].
- **Favourite users** can be given permanent grants [OBS-EI].

### 5.5 `$MaxedOut` and the waiting list

- **When a request is refused.** A request gets `$MaxedOut` when:
  - the connection holds no slot;
  - no normal slot is free;
  - the peer holds no grant;
  - and it doesn't qualify for a mini-slot (§5.2), or none is free.

  The uploader then closes the connection [OBS-EI] [OBS-AIR].
- **The waiting list.** A P8 uploader keeps peers that were refused in the last 10 minutes, in the
  order they first asked, and sends each its 1-based position.
  - A peer leaves the list when it gets a slot, when it leaves the hub, or after 10 minutes without
    asking again.
  - Positions are informational. A free slot goes to whoever asks first, as in every client
    observed.

## 6. File lists

### 6.1 `files.xml.bz2`

- **What it is.** The full list is an XML document in UTF-8, compressed with bzip2 [NMDC] §4.6.5
  [ADC] §4.2 [ADC-EXT] §3.2. It is requested as `file files.xml.bz2 0 -1` (§4.3).
- **The document**, as the DC++ family writes it [OBS-EI] [OBS-AIR]:

```
<?xml version="1.0" encoding="utf-8" standalone="yes"?>
<FileListing Version="1" CID="<39 base32>" Base="/" Generator="<client> <version>">
	<Directory Name="Music">
		<Directory Name="Album">
			<File Name="01 Intro.flac" Size="23170049" TTH="<39 base32>"/>
		</Directory>
	</Directory>
</FileListing>
```

- **`FileListing`** has these attributes:
  - **`Version="1"`.** [NMDC] §4.6.5 and [ADC] §4.2 forbid changing it.
  - **`CID`.** The listing client's own identity in base32. In NMDC nothing else uses it, and
    EiskaltDC++ ignores it when reading [OBS-EI].
  - **`Base="/"`.** The directory the list represents (§6.4).
  - **`Generator`.** The software, for information only [NMDC] §4.6.5.
  - AirDC++ adds `BaseDate` [OBS-AIR].
- **`Directory`** has `Name`, and optionally `Incomplete` (§6.4). It contains `Directory` and `File`
  elements.
  - AirDC++ adds `Date`, and on incomplete directories `Size`, `Directories` and `Files` [OBS-AIR].
  - [ADC-EXT] §3.28–3.30 define `Date`, `Size` and `Children`.
- **`File`** has these attributes:
  - **`Name`.** The file's name, one path component.
  - **`Size`.** In bytes, decimal.
  - **`TTH`.** The 39-character base32 root. It is required: [ADC-EXT] §3.1.2 makes it so, and
    EiskaltDC++ skips a `File` without `Name`, `Size` and `TTH` [OBS-EI].
  - AirDC++ adds `Date` in partial lists [OBS-AIR].
  - Older lists from other clients carry media attributes (`TS`, `HIT`, `BR`, `WH`, `MV`, `MA`),
    which EiskaltDC++ reads [OBS-EI].
- **The top level** of a full list holds only `Directory` elements, one per share root, named by
  its virtual name [OBS-EI] [OBS-AIR].
- **Layout.** Elements are written one per line, indented with tabs, with CRLF line ends. That is
  cosmetic, and readers MUST NOT depend on it.

**The structure, as observed, as a DTD.** [ADC] §4.2 gives the normative XML Schema, which allows
further attributes and elements anywhere ("lax"). A DTD can't say that, so read this as the
minimum:

```
<!ELEMENT FileListing (Directory | File)*>
<!ATTLIST FileListing
    Version    CDATA  #REQUIRED
    CID        CDATA  #REQUIRED
    Base       CDATA  #REQUIRED
    Generator  CDATA  #IMPLIED>
<!ELEMENT Directory (Directory | File)*>
<!ATTLIST Directory
    Name        CDATA   #REQUIRED
    Incomplete  (0 | 1) "0">
<!ELEMENT File EMPTY>
<!ATTLIST File
    Name  CDATA  #REQUIRED
    Size  CDATA  #REQUIRED
    TTH   CDATA  #REQUIRED>
```

### 6.2 Writing a list (a P8 uploader)

- **The header and root.** It writes the XML declaration above, with no BOM [ADC] §4.2, then:
  - `Version="1"`;
  - `Base="/"`;
  - `Generator="sublevels <version>"`;
  - `CID`: a random 39-character base32 value, kept for the account on that hub, and derived from
    nothing (not the nick, not any key). That stops lists from linking one user across hubs.
- **Escaping.** In attribute values, `&`, `<`, `>`, `"` and `'` are written as `&amp;`, `&lt;`,
  `&gt;`, `&quot;` and `&apos;`.
- **No unhashed files.** Every `File` has a `TTH`. A file not yet hashed is left out of the list, and
  out of search answers, until it is hashed (P12).
- **Names are unique** within a directory, compared case-insensitively [NMDC] §4.2.2 [ADC] §4.1.
  When two share roots have the same name, the second gets a suffix.
- **Names left out of the share entirely:**
  - `.` and `..`;
  - names containing `/`, `\`, `|`, or a control character below 0x20;
  - names that aren't valid UTF-8;
  - hidden names (beginning with `.`), unless a setting shares them. ncdc's `share_hidden` is off by
    default [NCDC-DOC].
- **Compression.** One bzip2 stream. ncdc reads multistream bzip2 only since 1.20 [NCDC-DOC], so
  older readers may not.
- **When it is built.** The list is rebuilt when the share index changes (FILES §2.4), not on each
  request.

### 6.3 Reading a list (a P8 downloader)

- **Lax reading.** It ignores unknown attributes and elements, and accepts a BOM [ADC] §4.2.
- **Bad entries.**
  - It skips a `File` without `Name`, `Size` or `TTH`, and a `TTH` that isn't 39 base32 characters.
  - It refuses a list containing `.` or `..` as a name [ADC] §4.1.
  - It treats names that differ only in case as duplicates [NMDC] §4.2.2.
- **Memory.** It decompresses and parses as a stream, never holding the whole list, as [NMDC]
  §4.2.3 advises against bzip2 bombs.
  - It stops at 256 MiB of XML, or at 1,000,000 entries.
  - EiskaltDC++ stops reading a list at a size that is a setting, 4 GiB of XML by default
    [OBS-EI]. The P8 limit is lower because the DC proxy reads lists on the hub.

### 6.4 Partial lists

- **The request.** `$ADCGET list /<dir>/ 0 -1[ RE1]` asks for one directory of the share [ADC] §4.1,
  §5.3.13.
  - The identifier MUST begin and end with `/`, and `/` alone means the top.
  - Anything else, or an unknown directory, gets `$Error File Not Available`.
- **The response** is the same XML as a full list, uncompressed. `ZL1` may apply (§4.5). The
  attributes are:
  - `Base="/<dir>/"`, the requested path, escaped;
  - `Version`, `CID` and `Generator` as in the full list.
- **Without `RE1`:**
  - the directory's files appear as `File` elements;
  - each subdirectory appears as an empty `Directory` element, with `Incomplete="1"` if it has any
    content;
  - for `/`, the share roots appear that way.

  EiskaltDC++ and AirDC++ do this [OBS-EI] [OBS-AIR].
- **With `RE1`:** the whole subtree, with no `Incomplete`.
  - A P8 uploader MAY cut it off, marking the directories it didn't expand `Incomplete="1"` [ADC]
    §5.3.13.
  - It cuts at 100,000 entries.

### 6.5 `files.xml`

`files.xml` is the full list uncompressed. EiskaltDC++ serves it by decompressing its
`files.xml.bz2` [OBS-EI]. A P8 uploader serves it, and compresses it with `ZL1` when asked.

### 6.6 `MyList.DcLst` and `MyList.bz2`

- **What they were.** Neo-Modus's Huffman-coded text list, `MyList.DcLst`, and the `BZList` variant,
  `MyList.bz2` [NMDC] §4.6.5, §4.6.12.
- **Nobody needs them now.**
  - EiskaltDC++ refuses `MyList.DcLst` with `$Error NMDC-style lists no longer supported, please
    upgrade your client|` [OBS-EI].
  - ncdc supports only XML lists [NCDC-DOC].
- **A P8 peer** never requests them, and answers `$Error File Not Available` to both.

## 7. Search as it touches clients

The hub routes `$Search` and passive `$SR` (P4). This section is the responder's side: which
results a client returns, and how it writes them. The DC proxy answers for its client from the
client's share index (FILES §2.3).

### 7.1 Matching

- **Which searches are answered.**
  - A responder answers an active search, and a passive search only if it is active itself. A
    passive responder can't serve a passive searcher [OBS-EI].
  - The DC proxy is active, so it answers both.
- **The pattern** (P4 §1) is split on `$` into terms, after decoding with the hub's code page.
  - **A file matches** when every term occurs, case-insensitively, in its own name or in the name of
    one of the directories above it. Each term has to fall within one name: it never spans a `\`
    [OBS-EI].
  - **A directory matches** by the same rule, applied to its own name and the names above it. Once a
    directory matches, the directories below it match too, until the result limit [OBS-EI].
- **Size.** With `sizelimit` `T`:
  - `ismax` `T` keeps files of at most `size` bytes;
  - `ismax` `F` keeps files of at least `size` bytes.

  Both bounds are inclusive. Directories carry no size in NMDC, so a minimum size leaves them out
  [OBS-EI].
- **Type.**
  - Types 2 to 7 keep files by extension. Clients' lists differ (EiskaltDC++'s are older and shorter
    [OBS-EI]), and a type only narrows results, so a P8 peer uses this list:

    | Type | Extensions |
    |---|---|
    | 2 audio | mp3 mp2 m4a aac flac alac ape ogg oga opus wav wma aif aiff mid midi mod s3m xm it |
    | 3 compressed | zip rar 7z tar gz tgz bz2 xz zst ace arj lha lzh cab |
    | 4 document | txt nfo pdf doc docx odt rtf htm html xls xlsx ods ppt pptx odp epub chm md |
    | 5 executable | exe com msi bat cmd sh apk deb rpm dmg |
    | 6 picture | jpg jpeg png gif bmp tif tiff webp svg ico psd heic |
    | 7 video | avi mkv mp4 m4v mov wmv flv webm mpg mpeg vob ogm ts m2ts 3gp |

  - Type 8 keeps directories only.
  - Type 1 keeps files and directories.
  - Type 9 matches the file whose TTH root equals the pattern after `TTH:`, exactly.
- **How many.** At most 10 results to an active search, and 5 to a passive one [NMDC] §4.4.24
  [ADC] §5.3.7 [OBS-EI].

### 7.2 `$SR`

```
file:       $SR <nick> <path><0x05><size> <free>/<total><0x05>TTH:<root> (<hub ip>:<hub port>)|
directory:  $SR <nick> <path> <free>/<total><0x05>TTH:<root> (<hub ip>:<hub port>)|
```

- **`<nick>`** is the responder's nick, in the hub's code page.
- **`<path>`** is the full path in the share, starting with the share root's name, with `\` as the
  separator and no leading `\`, in the hub's code page (P1 §2).
  - [NMDC] §4.4.24 asks for `\` even on Unix.
  - A directory's path has no trailing `\`. EiskaltDC++ adds one back when it reads it [OBS-EI].
  - Characters the code page can't represent are written as `?` (P1 §2). The downloader uses the
    TTH, so that does no harm.
- **`<free>/<total>`** are the responder's free and total upload slots (§5.1).
- **The hub-name field.** For a file it is `TTH:<root>` [NMDC] §4.4.24.
  - EiskaltDC++ discards a file result without a TTH, so a P8 peer MUST send one [OBS-EI].
  - For directories, EiskaltDC++ writes `TTH:` followed by the all-zero hash, 39 `A`s [OBS-EI]. A P8
    peer does the same. Older clients wrote the hub's name there.
- **`(<hub ip>:<hub port>)`** is the hub's address as the responder knows it.
  - [NMDC] §4.4.24 leaves the port out when it is 411. EiskaltDC++ always writes it [OBS-EI], and
    so does a P8 peer.
  - Searchers use it to find which hub the result came from, and fall back to looking up the nick
    [OBS-EI].
  - The DC proxy writes the hub's public IP and the port of the listener the searcher is connected
    to.
- **Active searches.**
  - Results go by UDP to the `<ip>:<port>` of the `$Search` (P4 §1), one `$SR` per datagram, each
    ending in `|` [OBS-EI].
  - EiskaltDC++ uses port 412 if the search gave none [OBS-EI].
  - The DC proxy sends them from the hub host. P4's address rewrite means it only ever sends to the
    searcher's own address.
- **Passive searches.** Results go through the hub, each ending in `<0x05><searcher's nick>` (P4
  §2). The DC proxy hands them to the hub directly.
- **Reading `$SR`** (a P8 searcher):
  - **File or directory:** one 0x05 before the slots means a directory, and two mean a file.
  - **The hub address** is found from the right, so that `( … )` in a hub name does no harm.
  - **Results without a TTH** are discarded [OBS-EI].
  - **The DC proxy's own searches** are passive (FILES §2.3), so their results come through the hub.

## 8. Limits and safety

A P8 peer enforces these per connection, per peer or per account. Each one is a setting; the
defaults are below.

| Limit | Default | When exceeded |
|---|---|---|
| TCP connect | 30 s | the attempt fails (§2.3) |
| TLS handshake | 30 s | close |
| Handshake, from connection to both `$Key`s | 30 s | close |
| An expected inbound connection (§2.2) | 60 s | forgotten; a later connection with that nick is closed |
| Inbound connections being handshaken from one address | 10 | close new ones at once |
| Message length, outside data | 16 KiB | close (EiskaltDC++ allows up to 16 MiB [OBS-EI]) |
| Malformed or unknown messages | 20 per minute | close (P1 §6) |
| A request's answer (uploader) | 30 s | the downloader closes |
| No data while data is due | 60 s | close |
| Idle connection, with no request and no data | 60 s | close (peers observed wait 180 s [OBS-EI] [OBS-AIR]) |
| Connections with one peer | 1 upload and 1 download | close the newer one, after its handshake |
| Requests on one connection | 600 per minute | close |
| The same request again, a fourth time within 60 s | 3 repeats | `$Error File Not Available` (ncdc throttles repeats too [NCDC-DOC]) |
| XML of a file list read (§6.3) | 256 MiB, 1,000,000 entries | stop, and fail the list |
| A partial list written with `RE1` (§6.4) | 100,000 entries | cut off with `Incomplete="1"` |
| Outbound connections (DC proxy, per account) | 10 per minute | queued |
| Upload and download bandwidth (DC proxy, per account) | set by the operator (FILES §5, Q4) | throttled |

- **One connection per direction per peer.**
  - EiskaltDC++ keeps at most one download connection and one upload connection per user, and closes
    a second upload connection [OBS-EI].
  - AirDC++ has more than one only on ADC (MCN) [OBS-AIR].
  - ncdc's `max_ul_per_user` is a setting [NCDC-DOC].
- **Path traversal.** A request's identifier is resolved only by walking the share index, one name
  at a time, from a share root.
  - It is never joined to a filesystem path or a storage key.
  - A path with an empty component, `.`, `..`, a backslash, or a name the index doesn't hold gets
    `$Error File Not Available`.
  - This is how EiskaltDC++ resolves paths too, so traversal can't reach outside the share
    [OBS-EI].
  - When the share is built, symbolic links that lead out of a share root are not followed. ncdc
    doesn't follow symbolic links by default [NCDC-DOC].
- **Nothing outside the share.**
  - **No partial file sharing.** EiskaltDC++ serves files by TTH that are still being downloaded,
    and finished downloads, even when they are not shared [OBS-EI]. [ADC-EXT] §3.12 (PFSR) describes
    the same idea. A P8 peer MUST NOT: only files in the share index are served, and downloads are
    shared only if the download location is itself a share root.
  - **The DC proxy** serves only the share index of its own client, never another account's, and
    never the hub's files.
- **Not a tunnel.** The DC proxy speaks only P8, connects out only as §2.3 allows, and lives only
  while its client's hub session does (FILES §2.3).
- **Integrity.** Every byte downloaded is checked by TTH (§4.8, P12). A failure drops the source for
  that file.
- **Disk.** A downloader checks a file's size against free space, or the account's TX.WTF quota,
  before it queues it. `ZL1` can fill storage faster than the transfer rate suggests [NMDC] §4.2.4.
- **Flooding.**
  - AirDC++ limits incoming `$ConnectToMe` per target address [OBS-AIR].
  - A P8 peer limits its own requests through the hub to P5 §3's rate.

## 9. The DC proxy and native clients

### 9.1 The DC proxy (FILES §2.3)

- **One listener for every proxy.** It takes plain and TLS on one port (§2.4). An inbound connection
  is routed to its proxy by the connecting side's `$MyNick`:
  - matched against the expected connections of all proxies (§2.2);
  - with the address checked against that nick's hub connection.

  While one proxy has a connection pending from a nick, another proxy's `$ConnectToMe` to the same
  nick waits until the first is used or expires. That keeps the routing unambiguous (FILES §2.3).
- **What NMDC users see.** To them a proxied client is an active user.
  - Its `$MyINFO` has `M:A`, its slots and share size, and flag 0x10 (TLS) but never 0x20 (§2.6).
  - Its `$ConnectToMe` gives the hub's public address and the listener's port, with `S` as §2.4
    says.
  - How the hub sends these is P5's DC-proxy section, still to be written.
- **No outbound connects to download.** To download from any peer, the proxy sends `$ConnectToMe`,
  and the peer connects in.
  - It connects out only to upload to an active peer that sent it `$ConnectToMe` (§2.1, §2.3).
  - Outbound connects use asyncio until libcvc's net engine N4 exists.
- **Analytics (D14).**
  - Bytes go to `bytes.relay` with `mode=proxy` (FILES §2.3).
  - Transfers, refusals (`$MaxedOut`, `$Error` by text) and handshake failures (by row of §3.7) are
    counted.
- **Captures.** For interop runs, the proxy can write its P8 traffic, decrypted, to the hub's capture
  directory, as the hub does for NMDC (P1). It is off by default.
  - File data is replaced by its length.
  - That is how most of "To capture" gets settled.

### 9.2 Native clients in direct mode (FILES §2.7)

- **The same protocol, in C++** in libcvc's host, from this item and P12.
- **The client's own listener** (TCP plain and TLS on one port, UDP for `$SR`), and its own
  certificate (§2.4).
- **Passive mode** when it can't listen: it uses `$RevConnectToMe` (§2.1), and has no NAT traversal
  in M4 (§2.6).
- **`p2p_tls`** defaults to `require` here, as FILES §2.7 asks for encrypted transfers.

### 9.3 Which phases need what

- **F1** (downloads into TX.WTF through the proxy): §1–4 as downloader, §6.3, §7.2 reading, §8.
- **F2** (sharing from TX.WTF): §4.9 as uploader, §5, §6.1–6.2, §6.4–6.6, §7.
- **F5** (native direct mode): all of it, in C++.

## 10. Open questions

**The spec writer's defaults until captures or Joe decide otherwise (2026-12-06):**
- `p2p_tls` is `require`, with an operator or user setting for `prefer`;
- `$Get` is refused;
- the source-address check is on, with a setting to relax it;
- the `CID` is per account per hub;
- a queue position reserves nothing.

- **`p2p_tls`'s default.**
  - `require` matches EiskaltDC++'s default and FILES §2.7.
  - `prefer` reaches more old clients.
  - This draft says `require` for both the proxy and native clients.
- **`$Get` uploads** for old clients (§4.7): this draft refuses them. No target client needs them.
- **Flag 0x20.** P2 §5 and P7 §2 read 0x20 as "TLS upload", after [NMDC] §4.4.25. EiskaltDC++ and
  AirDC++ write and read it as NAT traversal (§2.6). P2 §5 and P7 §2 should say so, and the hub
  should never infer TLS from 0x20.
- **P5 and NAT traversal.** P5 §1 parses a three-argument `$ConnectToMe` only with the sender's nick
  first. The NAT-traversal form puts it last, after an `N` suffix (§2.6). P5 should decide whether
  to forward it, even though P8 doesn't use it.
- **P5's DC-proxy section:** written as P5 §6 (the same F0 change): `$MyINFO` `M:A`, routing
  `$ConnectToMe` and `$RevConnectToMe` to and from proxies, the shared listener matched by
  `$MyNick`, and the relay-mode calls.
- **The source-address check** (§2.2) is on by default. CGNAT that gives one user several public
  addresses would break it. Captures from real networks should decide.
- **The `CID` attribute** (§6.2): per account and per hub, or per account across hubs.
- **The waiting list** (§5.5): whether positions should also reserve the next free slot, as ADC's
  QP ticket does [ADC-EXT] §3.11.

## Captured in

**Nothing on the client-to-client wire has been captured yet.** M1's and M2's interop runs capture
only hub connections. Client connections bypass the hub, and ran over TLS.

They do show, indirectly, that the flows this item describes work between the target clients:

- Five downloads between ncdc 1.23.1 and the AirDC++ web client 2.14.0 completed, each found by
  search and checked by SHA-256 [CAP-ncdc-1.23.1] [CAP-airdcpp-2.14.0]:
  - active to active, active to passive, passive to active;
  - over plain NMDC and over NMDCS;
  - with the `S` suffix whenever both users had TLS (P5 "Captured in").
- Downloads both ways between two EiskaltDC++ 2.6.2 instances, one active and one passive,
  completed and matched by SHA-256, over plain NMDC and NMDCS: #33's interop job
  [CAP-eiskaltdcpp-2.6.2].
  - Both had TLS, so their client connections used it (§2.4).
  - The driver turns compression off, so no `ZL1` (§4.5).

### Captured through the P8 relay (D20 F1, 2026-12-07)

These come from `tools/p8_relay.py` (#164), which ends TLS on both sides and logs both directions
with file data reduced to its length. They were recorded in CI run 47779738467, as artifacts
`transfers-nmdc-asyncio` and `interop-eiskaltdcpp-nmdc-asyncio` under `relayed/p8/`. The clients
were EiskaltDC++ 2.6.4 ([CAP-eiskaltdcpp-2.6.2]'s driver), AirDC++ web 2.14.0 and ncdc 1.23.1, all
on loopback through the sublevels hub over plain NMDC.

- **TLS (§2.4).** Every connection used TLS 1.3 with `TLS_AES_256_GCM_SHA384`. Each accepting side
  presented a self-signed certificate. The relay didn't ask for client certificates, so whether a
  connecting side presents one is not shown here (§2.4's AirDC++ requirement stays [OBS-AIR]).
- **`$Lock` (§3.3).** The `Ref=` part is sent only by the connecting side, and its form differs:
  - EiskaltDC++ and AirDC++: `$Lock EXTENDEDPROTOCOLABCABCABCABCABCABC Pk=DCPLUSPLUS<version>Ref=<hub
    ip>:<port>|`, with **no separator** between the version and `Ref=`;
  - ncdc: `$Lock EXTENDEDPROTOCOL/wut? Pk=ncdc-1.23.1,Ref=<hub ip>:<port>|`, with a comma;
  - the accepting side's `$Lock` has no `Ref=`.

  So a reader of `Pk=` takes everything up to `Ref=`, or up to a comma. A P8 sender writes
  `Pk=sublevels<version>` followed by `Ref=` only when connecting.
- **`$Supports` (§3.4).** The features sent:
  - EiskaltDC++ 2.6.4: `MiniSlots XmlBZList ADCGet TTHL TTHF`, with a **trailing space** before `|`;
  - AirDC++ 2.14.0: `MiniSlots XmlBZList ADCGet TTHL TTHF ZLIG`, also with a trailing space;
  - ncdc 1.23.1: `MiniSlots XmlBZList ADCGet TTHL TTHF`, without the trailing space.

  So a reader must ignore empty tokens.
- **Order (§3.2).** It matches §3.2: the connecting side sends `$MyNick` and `$Lock`, the accepting
  side answers with its own, then each side sends `$Supports`, `$Direction` and `$Key`. In these
  runs the downloader's three came first, about 40 ms after the locks.
- **`$Direction` (§3.5).**
  - An uploader with nothing to fetch sent `Upload <n>`. ncdc's `<n>` was `0`, and the DC++ family
    sent a random number.
  - The downloader sent `Download <n>` with a random number.
- **Requests (§4).** Every request was `$ADCGET file TTH/<root> <start> <bytes>` or `tthl … 0 -1`.
  No legacy `$Get` was sent, and no `ZL1` appeared, even between two peers that both list `ZLIG`
  (not captured yet).
  - **EiskaltDC++ as the downloader:** `tthl` first, then segments of 64 KiB, 64 KiB, 128 KiB,
    256 KiB and 384 KiB, each about twice the last and capped by what remained, back to back.
  - **AirDC++ as the downloader:** `tthl` first, then the whole 1 MiB file in one request.
  - **ncdc as the downloader:** no `tthl` in these runs (the tree came from an earlier connection),
    then 256 KiB, 256 KiB and 512 KiB, about 0.5 s apart.
- **`tthl` (P12 §3).** For a 1 MiB file, every uploader answered with **384 bytes**, which is 16
  hashes. That is a 64 KiB block size, P12's minimum.
- **Ending.** The downloader closed the connection when it had nothing more to fetch, and the uploader
  closed in turn. No `$MaxedOut` or `$Error` happened in these runs.

### Captured through the DC proxy and the ask-cert relay (D20 F1, 2026-12-07)

These come from CI run 47780111271 (#162's `dc-proxy` job, artifact `dc-proxy`) and run 47785538493
(#167's relay with `ask_cert`, artifacts `relayed-askcert/p8`).

- **Client certificates (§2.4).** When the accepting side asked for a client certificate, every
  connecting client presented one: ncdc 1.23.1, AirDC++ 2.14.0 and EiskaltDC++ 2.6.4, in 15
  connections and every one. The certificates were self-signed; the relay couldn't verify them and
  refused them, by design. When not asked (the proxy, run 47780111271), none was sent.
  - A P8 accepting side doesn't need to ask, because NMDC has no keyprints to check them against
    (§2.5). A P8 connecting side presents its own when asked (§2.4).
- **`tthl` (P12 §3).** Every client used 64 KiB blocks: 49 hashes for a 3,158,073-byte file, and 16
  for 1 MiB.
- **`$MyINFO` flags (P2 §5, §2.6).**
  - ncdc: 0x11;
  - EiskaltDC++ active: 0x11, and passive: **0x31**, which is 0x20 (NAT traversal) set by a passive
    client;
  - AirDC++: 0x53, which is 0x40 and 0x02 alongside 0x10 | 0x01.
- **`$Direction` when uploading to the proxy:** ncdc sends `Upload 0`; AirDC++ and EiskaltDC++ send a
  random number.
- **Timing:** ncdc's `$Supports`, `$Direction` and `$Key` came 40–80 ms after its `$Lock`, in separate
  TCP segments. A reader must not expect them in one segment.
- **All proxy downloads succeeded:** active and passive sources, over TLS 1.3, `tthl` then file
  ranges, every block TTH-checked and matched by SHA-256.

### Captured by the proxy's probes (#169, CI run 47796542718)

- **`ZL1` (§4.5).**
  - AirDC++ 2.14.0, which lists `ZLIG`, answered `$ADCGET list / 0 -1 ZL1` with `$ADCSND list / 0
    <n> ZL1` and a compressed body. It answered a `file` range asked with `ZL1` the same way,
    compressed.
  - ncdc 1.23.1 and EiskaltDC++ (its interop driver turns compression off) don't list `ZLIG`. The
    proxy didn't ask them for `ZL1`, and they answered uncompressed.
  - So a P8 downloader asks `ZL1` only of peers listing `ZLIG`, and must accept `ZL1` on any
    `$ADCSND` it asked it for.
- **Active search (P5 §6.3, #165).** The proxy's active `$Search` for a TTH found every source,
  passive ones included (ncdc and EiskaltDC++ in passive mode).
- **`$MaxedOut`:** not captured yet. The probe's attempt to set AirDC++ to 0 upload slots didn't
  take.

### Captured by the proxy's probes (#171, CI run 47799578755)

- **ncdc with one slot didn't refuse a second downloader.**
  - Setup: ncdcA (1.23.1) was given `/set slots 1`. Two proxies, `proxied2` and `proxied3`, then
    downloaded its 3 MiB file. `proxied2` read at 256 KiB/s, and `proxied3` connected about 3 s
    after it.
  - Both were served. Each asked `tthl`, then the ranges `0 1048576` and `1048576 2109497`, and got
    `$ADCSND` for every request. `proxied3`'s first range was answered while `proxied2`'s first range
    was still arriving (it took 3.8 s). No `$MaxedOut` was sent.
  - Why isn't established. The likely cause: on loopback, a 1 MiB range fits in the socket buffers,
    so ncdc finished writing it, and freed its slot, almost at once. The slow reader never held the
    slot. A probe must keep the uploader writing (see To capture, Slots).
- **ncdc refuses `minislots 0`:** ``Error setting `minislots': Invalid value.`` So ncdc always keeps at
  least one mini-slot, and a probe can't turn mini-slots off. It must ask for more than
  `minislot_size` instead.
- **AirDC++'s slot setting is `upload_slots`.**
  - `POST /settings/get {"keys": ["upload_slots"]}` answered `{"upload_slots": 2}`.
  - `slots` and `upload_slots_count` got HTTP 422. `/settings/definitions` got HTTP 405 for `GET`
    and HTTP 422 for `POST {}`.
  - So the key is right. #169's attempt to set it to 0 was refused for another reason: 0 may be out
    of range, or the set call may be wrong. Not established.

### Captured by the proxy's probes (#176, CI run 47804568921)

**Setup.** The probe holds the slot.
- The first proxy (`hold11`) read through a 16 KiB receive buffer. It asked for a 32 MiB file whole
  (`$ADCGET file TTH/… 0 -1`) and read it at about 256 KiB/s.
- 4 s in, while it was still reading, `hold12` asked for `0 1048576` of the same file, and then
  `hold13` did.

**ncdc 1.23.1, with `slots 1`:**
- The first had read 868,352 of 33,558,753 bytes at 4 s.
- `hold12` and `hold13` were each answered `$MaxedOut|`, with no position, 82 ms after their
  `$ADCGET`.
- So ncdc does refuse once its one slot is really held. This bears out #171's likely cause: the
  slot had been freed because the range fit in the socket buffers.

**AirDC++ 2.14.0, with `upload_slots` set to 1** (`POST /settings/set {"upload_slots": 1}` was
accepted):
- The first had read 999,424 bytes at 4 s.
- `hold12` was served: `$ADCSND file … 0 1048576`.
- `hold13` was answered `$MaxedOut 1|` 40 ms after its `$ADCGET`.
- Why AirDC++ served the second request with one slot held isn't established. The likely cause is
  an automatic extra slot, which DC++-derived clients open when upload speed is low. Not verified.
- The position counts peers waiting, not peers being served: `hold13` was the only one waiting,
  and got 1.

**Not shown:** who closed first after a `$MaxedOut`. The probe closes its own side as soon as it
reads one.

**What P8 takes from this (§4.6, §5.5):**
- A downloader meets both forms: `$MaxedOut|` (ncdc, EiskaltDC++) and `$MaxedOut <n>|` (AirDC++).
- A P8 uploader's position (§5.5) counts the waiting list as AirDC++ does: 1 for the first peer
  waiting, and peers being served are not counted.

## To capture

**How to capture.** Client connections need their own captures. Two ways work as a black box:

- **Before P8 exists:** a logging relay between two clients.
  - Clients accept untrusted certificates from peers (§2.4), so a relay that ends TLS on both sides
    with its own self-signed certificate sees the plaintext. This is the missing authentication of
    §2.5, put to use.
  - Or turn TLS off in both clients and record the loopback traffic: ncdc `tls_policy disabled`;
    EiskaltDC++ with TLS off and TLS not required.
- **Once P8 exists:** the P8 peer's own capture (§9.1), against each client in both roles.

Run against ncdc (1.23.1 in CI; 1.25 is current), AirDC++ web 2.14.0, EiskaltDC++ 2.6.2 through
eiskaltdcpp-interop, and DC++ if a Windows runner becomes available.

**Handshake (§3):**
- Each client's bytes as the connecting side and as the accepting side:
  - the order and batching of messages;
  - the lock and `Pk=`, including `Ref=` and its form (`host:port`, or `dchub://…`);
  - the `$Supports` list;
  - the `$Direction` numbers.
- ncdc's lock and `Pk=`; whether it sends `$Supports` only to an `EXTENDEDPROTOCOL` lock; whether
  it checks `$Key`.
- Whether any client minds a `Pk=` with a space in it, to decide whether P1 §4's form can be used
  here too.
- Each client's response to an unexpected `$MyNick`, and to a nick that isn't online.
- The tie-break, with both sides queueing a file from each other.
- What each client does with a bare `|`, to confirm the rule in §1.

**TLS (§2.4):**
- The TLS version and cipher negotiated between each pair.
- That AirDC++'s accepting side refuses a connecting side with no certificate (§2.4), and whether
  ncdc's asks for one.
- Whether any client sends SNI or ALPN. ncdc added ALPN in 1.22.
- What each client does with `S` when the listener speaks plain, and the reverse.
- EiskaltDC++'s default against a plain peer: the `$Error Secure connection required!` text, and
  when in the handshake it comes.
- What ncdc's single port does with each first byte.

**Transfers (§4):**
- The `$ADCGET` forms from each downloader:
  - TTH requests, and how their sizes change over a large download;
  - `tthl` requests, and above which file size;
  - `files.xml.bz2` requests;
  - AirDC++'s partial-list requests to NMDC users, with a directory name containing spaces, to settle
    the escaping (§4.2);
  - `RE1` and `TL1`.
- `ZL1` from EiskaltDC++ with compression on (the driver turns it off): what it requests, and what
  it answers.
- Whether ncdc honours or ignores `ZL1`.
- `$ADCSND` answers to `-1` from each uploader.
- `$MaxedOut`: captured from ncdc and AirDC++ (#176). Still to capture: EiskaltDC++'s, and each
  downloader's retry interval after it.
- `$Error` texts from each uploader, and each downloader's reaction to File Not Available and to
  other text.
- A three-source download of a large file (256 MiB or more), with the P8 peer as one source:
  - the segment sizes;
  - overlap requests;
  - slow-source dropping (EiskaltDC++ drops below 1 KiB/s).
- What each client does when a second download connection arrives from the same peer.

**Slots (§5):**
- With every slot busy, which requests each client still serves (lists, `tthl`, small files), and
  at what size limit (64 KiB or 65,792 bytes).
- ncdc's default `slots`, `minislots` and `minislot_size` (the manual doesn't state them), and its
  `max_ul_per_user`. Its lowest accepted `minislots` (0 is refused, #171).
- **The held-slot probe** is #176 (captured above). Still open:
  - why AirDC++ served a second downloader with `upload_slots` 1 held, and which setting turns that
    off;
  - whether a fourth request gets a higher AirDC++ position than the third;
  - the same probe against EiskaltDC++, through its driver's slot setting.

**File lists (§6):**
- Each client's `files.xml.bz2`:
  - the header and line ends;
  - `Generator`, `CID` and extra attributes (`Date`, `BaseDate`);
  - whether it is single-stream bzip2.
- Each client's answer to `files.xml`, `MyList.DcLst` and `MyList.bz2`.
- Each client's partial list for `/` and for a nested directory, with and without `RE1`.

**Search (§7):**
- The UDP `$SR` from each client:
  - the TTH field for files and directories (the 39 `A`s);
  - whether the port is written when it is 411;
  - one result per datagram;
  - the trailing `|`.
- How many results each client sends to active and to passive searches.
- Whether ncdc's matching includes directory names.

**Connections (§2, §8):**
- How long each client keeps an idle connection: 180 s is observed for EiskaltDC++ and AirDC++;
  ncdc's is unknown.
- Each client's connect timeout, and its retry intervals after failures.
- Whether EiskaltDC++ and AirDC++ send `N`/`R` `$ConnectToMe` between two passive users through the
  hub, and what P5's parser does with them (§2.6, §10).
- The DC proxy's source-address check (§2.2) against users on CGNAT and dual-stack connections.
