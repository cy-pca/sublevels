"""The Tiger Tree Hash Direct Connect names files by (spec/nmdc/P12-tth.md), through librhash.

- :func:`tiger`, :func:`tth`: Tiger/192 and the THEX root over 1024-byte leaves, from librhash
  (RHash's 0BSD library: the cvcpkg recipe ``rhash``, or the system's ``librhash``).
- :class:`Tree`: a file's tree at a block size (a power-of-two multiple of 1024 bytes), streamed:
  the hashes of that level are what a ``tthl`` answer carries (P8), and the root is the file's TTH.
  A node over an aligned block of 2^k x 1024 bytes is that block's own TTH, the last, shorter one
  included (an unpaired node is promoted unchanged), so each block is hashed in C with one call and
  only the levels above it are combined here: ``Tiger(0x01 || left || right)``.
- :func:`block_size_for`: the ``tthl`` block size this side sends (at least 64 KiB, and a tree of at
  most 10 levels over the blocks, P12 §3); :func:`check_leaves`: a received ``tthl`` level against
  a size and root, at any consistent block size.
- :func:`base32`/:func:`from_base32`: the 39-character text form (RFC 4648 §6, no padding).

The test suite checks all of it against an independent pure-Python Tiger and THEX
(tests/tiger_ref.py) and the published vectors.
"""

from __future__ import annotations

import base64
import ctypes
import ctypes.util
import os
import sys
from collections.abc import Iterable

LEAF = 1024
DIGEST = 24
RHASH_TIGER = 0x10
RHASH_TTH = 0x20
MIN_BLOCK = 64 * 1024  # the smallest tthl block this side sends (P12 §3)
MAX_LEVELS = 10  # the tree over the tthl blocks: at most this many levels


class RhashMissing(RuntimeError):
    """librhash couldn't be loaded."""


_lib = None


def _load():
    """librhash: $SUBLEVELS_LIBRHASH, else beside this Python's prefix (cvcpkg's rhash), else the
    system's."""
    global _lib
    if _lib is not None:
        return _lib
    names = [os.environ.get("SUBLEVELS_LIBRHASH", "")]
    for d in (os.path.join(sys.prefix, "lib"), os.path.join(sys.exec_prefix, "lib")):
        names += [os.path.join(d, n) for n in ("librhash.so.1", "librhash.so", "librhash.so.0",
                                               "librhash.dylib", "librhash.1.dylib")]
    names.append(ctypes.util.find_library("rhash") or "")
    errors = []
    for n in names:
        if not n or (os.path.sep in n and not os.path.exists(n)):
            continue
        try:
            lib = ctypes.CDLL(n)
        except OSError as e:
            errors.append(f"{n}: {e}")
            continue
        lib.rhash_library_init.restype = None
        lib.rhash_msg.argtypes = [ctypes.c_uint, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p]
        lib.rhash_msg.restype = ctypes.c_int
        lib.rhash_init.argtypes = [ctypes.c_uint]
        lib.rhash_init.restype = ctypes.c_void_p
        lib.rhash_update.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
        lib.rhash_update.restype = ctypes.c_int
        lib.rhash_final.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        lib.rhash_final.restype = ctypes.c_int
        lib.rhash_free.argtypes = [ctypes.c_void_p]
        lib.rhash_free.restype = None
        lib.rhash_library_init()
        _lib = lib
        return lib
    raise RhashMissing("librhash not found (install cvcpkg's rhash, or set SUBLEVELS_LIBRHASH)"
                       + (f": {'; '.join(errors)}" if errors else ""))


def _msg(hash_id: int, data: bytes) -> bytes:
    out = ctypes.create_string_buffer(DIGEST)
    if _load().rhash_msg(hash_id, data, len(data), out) < 0:
        raise RuntimeError("rhash_msg failed")
    return out.raw


def tiger(data: bytes) -> bytes:
    """Tiger/192 (the original padding), 24 bytes."""
    return _msg(RHASH_TIGER, bytes(data))


def tth(data: bytes) -> bytes:
    """The Tiger Tree Hash (THEX root) of DATA, 24 bytes."""
    return _msg(RHASH_TTH, bytes(data))


def combine(level: list[bytes]) -> bytes:
    """The root over one level of the tree: pairs hashed with 0x01, an unpaired node promoted."""
    if not level:
        raise ValueError("an empty level")
    while len(level) > 1:
        nxt = [tiger(b"\x01" + level[i] + level[i + 1]) for i in range(0, len(level) - 1, 2)]
        if len(level) % 2:
            nxt.append(level[-1])
        level = nxt
    return level[0]


