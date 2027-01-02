#!/usr/bin/env bash
# server/ci/install.sh ROOT: install arisrvx, pycvc and the service's Python stack from cvcpkg.org
# into ROOT/deps, as an operator installs them. ROOT/deps/bin/python3.12 is cvcpkg's CPython, the
# one arisrvx embeds, and runs the tests with pycvc beside it.
#
# The pins: libcvc 4.0.21: calls' end-to-end encrypted media (CR3, transfix/libcvc#1865, #1925) and
# the call components (CR4, #1949) that calls on the hub (C4) need, besides 4.0.17's relay byte
# streams with arisrvx's admission hooks (#1796, #1803), which the hub refuses until FU5
# (sublevels.streams), the room and chat verbs on a relay: document (#1805, #1807), 4.0.14's SH19
# menus, 4.0.13's mounted applications' relays for the shell (#1715), 4.0.11's native connection
# engine (N2, #1434) with TLS (N3, #1552), the bridged-users API (#1302) and S2-S7. libcvc is pinned
# to the build arisrvx and pycvc-cp312 4.0.21+cvc.1 are built against, 4.0.21+cvc.2; check every
# libcvc symbol they import is defined there (nm) when they are published for linux x86_64. Every
# pin matters: arisrvx and pycvc-cp312 depend on libcvc with no version, and a libcvc republished
# under the same upstream version has dropped symbols before (3.7.13+cvc.4 broke arisrvx
# 3.7.13+cvc.2). Move all three together, and with TX.WTF: an embedded TX.WTF runs in the hub's own
# Python, and txwtf-cp312 pins libcvc and pycvc-cp312 (0.7.5: ==4.0.21+cvc.2 and ==4.0.21+cvc.1),
# so cvcpkg refuses it in a prefix of any other libcvc. Install with cvcpkg 2.5.18 or later, which
# keeps exact pins.
#
# ARIGL=1 adds the client's tools, ari and arigl, with cvcpkg's Xvfb and Mesa, for the room bridge's
# end-to-end test and the client's tests, in a prefix of their own, ROOT/client: they reach the hub
# only over the network, so they needn't share its libcvc. They're on CLIENT_LIBCVC, 4.0.24, the
# app's min_libcvc: the net-* sockets (N5) the app's pump connects plain NMDC hubs over, a mounted
# application's own saved: keys (saved.mounted, the favorites in a shell), an optional relay: block
# (the launcher's run with no relay) and app-open's front (Sign in with nicotina), besides 4.0.21's
# call components and 4.0.17's room and chat verbs on a relay: document. ari and arigl 4.0.24+cvc.1
# import nothing libcvc and cvcgl 4.0.24+cvc.2 lack (nm, linux x86_64), so those are pinned too.
set -euo pipefail

[[ $# -eq 1 ]] || { echo "usage: $0 ROOT" >&2; exit 2; }
mkdir -p "$1"
root=$(cd "$1" && pwd)
deps=$root/deps

LIBCVC=${LIBCVC:-4.0.21}
LIBCVC_BUILD=${LIBCVC_BUILD:-cvc.2}
ARISRVX_BUILD=${ARISRVX_BUILD:-cvc.1}
CLIENT_LIBCVC=${CLIENT_LIBCVC:-4.0.24}
CLIENT_LIBCVC_BUILD=${CLIENT_LIBCVC_BUILD:-cvc.2}
CLIENT_CVCGL_BUILD=${CLIENT_CVCGL_BUILD:-cvc.2}
CLIENT_BUILD=${CLIENT_BUILD:-cvc.1}

cvcpkg install \
  "libcvc==$LIBCVC+$LIBCVC_BUILD" \
  "arisrvx==$LIBCVC+$ARISRVX_BUILD" \
  "pycvc-cp312==$LIBCVC+$ARISRVX_BUILD" \
  fastapi-cp312 uvicorn-cp312 sqlalchemy-cp312 maxminddb-cp312 httpx-cp312 pytest-cp312 \
  greenlet-cp312 sqlmodel-cp312 "alembic-cp312==1.20.0+cvc.1" aiosqlite-cp312 asyncpg-cp312 aiomysql-cp312 \
  cryptography-cp312 \
  --prefix "$deps" --config release --link shared --no-fallback-to-source
sed -n '/^- name: \(arisrvx\|pycvc-cp312\|libcvc\|libcvc-cuda\|python312\|fastapi-cp312\|uvicorn-cp312\)$/{p;n;p;}' \
  "$deps/share/libcvc-deps/lockfile.yaml"

# A host that cannot load would fail the smoke run for a reason that has nothing to do with
# sublevels: say so here.
if ldd "$deps/bin/arisrvx" "$deps/lib/python3.12/site-packages/_pycvc.so" | grep 'not found'; then
  echo "::error::arisrvx or pycvc cannot find a shared library" >&2
  exit 1
fi
"$deps/bin/python3.12" -c 'import pycvc, pycvc.ariadne, fastapi, uvicorn, sqlalchemy, greenlet, sqlmodel, alembic, aiosqlite, asyncpg, aiomysql, maxminddb, httpx, pytest' || {
  echo "::error::cvcpkg's python3.12 cannot import pycvc or the ASGI stack" >&2
  exit 1
}
"$deps/bin/python3.12" -c '
import pycvc.ariadne as a
s2 = hasattr(a, "export")
try:
    import pycvc.ariadne.testing
    s7 = True
except ImportError:
    s7 = False
yn = {True: "yes", False: "no"}
try:
    from pycvc.ariadne import net
    eng = hasattr(net, "net_engine")
except ImportError:
    eng = False
bridge = hasattr(a.Host, "room_presence")
streams = hasattr(a.Host, "stream_admit") and hasattr(a.Host, "stream_closed")
print("pycvc.ariadne: room-call (S2)", yn[s2] + ", ServerHarness (S7)", yn[s7] +
      ", bridged users", yn[bridge] + ", connection engine (N2)", yn[eng] +
      ", relay stream hooks", yn[streams])
'

# The client's tools (ARIGL=1, above): their own prefix, ROOT/client.
if [[ "${ARIGL:-}" == 1 ]]; then
  cvcpkg install \
    "libcvc==$CLIENT_LIBCVC+$CLIENT_LIBCVC_BUILD" \
    "cvcgl==$CLIENT_LIBCVC+$CLIENT_CVCGL_BUILD" \
    "ari==$CLIENT_LIBCVC+$CLIENT_BUILD" \
    "arigl==$CLIENT_LIBCVC+$CLIENT_BUILD" \
    xvfb mesa \
    --prefix "$root/client" --config release --link shared --no-fallback-to-source
  sed -n '/^- name: \(ari\|arigl\|cvcgl\|libcvc\)$/{p;n;p;}' "$root/client/share/libcvc-deps/lockfile.yaml"
  if ldd "$root/client/bin/ari" "$root/client/bin/arigl" | grep 'not found'; then
    echo "::error::ari or arigl cannot find a shared library" >&2
    exit 1
  fi
fi
