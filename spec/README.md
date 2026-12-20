# sublevels protocol spec

This is what implementers work from (see [CLEANROOM.md](../CLEANROOM.md)). It describes behaviour
on the wire and what a sublevels hub does. It contains no code, identifiers or structure from
any Direct Connect implementation.

## Conventions

- **MUST**, **SHOULD** and **MAY** are used as in RFC 2119.
- Wire examples are literal bytes in the hub's code page, except that `<0x05>` stands for the byte
  0x05 and `…` for elided data. Every NMDC message ends with `|`.
- **Hub**, below, means the sublevels hub. Where other hubs behave differently, the text says so.
- **To capture** marks behaviour that the sources leave open or get wrong. Each one is settled by a
  black-box packet capture against real clients during M1's interop runs (ncdc, AirDC++ web,
  EiskaltDC++, DC++). The result is written into the item, which then names the capture as a
  source.

## Sources

Every file lists the sources it was written from, by these tags.

| Tag | Source |
|---|---|
| [NMDC] | Fredrik Ullner, *NMDC Protocol*, version 1.3 (March 2013), New BSD License. https://nmdc.sourceforge.io/NMDC.html, read 2026-11-15 |
| [ADC-EXT] | *ADC Extensions*. https://adc.sourceforge.io/ADC-EXT.html, read 2026-11-15 |
| [D-n] | Decision n in [docs/ROADMAP.md](../docs/ROADMAP.md) |
| [ADC] | *ADC Protocol*, version 1.0.4. https://adc.sourceforge.io/ADC.html (for `$ADCGET`/`$ADCSND`, file lists and their schema) |
| [TIGER] | Anderson and Biham, "Tiger: A Fast New Hash Function", FSE 1996, with its reference test vectors |
| [THEX] | Chapweske and Mohr, "Tree Hash EXchange format (THEX)", draft, 2003 |
| [RFC4648] | RFC 4648, base16, base32 and base64 encodings (§6, base32) |
| [NCDC-DOC] | ncdc's public manual, FAQ and changelog, version 1.25 |
| [OBS-AIR] | Behaviour of the AirDC++ core (upstream source), observed by the spec writer and stated as behaviour only |
| [OBS-VH] | Behaviour of the Verlihub hub (upstream source), observed by the spec writer and stated here as behaviour only |
| [OBS-EI] | Behaviour of the EiskaltDC++ client (upstream source), observed the same way (including how it loads XML hub lists) |
| [CAP-ncdc-1.23.1] | Black-box captures of ncdc 1.23.1 (Ubuntu package) against the hub, from M1's interop and transfer runs, 2026-11-16 (cy-pca/sublevels#8, #10) |
| [CAP-airdcpp-2.14.0] | Black-box captures of the AirDC++ web client 2.14.0 (portable build, driven through its documented HTTP API), from the same runs and from #38 and #42 |
| [CAP-eiskaltdcpp-2.6.2] | Black-box runs of EiskaltDC++ 2.6.2 through its JSON-lines interop driver (`eiskaltdcpp-interop`, transfix/eiskaltdcpp-py#17), against the hub: cy-pca/sublevels#33, #38 |
| [CAP-verlihub-paladin] | A guest login to paladin.sublevels.net (Verlihub 1.7.0.0, Joe's fork), captured as raw bytes 2026-11-30: its MOTD's framing and bytes, its `&` in hub text, and its `$HubName <name> - <topic>` after login |
| [CAP-…] | Further captures, named by client and version |
| [OBS-TEHOME] | te-home.net's public XML hub list (`?do=hublist&get=hublist.xml`), read 2026-11-30: its columns, including Secure, Network, Logo and Icon, and its entries for wintermute and paladin |
| [OBS-VHPY] | The spec writer's reading of Joe's Verlihub fork with Python (transfix/verlihub `verlihub-py-release`, 2026-11-30): its Hub API, dashboard and geo enrichment, stated as behaviour only |
| [OBS-EI-QT] | The spec writer's reading of EiskaltDC++'s Qt 6 client (transfix/eiskaltdcpp master: its forms and view models, 2026-11-28), stated in `client/` as layout and behaviour only |
| [OBS-GODCPP] | go-dcpp v0.26.0 (BSD-3-Clause): `hublist/autoreg` (the port-2501 registration client and server) and `hublist` (the XML list types), read by the spec writer for behaviour only |
| [DCNF] | DCNF/Hublist's list generator (`hublist.py`), read 2026-11-26: the XML layout it writes, its column order, and how it normalises addresses |
| [PWIAM] | hublist.pwiam.com's pages, read 2026-11-26: list URLs, the RegServer on port 2501, the web form and the pinger |

[NMDC] is the base for all of `nmdc/`. It is a community reconstruction and has gaps and some
errors; where this spec departs from it, the item says why.

## NMDC items

| # | File | Status |
|---|------|--------|
| P1 | [nmdc/P1-framing.md](nmdc/P1-framing.md): framing, text, escaping, `$Lock`/`$Key` | Draft (M0) |
| P2 | [nmdc/P2-login.md](nmdc/P2-login.md): login, the user list, `$MyINFO` | Draft (M0) |
| P3 | [nmdc/P3-chat.md](nmdc/P3-chat.md): main chat and private messages | Draft (M0) |
| P4 | [nmdc/P4-search.md](nmdc/P4-search.md): search and results | Draft (M0) |
| P5 | [nmdc/P5-connect.md](nmdc/P5-connect.md): connection signalling; §6 the DC proxy and relay mode (D20) | Draft (M0; §6 F0) |
| P6 | [nmdc/P6-operators.md](nmdc/P6-operators.md): operators: kicks, bans, redirects, hub commands, menus | Draft (M2) |
| P7 | [nmdc/P7-transport.md](nmdc/P7-transport.md): TLS (M0); ZLIB (M2) | Draft (M0, TLS part) |
| P8 | [nmdc/P8-client.md](nmdc/P8-client.md): the client-to-client protocol: handshake, `$ADCGET`/`$ADCSND`, file lists, slots, segments, TLS, UDP `$SR` (docs/FILES.md, D20) | Draft (F0) |
| P9 | [nmdc/P9-hublists-hub.md](nmdc/P9-hublists-hub.md): hub lists, the hub's side: push registration and pingers | Draft (M2) |
| P10 | [nmdc/P10-hublist-server.md](nmdc/P10-hublist-server.md): the hub list's side: registrations, the pinger, the XML list | Draft (M2b) |
| P11 | [nmdc/P11-analytics.md](nmdc/P11-analytics.md): hub analytics for operators: the fork's set, and what sublevels provides | Draft (M2) |
| P12 | [nmdc/P12-tth.md](nmdc/P12-tth.md): Tiger, THEX and the Tiger Tree Hash, from the public papers; implemented with librhash (docs/FILES.md, D20) | Draft (F0) |
| P13 | [nmdc/P13-client-hub.md](nmdc/P13-client-hub.md): the hub protocol as a client: login, `$Key`, passwords, the tag and `H:`, the user list, chat, passive search, redirects, reconnecting, many hubs at once (docs/CLIENT_MULTIHUB.md) | Draft, in review |

## Client items

| # | File | Status |
|---|------|--------|
| C-L | [client/LAYOUT.md](client/LAYOUT.md): the client's layout, after EiskaltDC++'s Qt 6 client, with sublevels' additions | Draft (C0) |
| C-S | [client/STATE.md](client/STATE.md): the state tree every view binds to, and the actions | Draft (C0) |