def base32(digest: bytes) -> str:
    return base64.b32encode(digest).decode("ascii").rstrip("=")


def from_base32(text: str) -> bytes:
    """A 39-character TTH back to its 24 bytes (ValueError when it isn't one)."""
    t = text.strip().upper()
    if len(t) != 39:
        raise ValueError(f"a TTH is 39 base32 characters, not {len(t)}")
    raw = base64.b32decode(t + "=")
    if len(raw) != DIGEST:
        raise ValueError("not a TTH")
    return raw


def block_size_for(size: int) -> int:
    """The tthl block size this side sends for a file of SIZE bytes (P12 §3): at least 64 KiB, and
    large enough that the tree over the blocks has at most 10 levels (512 blocks)."""
    b = MIN_BLOCK
    while (size + b - 1) // b > 1 << (MAX_LEVELS - 1):
        b *= 2
    return b


def _blocks(size: int, block: int) -> int:
    return max(1, (size + block - 1) // block)


class Tree:
    """A file's tree, streamed in: :meth:`update` with the file's bytes in order, then :meth:`done`.
    ``leaves`` is the level at ``block`` bytes (a tthl answer), ``root`` the file's TTH."""

    def __init__(self, block: int = LEAF):
        if block < LEAF or block & (block - 1):
            raise ValueError("a block is a power-of-two multiple of 1024 bytes")
        self.block = block
        self.leaves: list[bytes] = []
        self.size = 0
        self.root: bytes | None = None
        self._ctx = None
        self._in_block = 0

    def update(self, data: bytes) -> None:
        lib = _load()
        mv = memoryview(bytes(data))
        while mv:
            if self._ctx is None:
                self._ctx = lib.rhash_init(RHASH_TTH)
                if not self._ctx:
                    raise RuntimeError("rhash_init failed")
            take = min(len(mv), self.block - self._in_block)
            chunk = bytes(mv[:take])
            lib.rhash_update(self._ctx, chunk, take)
            self._in_block += take
            self.size += take
            mv = mv[take:]
            if self._in_block == self.block:
                self._close_block()

    def _close_block(self) -> None:
        lib = _load()
        out = ctypes.create_string_buffer(DIGEST)
        lib.rhash_final(self._ctx, out)
        lib.rhash_free(self._ctx)
        self._ctx, self._in_block = None, 0
        self.leaves.append(out.raw)

    def done(self) -> bytes:
        """Finish: the last, shorter block (or, for an empty file, the one empty leaf)."""
        if self._ctx is not None:
            self._close_block()
        if not self.leaves:
            self.leaves.append(tth(b""))
        self.root = combine(self.leaves)
        return self.root


def hash_file(path: str, block: int | None = None, chunk: int = 1 << 20) -> Tree:
    """A file's tree, streamed from disk (never read whole), at BLOCK (default: block_size_for)."""
    size = os.path.getsize(path)
    t = Tree(block or block_size_for(size))
    with open(path, "rb") as f:
        while buf := f.read(chunk):
            t.update(buf)
    t.done()
    return t


def check_leaves(leaves: Iterable[bytes] | bytes, size: int, root: bytes) -> int:
    """A received tthl level (the hashes, or their concatenated bytes) for a file of SIZE bytes:
    its block size, derived from the size and the count (any power-of-two multiple of 1024 that
    fits, P12 §3), when it combines to ROOT. Raises ValueError otherwise."""
    if isinstance(leaves, (bytes, bytearray, memoryview)):
        raw = bytes(leaves)
        if len(raw) % DIGEST:
            raise ValueError("a tthl answer is whole 24-byte hashes")
        leaves = [raw[i:i + DIGEST] for i in range(0, len(raw), DIGEST)]
    leaves = list(leaves)
    if not leaves:
        raise ValueError("no hashes")
    block = LEAF
    while _blocks(size, block) > len(leaves):
        block *= 2
    if _blocks(size, block) != len(leaves):
        raise ValueError(f"{len(leaves)} hashes fit no block size for {size} bytes")
    if combine(leaves) != root:
        raise ValueError("the hashes don't combine to the file's TTH")
    return block


def check_block(data: bytes, leaf: bytes) -> bool:
    """Whether DATA (one tthl block, the last one possibly shorter) hashes to LEAF."""
    return tth(data) == leaf
