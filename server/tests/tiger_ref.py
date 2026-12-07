"""An independent Tiger and Tiger Tree Hash, for the test suite only (spec/nmdc/P12-tth.md §4).

Written from the public documents alone: Anderson and Biham, "Tiger: A Fast New Hash Function"
(FSE 1996), whose S-boxes are generated here by the paper's own procedure, and THEX (Chapweske and
Mohr, 2003) for the tree. It is slow (pure Python) and stays out of the hot path: the hub hashes
with librhash (sublevels.dc.tth), and the tests check one against the other and both against the
published vectors.
"""

from __future__ import annotations

import struct

M = (1 << 64) - 1
_GEN_TEXT = b"Tiger - A Fast New Hash Function, by Ross Anderson and Eli Biham"
_T: list[int] | None = None  # the four S-boxes, 4 x 256 words


def _round(a, b, c, x, mul, t):
    c ^= x
    a = (a - (t[c & 0xFF] ^ t[256 + ((c >> 16) & 0xFF)] ^ t[512 + ((c >> 32) & 0xFF)]
              ^ t[768 + ((c >> 48) & 0xFF)])) & M
    b = (b + (t[768 + ((c >> 8) & 0xFF)] ^ t[512 + ((c >> 24) & 0xFF)] ^ t[256 + ((c >> 40) & 0xFF)]
              ^ t[(c >> 56) & 0xFF])) & M
    b = (b * mul) & M
    return a, b, c


def _pass(a, b, c, x, mul, t):
    a, b, c = _round(a, b, c, x[0], mul, t)
    b, c, a = _round(b, c, a, x[1], mul, t)
    c, a, b = _round(c, a, b, x[2], mul, t)
    a, b, c = _round(a, b, c, x[3], mul, t)
    b, c, a = _round(b, c, a, x[4], mul, t)
    c, a, b = _round(c, a, b, x[5], mul, t)
    a, b, c = _round(a, b, c, x[6], mul, t)
    b, c, a = _round(b, c, a, x[7], mul, t)
    return a, b, c


def _key_schedule(x):
    x[0] = (x[0] - (x[7] ^ 0xA5A5A5A5A5A5A5A5)) & M
    x[1] ^= x[0]
    x[2] = (x[2] + x[1]) & M
    x[3] = (x[3] - (x[2] ^ ((~x[1] << 19) & M))) & M
    x[4] ^= x[3]
    x[5] = (x[5] + x[4]) & M
    x[6] = (x[6] - (x[5] ^ ((~x[4] & M) >> 23))) & M
    x[7] ^= x[6]
    x[0] = (x[0] + x[7]) & M
    x[1] = (x[1] - (x[0] ^ ((~x[7] << 19) & M))) & M
    x[2] ^= x[1]
    x[3] = (x[3] + x[2]) & M
    x[4] = (x[4] - (x[3] ^ ((~x[2] & M) >> 23))) & M
    x[5] ^= x[4]
    x[6] = (x[6] + x[5]) & M
    x[7] = (x[7] - (x[6] ^ 0x0123456789ABCDEF)) & M


def _compress(state, block_words, t):
    a, b, c = state
    aa, bb, cc = a, b, c
    x = list(block_words)
    a, b, c = _pass(a, b, c, x, 5, t)
    _key_schedule(x)
    c, a, b = _pass(c, a, b, x, 7, t)
    _key_schedule(x)
    b, c, a = _pass(b, c, a, x, 9, t)
    return [a ^ aa, (b - bb) & M, (c + cc) & M]


def _sboxes() -> list[int]:
    """The paper's generation of the S-boxes: each starts as bytes i, then five passes of swaps
    driven by compressing the fixed text with the boxes as they stand."""
    global _T
    if _T is not None:
        return _T
    t = [int.from_bytes(bytes([i & 0xFF] * 8), "little") for i in range(1024)]
    tb = [bytearray(v.to_bytes(8, "little")) for v in t]
    words = struct.unpack("<8Q", _GEN_TEXT.ljust(64, b"\0")[:64])
    state = [0x0123456789ABCDEF, 0xFEDCBA9876543210, 0xF096A5B4C3B2E187]
    abc = 2
    for _ in range(5):
        for i in range(256):
            for sb in range(0, 1024, 256):
                abc += 1
                if abc == 3:
                    abc = 0
                    cur = [int.from_bytes(bytes(b), "little") for b in tb]
                    state = _compress(state, words, cur)
                sbytes = state[abc].to_bytes(8, "little")
                for col in range(8):
                    j = sb + sbytes[col]
                    tb[sb + i][col], tb[j][col] = tb[j][col], tb[sb + i][col]
    _T = [int.from_bytes(bytes(b), "little") for b in tb]
    return _T


def tiger(data: bytes) -> bytes:
    """Tiger/192 with the original padding (0x01, not Tiger2's 0x80), digest little-endian."""
    t = _sboxes()
    msg = data + b"\x01"
    msg += b"\0" * ((56 - len(msg)) % 64) + struct.pack("<Q", (len(data) * 8) & M)
    state = [0x0123456789ABCDEF, 0xFEDCBA9876543210, 0xF096A5B4C3B2E187]
    for off in range(0, len(msg), 64):
        state = _compress(state, struct.unpack("<8Q", msg[off:off + 64]), t)
    return b"".join(w.to_bytes(8, "little") for w in state)


def tth_levels(data: bytes) -> list[list[bytes]]:
    """THEX over 1024-byte leaves: every level, leaves first, the root's last."""
    blocks = [data[i:i + 1024] for i in range(0, len(data), 1024)] or [b""]
    level = [tiger(b"\0" + b) for b in blocks]
    levels = [level]
    while len(level) > 1:
        nxt = [tiger(b"\x01" + level[i] + level[i + 1]) for i in range(0, len(level) - 1, 2)]
        if len(level) % 2:
            nxt.append(level[-1])  # an unpaired node is promoted unchanged
        level = nxt
        levels.append(level)
    return levels


def tth(data: bytes) -> bytes:
    return tth_levels(data)[-1][0]
