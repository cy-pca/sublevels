"""P1: the code page edge, escaping, ``$Lock`` and ``$Key`` (spec/nmdc/P1-framing.md)."""

from __future__ import annotations

import codecs
import re
import secrets
import string

# -- the code page (P1 §2) -------------------------------------------------------------------------


class CodePage:
    """A single-byte code page at the NMDC edge.

    Decoding never fails: a byte the code page leaves unassigned decodes to the code point of the
    same number (Windows-1252's 0x81, 0x8D, 0x8F, 0x90 and 0x9D become U+0081 and so on), so
    ``encode(decode(b)) == b`` for every byte string. Encoding writes ``?`` for a character the code
    page cannot hold, never a numeric character reference.
    """

    def __init__(self, name: str = "cp1252"):
        self.name = codecs.lookup(name).name
        if self.name == "utf-8":  # P1 §2's UTF-8 hubs: UTF8CodePage
            raise ValueError("utf-8 is not a single-byte code page: use code_page()")
        table = []
        for b in range(256):
            try:
                c = bytes([b]).decode(self.name)
            except UnicodeDecodeError:
                c = chr(b)
            if len(c) != 1:
                raise ValueError(f"{name}: not a single-byte code page")
            table.append(c)
        if len(set(table)) != 256 or "é".encode(self.name, errors="ignore") == "é".encode("utf-8"):
            raise ValueError(f"{name}: not a single-byte code page")
        # Decoding: the bytes read as Latin-1 (one code point per byte), then mapped.
        self._decode = {b: ord(c) for b, c in enumerate(table) if ord(c) != b}
        # Encoding: each code point the page holds maps to its byte; every other code point below
        # 256 maps to '?', and Latin-1's own replacement covers the rest.
        to_byte = {ord(c): b for b, c in enumerate(table)}
        self._encode = {cp: ord("?") for cp in range(256) if cp not in to_byte}
        self._encode.update({cp: b for cp, b in to_byte.items() if cp != b})

    def decode(self, data: bytes) -> str:
        return data.decode("latin-1").translate(self._decode)

    def encode(self, text: str) -> bytes:
        return text.translate(self._encode).encode("latin-1", errors="replace")


class UTF8CodePage:
    """P1 §2's UTF-8 hubs, as the sublevels network's legacy hubs are: the hub writes UTF-8, and
    reads each message as UTF-8, or as Windows-1252 when it isn't valid UTF-8 (a client left on
    its system code page still reads sensibly). Decoding never fails. ``|`` and ``$`` are ASCII,
    and no UTF-8 sequence holds those bytes, so framing is unchanged."""

    name = "utf-8"

    def __init__(self):
        self._fallback = CodePage("cp1252")

    def decode(self, data: bytes) -> str:
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            return self._fallback.decode(data)

    def encode(self, text: str) -> bytes:
        return text.encode("utf-8", errors="replace")


def code_page(name: str = "cp1252"):
    """The hub's code page (P1 §2): ``utf-8``, or a single-byte one."""
    return UTF8CodePage() if codecs.lookup(name).name == "utf-8" else CodePage(name)


# -- escaping (P1 §3) ------------------------------------------------------------------------------

DCN_BYTES = (0, 5, 36, 96, 124, 126)


_AMP_ESCAPE = re.compile(r"&(?=#36;|#124;|amp;)")


def escape(text: str) -> str:
    """Display text the hub writes (P1 §3): ``$`` as ``&#36;``, ``|`` as ``&#124;``, and ``&`` as
    ``&amp;`` only where it begins ``#36;``, ``#124;`` or ``amp;``, which would otherwise read as an
    escape. Any other ``&`` goes as it is, as Verlihub sends it (a URL's ``?a=1&b=2``)."""
    return _AMP_ESCAPE.sub("&amp;", text).replace("$", "&#36;").replace("|", "&#124;")


def unescape(text: str) -> str:
    """Display text the hub reads: the HTML scheme's three escapes and the DCN scheme's ``$`` and
    ``|``, and nothing else."""
    return (text.replace("&#36;", "$").replace("&#124;", "|").replace("/%DCN036%/", "$")
            .replace("/%DCN124%/", "|").replace("&amp;", "&"))


def dcn_escape(data: bytes) -> bytes:
    out = bytearray()
    for b in data:
        if b in DCN_BYTES:
            out += b"/%%DCN%03d%%/" % b
        else:
            out.append(b)
    return bytes(out)


def dcn_unescape(data: bytes) -> bytes:
    for b in DCN_BYTES:
        data = data.replace(b"/%%DCN%03d%%/" % b, bytes([b]))
    return data


# -- $Lock and $Key (P1 §4, §5) --------------------------------------------------------------------

LOCK_PREFIX = b"EXTENDEDPROTOCOL_sublevels_"
_LOCK_ALPHABET = string.ascii_letters + string.digits


def make_lock() -> bytes:
    """A fresh lock: ``EXTENDEDPROTOCOL_sublevels_`` and 24 random letters and digits."""
    return LOCK_PREFIX + "".join(secrets.choice(_LOCK_ALPHABET) for _ in range(24)).encode()


def lock_to_key(lock: bytes, magic: int = 5) -> bytes:
    """The ``$Key`` for ``lock`` (its bytes before `` Pk=``), DCN-escaped (P1 §5). ``magic`` is
    step 2's constant: 5, or for a hub list the legacy one (``legacy_magic``, P9 §1)."""
    n = len(lock)
    if n < 2:
        raise ValueError("a lock has at least two bytes")
    key = bytearray(n)
    for i in range(1, n):
        key[i] = lock[i] ^ lock[i - 1]
    key[0] = lock[0] ^ lock[-1] ^ lock[-2] ^ (magic & 0xFF)
    for i in range(n):
        key[i] = ((key[i] << 4) & 0xF0) | (key[i] >> 4)
    return dcn_escape(bytes(key))


def legacy_magic(port: int) -> int:
    """[NMDC] §4.4.39's constant for hub-to-list connections, from the hub's own local port on
    that connection: ``(p & 0xFF) + ((p >> 8) & 0xFF)``, as 8 bits (P9 §1)."""
    return ((port & 0xFF) + ((port >> 8) & 0xFF)) & 0xFF


def key_matches(lock: bytes, received: bytes) -> bool:
    """Whether a ``$Key`` argument as received answers ``lock``. Both sides are compared with the
    DCN escapes undone, so a client that escapes more or fewer bytes still matches."""
    return dcn_unescape(received) == dcn_unescape(lock_to_key(lock))
