# P7. Transport: TLS, and compression

Sources: [NMDC] §4.4.38, §4.5.16, §4.5.17, §4.6.19; [ADC-EXT] §3.16 (KEYP); [OBS-VH]; [OBS-EI];
the D-items in docs/ROADMAP.md (D1, M2's deployment); [CAP-ncdc-1.23.1], [CAP-airdcpp-2.14.0], [CAP-eiskaltdcpp-2.6.2].

## 1. Hub TLS (`nmdcs://`)

- A client asked to connect to `nmdcs://host:port` opens TCP and starts a TLS handshake at once.
  When it completes, the NMDC session (P1, P2) runs inside TLS, and the hub sends `$Lock` first as
  usual.
- [NMDC] does not specify hub TLS. The behaviour above is what `nmdcs://` means to the clients that
  support it; the details are To capture.
- **Listeners.** The hub listens for plain NMDC on 411 and for TLS on a second port, 4111 by
  default. Both are hub settings.
- **TLS on the plain port.** The hub MAY also accept TLS on the plain port, by telling a TLS
  handshake from plain NMDC by the client's first byte (0x16 is a TLS record). NMDC hubs speak
  first, so a plain client sends nothing until it sees `$Lock`. The hub therefore waits for the
  client's first byte for a short time, 300 ms by default, before sending `$Lock` in clear. This
  adds that wait to every plain login, so it is off by default.
- **Versions.** TLS 1.2 and 1.3. Older versions are refused, though some old clients only have
  them.
- **Certificate.** The hub presents a publicly trusted certificate for its host name (for
  `hub.sublevels.net`, from the arisrvx host). It reloads the certificate when the file changes,
  without a restart and without dropping connections.
- **Keyprints.** [ADC-EXT] §3.16 (KEYP) adds `?kp=SHA256/<base32 of the certificate's SHA-256>` to
  hub addresses, so clients can pin a certificate that no authority signs. The hub publishes its
  keyprint (in its hub-list entry and on its web page) beside the plain address, so clients that
  read `kp` in `nmdcs://` addresses can pin it.
- **Requiring TLS.** With `tls_required` on, a plain connection gets one bot line giving the
  `nmdcs://` address, then `$ForceMove nmdcs://host:port|` and close. Whether clients follow a
  `$ForceMove` to `nmdcs://` is To capture. Passwords are refused over plain connections by default
  (P2 §4).

## 2. Client-to-client TLS

- A client that listed `TLS` in `$Supports` may send `$ConnectToMe` with an `S` after the port,
  meaning its listener speaks TLS [NMDC] §4.6.19. The hub keeps the suffix (P5 §1).
- The `$MyINFO` flag bit 0x10 says the user supports TLS between clients (P2 §5). 0x20 is NAT
  traversal in current clients, not TLS (P8 §2.6). The hub only reads them.
- The hub's own `$Supports` lists `TLS` once it has checked that clients do not need the hub to do
  anything else for client TLS.

## 3. Compression: `ZPipe0`

- **The form.** To a client that listed `ZPipe0`, the hub may send `$ZOn|` and then, at once, one
  complete zlib stream whose content is ordinary NMDC messages. When the stream ends, the connection
  is back to plain messages, with no further marker. [NMDC] §4.5.17 writes this as `$ZOn blob|`,
  which leaves the `|`'s place open. The captures settle it: both clients tested take `$ZOn|`
  followed by the stream, and neither takes `$ZOn <stream>|` (AirDC++ never completes its login,
  and EiskaltDC++ logs in but sees no users) [CAP-airdcpp-2.14.0] [CAP-eiskaltdcpp-2.6.2].
- **Where the hub uses it.** For the login user list (P2 §6) when it is at least a configured size
  (4 KiB by default). The hub then lists `ZPipe0` in its own `$Supports` (P2 §2). It never sends
  `$ZOn` to a client that did not list `ZPipe0`.
- **`$Z` (`ZLine`).** An older form with its own escaping [NMDC] §4.5.16. The hub does not support
  it.

## 4. TLS hints in the lock

- [OBS-VH]: Verlihub with a TLS port writes `TLS_` or `TLSONLY_` into its lock after
  `EXTENDEDPROTOCOL_NMDC_` (P1 §4).
- [OBS-EI]: EiskaltDC++ only checks that the lock starts with `EXTENDEDPROTOCOL`; it does not act on
  such a hint.
- The hub adds no hint. If M1's captures show a target client switching to TLS because of one, the
  hub adds the same hint.

## Captured in M1

Black-box captures from M1's interop and transfer runs (2026-11-16): ncdc 1.23.1 (Ubuntu package)
and the AirDC++ web client 2.14.0 (portable build), against the sublevels hub.

- **`nmdcs://`.** ncdc starts TLS with the first byte on the NMDCS port, and took a self-signed
  certificate on first use without being asked [CAP-ncdc-1.23.1].
- **Keyprints.** Both clients accept `?kp=SHA256/<base32>` in an `nmdcs://` address and log in
  [CAP-ncdc-1.23.1] [CAP-airdcpp-2.14.0]. The hub computes its keyprint as [ADC-EXT] KEYP defines it: `SHA256/`, then the
  unpadded base32 SHA-256 of the certificate's DER. It recomputes it whenever the certificate is
  reloaded.
  - With a wrong keyprint, AirDC++ ends the TLS handshake. The hub never sees a login. AirDC++
    reports the session as `disconnected`, not the `keyprint_mismatch` state its API documents
    [CAP-airdcpp-2.14.0].
- **`$ForceMove` to `nmdcs://`.** AirDC++ follows `$ForceMove nmdcs://host:port/?kp=…|` from a
  TLS-only hub (§1, `tls_required`) and ends up on NMDCS [CAP-airdcpp-2.14.0]. In one run it reconnected by
  itself. In an earlier one it showed a `redirect` state with the address until its API followed it.
- **Client TLS.** Client-to-client connections with the `S` suffix ran over TLS [CAP-ncdc-1.23.1] [CAP-airdcpp-2.14.0].

## To capture

- How DC++ and EiskaltDC++ treat `nmdcs://`: TLS versions, SNI, certificate checking, and `kp`.
- Whether ncdc, DC++ and EiskaltDC++ follow a `$ForceMove` to an `nmdcs://` address.
- Whether any target client uses a TLS hint in the lock.
- Whether ncdc and DC++ list `ZPipe0`, and if so, that they take the same form.
