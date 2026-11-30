#!/usr/bin/env bash
# client/web/stage.sh OUT NICOTINA_SHARE: lay the sublevels app (share/sublevels-client/app.ari) out
# in OUT as it loads, for arigl-web's page, for ari and arigl, and for the tests:
#   OUT/app.ari, OUT/admin_app.ari, ...       the app's documents
#   OUT/components/sublevels/*.ari            the sublevels components they load
#   OUT/nicotina/                             nicotina's share/nicotina (its components, ui, site.ari)
# Every load is relative, so the same tree works from disk and over https (a browser resolves no
# cvc://components/sublevels/). NICOTINA_SHARE is a nicotina checkout's share/nicotina, or the
# nicotina-components package's once it ships (nicotina N5). Its fleet.policy is left out.
set -euo pipefail
[[ $# -eq 2 ]] || { echo "usage: $0 OUT NICOTINA_SHARE" >&2; exit 2; }
here=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
# A checkout (client/: share/sublevels-client/*.ari, components/) or an install
# (share/sublevels-client/: *.ari, components/, web/ beside them).
if [[ -d "$here/share/sublevels-client" ]]; then docs=$here/share/sublevels-client; else docs=$here; fi
out=$1 nic=$2
[[ -f "$nic/components/session.ari" ]] || { echo "stage: no nicotina components in $nic" >&2; exit 1; }
mkdir -p "$out/components/sublevels" "$out/nicotina"
install -m 0644 "$docs"/*.ari "$out/"
install -m 0644 "$here"/components/sublevels/*.ari "$out/components/sublevels/"
(cd "$nic" && find . -type f ! -name fleet.policy -print0) | while IFS= read -r -d '' f; do
  install -D -m 0644 "$nic/$f" "$out/nicotina/$f"
done
echo "stage: $out"
