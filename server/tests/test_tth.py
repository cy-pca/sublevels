"""The Tiger Tree Hash (spec/nmdc/P12-tth.md): sublevels.dc.tth (librhash) against the published
vectors and an independent pure-Python Tiger and THEX (tiger_ref.py), at the leaf level and at the
tthl block sizes."""

import os
import random

import pytest

import tiger_ref as ref
from sublevels.dc import tth as T

try:
    T._load()
except T.RhashMissing as e:  # pragma: no cover - CI and the package have librhash
    if os.environ.get("SUBLEVELS_REQUIRE_RHASH"):
        raise
    pytest.skip(f"librhash: {e}", allow_module_level=True)

KIB = 1024


@pytest.mark.parametrize("msg, want", [
    (b"", "3293AC630C13F0245F92BBB1766E16167A4E58492DDE73F3"),  # [TIGER]'s vectors (P12 §1)
    (b"abc", "2AAB1484E8C158F2BFB8C5FF41B57A525129131C957B5F93"),
    (b"Tiger", "DD00230799F5009FEC6DEBC838BB6A27DF2B9D6F110C7937"),
])
def test_tiger_vectors_from_librhash_and_the_reference(msg, want):
    assert T.tiger(msg).hex().upper() == want
    assert ref.tiger(msg).hex().upper() == want


@pytest.mark.parametrize("data, want", [
    (b"", "LWPNACQDBZRYXW3VHJVCJ64QBZNGHOHHHZWCLNQ"),  # P12 §2
    (b"\0", "VK54ZIEEVTWNAUI5D5RDFIL37LX2IQNSTAXFKSA"),
    # one full leaf, and one plus a byte: recorded here from both implementations, as P12 §2 says
    (bytes(1024), "CMKDYROZKSC6VTM4I7LSMMHPAE4UG3FXPXZGGKY"),
    (bytes(1025), "X5L7BVJUPJZELRNCGIBQ7M32NKBEKCWQLWXSD2Q"),
])
def test_tth_vectors(data, want):
    assert T.base32(T.tth(data)) == want
    assert T.base32(ref.tth(data)) == want
    t = T.Tree()
    t.update(data)
    assert T.base32(t.done()) == want


@pytest.mark.parametrize("size", [0, 1, 1023, 1024, 1025, 2048, 3 * KIB + 1, 5 * KIB, 17 * KIB + 3])
def test_librhash_and_the_reference_agree_on_every_level(size):
    data = random.Random(size).randbytes(size)
    levels = ref.tth_levels(data)
    assert T.tth(data) == levels[-1][0]
    for k, level in enumerate(levels):  # a level at 1024 x 2^k bytes, fed in uneven pieces
        t = T.Tree(KIB << k)
        rnd = random.Random(k)
        off = 0
        while off < size:
            n = rnd.randint(1, 3000)
            t.update(data[off:off + n])
            off += n
        assert t.done() == levels[-1][0]
        assert t.leaves == level, (size, k)


def test_tthl_block_sizes():
    assert T.block_size_for(0) == 64 * KIB  # at least 64 KiB
    assert T.block_size_for(1) == 64 * KIB
    assert T.block_size_for(512 * 64 * KIB) == 64 * KIB  # 512 blocks: a tree of 10 levels
    assert T.block_size_for(512 * 64 * KIB + 1) == 128 * KIB
    assert T.block_size_for(4 << 30) == 8 << 20  # 4 GiB: 512 blocks of 8 MiB
    for size in (0, 1, 1 << 20, 100 << 20, (4 << 30) + 5):
        b = T.block_size_for(size)
        assert b >= 64 * KIB and b & (b - 1) == 0 and max(1, -(-size // b)) <= 512


def test_a_received_tthl_level_is_checked_at_any_consistent_block_size():
    data = random.Random(7).randbytes(300 * KIB + 11)
    root = T.tth(data)
    for block in (KIB, 4 * KIB, 64 * KIB, 128 * KIB, 512 * KIB):
        t = T.Tree(block)
        t.update(data)
        t.done()
        raw = b"".join(t.leaves)
        assert T.check_leaves(raw, len(data), root) == block
        assert T.check_leaves(t.leaves, len(data), root) == block
        bad = bytearray(raw)
        bad[0] ^= 1
        with pytest.raises(ValueError, match="combine"):
            T.check_leaves(bytes(bad), len(data), root)
    with pytest.raises(ValueError, match="fit no block size"):
        T.check_leaves([root] * 7, len(data), root)  # 7: no block size gives 7 blocks here
    with pytest.raises(ValueError, match="whole 24-byte"):
        T.check_leaves(b"x" * 25, len(data), root)
    # a segment, checked against its leaf
    t = T.Tree(64 * KIB)
    t.update(data)
    t.done()
    assert T.check_block(data[64 * KIB:128 * KIB], t.leaves[1])
    assert T.check_block(data[256 * KIB:], t.leaves[-1])  # the last, shorter one
    assert not T.check_block(data[64 * KIB:128 * KIB - 1] + b"!", t.leaves[1])


def test_a_file_is_hashed_streamed(tmp_path):
    p = tmp_path / "f.bin"
    data = os.urandom(3 * (64 * KIB) + 999)
    p.write_bytes(data)
    t = T.hash_file(str(p), chunk=10_000)
    assert t.root == T.tth(data) and t.block == 64 * KIB and len(t.leaves) == 4
    empty = tmp_path / "empty"
    empty.write_bytes(b"")
    assert T.base32(T.hash_file(str(empty)).root) == "LWPNACQDBZRYXW3VHJVCJ64QBZNGHOHHHZWCLNQ"


def test_the_text_form():
    root = T.tth(b"abc")
    text = T.base32(root)
    assert len(text) == 39 and text.isupper() and "=" not in text
    assert T.from_base32(text) == root and T.from_base32(text.lower()) == root
    for bad in ("", text[:-1], text + "A", "1" * 39):
        with pytest.raises(ValueError):
            T.from_base32(bad)
    with pytest.raises(ValueError):
        T.Tree(1000)  # not a power-of-two multiple of 1024
