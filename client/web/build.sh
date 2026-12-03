#!/usr/bin/env bash
# client/web/build.sh OUT --nicotina DIR --arigl-web DIR --origin URL [--base PATH]
#                         [--room NAME] [--relay-path PATH | --relay URL] [--instance URL]
#                         [--credential NAME] [--sign-in]
#
# The sublevels app for a browser: OUT is a directory to serve as it is, at the URL path --base
# (default /apps/sublevels/) of the site whose origin is URL (https://thistledown.sublevels.net):
#   OUT/index.html, arigl.js, arigl.wasm, ...   arigl-web's page (its share/arigl-web, 4.0.11+)
#   OUT/app.ari, components/, nicotina/          the app, staged by stage.sh
#   OUT/ariadne.config.json                      the page's config: the app, the relay, the sign-in
#   OUT/app.policy                               the network policy (no secret)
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
set -euo pipefail

usage() { sed -n '2,21p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }
out="" nicotina="" web="" origin="" room=standup path=/relay-ws instance="" base=/apps/sublevels/ cred="" relay="" signin=""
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
    -h|--help) usage; exit 0 ;;
    *) echo "build: unknown option $1" >&2; exit 2 ;;
  esac
done
[[ "$origin" =~ ^https?://[^/]+$ ]] || { echo "build: --origin must be http(s)://host[:port]" >&2; exit 2; }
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

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
bash "$here/stage.sh" "$out" "$nicotina" >/dev/null
for f in index.html arigl-web.js arigl-web.css arigl.js arigl.wasm cvc-audio-worklet.js LICENSE \
         THIRD_PARTY_NOTICES.md; do
  [[ -f "$web/$f" ]] && install -m 0644 "$web/$f" "$out/$f"
done

# The relay's origin, for the policy: wss:// is https://, ws:// is http://, on the page's host.
inst_origin=$(printf '%s' "$instance" | sed -E 's#^(https?://[^/]+).*#\1#')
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
} >"$out/app.policy"

# nicotina's full app runs beside the hub (CLIENT_UI §8.2, app.ari --nicotina_app). Mounted, it gets
# no argv in libcvc 4.0.11, so its main.ari takes the instance from shell_entry.json beside it.
"${PYTHON:-python3}" -c 'import json, sys; json.dump({"instance": sys.argv[1]}, open(sys.argv[2], "w"))' \
  "$instance" "$out/nicotina/shell_entry.json"

# Every document the page may load: the app's (admin_app.ari is mounted by URI, so nothing names
# it), its components and nicotina's, with nicotina's entry, fetched with the page.
preload=$(cd "$out" && { find . -name '*.ari' ! -path ./app.ari -printf '%P\n'; printf '%s\n' nicotina/shell_entry.json; } | sort)
"${PYTHON:-python3}" - "$out" "$path" "$room" "$cred" "$instance" "$origin" "$base" "$relay" "$signin" $preload <<'EOF'
import json, sys
out, path, room, cred, instance, origin, base, relay, signin, *preload = sys.argv[1:]
inst = "{origin}" if instance == origin else instance
config = {
    "title": "sublevels",
    "src": "app.ari",
    "src_param": False,
    "flags": ["--net-policy", base + "app.policy", "--relay", relay or "{ws_origin}" + path,
              "--relay-room", room] + (["--relay-credential", cred] if signin else []),
    "args": ["--instance", inst, "--nicotina_app", "1"],
    "preload": ["app.policy"] + preload,
    "fullscreen_button": True,
}
with open(f"{out}/ariadne.config.json", "w") as f:
    json.dump(config, f, indent=1)
    f.write("\n")
EOF
echo "build: $out (serve it at $origin$base; relay at ${origin/http/ws}$path, room $room)"
