#!/usr/bin/env bash
# client/web/build.sh OUT --nicotina DIR --arigl-web DIR --origin URL [--base PATH]
#                         [--room NAME] [--relay-path PATH | --relay URL] [--instance URL]
#                         [--credential NAME] [--sign-in] [--shell-doc FILE]
#                         [--media-relay URL|none]
#
# The sublevels app for a browser: OUT is a directory to serve as it is, at the URL path --base
# (default /apps/sublevels/) of the site whose origin is URL (https://thistledown.sublevels.net):
#   OUT/index.html, arigl.js, arigl.wasm, ...   arigl-web's page (its share/arigl-web, 4.0.11+)
#   OUT/cvc-*.js                                 libcvc's page helpers, each the package has
#   OUT/app.ari, components/, nicotina/          the app, staged by stage.sh
#   OUT/ariadne.config.json                      the page's config: the app, the relay, the sign-in
#   OUT/app.policy                               the network policy (no secret), media relay too
#
# The page runs app.ari with its relay at {ws_origin}PATH (--relay-path, default /relay-ws: a
# WebSocket the site proxies to the relay's --ws-listen) in room NAME (default standup), and the
# hub's TX.WTF at --instance (default the page's origin). The page joins the relay as a guest at
# once: guests chat and pick a name with no sign-in (Joe, 2026-11-30). Signing in to TX.WTF is
# optional, and kept in the page's memory only as nicotina's credential txwtf.<host>, bound to that
# one origin (a reload signs out: a browser has no credential store). --sign-in makes the relay
# join present that sign-in instead (it waits for one; the hub's authenticate hook checks it with
# TX.WTF, docs/IDENTITY.md §3), which the admin console needs until libcvc can move a joined guest
# to a credential. --credential names another credential (nicotina falls back to `txwtf` when that
# one is bound): for a local TX.WTF on a port, which nicotina's own name can't be.
#
# A picture or video from a site that sends no CORS headers, which the browser won't let the page
# read, goes through the hub's media relay (docs/SERVER_SETUP.md §7b, libcvc's SH18b §8.3). The
# policy's `media-relay` line names it: --origin's /media/, which the site proxies to the hub
# (SERVER_SETUP §8), sent with the TX.WTF credential above. --media-relay URL names another base
# URL, whose origin is then allowed and the credential bound to it; none writes no line. arigl-web
# reads the line from 4.0.16 on (transfix/libcvc#1812). An older one refuses the whole policy and
# the page doesn't start, so with one build.sh writes no line and says so (--media-relay URL stops).
set -euo pipefail

usage() { sed -n '2,32p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }
out="" nicotina="" web="" origin="" room=standup path=/relay-ws instance="" base=/apps/sublevels/ cred="" relay="" signin="" shell_doc="" media=""
[[ $# -ge 1 ]] || { usage >&2; exit 2; }
out=$1; shift
while [[ $# -gt 0 ]]; do
  case "$1" in
    --nicotina) nicotina=${2:?}; shift 2 ;;
    --arigl-web) web=${2:?}; shift 2 ;;
    --origin) origin=${2:?}; shift 2 ;;
    --room) room=${2:?}; shift 2 ;;
    --relay-path) path=${2:?}; shift 2 ;;
    --instance) instance=${2:?}; shift 2 ;;
    --base) base=${2:?}; shift 2 ;;
    --relay) relay=${2:?}; shift 2 ;;
    --credential) cred=${2:?}; shift 2 ;;
    --sign-in) signin=1; shift ;;
    --shell-doc) shell_doc=${2:?}; shift 2 ;;
    --media-relay) media=${2:?}; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "build: unknown option $1" >&2; exit 2 ;;
  esac
