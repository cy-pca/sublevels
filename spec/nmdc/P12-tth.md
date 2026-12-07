# P12. Tiger, THEX and the Tiger Tree Hash

**Status:** Draft (F0, 2026-12-06), for D20 ([docs/FILES.md](../../docs/FILES.md)).

Direct Connect names files by their **Tiger Tree Hash (TTH)**. File lists, `$SR` results, `$ADCGET
file TTH/…` and `tthl` all depend on it (P8). This item comes from public documents only:
- [TIGER]: Anderson and Biham, "Tiger: A Fast New Hash Function" (FSE 1996), with its reference
  test vectors;
- [THEX]: Chapweske and Mohr, "Tree Hash EXchange format (THEX)", draft, 2003;
- [RFC4648] §6: base32.

No GPL source is needed or used.

## 1. Tiger

- **The algorithm:** Tiger as in [TIGER], producing 192 bits (24 bytes).
- **Padding:** the original padding, where the first padding byte is **0x01**. This is *not*
  "Tiger2", which pads with 0x80. Direct Connect uses the original.
- **Byte order:** the 24-byte digest is the three 64-bit words in little-endian order, as [TIGER]'s
  reference implementation writes them.
- **Test vector:**
  - Tiger("") = `3293AC630C13F0245F92BBB1766E16167A4E58492DDE73F3` (hex).
  - A conformance test checks this and [TIGER]'s other published vectors.

## 2. The tree (THEX)

- **Leaves:** the file is split into **1024-byte** blocks, the last one possibly shorter. Each leaf
  hash is `Tiger(0x00 ‖ block)`.
- **Internal nodes:** `Tiger(0x01 ‖ left ‖ right)`. At each level, an unpaired last node is
  **promoted unchanged** to the next level; it isn't hashed with itself.
- **The root is the file's TTH.**
- **An empty file** has one leaf, `Tiger(0x00)`.
- **Text form:** base32 ([RFC4648] §6, upper case, no padding) of the 24-byte root, 39 characters.
  In Direct Connect it appears as `TTH:<base32>` in `$SR` and search queries (P4), as
  `TTH/<base32>` in `$ADCGET` (P8), and as the `TTH` attribute in file lists.
- **Test vectors**, all to be checked by the conformance test against the implementation (§4):
  - the empty file: `LWPNACQDBZRYXW3VHJVCJ64QBZNGHOHHHZWCLNQ`;
  - one zero byte: `VK54ZIEEVTWNAUI5D5RDFIL37LX2IQNSTAXFKSA`;
  - 1024 and 1025 bytes of zeros (one full leaf, and one plus one byte). These values come from
    the implementation run against independent tools and are recorded in the test.

## 3. Leaf data (`tthl`) and block sizes

- **What `tthl` is:** a client fetches a file's tree leaves with `$ADCGET tthl TTH/<root> 0 -1`
  (P8). The answer is the concatenated 24-byte hashes of **one level** of the tree. That level is
  the **leaf level for a larger block size**: a power-of-two multiple of 1024 bytes.
- **The block size,** as observed in deployed clients (to confirm by capture, P8 "To capture"):
  - at least **64 KiB**;
  - chosen so that the tree over those blocks has at most **10 levels**, so a large file sends
    more bytes per hash rather than more hashes.
  - A receiver derives the block size from the file size and the number of hashes it received.
    It must accept any power-of-two block size of at least 1024 bytes that is consistent with
    those two numbers.
- **Checking a download:** a segment aligned to the block size is checked against its leaf. The
  whole file is checked against the root.

## 4. Implementation

- **The library:** RHash's **librhash**, which has Tiger and TTH. Its licence is the BSD
  Zero-Clause Licence (0BSD), as stated in its COPYING and confirmed on 2026-12-07.
  - One C library for the hub (Python, through ctypes or a small binding) and for libcvc (X6,
    native and wasm).
  - A cvcpkg recipe `rhash`.
- **An independent check:** a clean implementation from [TIGER] and [THEX] alone, in Python, for
  the test suite. It runs the same vectors and stays out of the hot path.
- **Hashing large files:** stream them. Never read the whole file. Keep a cache keyed by path,
  size and mtime (native clients) or by TX.WTF file id and checksum (TX.WTF storage).

## Captured

- **For a 1 MiB file,** EiskaltDC++ 2.6.4, AirDC++ 2.14.0 and ncdc 1.23.1 each answered `tthl` with 384
  bytes, 16 hashes, so 64 KiB blocks (P8 "Captured through the P8 relay").

## To capture

- The `tthl` block size and hash count that EiskaltDC++, AirDC++ and ncdc send for files of 0 B,
  1 KiB, 64 KiB, 1 MiB, 100 MiB and 4 GiB.
- How each client reacts to a `tthl` answer whose block size it doesn't use itself.
