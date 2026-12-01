"""Hub-local account passwords (P6 §1, #109): argon2id, checked in constant time.

argon2id comes from libsodium's ``crypto_pwhash_str`` (the PHC string ``$argon2id$v=19$m=…``),
loaded with ctypes from the runtime libcvc already carries (cvcpkg's libsodium), so the hub needs
no other package. Its interactive limits cost about 64 MiB and 0.1 s a hash, so a check never runs
on the hub's loop: :func:`check_async` runs it on a pool of its own, two threads at most, so a burst
of logins can't take more than two hashes' memory at once.

Hashes from before #109 (``scrypt$N$r$p$salt$hash``) are still accepted, and replaced with argon2id
on the account's next good login (:func:`needs_rehash`). Without libsodium (a build without it), new
hashes are scrypt, as before, and the hub says so once.

A password is never logged, and never written anywhere but as its hash.
"""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import ctypes
import ctypes.util
import glob
import hashlib
import hmac
import logging
import os
import secrets
import sys

log = logging.getLogger("sublevels.accounts")

_N, _R, _P = 2 ** 14, 8, 1  # scrypt's, for hashes from before #109
_sodium_lib = None
_sodium_tried = False
_pool: concurrent.futures.ThreadPoolExecutor | None = None


def _sodium():
    """libsodium, or None. Searched beside this Python (a cvcpkg prefix), then the system's."""
    global _sodium_lib, _sodium_tried
    if _sodium_tried:
        return _sodium_lib
    _sodium_tried = True
    names = sorted(glob.glob(os.path.join(sys.prefix, "lib", "libsodium.so*")))
    names += sorted(glob.glob(os.path.join(sys.prefix, "lib", "libsodium*.dylib")))
    found = ctypes.util.find_library("sodium")
    if found:
        names.append(found)
    for name in names:
        try:
            lib = ctypes.CDLL(name)
            if lib.sodium_init() < 0:
                continue
        except OSError:
            continue
        lib.crypto_pwhash_strbytes.restype = ctypes.c_size_t
        lib.crypto_pwhash_opslimit_interactive.restype = ctypes.c_ulonglong
        lib.crypto_pwhash_memlimit_interactive.restype = ctypes.c_size_t
        lib.crypto_pwhash_str_alg.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_ulonglong,
                                              ctypes.c_ulonglong, ctypes.c_size_t, ctypes.c_int]
        lib.crypto_pwhash_str_verify.argtypes = [ctypes.c_char_p, ctypes.c_char_p,
                                                 ctypes.c_ulonglong]
        _sodium_lib = lib
        return lib
    log.warning("accounts: no libsodium, so new passwords are hashed with scrypt, not argon2id")
    return None


def argon2_available() -> bool:
    return _sodium() is not None


def _scrypt(password: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    b = base64.b64encode
    return f"scrypt${_N}${_R}${_P}${b(salt).decode()}${b(h).decode()}"


def hash_password(password: str) -> str:
    """``password``'s argon2id hash (scrypt without libsodium)."""
    lib = _sodium()
    if lib is None:
        return _scrypt(password)
    pw = password.encode("utf-8")
    out = ctypes.create_string_buffer(lib.crypto_pwhash_strbytes())
    if lib.crypto_pwhash_str_alg(out, pw, len(pw), lib.crypto_pwhash_opslimit_interactive(),
                                 lib.crypto_pwhash_memlimit_interactive(),
                                 lib.crypto_pwhash_alg_argon2id13()) != 0:
        raise MemoryError("argon2id: out of memory")
    return out.value.decode("ascii")


def verify_password(password: str, stored: str) -> bool:
    """Whether ``password`` is ``stored``'s, in constant time (libsodium's, or hmac's)."""
    pw = password.encode("utf-8")
    if stored.startswith("$argon2id$"):
        lib = _sodium()
        return lib is not None and lib.crypto_pwhash_str_verify(stored.encode("ascii"), pw,
                                                                len(pw)) == 0
    try:
        kind, n, r, p, salt, h = stored.split("$")
        if kind != "scrypt":
            return False
        want = base64.b64decode(h)
        got = hashlib.scrypt(pw, salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                             dklen=len(want))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, want)


def needs_rehash(stored: str) -> bool:
    """A hash from before #109, to replace after a good login."""
    return not stored.startswith("$argon2id$") and argon2_available()


async def run_hashing(fn, *args):
    """``fn(*args)`` on the hashing pool, off the hub's loop."""
    global _pool
    if _pool is None:
        _pool = concurrent.futures.ThreadPoolExecutor(max_workers=2,
                                                      thread_name_prefix="sublevels-passwords")
    return await asyncio.get_running_loop().run_in_executor(_pool, fn, *args)


def generate_password() -> str:
    """A password to show once (``!reg``, ``accounts add --generate``): 16 characters a client can
    send in ``$MyPass`` (no ``|``, ``$`` or spaces)."""
    return secrets.token_urlsafe(12)
