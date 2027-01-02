#!/usr/bin/env bash
# client/tests/app.sh PREFIX NICOTINA: the sublevels app (share/sublevels-client/app.ari), staged
# with nicotina's components (client/web/stage.sh) from NICOTINA, a cy-pca/nicotina checkout (its
# share/nicotina, and its tests/stub_txwtf.py for a TX.WTF that keeps a session).
#
#   1. With --relay-credential (the --sign-in launch), signed out (no TX.WTF session): nicotina's
#      sign-in form, and the relay waiting for the credential. Then signed in (the stub's session),
#      as an admin and not: the admin console is mounted for an admin only. ari snapshot, FTXUI and
#      tvision.
#   2. With ARISRVX set and txwtf installed in PREFIX: a real hub under arisrvx with TX.WTF embedded
#      (the deploy's shape). A TX.WTF admin signs in; the relay admits the app with that session
#      (docs/IDENTITY.md §3); the hub says it is an admin, the admin console mounts and reads the
#      hub over room-call; an NMDC user's line shows in the app's chat. No admin token anywhere.
#      Then a guest (Joe, 2026-11-30: guests are first-class), with no sign-in and no credential:
#      joined at once as guest-<hex>, with Sign in offered; it renames under the hub's rules and
#      chats (tests/app_guest.ari); a second run keeps its name; and bin/sublevels-client app runs
#      it from this checkout with every import resolved.
set -euo pipefail

