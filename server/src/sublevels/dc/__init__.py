"""Client-to-client Direct Connect (D20, docs/FILES.md): the hub's downloader side of P8, the Tiger
Tree Hash files are named by (P12, tth.py), and the DC proxy (P5 §6).

- tth.py: Tiger, TTH and tthl levels through librhash (P12).
- wire.py: P8's framing, ``$ADCSND`` and ADC escaping, ``$Direction``; zlib (``ZL1``) data.
- tls.py: TLS between peers, and the hub's self-signed P8 certificate.
- peer.py: connecting, the handshake, requests and refusals, and the inbound listener (plain and
  TLS on one port, matched by ``$MyNick``).
- download.py: one file by TTH from up to four sources, every block checked against the tree.
- filelist.py: reading ``files.xml.bz2`` and partial lists as a stream, with P8 §6.3's limits.
"""