done
[[ "$origin" =~ ^https?://[^/]+$ ]] || { echo "build: --origin must be http(s)://host[:port]" >&2; exit 2; }
[[ -f "$shell_doc" ]] || { echo "build: --shell-doc FILE: libcvc's shell.ari (share/libcvc/ariadne/components/shell.ari)" >&2; exit 2; }
[[ -f "$web/index.html" && -f "$web/arigl.wasm" ]] || { echo "build: --arigl-web DIR must be arigl-web's share/arigl-web" >&2; exit 2; }
[[ "$path" == /* ]] || { echo "build: --relay-path must start with /" >&2; exit 2; }
[[ "$room" =~ ^[A-Za-z0-9._-]+$ ]] || { echo "build: --room: letters, digits, . _ -" >&2; exit 2; }
instance=${instance:-$origin}
host=${instance#*://}
# nicotina keeps a site's session as txwtf.<host> (its site-cred-name), every character but
# A-Z a-z 0-9 . _ - made "-" (hashed past 64): a TX.WTF on localhost:8765 is txwtf.localhost-8765.
[[ "$base" == /*/ || "$base" == / ]] || { echo "build: --base must start and end with /" >&2; exit 2; }
cred=${cred:-txwtf.$(printf '%s' "$host" | sed 's/[^A-Za-z0-9._-]/-/g')}
[[ "$cred" =~ ^[A-Za-z0-9._-]{1,64}$ ]] || {
  echo "build: the TX.WTF at $instance makes nicotina's credential '$cred': pass --credential" >&2; exit 2; }
# The hub's media relay (above): --origin's /media/ unless --media-relay names it. From 4.0.16 on,
# arigl.wasm holds its policy parser's words for the line; an older one has none.
if [[ "$media" != none ]]; then
  asked=$media
  media=${media:-$origin/media/}
  [[ "$media" =~ ^https?://[^/?#[:space:]]+/[^?#[:space:]]*$ ]] || {
    echo "build: --media-relay must be http(s)://host[:port]/path/ (no query) or none" >&2; exit 2; }
  if ! grep -q -a -F media-relay "$web/arigl.wasm"; then
    [[ -z "$asked" ]] || {
      echo "build: --media-relay: $web is an arigl-web before 4.0.16, which can't read the line" >&2; exit 2; }
    echo "build: $web is an arigl-web before 4.0.16: no media-relay line, so pictures and videos" \
         "from sites without CORS won't show" >&2
    media=none
  fi
fi

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
bash "$here/stage.sh" "$out" "$nicotina" >/dev/null
# A browser keeps no end-to-end encryption keys yet: the page's dm_e2ee.ari (Messages' encrypted
# conversations, DM1) is dm_e2ee_web.ari, which declares no e2ee-* verb the page would warn about
# and says to open them in nicotina on a computer.
install -m 0644 "$out/components/sublevels/dm_e2ee_web.ari" "$out/components/sublevels/dm_e2ee.ari"
for f in index.html arigl-web.js arigl-web.css arigl.js arigl.wasm LICENSE THIRD_PARTY_NOTICES.md; do
  [[ -f "$web/$f" ]] && install -m 0644 "$web/$f" "$out/$f"
done
# libcvc's page helpers: scripts arigl.js loads from beside itself (locateFile). Each is optional,
# and a package has the ones its libcvc release makes:
#   cvc-audio-worklet.js  cvcMedia's AudioWorklets, a conference's mic and speaker (cyprty's
#                         conference features, in the shell; transfix/libcvc#1412, arigl-web
#                         4.0.12+). Without it the module tries a blob: copy, then SDL's audio.
#   cvc-image-worker.js   the worker pictures are decoded in, off the page's thread
#                         (transfix/libcvc#1775). Without it: stb, on the page's thread.
# Every one the package has is staged, so a helper a later release adds ships with no change here.
for f in "$web"/cvc-*.js; do
  [[ -f "$f" ]] && install -m 0644 "$f" "$out/${f##*/}"
done
# arigl.js naming a helper the package lacks falls back to the slower path above.
for h in $(grep -o 'cvc-[a-z0-9-]*\.js' "$web/arigl.js" 2>/dev/null | sort -u); do
  [[ -f "$web/$h" ]] || echo "build: arigl.js loads $h, which $web doesn't have" >&2
done

# The relay's origin, for the policy: wss:// is https://, ws:// is http://, on the page's host.
inst_origin=$(printf '%s' "$instance" | sed -E 's#^(https?://[^/]+).*#\1#')
r=""
{
  echo "# sublevels app: what the page may reach. No secret: the sign-in lives in the page's memory."
  echo "allow $inst_origin"
  [[ "$origin" != "$inst_origin" ]] && echo "allow $origin"
  echo "credential $cred $inst_origin"
  [[ "$origin" != "$inst_origin" ]] && echo "credential $cred $origin"
  if [[ -n "$relay" ]]; then  # a relay elsewhere: its origin too (ws:// is http://)
    r=$(printf '%s' "$relay" | sed -E 's#^ws://#http://#; s#^wss://#https://#; s#^(https?://[^/]+).*#\1#')
    [[ "$r" != "$inst_origin" && "$r" != "$origin" ]] && { echo "allow $r"; echo "credential $cred $r"; }
  fi
  if [[ "$media" != none ]]; then  # the hub's media relay, with the sign-in; elsewhere, its origin
    m=$(printf '%s' "$media" | sed -E 's#^(https?://[^/]+).*#\1#')
    [[ "$m" != "$inst_origin" && "$m" != "$origin" && "$m" != "$r" ]] && { echo "allow $m"; echo "credential $cred $m"; }
    echo "media-relay $media $cred"
  fi
} >"$out/app.policy"

# libcvc's shell runs the page (CLIENT_UI §8.2, §8.5): the hub app (app.ari) and nicotina's full
# app (nicotina/main.ari) as its catalog's applications, side by side, signed in once in nicotina.
# The catalog gives an entry no argv, so each takes its arguments from a file beside it:
# sublevels_entry.json (app.ari) and nicotina/shell_entry.json (main.ari). The shell document is
# --shell-doc's, staged as the page's src (libcvc's share/libcvc/ariadne/components/shell.ari, of the
# release the arigl-web is): a cvc:// src would leave the page's files unfetched. nicotina's app is
# titled by its site's host, as nicotina names a site (lower case, no default port; Joe, 2026-12-12:
# the host, never "TX.WTF"): Apps › thistledown.sublevels.net.
"${PYTHON:-python3}" - "$instance" "$out" <<'PY'
import json, sys
from urllib.parse import urlsplit
instance, out = sys.argv[1:]
u = urlsplit(instance)
host = u.netloc.rpartition("@")[2].lower()
for scheme, port in (("https", ":443"), ("http", ":80")):
    if u.scheme == scheme and host.endswith(port):
        host = host[: -len(port)]
nicotina = {"slug": "nicotina", "title": host or "nicotina",
            "desc": f"nicotina at {host}: its feed, profile and DMs" if host else "nicotina",
            "doc": "nicotina/main.ari"}
json.dump({"demos": [{"slug": "sublevels", "title": "sublevels",
                      "desc": "the hub: its chat, users and public hubs", "doc": "app.ari"}, nicotina]},
          open(f"{out}/apps.json", "w"), indent=1)
json.dump({"instance": instance, "shell": "1", "page": "1"}, open(f"{out}/sublevels_entry.json", "w"))
json.dump({"instance": instance}, open(f"{out}/nicotina/shell_entry.json", "w"))
PY
install -m 0644 "$shell_doc" "$out/shell.ari"
src=shell.ari

# Every document the page may load: the shell's catalog and its applications', the components
# they load, and the entries.
preload=$(cd "$out" && { find . -name '*.ari' ! -path ./shell.ari -printf '%P\n'
                         printf '%s\n' apps.json sublevels_entry.json nicotina/shell_entry.json; } | sort)
"${PYTHON:-python3}" - "$out" "$path" "$room" "$cred" "$src" "$base" "$relay" "$signin" $preload <<'EOF'
import json, sys
out, path, room, cred, src, base, relay, signin, *preload = sys.argv[1:]
config = {
    "title": "sublevels",
    "src": src,
    "src_param": False,
    "flags": ["--net-policy", base + "app.policy", "--relay", relay or "{ws_origin}" + path,
              "--relay-room", room] + (["--relay-credential", cred] if signin else []),
    "args": ["--catalog", "apps.json", "--open", "sublevels,nicotina"],
    "preload": ["app.policy"] + preload,
    "fullscreen_button": True,
    # A device id and key of this browser's own (arigl-web keeps them in localStorage), which the
    # relay pins: each browser its own client id. Without them every page behind the site's proxy
    # hashes to one (ARISRV_IDENTITY 2.1), and the hub could tell no two apart (DM1's account).
    "device_identity": True,
}
with open(f"{out}/ariadne.config.json", "w") as f:
    json.dump(config, f, indent=1)
    f.write("\n")
EOF
echo "build: $out (serve it at $origin$base; relay at ${origin/http/ws}$path, room $room;" \
     "media relay $media)"