[[ $# -eq 2 ]] || { echo "usage: $0 PREFIX NICOTINA" >&2; exit 2; }
prefix=$(cd "$1" && pwd) nicotina=$(cd "$2" && pwd)
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
client=$(cd "$here/.." && pwd)
server=$(cd "$client/../server" && pwd)
ari=${ARI:-$prefix/bin/ari}  # ARI: another ari, a local libcvc build's (its relay: documents' room verbs)
py=$prefix/bin/python3.12
# The prefix's packages only (a hermetic prefix): with the user's site-packages first on sys.path,
# TX.WTF's imports came half from ~/.local at versions the prefix doesn't pin
export PYTHONNOUSERSITE=1
# shellcheck source=hub_wait.sh
. "$(dirname "${BASH_SOURCE[0]}")/hub_wait.sh"
work=$(mktemp -d)
# Never the user's own data: every hub here keeps its data under $work (SUBLEVELS_DATA_DIR), and so
# does anything else that would default to the user's data directory; checked at the end
realdata=${XDG_DATA_HOME:-$HOME/.local/share}
export XDG_DATA_HOME=$work/xdg-data
# Nor the user's own settings and keys: ari keeps a document's saved: settings, and the shell its
# record, under $XDG_CONFIG_HOME/cvc/shell (~/.config/cvc/shell by default), beside the device key;
# the launcher's app mode keeps the DMs' e2ee keys under $XDG_CONFIG_HOME/nicotina/e2ee. Every run
# here keeps them under $work instead, and the user's cvc/ and nicotina/ are checked at the end as
# they were: each file's path, size and mtime, never its contents (nicotina/ holds a credentials file)
realconfig=${XDG_CONFIG_HOME:-$HOME/.config}
export XDG_CONFIG_HOME=$work/xdg-config
config_seen() {
  find "$realconfig/cvc" "$realconfig/nicotina" -printf '%p %s %T@\n' 2>/dev/null | sort || true
}
config_before=$(config_seen)
settings_kept() {  # at each way out that runs to the end: the user's cvc/ and nicotina/ as at the start
  if [[ "$(config_seen)" != "$config_before" ]]; then
    fail "a case wrote the user's own settings and keys ($realconfig/cvc, $realconfig/nicotina)"
    diff <(echo "$config_before") <(config_seen) || true
  else pass "no case wrote the user's own settings and keys ($realconfig/cvc, $realconfig/nicotina), every run's under this run's own"; fi
}
pids=()
# APP_OUT=DIR keeps this run's logs there (CI uploads them with the client's snapshots): the hub's,
# the cases', and the requests TX.WTF refused (its request log's rows with a status of 400 or more)
keep() {
  [[ -n "${APP_OUT:-}" ]] || return 0
  mkdir -p "$APP_OUT"
  cp "$work"/*.log "$work"/*.txt "$APP_OUT"/ 2>/dev/null || true
  if [[ -d "$work/nmdc_dms" ]]; then mkdir -p "$APP_OUT/nmdc_dms" && cp "$work"/nmdc_dms/*.log "$APP_OUT/nmdc_dms"/ 2>/dev/null || true; fi
  [[ -f "$work/txwtf/txwtf.sqlite3" ]] || return 0
  "$py" - "$work/txwtf/txwtf.sqlite3" >"$APP_OUT/txwtf-refused.txt" 2>&1 <<'EOF' || true
import sqlite3, sys
db = sqlite3.connect(sys.argv[1])
print("by status:", db.execute("select status_code, count(*) from requestlog group by status_code"
                               " order by 1").fetchall())
for row in db.execute("select timestamp, method, endpoint, status_code, user_id, remote_addr"
                      " from requestlog where status_code >= 400 order by timestamp"):
    print(*row)
EOF
}
cleanup() { for p in "${pids[@]}"; do kill "$p" 2>/dev/null || true; done; keep; rm -rf "$work"; }
trap cleanup EXIT
failed=0
pass() { echo "app: PASS $*"; }
fail() { echo "app: FAIL $*"; failed=1; }
ports() { python3 -c "
import socket
ss=[socket.socket() for _ in range($1)]
[s.bind(('127.0.0.1', 0)) for s in ss]
print(*[s.getsockname()[1] for s in ss])"; }
has() { grep -qF -- "$2" "$1" || { echo "  (no '$2' in $1)"; return 1; }; }

stage=$work/stage
bash "$client/web/stage.sh" "$stage" "$nicotina/share/nicotina" >/dev/null

# --- 1. signed out, then signed in with the stub --------------------------------------------------
python3 -I -B "$nicotina/tests/stub_txwtf.py" --port 0 --port-file "$work/stubport" \
  --log "$work/stub.log" --signed-in ada 2>"$work/stub.err" &
pids+=($!)
# its port, by a deadline (#264's waits): a cold cache on a busy disk starts it slowly
end=$((SECONDS + 60))
until [[ -s "$work/stubport" ]] || (( SECONDS >= end )); do sleep 0.1; done
[[ -s "$work/stubport" ]] || { fail "nicotina's stub TX.WTF wrote no port in 60 s"; cat "$work/stub.err"; exit 1; }
stub="http://127.0.0.1:$(cat "$work/stubport")"
export STUB_TOKEN
STUB_TOKEN=$(python3 -I -B -c "import sys; sys.path.insert(0, sys.argv[1]); import stub_txwtf as s
print(s.TOKENS['ada'])" "$nicotina/tests")   # never echoed
printf 'allow %s\ncredential txwtf %s\n' "$stub" "$stub" >"$work/stub.policy"
# No relay answers on port 9: the app only waits for it.
relay=(--relay grpc://127.0.0.1:9 --relay-credential txwtf)
for backend in ftxui tvision; do
  out=$work/out-$backend.txt
  (cd "$stage" && "$ari" snapshot --backend "$backend" --net-allow "$stub" "${relay[@]}" \
     --frames 120 --width 200 --height 50 app.ari --instance "$stub" >"$out" 2>&1) || true
  if has "$out" "Create an account" && has "$out" "once credential txwtf holds a token"; then
    pass "signed out ($backend): nicotina's sign-in, the relay waiting for the sign-in"
  else fail "signed out ($backend)"; cat "$out"; fi
  admin=$work/admin-$backend.txt
  (cd "$stage" && "$ari" snapshot --backend "$backend" --net-policy "$work/stub.policy" \
     --credential-env txwtf=STUB_TOKEN "${relay[@]}" --frames 600 --width 200 --height 50 \
     app.ari --instance "$stub" --fake_roles "admin, op" >"$admin" 2>&1) || true
  if has "$admin" "Signed in to ${stub#http://} as ada" && has "$admin" "[ Admin ]" && ! grep -qF "Bans" "$admin" \
     && ! grep -qF "Create an account" "$admin"; then
    pass "signed in as an admin ($backend): the session at its site's host, Hub admin offered, the console not opened by itself"
  else fail "signed in as an admin ($backend)"; cat "$admin"; fi
  op=$work/op-$backend.txt
  (cd "$stage" && "$ari" snapshot --backend "$backend" --net-policy "$work/stub.policy" \
     --credential-env txwtf=STUB_TOKEN "${relay[@]}" --frames 600 --width 200 --height 50 \
     app.ari --instance "$stub" --fake_roles "op" >"$op" 2>&1) || true
  if has "$op" "Signed in to ${stub#http://} as ada" && has "$op" "[ Admin ]" && ! grep -qF "Bans" "$op"; then
    pass "signed in as an op ($backend): Hub admin offered (P11 §6.6), not opened"
  else fail "signed in as an op ($backend)"; cat "$op"; fi
  user=$work/user-$backend.txt
  (cd "$stage" && "$ari" snapshot --backend "$backend" --net-policy "$work/stub.policy" \
     --credential-env txwtf=STUB_TOKEN "${relay[@]}" --frames 600 --width 200 --height 50 \
     app.ari --instance "$stub" --fake_roles "user" >"$user" 2>&1) || true
  if has "$user" "Signed in to ${stub#http://} as ada" && ! grep -qF "Hub admin" "$user"; then
    pass "signed in, neither op nor admin ($backend): no Hub admin, no console"
  else fail "signed in, neither op nor admin ($backend)"; cat "$user"; fi
  # Messages (DM1): ada's TX.WTF DMs from the app's own session (nicotina's session.ari at
  # sessions.site), nicotina's stub's three: grace's plaintext one (its last message 09:10), and
  # charles's and mary's encrypted, which stay locked on a host with no key store. (That stub has
  # no .../participants, so they show as "user <id>" here; tests/run.sh checks the names.)
  msgs=$work/messages-$backend.txt
  (cd "$stage" && "$ari" snapshot --backend "$backend" --net-policy "$work/stub.policy" \
     --credential-env txwtf=STUB_TOKEN "${relay[@]}" --frames 600 --width 200 --height 50 \
     --click Messages app.ari --instance "$stub" --fake_roles "user" >"$msgs" 2>&1) || true
  if has "$msgs" "3 conversations" && has "$msgs" "2026-10-31 09:10" && has "$msgs" "· encrypted" \
     && has "$msgs" "Encrypted conversations stay locked here" \
     && has "$msgs" "sublevels: encrypted messages: locked"; then
    pass "signed in ($backend): Messages lists the TX.WTF DMs from the app's own session"
  else fail "Messages, signed in ($backend)"; cat "$msgs"; fi
done

# --- the launcher with no sublevels hub (docs/CLIENT_MULTIHUB.md §7) --------------------------------
# bin/sublevels-client with bare hub addresses and no --relay: what it refuses, with a line each;
# its stage, the same directory every run (so a shell finds an application's kept record by the
# same document URI), a private one while another launch holds it; and the staged app.ari, app.ari
# itself, its relay: block and all (optional, libcvc 4.0.24: run with no relay, relay.status none)
launch() {  # launch OUT ARGS...: the launcher as a snapshot, its cache under $work/cache
  local out=$1; shift
  XDG_CACHE_HOME=$work/cache PATH="$(dirname "$ari"):$PATH" bash "$client/bin/sublevels-client" \
    --nicotina "$nicotina/share/nicotina" --snapshot 60 "$@" >"$out" 2>&1
}
refused=0
for c in "adc://hub.example.net|ADC hubs aren't supported" \
         "http://thistledown.sublevels.net|a sublevels hub's site is https:// only" \
         "dchub://joe:pw@hub.example.net|no user or password on the command line" \
         "--nick a|b|a nick has no spaces" \
         "--txwtf https://hub.example.net|--txwtf URL and --relay URL together"; do
  args=${c%|*} want=${c##*|} rc=0
  # shellcheck disable=SC2086 # ARGS are words
  launch "$work/launch-refused.txt" $args || rc=$?
  if [[ $rc == 2 ]] && has "$work/launch-refused.txt" "$want"; then refused=$((refused + 1))
  else echo "  ($args: exit $rc)"; cat "$work/launch-refused.txt"; fi
done
[[ $refused == 5 ]] && pass "the launcher refuses ADC, an http:// site, a password, a bad nick, and half a sublevels hub, each with a line" \
  || fail "the launcher's refusals ($refused of 5)"
# A sublevels hub's site (https://SITE, docs/CLIENT_MULTIHUB.md §3, §7): the launcher reads its
# /.well-known/sublevels before anything starts, from tests/fake_discovery.py, an HTTPS site whose
# certificate the launcher's curl trusts through CURL_CA_BUNDLE. What it refuses, each with a line
# and exit 2: not a sublevels hub, a 404, a redirect, an answer that isn't JSON, a malformed relay,
# a site that doesn't answer, two sites, a site beside --relay, and a relay, TX.WTF site or hub on
# another host than the site's. And with no relay it can dial (wss:// alone, or no scheme it knows)
# or no https TX.WTF: the hub's own address,
# nmdcs:// with its keyprint, as a plain hub, the line saying why, the site's origin in the policy.
# The relay it does take is tried end to end against the real hub, below.
disc=$work/disc
mkdir -p "$disc"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=localhost -addext subjectAltName=DNS:localhost \
  -keyout "$disc/key.pem" -out "$disc/cert.pem" >/dev/null 2>&1
python3 -I "$here/fake_discovery.py" --cert "$disc/cert.pem" --key "$disc/key.pem" --dir "$disc" \
  --port-file "$disc/port" &
pids+=($!)
for _ in $(seq 100); do [[ -s "$disc/port" ]] && break; sleep 0.1; done
dsite=https://localhost:$(cat "$disc/port")
dlaunch() {  # dlaunch OUT ARGS...: launch, its curl trusting the fake site
  local out=$1; shift
  CURL_CA_BUNDLE=$disc/cert.pem XDG_CACHE_HOME=$work/cache PATH="$(dirname "$ari"):$PATH" \
    bash "$client/bin/sublevels-client" --nicotina "$nicotina/share/nicotina" --snapshot 60 "$@" >"$out" 2>&1
}
answer() {  # answer STATUS BODY [LOCATION]: what the fake site says next
  printf '%s' "$1" >"$disc/status"; printf '%s' "$2" >"$disc/body"; printf '%s' "${3:-}" >"$disc/location"
}
kp=SHA256/4MYQYB6QB5QFJDCF5L5YGNQAFB6MUI7GHEVDHLZUMRJHUH4CWXTQ
hubpart='"hub": {"name": "Fake Hub", "nmdc": "dchub://localhost:4110", "nmdcs": "nmdcs://localhost:4111/?kp='$kp'", "keyprint": "'$kp'"}'
drefused=0 dcases=0
for c in "200|{\"name\": \"a site\"}||$dsite|isn't a sublevels hub: its /.well-known/sublevels doesn't say it is one" \
         "404|||$dsite|answered HTTP 404" \
         "302||https://elsewhere.example/x|$dsite|answered HTTP 302" \
         "200|<html>not json</html>||$dsite|its discovery document isn't JSON" \
         "200|{\"sublevels\": \"0.3.17\", \"relay\": \"grpcs://x:1\"}||$dsite|is malformed" \
         "200|||https://127.0.0.1:1|couldn't reach it" \
         "200|||$dsite https://other.example|one sublevels hub's site a run" \
         "200|||$dsite --relay grpcs://x:1|not both" \
         "200|{\"sublevels\": \"0.3.17\", \"relay\": {\"urls\": [\"grpcs://other.example:7700\"], \"room\": \"x\"}, \"txwtf\": \"https://localhost\"}||$dsite|its discovery names a relay on another host, other.example; this client joins only the site's own" \
         "200|{\"sublevels\": \"0.3.17\", \"relay\": {\"urls\": [\"grpcs://localhost:7700\"], \"room\": \"x\"}, \"txwtf\": \"https://login.other.example\"}||$dsite|its discovery names a TX.WTF site on another host, login.other.example" \
         "200|{\"sublevels\": \"0.3.17\", \"hub\": {\"nmdcs\": \"nmdcs://hub.other.example:411\"}, \"relay\": null, \"txwtf\": null}||$dsite|its discovery names a hub address on another host, hub.other.example"; do
  IFS='|' read -r st body loc args want <<<"$c"
  answer "$st" "$body" "$loc"; dcases=$((dcases + 1)); rc=0
  # shellcheck disable=SC2086 # ARGS are words
  dlaunch "$work/disc-refused.txt" $args || rc=$?
  if [[ $rc == 2 ]] && has "$work/disc-refused.txt" "$want"; then drefused=$((drefused + 1))
  else echo "  ($st $args: exit $rc, wanted '$want')"; cat "$work/disc-refused.txt"; fi
done
[[ $drefused == "$dcases" ]] && pass "a sublevels hub's site: not a hub, a 404, a redirect, not JSON, malformed, unreachable, two sites, beside --relay, a relay, TX.WTF or hub on another host: each refused with a line" \
  || fail "a sublevels hub's site's refusals ($drefused of $dcases)"
dplain=0
for c in "{\"urls\": [\"wss://localhost/relay-ws\"], \"room\": \"fake\"}|\"https://localhost\"|its relay is only reachable from a browser (wss://)" \
         "{\"urls\": [\"quic://localhost:7700\"], \"room\": \"fake\"}|\"https://localhost\"|it publishes no relay this client can join (grpcs://host:port)" \
         "null|\"https://localhost\"|it publishes no relay" \
         "{\"urls\": [\"grpcs://localhost:7700\"], \"room\": \"fake\"}|\"http://login.localhost\"|its TX.WTF site isn't https://"; do
  IFS='|' read -r relay tx why <<<"$c"
  answer 200 "{\"sublevels\": \"0.3.17\", $hubpart, \"relay\": $relay, \"txwtf\": $tx}"
  dlaunch "$work/disc-plain.txt" "$dsite" || true
  if has "$work/disc-plain.txt" "${dsite#https://}: $why, so this client joins it over NMDC at nmdcs://localhost:4111, pinned to its keyprint; Change name, Sign in, direct messages and Files' downloads need its relay." \
     && grep -qxF "allow $dsite" "$work/cache/sublevels-client/stage/policy" 2>/dev/null; then dplain=$((dplain + 1))
  else echo "  (relay $relay, txwtf $tx)"; cat "$work/disc-plain.txt"; fi
done
[[ $dplain == 4 ]] && pass "a sublevels hub's site with no relay this host can dial (wss:// alone, none it knows, none) or no https TX.WTF: its nmdcs:// address, keyprint and all, as a plain hub, with the line why" \
  || fail "a sublevels hub's site, connected as a plain hub ($dplain of 4)"
# wss:// where the host dials it natively (transfix/libcvc#2093): the capability relay.wss in its
# `host-info --json`, the --help's --relay entry read only where there is no host-info. Stand-in
# hosts, each printing what it was given: one whose host-info has relay.wss (its --help naming no
# wss://) takes the site's wss:// relay ahead of a plaintext one, its origin given the sign-in; one
# whose host-info lacks it takes the plaintext one, though its --help names wss://; one with no
# host-info, whose --help names wss://, takes wss://.
standin() {  # standin NAME INFO HELP_WSS: a stand-in host in $disc/NAME (INFO "" for no host-info)
  local d=$disc/$1
  mkdir -p "$d/bin" "$d/share/libcvc/ariadne/components"
  : >"$d/share/libcvc/ariadne/components/shell.ari"
  local list="grpc://, grpcs:// or ws://"; [[ $3 == 1 ]] && list="grpc://, grpcs://, ws:// or\n                         wss://"
  {
    echo '#!/bin/sh'
    if [[ -n "$2" ]]; then echo "if [ \"\$1\" = host-info ]; then echo '$2'; exit 0; fi"
    else echo 'if [ "$1" = host-info ]; then echo "ari: no document given" >&2; exit 2; fi'; fi
    echo "if [ \"\$1\" = --help ]; then printf \"  --relay URL            join the relay at URL ($list)\\n  --relay-room NAME      the room\\n\"; exit 0; fi"
    echo 'echo "stand-in host: $*"'
  } >"$d/bin/ari"
  chmod +x "$d/bin/ari"
}
standin wss-info '{"capabilities": ["net.tcp", "relay.wss"]}' 0
standin no-wss-info '{"capabilities": ["net.tcp"]}' 1
standin help-only "" 1
answer 200 "{\"sublevels\": \"0.3.17\", $hubpart, \"relay\": {\"urls\": [\"grpc://127.0.0.1:1\", \"wss://localhost/relay-ws\"], \"room\": \"fake\"}, \"txwtf\": \"https://localhost\"}"
dwss=0
for c in "wss-info|wss://localhost/relay-ws" "no-wss-info|grpc://127.0.0.1:1" "help-only|wss://localhost/relay-ws"; do
  IFS='|' read -r which want <<<"$c"
  CURL_CA_BUNDLE=$disc/cert.pem XDG_CACHE_HOME=$work/cache PATH="$disc/$which/bin:$PATH" bash "$client/bin/sublevels-client" \
    "$dsite" --nicotina "$nicotina/share/nicotina" --snapshot 5 >"$work/disc-wss.txt" 2>&1 || true
  if has "$work/disc-wss.txt" "relay $want, room fake, TX.WTF https://localhost" \
     && has "$work/disc-wss.txt" "--relay $want --relay-room fake shell.ari" \
     && { [[ $want != wss://* ]] || grep -qxF "credential txwtf.localhost https://localhost" "$work/cache/sublevels-client/stage/policy"; }; then
    dwss=$((dwss + 1))
  else echo "  ($which: wanted $want)"; cat "$work/disc-wss.txt"; fi
done
[[ $dwss == 3 ]] && pass "wss:// by the host's host-info (relay.wss), its --help only where it has none: a site's wss:// relay taken ahead of a plaintext one where the host has it, not where host-info says no, its origin given the sign-in" \
  || fail "a sublevels hub's site's wss:// relay by the host's capability ($dwss of 3)"
launch "$work/launch-1.txt" dchub://hub.example.net || true
launch "$work/launch-2.txt" dchub://hub.example.net || true
staged=$(sed -n 's/^sublevels-client: staged in //p' "$work/launch-1.txt")
if [[ "$staged" == "$work/cache/sublevels-client/stage" ]] && has "$work/launch-2.txt" "staged in $staged" \
   && cmp -s "$client/share/sublevels-client/app.ari" "$staged/app.ari" \
   && ! has "$work/launch-1.txt" "relay: names no url"; then
  pass "the launcher stages in the same place every run, app.ari as it is (its optional relay: block kept), and runs it with no relay"
else fail "the launcher's stage ($staged)"; cat "$work/launch-1.txt"; fi
# Two launches started together: the first holds the stage (flock, while it or its host lives),
# the second stages privately and removes that, and the first's stage is untouched meanwhile
if command -v flock >/dev/null; then
  XDG_CACHE_HOME=$work/cache PATH="$(dirname "$ari"):$PATH" bash "$client/bin/sublevels-client" \
    --nicotina "$nicotina/share/nicotina" --snapshot 3000 dchub://hub.example.net >"$work/launch-first.txt" 2>&1 &
  first=$!
  # the first holds the stage before the second starts: its "staged in" line, by a deadline (its
  # copy of nicotina is slow on a busy disk; a fixed 10 s was not enough)
  end=$((SECONDS + 90))
  until grep -q "staged in" "$work/launch-first.txt" 2>/dev/null || (( SECONDS >= end )); do sleep 0.1; done
  if ! grep -q "staged in" "$work/launch-first.txt" 2>/dev/null; then
    fail "two launches at once: the first launch printed no \"staged in\" line in 90 s"; cat "$work/launch-first.txt"
  fi
  launch "$work/launch-second.txt" dchub://hub.example.net || true
  private=$(sed -n 's/^sublevels-client: staged in //p' "$work/launch-second.txt")
  alive=0; kill -0 "$first" 2>/dev/null && alive=1
  intact=0; cmp -s "$staged/app.ari" "$client/share/sublevels-client/app.ari" && intact=1
  wait "$first" 2>/dev/null || true
  if has "$work/launch-first.txt" "staged in $staged" && [[ $alive == 1 && $intact == 1 ]] \
     && [[ -n "$private" && "$private" != "$staged" && ! -e "$private" ]]; then
    pass "two launches at once: the second stages privately and removes it, the first's stage untouched"
  else fail "two launches at once (second: $private, first alive: $alive, its stage intact: $intact)"
    cat "$work/launch-first.txt" "$work/launch-second.txt"; fi
else echo "app: SKIP two launches at once (no flock: every launch stages privately)"; fi

# The app run with no relay and no TX.WTF, as the launcher runs it (app.ari alone): every view at
# 80x24 in both terminal backends, and arigl, with nothing in the log but the host's optional
# requirements; the view a run starts on (Public hubs, or the command line's hub); what needs a
# relay off, saying why; a hub given on the command line listed from the first frame, waiting
# to connect or connecting (the pump, libcvc 4.0.24's net-*), and no interim line. CASE|ARGS|what
# it must show|...
clean() {  # clean OUT: no warning or error of the host's or the document's but optional requirements
  ! grep -v "optional requirement .* is not available on this host" "$1" \
      | grep -qiE "warning|error|could not be resolved|unknown unit|unknown option"
}
alone_checks=(
  "the start, nothing given||[>Public hubs<]|No sublevels hub here: plain NMDC hubs only.|Change name, Sign in, direct messages and Files' downloads need its relay.|Filter (name, description, address)"
  "the start, a hub given|dchub://192.0.2.1:411|[>Hub<]|Hub: dchub://192.0.2.1:411| as guest-|(a name picked for you; change it any time)|Change nick: [|!This client can't connect to NMDC hubs until its libcvc update."
  "the start, a hub and a nick given|--nick alice dchub://192.0.2.1:411|[>Hub<]|Hub: dchub://192.0.2.1:411| as alice…|!a name picked for you"
  "Hub, none open|-- --click [ Hub ]|[>Hub<]|No hub open yet.|[ Hubs ][ Public hubs ]|!Waiting for the hub"
  "Hubs|-- --click [ Hubs ]|[>Hubs<]|No other hubs yet.|!This client can't connect to NMDC hubs until its libcvc update."
  "Files|-- --click [ Files ]|[>Files<]|Search asks the plain NMDC hubs you're on; downloads need a sublevels hub.|[ Search ]|!Waiting for the hub"
  "Messages|-- --click [ Messages ]|[>Messages<]|Direct messages, and NMDC users' messages, need a sublevels hub's relay.|Plain NMDC hubs' private messages are here.|!Sign in for your direct messages"
)
for backend in ftxui tvision; do
  for c in "${alone_checks[@]}"; do
    IFS='|' read -r what args want <<<"$c"
    out=$work/alone-$backend-$(printf '%s' "$what" | tr -c 'A-Za-z0-9' _).txt
    # the click's text is one word ("[ Hubs ]"), the rest the launcher's words
    hostargs=(--width 80 --height 24 --backend "$backend")
    if [[ "$args" == "-- --click "* ]]; then launch "$out" -- "${hostargs[@]}" --click "${args#-- --click }" || true
    else
      # shellcheck disable=SC2086 # ARGS are words
      launch "$out" $args -- "${hostargs[@]}" || true
    fi
    missing=()
    IFS='|' read -ra wants <<<"$want"
    for w in "${wants[@]}"; do
      if [[ "$w" == !* ]]; then grep -qF -- "${w#!}" "$out" && missing+=("(not) ${w#!}")
      else grep -qF -- "$w" "$out" || missing+=("$w"); fi
    done
    clean "$out" || missing+=("(a warning or an error)")
    if [[ ${#missing[@]} -eq 0 ]]; then pass "no relay, $backend 80x24: $what"
    else fail "no relay, $backend 80x24: $what: missing ${missing[*]}"; cat "$out"; fi
  done
done
# A plain hub's kept nick (docs/CLIENT_MULTIHUB.md §7): picked once, guest-<4 hex>, and the same the
# next run (saved:, under `ari run`, quitting after 20 s with --set test.quit_after)
mkdir -p "$work/nick-settings"
for i in 1 2; do
  XDG_CACHE_HOME=$work/cache PATH="$(dirname "$ari"):$PATH" bash "$client/bin/sublevels-client" \
    --nicotina "$nicotina/share/nicotina" dchub://192.0.2.1:411 -- --settings-dir "$work/nick-settings" \
    --set test.quit_after=20 >"$work/nick-run$i.txt" 2>&1 </dev/null || true
done
n1=$(grep -ao "sublevels: plain hubs' nick: guest-[0-9a-f]\{4\}" "$work/nick-run1.txt" | head -1 || true)
n2=$(grep -ao "sublevels: plain hubs' nick: guest-[0-9a-f]\{4\}" "$work/nick-run2.txt" | head -1 || true)
if [[ -n "$n1" && "$n1" == "$n2" ]]; then pass "a plain hub's kept nick: guest-<4 hex>, picked once and the same the next run (${n1##* })"
else fail "a plain hub's kept nick across runs ('$n1', '$n2')"; tail -5 "$work/nick-run1.txt" "$work/nick-run2.txt"; fi
arigl=$(dirname "$ari")/arigl
if [[ -x "$arigl" && -n "${DISPLAY:-}" ]]; then
  # the stage the launcher left (the same every run), drawn in a window
  launch "$work/alone-stage.txt" || true
  if (cd "$work/cache/sublevels-client/stage" && "$arigl" snapshot --net-policy policy --frames 60 \
        --png "$work/alone.png" app.ari --no_relay 1 >"$work/alone-arigl.txt" 2>&1) \
     && [[ -s "$work/alone.png" ]] && clean "$work/alone-arigl.txt"; then
    pass "no relay, arigl: the app alone draws in a window"
    if [[ -n "${APP_OUT:-}" ]]; then mkdir -p "$APP_OUT" && cp "$work/alone.png" "$APP_OUT/alone-arigl.png"; fi
  else fail "no relay, arigl"; cat "$work/alone-arigl.txt"; fi
else echo "app: SKIP no relay in arigl (no arigl beside ari, or no DISPLAY)"; fi

# --- 2. a real hub with TX.WTF embedded -------------------------------------------------------------
if [[ -z "${ARISRVX:-}" ]] || ! "$py" -c "import txwtf.api" 2>/dev/null; then
  echo "app: SKIP the real hub (set ARISRVX, and install txwtf-full in $prefix)"
  settings_kept
  exit "$failed"
fi
read -r st me ws ht nm tp ns dp < <(ports 8)
# NMDCS for the TX.WTF password logins below (P2 §4: over TLS only, always; a plain login is moved
# to this address): this run's own self-signed certificate.
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=127.0.0.1 \
  -keyout "$work/hub.key" -out "$work/hub.crt" >/dev/null 2>&1
tx=$work/txwtf
mkdir -p "$tx/storage"
export TXWTF_DB_URL="sqlite+aiosqlite:///$tx/txwtf.sqlite3" TXWTF_STORAGE_PATH="$tx/storage"
TXWTF_API_JWT_SECRET=$(head -c 32 /dev/urandom | base64 | tr -dc A-Za-z0-9)   # this run's only
export TXWTF_API_JWT_SECRET
(cd "$tx" && "$py" -m txwtf init-db --skip-root-user >"$work/initdb.log" 2>&1)
pw="Aa1#$(head -c 12 /dev/urandom | base64 | tr -dc A-Za-z0-9)"   # this run's only, never echoed
# hubadmin (registered below, TX.WTF's first account and so its admin, which holds GuestLoginAsHub)
# is the hub's service account for its NMDC guests (DM3b): its password from a file, never argv
(umask 077 && printf '%s\n' "$pw" >"$work/hubsvc.pw")
# exec: $! is the hub itself, so the cleanup stops it (a subshell's kill would leave it running).
# TXWTF_RATE_LIMIT_EXEMPT_IPS: this test's TX.WTF only, never the hub's defaults. TX.WTF limits
# requests per address, and here every one (the hub's for each login, its sockets' tickets, the
# cases' own calls, the shell's links) comes from 127.0.0.1: a run spent the write budget, and a
# later case failed on 429s meant for one abusive address (the shell's link, on CI). The 429
# paths stay tested in the server suite (a post refused, messages read again at the next look, a
# +dms read tried again) and app_events.ari (a refused link).
# -u PYTHONDONTWRITEBYTECODE: the hub writes its bytecode, so the next start reads it
(cd "$server" && exec env -u PYTHONDONTWRITEBYTECODE SUBLEVELS_HTTP_LISTEN=127.0.0.1:$ht SUBLEVELS_NMDC_LISTEN=127.0.0.1:$nm \
   TXWTF_RATE_LIMIT_EXEMPT_IPS=127.0.0.1 \
   SUBLEVELS_NMDCS_LISTEN=127.0.0.1:$ns SUBLEVELS_NMDCS_ADDRESS=nmdcs://127.0.0.1:$ns \
   SUBLEVELS_TLS_CERT="$work/hub.crt" \
   SUBLEVELS_TLS_KEY="$work/hub.key" SUBLEVELS_DATA_DIR="$work/data" SUBLEVELS_HUBLISTS=off \
   SUBLEVELS_HUB_NAME="App Test Hub" SUBLEVELS_TXWTF=embedded SUBLEVELS_TXWTF_LISTEN=127.0.0.1:$tp \
   SUBLEVELS_PUBLIC_ADDRESS=127.0.0.1:$nm SUBLEVELS_DC_PROXY_LISTEN=127.0.0.1:$dp \
   SUBLEVELS_DC_PROXY_ALLOW_PRIVATE=1 SUBLEVELS_TXWTF_HUB_ACCOUNT=hubadmin \
   SUBLEVELS_TXWTF_HUB_PASSWORD_FILE="$work/hubsvc.pw" \
   "$ARISRVX" --python main.py --doc share/sublevels/server.ari --state-listen 127.0.0.1:$st \
   --media-listen 127.0.0.1:$me --ws-listen 127.0.0.1:$ws --shutdown-timeout 5 \
   >"$work/hub.log" 2>&1) &
pids+=($!)
txwtf=http://127.0.0.1:$tp
wait_hub "${pids[-1]}" "$txwtf/docs" "TX.WTF's /docs" "$work/hub.log" || { fail "the hub's start"; exit 1; }
body=$(printf '{"username":"hubadmin","password":"%s","verify_password":"%s","name":"Hub Admin","email":"hubadmin@example.org"}' "$pw" "$pw")
curl -fsS -o /dev/null -X POST "$txwtf/user/register" -H 'Content-Type: application/json' -d "$body" \
  || { fail "TX.WTF: register the admin"; exit 1; }
export TXWTF_TOKEN
TXWTF_TOKEN=$(curl -fsS -X POST "$txwtf/user/login" -H 'Content-Type: application/json' \
  -d "$(printf '{"username":"hubadmin","password":"%s"}' "$pw")" | "$py" -c "import sys, json
print(json.load(sys.stdin)['token'])")
grep -q "identity: TX.WTF sessions at $txwtf become principals" "$work/hub.log" \
  && pass "the hub judges the relay's connections with its TX.WTF" || fail "the hub has no authenticate hook"
# TX.WTF's web app (txwtf-spa, from txwtf-full): under arisrvx, the hub points TXWTF_WEB_DIR at the
# copy in this prefix (txwtf_service.web_env), and TX.WTF serves /app from it.
# Each response goes to a file first: under pipefail, `curl | grep -q` fails when grep stops early.
web=$(cd "$prefix" && pwd -P)/share/txwtf-spa/web
if [[ -f "$web/index.html" ]]; then
  named=$(grep -o 'TX.WTF: its web app from .*' "$work/hub.log" | head -n 1 || true)
  named=${named#TX.WTF: its web app from }
  real=$(cd "$named" 2>/dev/null && pwd -P || true)
  if [[ -n "$named" && "$real" == "$web" ]]; then
    pass "the hub names TX.WTF's web app in this prefix ($web)"
  else
    fail "the hub named TX.WTF's web app '${named:-nothing}' ($real), not $web"
  fi
  code=$(curl -sS -o "$work/app.html" -w '%{http_code}' "$txwtf/app" || true)
  if [[ "$code" == 200 ]] && grep -q 'id="navbar-site-title"' "$work/app.html"; then
    pass "TX.WTF's /app is the web app's index.html"
  else
    fail "TX.WTF's /app: HTTP $code, $(wc -c <"$work/app.html" 2>/dev/null || echo 0) bytes, no navbar-site-title"
  fi
  code=$(curl -sS -o "$work/api.js" -w '%{http_code}' "$txwtf/static/js/api.js" || true)
  if [[ "$code" == 200 ]] && cmp -s "$work/api.js" "$web/js/api.js"; then
    pass "TX.WTF's /static/js/api.js is the web app's copy"
  else
    fail "TX.WTF's /static/js/api.js: HTTP $code, not $web/js/api.js ($(cmp "$work/api.js" "$web/js/api.js" 2>&1 | head -n 1))"
  fi
else
  echo "app: SKIP TX.WTF's web app (no txwtf-spa in $prefix)"
fi
# P2 §3-4 (#112): hubadmin's username is a registered nick now (its registration reads the list
# again soon). A TX.WTF account's password never crosses unencrypted (Joe, 2026-12-11: "TX.WTF
# accounts stay TLS"): over plain NMDC the hub asks for none, whatever the nick's case, and sends
# $ForceMove to its nmdcs:// address. Over NMDCS, HubAdmin logs in with its own TX.WTF password,
# which the hub checks by logging in to TX.WTF with the account's own spelling, hubadmin.
sleep 3
(cd "$server" && HUB_PW="$pw" "$py" - "$nm" "$ns" <<'EOF' >"$work/reserved.log" 2>&1) || true
import asyncio, os, sys
sys.path.insert(0, "tools")
from nmdc_client import Client
async def attempt(nick, port, tls, password=None, moved=None):
    c = Client(nick)
    await c.connect("127.0.0.1", port, tls=tls)
    try:
        await c.login(timeout=8, password=password)
        return "LOGGED IN"
    except Exception as e:
        if moved and "$GetPass|" not in c.received \
                and any(m.startswith(f"$ForceMove {moved}") for m in c.received):
            return "REFUSED, MOVED"
        return f"REFUSED {type(e).__name__}"
    finally:
        await c.close()
async def go():
    print("nopass", await attempt("HubAdmin", int(sys.argv[1]), False))
    print("plain", await attempt("HubAdmin", int(sys.argv[1]), False, os.environ["HUB_PW"],
                                 moved=f"nmdcs://127.0.0.1:{sys.argv[2]}"))
    print("wrong", await attempt("hubadmin", int(sys.argv[2]), True, "not-the-password"))
    print("right", await attempt("HubAdmin", int(sys.argv[2]), True, os.environ["HUB_PW"]))
asyncio.run(go())
EOF
if grep -q "^nopass REFUSED" "$work/reserved.log" && grep -q "^plain REFUSED, MOVED" "$work/reserved.log" \
   && grep -q "password over a plain connection" "$work/hub.log"; then
  pass "an NMDC guest can't take a TX.WTF account's username, and its password is never asked over plain NMDC: \$ForceMove to nmdcs:// (P2 §4)"
else fail "a TX.WTF account's username on plain NMDC"; cat "$work/reserved.log"; tail -20 "$work/hub.log"; fi
if grep -q "^wrong REFUSED" "$work/reserved.log" && grep -q "^right LOGGED IN" "$work/reserved.log"; then
  pass "over NMDCS, HubAdmin logs in with its TX.WTF password (as hubadmin), and a wrong one gets \$BadPass (#112)"
else fail "a TX.WTF password login over NMDCS"; cat "$work/reserved.log"; tail -20 "$work/hub.log"; fi
# An NMDC user, to say something the app's chat must show.
(cd "$server" && exec "$py" - "$nm" <<'EOF' >"$work/nmdc.log" 2>&1) &
import asyncio, sys
sys.path.insert(0, "tools")
from nmdc_client import Client
async def go():
    c = Client("ncuser")
    await c.connect("127.0.0.1", int(sys.argv[1]))
    await c.login()
    await asyncio.sleep(2)
    c.send("<ncuser> hello from an NMDC client|")
    await asyncio.sleep(240)
asyncio.run(go())
EOF
pids+=($!)
sleep 4
printf 'allow %s\nallow http://127.0.0.1:%s\ncredential txwtf %s\ncredential txwtf http://127.0.0.1:%s\n' \
  "$txwtf" "$st" "$txwtf" "$st" >"$work/real.policy"
out=$work/real.txt
(cd "$stage" && "$ari" snapshot --net-policy "$work/real.policy" --credential-env txwtf=TXWTF_TOKEN \
   --relay "grpc://127.0.0.1:$st" --relay-room standup --relay-credential txwtf --frames 2400 \
   --width 220 --height 60 app.ari --instance "$txwtf" --open_admin 1 >"$out" 2>&1) || true
# the console is a window of the app's own, not an application: the menu bar (the screen's first
# line) has no "Hub admin" title of its own (one awk, no pipe: `grep | head` dies of SIGPIPE on a
# long output, which pipefail and set -e turn into the whole script stopping with no FAIL line)
bar=$(awk '!/^(ari:|relay:|")/ { print; exit }' "$out" || true)
if has "$out" "relay: joined" && has "$out" "You are: admin" && has "$out" "Hub: App Test Hub" \
   && [[ "$bar" != *"Hub admin"* ]] && ! grep -qF "which this host does not provide" "$out"; then
  pass "a TX.WTF admin: the relay admitted the sign-in, the admin console (opened as Hub admin opens it) reads the hub over room-call, and the menu bar has no Hub admin title"
else fail "the real hub: the admin console"; cat "$out"; tail -20 "$work/hub.log"; fi
grep -q "identity: .* is hubadmin (admin, op)" "$work/hub.log" \
  && pass "the hub's hook made the app's connection hubadmin (admin, op)" || fail "the hook's verdict"
# the bot's lines name the hub's TX.WTF by its host (no TXWTF_LOCAL_DOMAIN here: the public
# address's), and the admin console's TLS line the same
if grep -qF "the bot names it 127.0.0.1" "$work/hub.log" && has "$out" "Accounts on 127.0.0.1 always log in over TLS."; then
  pass "the hub names its TX.WTF by its host (SUBLEVELS_PUBLIC_ADDRESS's), in the bot's lines and the console"
else fail "the hub's TX.WTF host"; grep "accounts:" "$work/hub.log"; fi
# --- a guest: no sign-in, no credential ------------------------------------------------------------
guest() {  # guest OUT: the app as a guest of the hub
  (cd "$stage" && "$ari" snapshot --net-policy "$work/real.policy" --relay "grpc://127.0.0.1:$st" \
     --relay-room standup --frames 600 --width 200 --height 50 app.ari --instance "$txwtf" >"$1" 2>&1) || true
}
guest "$work/guest.txt"
if has "$work/guest.txt" "Hub connection: joined" && has "$work/guest.txt" "You are: guest-" \
   && has "$work/guest.txt" "[ Sign in ]" && has "$work/guest.txt" "ncuser" \
   && has "$work/guest.txt" "[>Hub<][ Hubs ][ Public hubs ][ Files ][ Messages ]" \
   && has "$work/guest.txt" "[>Chat<][ Users ][ Message of the day ][ Rules ]" && has "$work/guest.txt" " Views " \
   && has "$work/guest.txt" "Hubs: 1 (1 normal, 0 registered, 0 op)" \
   && has "$work/guest.txt" "sublevels: encrypted messages: locked" \
   && ! grep -qF "waiting for credential" "$work/guest.txt" && ! grep -qF "Create an account" "$work/guest.txt" \
   && ! grep -qF "Hub admin" "$work/guest.txt" \
   && ! grep -qF "which this host does not provide" "$work/guest.txt"; then
  pass "a guest: joined at once as guest-<hex>, the chat and users in the Hub view (the view bar, the Views menu), Sign in offered, no credential waited for"
else fail "a guest"; cat "$work/guest.txt"; fi
if "$ari" test --net-policy "$work/real.policy" --relay "grpc://127.0.0.1:$st" --relay-room standup \
     --component-path "$client" "$here/app_guest.ari" >"$work/guest-test.log" 2>&1; then
  pass "a guest renames under the hub's rules (not an online user's nick) and chats"
else fail "a guest renames and chats"; cat "$work/guest-test.log"; fi
# D18 (P2 §3): another live device holds holder7; renaming to it, which the hub may accept but the
# relay refuses, leaves the app with its old name, at the hub too.
CVC_DEVICE_ID=sublevels-app-test-holder "$ari" test --net-policy "$work/real.policy" \
  --relay "grpc://127.0.0.1:$st" --relay-room standup --component-path "$client" \
  "$here/app_hold.ari" >"$work/hold-test.log" 2>&1 &
hpid=$!
sleep 6
if "$ari" test --net-policy "$work/real.policy" --relay "grpc://127.0.0.1:$st" --relay-room standup \
     --component-path "$client" "$here/app_clash.ari" >"$work/clash-test.log" 2>&1; then
  pass "a rename the relay refuses (another live device's name) leaves the old name, app and hub"
else fail "a refused rename"; cat "$work/clash-test.log" "$work/hold-test.log"; fi
wait "$hpid" || true
# D18 (P2 §5): the app's guest is in NMDC's user list, labelled [sublevels] (its sublevels.hello),
# and NMDC users are labelled [nmdc].
"$ari" test --net-policy "$work/real.policy" --relay "grpc://127.0.0.1:$st" --relay-room standup \
  --component-path "$client" "$here/app_label.ari" >"$work/label-test.log" 2>&1 &
lpid=$!
sleep 7
(cd "$server" && "$py" - "$nm" <<'EOF' >"$work/labels.log" 2>&1) || true
import asyncio, sys
sys.path.insert(0, "tools")
from nmdc_client import Client
async def go():
    c = Client("labelcheck")
    await c.connect("127.0.0.1", int(sys.argv[1]))
    await c.login()
    try:
        while True:
            await c.read(2)
    except asyncio.TimeoutError:
        pass
    for m in c.received:
        if m.startswith("$MyINFO "):
            print(m)
asyncio.run(go())
EOF
wait "$lpid" || true
if grep -q '^\$MyINFO \$ALL [^ ]* \[sublevels\]<sublevels V:' "$work/labels.log" \
   && grep -q '^\$MyINFO \$ALL ncuser .*\[nmdc\]' "$work/labels.log"; then
  pass "NMDC lists the app's guest as a user labelled [sublevels], and NMDC users [nmdc] (D18)"
else fail "client labels in NMDC's user list"; cat "$work/labels.log" "$work/label-test.log"; fi
guest "$work/guest2.txt"
if has "$work/guest2.txt" "You are: visitor42" && has "$work/guest2.txt" "visitor42: hello as a guest" \
   && ! grep -qF "[standup]visitor42" "$work/guest2.txt"; then
  pass "a second run keeps the guest's name, and its line is in the hub's chat"
else fail "a second run: the guest's name and line"; cat "$work/guest2.txt"; fi
# Joined as a guest, then signed in (the host holds hubadmin's session): the app links its guest
# connection to the account (links.py), and the hub then treats it as hubadmin, so the admin
# console mounts with no --relay-credential and reads the hub (its calls carry the link secret).
(cd "$stage" && "$ari" snapshot --net-policy "$work/real.policy" --credential-env txwtf=TXWTF_TOKEN \
   --relay "grpc://127.0.0.1:$st" --relay-room standup --frames 2400 --width 220 --height 60 \
   app.ari --instance "$txwtf" --open_admin 1 >"$work/linked.txt" 2>&1) || true
if has "$work/linked.txt" "Signed in to ${txwtf#http://} as hubadmin" && has "$work/linked.txt" "Hub admin" \
   && has "$work/linked.txt" "Name: App Test Hub" && grep -q "links: .* is now hubadmin" "$work/hub.log"; then
  pass "a guest that signs in is linked to its account, and the admin console mounts"
else fail "a guest's link to its account"; cat "$work/linked.txt"; grep "links:" "$work/hub.log"; fi
# The app's pump (components/sublevels/nmdc_pump.ari) against this hub's NMDC address, over the
# net-* verbs (libcvc N5): tests/pump_live.ari logs in as pumpuser, says a line in the main chat
# and reads it back, and answers the private message tests/nmdc_peer.py writes it as zed2. An ari
# without the verbs (before libcvc 4.0.24) is skipped.
printf 'meta: { name: has N5, min_libcvc: 4.0.12 }\nrequires: [net-connect]\nroot:\n  - text: N5\n' >"$work/has_n5.ari"
if "$ari" check --net "$work/has_n5.ari" >/dev/null 2>&1; then
  printf 'allow tcp://127.0.0.1:%s\n' "$nm" >"$work/pump.policy"
  "$py" -I "$here/nmdc_peer.py" 127.0.0.1 "$nm" zed2 pumpuser 120 >"$work/pump-peer.log" 2>&1 &
  peer=$!
  # ari run, not ari test: a test's action counts the ticks' steps, which the pump's work spends;
  # the document quits 0 once done, or 1 with a PUMP STOPPED line after 120 s
  prc=0
  "$ari" run --net --net-policy "$work/pump.policy" --set "test.hub=dchub://127.0.0.1:$nm" \
    --component-path "$client" "$here/pump_live.ari" >"$work/pump.log" 2>&1 </dev/null || prc=$?
  peerrc=0; wait "$peer" || peerrc=$?
  if [[ $prc == 0 && $peerrc == 0 ]] && has "$work/pump.log" "PUMP online at dchub://127.0.0.1:$nm as pumpuser" \
     && has "$work/pump.log" "PUMP said a line and read it back" && has "$work/pump.log" "PUMP got zed2's message" \
     && has "$work/pump-peer.log" "got '\$To: zed2 From: pumpuser \$<pumpuser> hello back from the pump|'"; then
    pass "the app's pump on a real hub over net-*: it logs in, says a line and reads it back, and answers an NMDC user's private message"
  else fail "the app's pump on a real hub (test $prc, peer $peerrc)"; cat "$work/pump.log" "$work/pump-peer.log"; fi
else echo "app: SKIP the app's pump on a real hub (this ari has no net-* verbs: libcvc N5, 4.0.24)"; fi
# DM2: an NMDC user's private messages in the app's Messages, over room DMs through the hub's bridge,
# both ways (tests/nmdc_dms.py: a hub of its own, an NMDC client, messages_nmdc.ari in this ari).
# They need the room and chat verbs on a relay: document (transfix/libcvc#1807). An ari without
# them (before libcvc 4.0.17) runs the app with dm_nmdc.ari's optional requirements unmet: DM2 is
# off, and Messages says so. REQUIRE_DM2 (CI, whose client ari is 4.0.17): that is a failure.
if grep -q "optional requirement room-join" "$work/out-ftxui.txt"; then
  if has "$work/messages-ftxui.txt" "NMDC users' private messages need a newer libcvc"; then
    pass "NMDC users' private messages (DM2) are off on an ari with no room and chat verbs on a relay, and Messages says so"
  else fail "DM2 off: Messages' line"; cat "$work/messages-ftxui.txt"; fi
  if [[ -n "${REQUIRE_DM2:-}" ]]; then
    fail "NMDC users' private messages end to end (DM2): REQUIRE_DM2, and this ari has no room and chat verbs on a relay"
  else
    echo "app: SKIP NMDC users' private messages end to end (DM2): this ari has no room and chat verbs on a relay (transfix/libcvc#1807)"
  fi
elif "$py" -I -B "$here/nmdc_dms.py" "$prefix" "$ari" "$work/nmdc_dms" >"$work/nmdc_dms.txt" 2>&1; then
  pass "NMDC users' private messages: a room DM to the app, listed and opened with Message, the reply a \$To: back (DM2)"
else fail "NMDC users' private messages (DM2)"; cat "$work/nmdc_dms.txt"; fi
# nicotina's sign-in events (COMPONENTS.md §3.11) drive the link: each kind (tests/app_events.ari).
sed "s#@TXWTF@#$txwtf#" "$here/app_events.ari" >"$work/app_events.ari"
if "$ari" test --net-policy "$work/real.policy" --credential-env txwtf=TXWTF_TOKEN \
     --relay "grpc://127.0.0.1:$st" --relay-room standup --component-path "$client" \
     "$work/app_events.ari" >"$work/events-test.log" 2>&1; then
  pass "sign-in events: signed_in and switched link, signed_out and expired unlink, restored only when unlinked"
else fail "sign-in events"; cat "$work/events-test.log"; fi
# Two plain TX.WTF accounts, for the CLI's checks below (a user's refusal) and the token check.
account() {  # account NAME: register NAME with this run's password; prints its token and id
  local pw="Aa1#$(head -c 12 /dev/urandom | base64 | tr -dc A-Za-z0-9)"   # never echoed
  curl -fsS -o /dev/null -X POST "$txwtf/user/register" -H 'Content-Type: application/json' \
    -d "$(printf '{"username":"%s","password":"%s","verify_password":"%s","name":"%s","email":"%s@example.org"}' "$1" "$pw" "$pw" "$1" "$1")" \
    || return 1
  curl -fsS -X POST "$txwtf/user/login" -H 'Content-Type: application/json' \
    -d "$(printf '{"username":"%s","password":"%s"}' "$1" "$pw")" | "$py" -c "import sys, json
r = json.load(sys.stdin)
print(r['token'], r['user']['id'])"
}
read -r DM1_TOKEN _ < <(account dmone)
read -r DM2_TOKEN dm2_id < <(account dmtwo)
export DM1_TOKEN DM2_TOKEN
# DM3a: an NMDC user logged in with their TX.WTF password (hubadmin, over NMDCS) has their private
# messages in TX.WTF: a $To: to dmone, an account not on the hub, is in their conversation there
# (read back as dmone), and dmone's answer from TX.WTF reaches hubadmin's NMDC client as a $To:.
(cd "$server" && HUB_PW="$pw" TXWTF="$txwtf" "$py" - "$ns" "$work/hub.log" <<'EOF' >"$work/dm3a.log" 2>&1) || true
import asyncio, json, os, sys, urllib.request
sys.path.insert(0, "tools")
from nmdc_client import Client
async def poll(get, ok, seconds=10.0):
    """get() again until ok(its value), for up to SECONDS (tests/hub_wait.sh's deadline): TX.WTF keeps
    a message, a conversation or a count a moment after the call that makes it"""
    end = asyncio.get_running_loop().time() + seconds
    while True:
        v = get()
        if ok(v) or asyncio.get_running_loop().time() >= end:
            return v
        await asyncio.sleep(0.25)
def api(method, path, token, body=None):
    req = urllib.request.Request(os.environ["TXWTF"] + path, method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": "Bearer " + token,
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)
def in_log(what):
    with open(sys.argv[2], errors="replace") as f:
        return f.read().count(what)
first, up = "txwtf dms: hubadmin's conversations taken as they are", "txwtf dms: hubadmin's event socket is up"
async def go():
    before = (in_log(first), in_log(up))
    c = Client("hubadmin")
    await c.connect("127.0.0.1", int(sys.argv[1]), tls=True)
    await c.login(timeout=8, password=os.environ["HUB_PW"])
    # the hub's first look at the login's conversations, which takes them as they are (after it,
    # what comes reaches the login), and its event socket (DM3b): with the socket up the hub looks
    # only once a minute otherwise, so the answer below comes over the socket
    for _ in range(150):
        if in_log(first) > before[0] and in_log(up) > before[1]:
            break
        await asyncio.sleep(0.1)
    else:
        print("no first look" if in_log(first) == before[0] else "no event socket")
    c.send("$To: dmone From: hubadmin $<hubadmin> hello dmone from NMDC|")
    tok = os.environ["DM1_TOKEN"]
    # the conversation, then its message: each kept a moment after the $To:, the message after the
    # conversation it is in, so both are waited for
    convs = await poll(lambda: api("GET", "/social/dm/conversations?limit=50&offset=0", tok), bool)
    conv = convs[0] if convs else None
    msgs = await poll(lambda: api("GET", f"/social/dm/conversations/{conv['id']}/messages?limit=20", tok),
                      lambda ms: any(m.get("content") == "hello dmone from NMDC" for m in ms)) if conv else []
    print("kept", [m["content"] for m in msgs])
    lines = []  # everything hubadmin's client got, the bot's lines included, for a failure's log
    async def read(n):
        for _ in range(n):
            try:
                m = await c.read(timeout=1.0)
            except Exception:
                continue
            lines.append(m)
            if m.startswith("$To: hubadmin From: ") and "from TX.WTF" in m:
                return
    if conv is None:
        await read(5)
        print("no conversation for dmone")
    else:
        api("POST", f"/social/dm/conversations/{conv['id']}/messages", tok, {"content": "hi hubadmin from TX.WTF"})
        await read(40)
    for m in lines:
        print("got" if m.startswith("$To: hubadmin From: ") else "line", m[:300])
    await c.close()
asyncio.run(go())
EOF
if grep -q "^kept \['hello dmone from NMDC'\]" "$work/dm3a.log" \
   && grep -q "^got \$To: hubadmin From: sublevels .*dmone isn't on the hub" "$work/dm3a.log" \
   && grep -q '^got \$To: hubadmin From: dmone \$<dmone> hi hubadmin from TX.WTF|' "$work/dm3a.log"; then
  pass "an NMDC TX.WTF login's \$To: is its TX.WTF conversation, and the answer there comes back as a \$To: (DM3a)"
else fail "NMDC TX.WTF logins' private messages in TX.WTF (DM3a)"; cat "$work/dm3a.log"; grep -i "txwtf dms" "$work/hub.log" | tail -5; fi
# DM3b: an NMDC guest (zed, no password) is a TX.WTF guest of its own for the session, signed in by
# the hub's service account (hubadmin): its $To: to dmone is dmone's conversation with that guest,
# and dmone's answer from TX.WTF reaches zed's DC client as a $To:.
(cd "$server" && TXWTF="$txwtf" "$py" - "$nm" "$work/hub.log" <<'EOF' >"$work/dm3b.log" 2>&1) || true
import asyncio, json, os, sys, urllib.request
sys.path.insert(0, "tools")
from nmdc_client import Client
def api(method, path, token, body=None):
    req = urllib.request.Request(os.environ["TXWTF"] + path, method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": "Bearer " + token,
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)
def in_log(what):
    with open(sys.argv[2], errors="replace") as f:
        return f.read().count(what)
signed, up = "txwtf guests: zed is a TX.WTF guest", "txwtf dms: zed's event socket is up"
async def go():
    before = (in_log(signed), in_log(up))
    c = Client("zed")
    await c.connect("127.0.0.1", int(sys.argv[1]))
    await c.login(timeout=8)
    # signed in as a guest of its own, and its event socket up: the answer below comes over it
    for _ in range(150):
        if in_log(signed) > before[0] and in_log(up) > before[1]:
            break
        await asyncio.sleep(0.1)
    else:
        print("no guest" if in_log(signed) == before[0] else "no event socket")
    c.send("$To: dmone From: zed $<zed> hello dmone from a guest|")
    tok = os.environ["DM1_TOKEN"]
    conv = None
    for _ in range(20):
        await asyncio.sleep(0.5)
        for cv in api("GET", "/social/dm/conversations?limit=50&offset=0", tok):
            ms = api("GET", f"/social/dm/conversations/{cv['id']}/messages?limit=5", tok)
            if any(m.get("content") == "hello dmone from a guest" for m in ms):
                conv = cv
                break
        if conv:
            break
    if conv:
        who = api("GET", f"/social/dm/conversations/{conv['id']}/participants", tok)
        print("with", sorted(p.get("username") for p in who if p.get("username") != "dmone"))
        api("POST", f"/social/dm/conversations/{conv['id']}/messages", tok, {"content": "hi guest from TX.WTF"})
    else:
        print("no conversation for dmone")
    lines = []
    for _ in range(40 if conv else 5):
        try:
            m = await c.read(timeout=1.0)
        except Exception:
            continue
        lines.append(m)
        if m.startswith("$To: zed From: dmone ") and "from TX.WTF" in m:
            break
    for m in lines:
        print("got" if m.startswith("$To: zed From: ") else "line", m[:300])
    await c.close()
asyncio.run(go())
EOF
if grep -q "^with \['guest-" "$work/dm3b.log" \
   && grep -q '^got \$To: zed From: dmone \$<dmone> hi guest from TX.WTF|' "$work/dm3b.log"; then
  pass "an NMDC guest is a TX.WTF guest of its own for the session: its \$To: is dmone's conversation with it, and the answer comes back (DM3b)"
else fail "NMDC guests' private messages in TX.WTF (DM3b)"; cat "$work/dm3b.log"; grep -iE "txwtf (dms|guests)" "$work/hub.log" | tail -6; fi
# DM3b: what came while away. dmone writes to hubadmin, who isn't on the hub; hubadmin logs in again.
# A TX.WTF that lists the caller's own unread_count (0.7.3, cy-pca/txwtf#88): a bot PM with dmone's
# count at login, and +dms replays them as $To: from dmone and marks the conversation read. One
# without it (0.7.2): no count, and +dms says it needs a newer TX.WTF. From 0.7.3 on, which the
# recipe asks for, the counts must be there: the 0.7.2 answer is then a failure.
txwtf_counts=$("$py" -c 'import sys; from importlib.metadata import version
v = tuple(int(x) for x in version("txwtf").split("+")[0].split(".")[:3]); print(int(v >= (0, 7, 3)))' \
  2>/dev/null || echo 0)
(cd "$server" && HUB_PW="$pw" TXWTF="$txwtf" "$py" - "$ns" "$work/hub.log" <<'EOF' >"$work/dm3b-away.log" 2>&1) || true
import asyncio, json, os, sys, urllib.request
sys.path.insert(0, "tools")
from nmdc_client import Client
def api(method, path, token, body=None):
    req = urllib.request.Request(os.environ["TXWTF"] + path, method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": "Bearer " + token,
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)
def in_log(what):
    with open(sys.argv[2], errors="replace") as f:
        return f.read().count(what)
async def poll(get, ok, seconds=10.0):
    """get() again until ok(its value), for up to SECONDS (tests/hub_wait.sh's deadline): TX.WTF keeps
    a message, a conversation or a count a moment after the call that makes it"""
    end = asyncio.get_running_loop().time() + seconds
    while True:
        v = get()
        if ok(v) or asyncio.get_running_loop().time() >= end:
            return v
        await asyncio.sleep(0.25)
def mine(conv_id):  # hubadmin's own row for the conversation in its list
    return next((cv for cv in api("GET", "/social/dm/conversations?limit=50&offset=0",
                                  os.environ["TXWTF_TOKEN"]) if cv["id"] == conv_id), {})
first = "txwtf dms: hubadmin's conversations taken as they are"
async def go():
    tok = os.environ["DM1_TOKEN"]
    def with_hubadmin():  # DM3a's conversation, dmone's with hubadmin
        for cv in api("GET", "/social/dm/conversations?limit=50&offset=0", tok):
            ms = api("GET", f"/social/dm/conversations/{cv['id']}/messages?limit=20", tok)
            if any(m.get("content") == "hello dmone from NMDC" for m in ms):
                return cv
        return None
    conv = await poll(with_hubadmin, lambda cv: cv is not None)
    if conv is None:
        print("no conversation with hubadmin")
        return
    for text in ("away one", "away two"):
        api("POST", f"/social/dm/conversations/{conv['id']}/messages", tok, {"content": text})
    # hubadmin's unread count, once it has counted both (a TX.WTF without counts has no field)
    row = await poll(lambda: mine(conv["id"]), lambda r: "unread_count" not in r or (r.get("unread_count") or 0) >= 2)
    print("fields", "unread_count" in row, "unread", row.get("unread_count"))
    before = in_log(first)
    c = Client("hubadmin")
    await c.connect("127.0.0.1", int(sys.argv[1]), tls=True)
    await c.login(timeout=8, password=os.environ["HUB_PW"])
    for _ in range(150):
        if in_log(first) > before:
            break
        await asyncio.sleep(0.1)
    else:
        print("no first look")
    lines = []
    async def read(n, done=lambda m: False):
        for _ in range(n):
            try:
                m = await c.read(timeout=0.5)
            except Exception:
                continue
            lines.append(m)
            if done(m):
                return
    await read(6)  # the first look's PM, if any
    print("sent +dms")
    lines.append("--- +dms")
    c.send("$To: sublevels From: hubadmin $<hubadmin> +dms|")
    await read(40, lambda m: m.startswith("$To: hubadmin From: sublevels ")
                             and ("unread message" in m or "needs a newer" in m))
    # the read is posted after the summary line's send: the count, once it is 0
    print("after", (await poll(lambda: mine(conv["id"]), lambda r: r.get("unread_count") in (0, None))).get("unread_count"))
    for m in lines:
        print("got" if m.startswith("$To: hubadmin From: ") else "line", m[:300])
    await c.close()
asyncio.run(go())
EOF
if grep -q "^fields True unread [0-9]" "$work/dm3b-away.log"; then
  n=$(sed -n 's/^fields True unread \([0-9]*\)$/\1/p' "$work/dm3b-away.log")
  if [[ "$n" -ge 2 ]] \
     && grep -q "^got \$To: hubadmin From: sublevels \$<sublevels> While you were away: dmone ($n)\. Type +dms" "$work/dm3b-away.log" \
     && sed -n '/^line --- +dms/,$p' "$work/dm3b-away.log" | grep -q '^got \$To: hubadmin From: dmone \$<dmone> away one|' \
     && sed -n '/^line --- +dms/,$p' "$work/dm3b-away.log" | grep -q '^got \$To: hubadmin From: dmone \$<dmone> away two|' \
     && grep -q "^got \$To: hubadmin From: sublevels \$<sublevels> $n unread messages here, marked read\.|" "$work/dm3b-away.log" \
     && grep -q "^after 0$" "$work/dm3b-away.log"; then
    pass "a login is told what came while it was away, and +dms replays it and marks it read (DM3b)"
  else fail "what came while away, and +dms (DM3b)"; cat "$work/dm3b-away.log"; grep -i "txwtf dms" "$work/hub.log" | tail -5; fi
elif [[ "$txwtf_counts" != 1 ]] && grep -q "^fields False" "$work/dm3b-away.log" \
     && ! grep -q "While you were away" "$work/dm3b-away.log" \
     && grep -q '^got \$To: hubadmin From: sublevels \$<sublevels> +dms needs a newer TX.WTF on ' "$work/dm3b-away.log"; then
  pass "on a TX.WTF without unread counts: none at login, and +dms says it needs a newer one (DM3b)"
else fail "what came while away, and +dms (DM3b$([[ "$txwtf_counts" == 1 ]] && echo ": TX.WTF 0.7.3 or later lists unread_count"))"
  cat "$work/dm3b-away.log"; grep -i "txwtf dms" "$work/hub.log" | tail -5; fi
# DM3c item 5: an app guest's TX.WTF conversations (tests/app_guest_dms.ari). A hub guest names
# itself; Messages' first look signs in a TX.WTF guest of its own by the device's key (a key of this
# run's own); it links to it, staying a guest of the hub's under its own name; dmone writes to it,
# and its answer reaches dmone. Needs an ari that signs a guest's challenge (libcvc 4.0.17).
sed -e "s#@TXWTF@#$txwtf#g" -e "s#@NICOTINA@#$nicotina#g" "$here/app_guest_dms.ari" >"$work/app_guest_dms.ari"
{ cat "$work/real.policy"; printf 'credential dmone %s\n' "$txwtf"; } >"$work/guest-dms.policy"
if CVC_DEVICE_KEY_FILE="$work/device-key" DMONE_TOKEN="$DM1_TOKEN" "$ari" test \
     --net-policy "$work/guest-dms.policy" --credential-env dmone=DMONE_TOKEN \
     --relay "grpc://127.0.0.1:$st" --relay-room standup --component-path "$client" \
     "$work/app_guest_dms.ari" >"$work/guest-dms.log" 2>&1; then
  pass "an app guest's TX.WTF guest: signed in by its device key on Messages' first look, linked under its own name, and its conversation with dmone both ways (DM3c)"
else fail "an app guest's TX.WTF conversations (DM3c)"; cat "$work/guest-dms.log"; grep -iE "links:|identity:" "$work/hub.log" | tail -6; fi
# --- the shell: the hub app and nicotina's full app as catalog applications (CLIENT_UI §8.5) ---------
# Needs an ari whose mounted applications join their relay: blocks (transfix/libcvc#1715): SHELL_ARI,
# else this prefix's ari, which is skipped when it predates that (min_libcvc in shell_apps.ari),
# unless REQUIRE_SHELL is set (CI, on the pinned 4.0.14): then that is a failure.
# Three runs: nicotina signed in as an admin (hubadmin), as a plain user (dmone), and not at all.
shell_ari=${SHELL_ARI:-$ari} shell_old=0
shell_cred="txwtf.$(printf '%s' "${txwtf#*://}" | sed 's/[^A-Za-z0-9._-]/-/g')"
cp "$here/shell_apps.ari" "$stage/"
printf '{"instance": "%s", "shell": "1", "open_admin": "1"}\n' "$txwtf" >"$stage/sublevels_entry.json"
printf '{"instance": "%s"}\n' "$txwtf" >"$stage/nicotina/shell_entry.json"
printf 'allow %s\nallow http://127.0.0.1:%s\ncredential %s %s\n' "$txwtf" "$st" "$shell_cred" "$txwtf" >"$work/shell.policy"
shell_run() {  # shell_run ROLE [TOKEN_VAR]: shell_apps.ari as ROLE; 0 pass, 1 fail, 2 skip
  local cred=(); [[ -n "${2:-}" ]] && cred=(--credential-env "$shell_cred=$2")
  (cd "$stage" && "$shell_ari" test --net-policy "$work/shell.policy" "${cred[@]}" \
     --relay "grpc://127.0.0.1:$st" --relay-room standup --set "test.cred=$shell_cred" \
     --set "test.origin=$txwtf" --set "test.role=$1" shell_apps.ari >"$work/shell-$1.log" 2>&1) && return 0
  grep -qF "document requires libcvc >=" "$work/shell-$1.log" && return 2
  return 1
}
for run in "admin TXWTF_TOKEN" "user DM1_TOKEN" "guest"; do
  read -r role tok <<<"$run"
  rc=0; shell_run "$role" "$tok" || rc=$?
  case $rc in
    0) case $role in
         admin) what="nicotina's sign-in links it, the admin console calls through it, signing out unlinks" ;;
         user) what="nicotina's sign-in links it, no Hub admin offered and open_admin ignored, signing out unlinks" ;;
         *) what="a guest, no Hub admin offered and open_admin ignored" ;;
       esac
       pass "the shell, as $role: the hub app joins and mirrors beside nicotina's; $what" ;;
    2) if [[ -n "${REQUIRE_SHELL:-}" ]]; then  # CI: the pinned ari has them, so a skip is a failure
         fail "the shell: its ari predates mounted applications' relays (libcvc#1715)"
         cat "$work/shell-$role.log"; break
       fi
       echo "app: SKIP the shell (its ari predates mounted applications' relays, libcvc#1715: set SHELL_ARI)"
       shell_old=1; break ;;
    *) fail "the shell, as $role (shell_apps.ari)"; cat "$work/shell-$role.log" ;;
  esac
done
rm -f "$stage/sublevels_entry.json" "$stage/nicotina/shell_entry.json" "$stage/shell_apps.ari"
# `sublevels client` (spec #113): the hub's commands from a shell, as the signed-in user, through
# the console's own role-checked room-calls. hubadmin may; dmone, a plain user, may not.
client_cli() {  # client_cli OUT TOKEN COMMAND...: the CLI, its session from the environment
  local out=$1 tok=$2; shift 2
  (cd "$server" && env -u SUBLEVELS_USERNAME -u SUBLEVELS_PASSWORD SUBLEVELS_TOKEN="$tok" \
     SUBLEVELS_ARI="$ari" SUBLEVELS_RELAY="grpc://127.0.0.1:$st" SUBLEVELS_TXWTF_URL="$txwtf" \
     PYTHONPATH="$server/src" "$py" -m sublevels.client_cli "$@" >"$out" 2>&1)
}
w=0 b=0 f=0 n=0  # exit codes (set -e: kept, not fatal)
client_cli "$work/cli-whoami.txt" "$TXWTF_TOKEN" whoami || w=$?
client_cli "$work/cli-bans.txt" "$TXWTF_TOKEN" bans || b=$?
client_cli "$work/cli-set.txt" "$DM1_TOKEN" set topic "not yours" || f=$?
(cd "$server" && env -u SUBLEVELS_TOKEN -u SUBLEVELS_USERNAME -u SUBLEVELS_PASSWORD \
   PYTHONPATH="$server/src" "$py" -m sublevels.client_cli whoami >"$work/cli-none.txt" 2>&1) || n=$?
if [[ $w == 0 && $b == 0 && $f == 3 && $n == 2 ]] && grep -q '"admin"' "$work/cli-whoami.txt" \
   && grep -q "forbidden" "$work/cli-set.txt" && grep -q "no credential" "$work/cli-none.txt"; then
  pass "sublevels client: an admin's whoami and bans; a user forbidden; no credential, no call"
else fail "sublevels client ($w $b $f $n)"; cat "$work"/cli-*.txt; fi
# The launcher runs the shell (both applications), so it needs the shell's ari too: SHELL_ARI's
# directory on PATH (SHELL_DOC: its shell.ari, for an ari that isn't installed with one).
if [[ $shell_old == 1 ]]; then
  echo "app: SKIP sublevels-client app (the shell's ari predates libcvc#1715: set SHELL_ARI)"
else
  XDG_CACHE_HOME=$work/cache PATH="$(dirname "$shell_ari"):$prefix/bin:$PATH" bash "$client/bin/sublevels-client" app --txwtf "$txwtf" \
    --relay "grpc://127.0.0.1:$st" --room standup --nicotina "$nicotina/share/nicotina" \
    ${SHELL_DOC:+--shell-doc "$SHELL_DOC"} --credential-store "$work/launcher-store" --snapshot 600 \
    --e2ee-store "$work/launcher-e2ee" \
    ${SHELL_DOC:+-- --component-path "$(dirname "$SHELL_DOC")"} >"$work/launcher.txt" 2>&1 || true
  # the hub app's own lines (it prints each milestone) and nicotina's sign-in at this TX.WTF; the
  # shell's own dev/processes.ari is left to the host
  if has "$work/launcher.txt" "sublevels shares" && has "$work/launcher.txt" "sublevels: hub: App Test Hub" \
     && has "$work/launcher.txt" "sublevels: you are: visitor42" && has "$work/launcher.txt" "Site: < $txwtf >" \
     && has "$work/launcher.txt" "sublevels: encrypted messages: read here" \
     && ! grep -v "processes" "$work/launcher.txt" | grep -qF -e "could not be resolved" -e "unknown unit"; then
    pass "sublevels-client app from this checkout: the shell, the hub app as a guest beside nicotina's, every import resolved, the DMs' key store passed"
  else fail "sublevels-client app"; cat "$work/launcher.txt"; fi
  # The same hub found by its site (https://SITE): the fake site's discovery names this relay
  # (after a wss:// one it can't dial), its room and this TX.WTF, and the launch is the one above
  answer 200 "{\"sublevels\": \"0.3.17\", $hubpart, \"relay\": {\"urls\": [\"wss://localhost/relay-ws\", \"grpc://127.0.0.1:$st\"], \"room\": \"standup\"}, \"txwtf\": \"$txwtf\"}"
  CURL_CA_BUNDLE=$disc/cert.pem XDG_CACHE_HOME=$work/cache PATH="$(dirname "$shell_ari"):$prefix/bin:$PATH" \
    bash "$client/bin/sublevels-client" app "$dsite" --nicotina "$nicotina/share/nicotina" \
    ${SHELL_DOC:+--shell-doc "$SHELL_DOC"} --credential-store "$work/launcher-store" --snapshot 600 \
    --e2ee-store "" ${SHELL_DOC:+-- --component-path "$(dirname "$SHELL_DOC")"} >"$work/launcher-site.txt" 2>&1 || true
  if has "$work/launcher-site.txt" "$dsite (Fake Hub, sublevels 0.3.17): relay grpc://127.0.0.1:$st, room standup, TX.WTF $txwtf" \
     && has "$work/launcher-site.txt" "sublevels: hub: App Test Hub" && has "$work/launcher-site.txt" "Site: < $txwtf >" \
     && grep -qxF "allow $dsite" "$work/cache/sublevels-client/stage/policy"; then
    pass "sublevels-client https://SITE: its discovery's relay, room and TX.WTF, the shell and the hub app joined as above, the site allowed and given no credential"
  else fail "sublevels-client https://SITE"; cat "$work/launcher-site.txt"; fi
  # The shell's bar is Apps, Settings, Help, Windows (libcvc 4.0.14, SH19), each running application
  # a submenu of Apps. The Views menu is role: app, so Apps › sublevels holds its items straight in
  # it, then the shell's commands for the hub app, with no Views submenu and no Quit but the
  # shell's. The shell's Launcher and Settings windows closed, as nicotina's tests/shell.sh has them.
  XDG_CACHE_HOME=$work/cache PATH="$(dirname "$shell_ari"):$prefix/bin:$PATH" bash "$client/bin/sublevels-client" app --txwtf "$txwtf" \
    --relay "grpc://127.0.0.1:$st" --room standup --nicotina "$nicotina/share/nicotina" \
    ${SHELL_DOC:+--shell-doc "$SHELL_DOC"} --credential-store "$work/launcher-store" --snapshot 300 \
    --e2ee-store "" -- --set tree.launcher.open=0 --set tree.settings.open=0 --click Apps --click "sublevels ▸" \
    ${SHELL_DOC:+--component-path "$(dirname "$SHELL_DOC")"} >"$work/launcher-menu.txt" 2>&1 || true
  item() { grep -qE "│ $1 +│" "$work/launcher-menu.txt" || { echo "  (no menu item '$1')"; return 1; }; }
  if item Hub && item "Public hubs" && item Files && item Messages && item "Restart sublevels" \
     && item "Quit sublevels" && has "$work/launcher-menu.txt" "${txwtf#http://} ▸" \
     && ! grep -qF "Views ▸" "$work/launcher-menu.txt" && ! grep -qE "│ Quit +│" "$work/launcher-menu.txt"; then
    pass "the shell's Apps › sublevels: the Views menu's items straight in it (role: app), then the shell's Quit sublevels; nicotina's app titled by its site's host"
  else fail "the shell's Apps › sublevels"; cat "$work/launcher-menu.txt"; fi
fi
# No hub, nor anything else here, wrote to the user's own data directory (DM2's hub once did:
# ~/.local/share/sublevels/sublevels.sqlite3): no log or output of this run names it
if grep -rlF "$realdata/" "$work" --include="*.log" --include="*.txt" >"$work/realdata.lst" 2>/dev/null; then
  fail "a hub or a case used the user's own data directory ($realdata)"; cat "$work/realdata.lst"
else pass "no hub or case touched the user's own data directory, every hub's data under this run's own"; fi
settings_kept
if grep -qF -e "$TXWTF_TOKEN" -e "$DM1_TOKEN" -e "$DM2_TOKEN" -e "$pw" "$out" "$work/hub.log" "$work"/cli-*.txt \
     "$work/dm3a.log" "$work/dm3b.log"; then fail "a session token or the service account's password was printed"; else
  pass "the session tokens and the service account's password appear in no output"; fi
exit "$failed"
