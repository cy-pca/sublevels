#!/usr/bin/env bash
# client/tests/run.sh PREFIX: the sublevels client's tests (docs/CLIENT_UI.md: every view is done
# only when an `ari snapshot` test covers it, in FTXUI and tvision, plus arigl).
#
#   1. ari test: core.ari, and the admin adapters' logic over the fake adapter (admin_actions.ari);
#   2. ari snapshot of the admin console over the fixture, every tab, in FTXUI and in tvision,
#      each checked for what that tab must show;
#   3. arigl snapshot of the same in a window (needs DISPLAY, e.g. cvcpkg's Xvfb with Mesa);
#   4. with ARISRVX set (an arisrvx binary): a real hub, and the native adapter against it
#      (admin_native.ari), with the admin token handed to the host as a credential; and over its
#      relay, which scopes reads, two hub accounts' and a guest's view of Files' pushed results
#      (files_scope.ari, FU2c part 2), and a guest's view of the hub, on a hub that takes guests
#      and one for registered users only (guest_view.ari).
#
# PREFIX holds ari (and arigl for step 3) and, for step 4, cvcpkg's python3.12. ARI names another
# ari, with its arigl beside it: the client's own prefix (server/ci/install.sh's ROOT/client), whose
# libcvc may be newer than the hub's. Every step prints PASS or FAIL; the exit status is the number
# of failures.
set -uo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
client=$(cd "$here/.." && pwd)
prefix=${1:?usage: run.sh PREFIX}
ari=${ARI:-$prefix/bin/ari}
arigl=$(dirname "$ari")/arigl
work=$(mktemp -d)
fails=0
pass() { echo "client: PASS $*"; }
fail() { echo "client: FAIL $*"; fails=$((fails + 1)); }

# 1. the logic
# (a key store: messages_view.ari loads Messages' encrypted conversations, whose e2ee-* verbs are
# optional, and a host without them warns)
if "$ari" test --net --e2ee-store "$work/e2ee-test" --component-path "$client" "$here/core.ari" \
     "$here/admin_actions.ari" "$here/files_view.ari" "$here/messages_view.ari" "$here/hubs_view.ari" \
     "$here/public_hubs_view.ari" "$here/app_hello_counts.ari" "$here/nav_view.ari" "$here/me_signin.ari" \
     >"$work/test.log" 2>&1; then
  pass "ari test (core, admin actions, files, messages, hubs, public hubs and favorites, the hello's hub counts, the view bar, a refused name's Sign in)"
else
  fail "ari test"; cat "$work/test.log"
fi

# The discovery client (P13 §10), with no network: https://hub.example.net is the one origin the
# policy names
if "$ari" test --net-allow https://hub.example.net --component-path "$client" "$here/discovery.ari" \
     >"$work/discovery.log" 2>&1; then
  pass "ari test (discovery)"
else
  fail "ari test (discovery)"; cat "$work/discovery.log"
fi

# Public hubs on no sublevels hub: the public site asked by a process of its own, so nothing waits
# for it (the site a test host the policy allows and nothing answers for)
if "$ari" test --net-allow https://hub.example.net --component-path "$client" "$here/public_fetch.ari" \
     >"$work/public-fetch.log" 2>&1; then
  pass "ari test (the public lists, not waited for)"
else
  fail "ari test (the public lists, not waited for)"; cat "$work/public-fetch.log"
fi

# The vanilla adapter (components/sublevels/nmdc.ari, P13) against scripted hubs, with no network.
# It needs libcvc's code pages and bit operations (LA, transfix/libcvc#1986): an older ari is skipped.
printf 'meta: { name: has LA, min_libcvc: 4.0.12 }\nrequires: [bit-xor, bytes.from-list]\nroot:\n  - text: LA\n' \
  >"$work/has_la.ari"
if "$ari" check "$work/has_la.ari" >/dev/null 2>&1; then
  if "$ari" test --net-allow https://hub.example.net --component-path "$client" "$here/nmdc_adapter.ari" \
       >"$work/nmdc.log" 2>&1; then
    pass "ari test (nmdc adapter)"
  else
    fail "ari test (nmdc adapter)"; cat "$work/nmdc.log"
  fi
  # the app's pump (components/sublevels/nmdc_pump.ari) over fake sockets; against a real hub, app.sh
  if "$ari" test --net-allow https://hub.example.net --component-path "$client" "$here/nmdc_pump.ari" \
       >"$work/nmdc-pump.log" 2>&1; then
    pass "ari test (the app's pump)"
  else
    fail "ari test (the app's pump)"; cat "$work/nmdc-pump.log"
  fi
else
  echo "client: SKIP the nmdc adapter and the app's pump (this ari has no code pages or bit operations: libcvc LA)"
fi
# the pump where there are no sockets, as on the web page: run with no network verbs at all
if "$ari" test --component-path "$client" "$here/pump_no_sockets.ari" >"$work/pump-no-sockets.log" 2>&1; then
  pass "ari test (the app's pump with no sockets)"
else
  fail "ari test (the app's pump with no sockets)"; cat "$work/pump-no-sockets.log"
fi

# 2. every tab, in both terminal backends: TAB|what it must show|...
checks=(
  "Hub|Name: Example Hub|Transport: auto|New topic: [the example topic]|Hub accounts' passwords need TLS: false|Warning for a password over plain NMDC: {nick}, you logged in with your password over an unencrypted connection|Accounts on hub.example.org always log in over TLS.|These two settings are for the hub's own accounts.|[ Take hub passwords over TLS only ]|[ Save warning ]"
  "Documents|Welcome to the example hub.|1. No spam."
  "Hub lists|hublist.example.org:2501|push|sent|pinger.example.org:2501|Logo: https://hub.example.org/logo.png|Category (Network): Example Network|Encoding: CP1252|Save logo"
  "Location policy|Policy: off|Set the policy|GeoLite2 loaded: true"
  "Bans|ip:203.0.113.7|net:198.51.100.0/24|permanent|spamming"
  "Logs|Operator log|topic|dave|erin|closed by the client"
  "Live|Users online: 4|Total share: 6.0 GB|Largest share: 5.0 GB, alice|Sharing nothing: 1|London, England, GB|AS64500 Example Net|(unknown)|Clone groups: 0|10.0.0.9"
  "Analytics|[ Day ]|Window: 1h at 10s from 2027-01-15T07:00:00Z|Logins in the window: 6|Session length, median: 10m 00s|90th percentile: 30m 00s|Users online and peak|Users by country"
  "Users online|alice|81.2.69.1|GB|joe|admin|Selected: nobody"
  "People|Find (a nick|alice|guest|online|account|Registered accounts|Machines (client ids)|Logins, newest first"
  "Geography|Online now: 4|London|GB|Logins in the period|By city|By network (ASN|Example Net"
)
for backend in ftxui tvision; do
  for c in "${checks[@]}"; do
    IFS='|' read -r tab want <<<"${c%%|*}|${c#*|}"
    out=$work/$backend-${tab// /_}.txt
    "$ari" snapshot --net --backend "$backend" --component-path "$client" --frames 8 \
      --width 140 --height 44 "$here/admin_view.ari" --tab "$tab" >"$out" 2>&1
    missing=()
    IFS='|' read -ra wants <<<"$want"
    for w in "${wants[@]}"; do grep -qF -- "$w" "$out" || missing+=("$w"); done
    # ari's own warnings (the Hub tab shows the hub's plain-password warning text as a setting)
    if grep -q "ari: warning" "$out"; then missing+=("(a warning)"); fi
    if [[ ${#missing[@]} -eq 0 ]]; then pass "$backend: $tab"
    else fail "$backend: $tab: missing ${missing[*]}"; cat "$out"; fi
  done
done
# The hub view (C2): every tab, in both terminal backends, over what a hub publishes.
hub_checks=(
  "Chat|Hub: Example Hub|Topic: the example topic|Users online: 5|Shared: 5.0 GiB|alice: hello everyone|@mod"
  "Users|pick|nick|5.0 GiB|EiskaltDC++|GB|DE|bot|op"
  "Users (op)|Picked: alice|Reason|Ban for|[ Kick ]|[ Redirect ]|[ Ban ]|[ Info ]"
  "Users (picked)|User: alice|Client: EiskaltDC++ 2.6.4|Tag: <EiskaltDC++ V:2.6.4,M:A,H:1/0/2,S:5>|Connection: LAN(T3)|E-mail: alice@example.org|Share (bytes): 5368709120|Slots: 5|Hubs: 1/0/2"
  "Message of the day|Welcome to the example hub.|Be kind."
  "Rules|1. No spam.|2. Share something."
)
for backend in ftxui tvision; do
  for c in "${hub_checks[@]}"; do
    IFS='|' read -r tab want <<<"${c%%|*}|${c#*|}"
    out=$work/hub-$backend-${tab// /_}.txt
    "$ari" snapshot --backend "$backend" --component-path "$client" --frames 8 \
      --width 140 --height 60 "$here/hub_view.ari" --tab "${tab%% (*}" \
      $([[ "$tab" == *" (op)" ]] && echo --roles op) $([[ "$tab" == *" (picked)" ]] && echo --pick alice) \
      >"$out" 2>&1
    missing=()
    IFS='|' read -ra wants <<<"$want"
    for w in "${wants[@]}"; do grep -qF -- "$w" "$out" || missing+=("$w"); done
    if grep -q "warning" "$out"; then missing+=("(a warning)"); fi
    if [[ ${#missing[@]} -eq 0 ]]; then pass "$backend: hub view, $tab"
    else fail "$backend: hub view, $tab: missing ${missing[*]}"; cat "$out"; fi
  done
done

# Public hubs (LAYOUT §9, docs/CLIENT_MULTIHUB.md §5): a first-time user's way to a hub from a list,
# a step a case, at 80x24 (and once at 220x40), in both terminal backends.
# CASE|ARGS|SIZE|what it must show|...; a want starting with ! must not show.
public_checks=(
  "the tab opened, a list shown|||Lists from Example Hub (the hub you're on), fetched|List: < lists.example >|Select a hub and press Enter, or Connect, to join it.|3 of 3 hubs|paladin|wintermute|120 users · US · sharing 3.0 TiB · TLS, keyprint SHA256/PALADINKEY|[ Copy address ][ Connect ][ Add to favorites ]|This client can't connect to NMDC hubs until its libcvc update.|Use Copy address to open a hub in another DC client."
  "with the adapter's pump: Connect leads|--ready 1||[ Connect ][ Copy address ][ Add to favorites ]|!This client can't connect"
  "on no sublevels hub: the public lists|--nohub 1||Lists from thistledown.sublevels.net, fetched|You're on no sublevels hub, so these are its public lists.|3 of 3 hubs"
  "a hub with no lists|--empty 1||Example Hub (the hub you're on) has no public lists configured.|!List: <"
  "wide, with the favorites|--ready 1|220x40|nmdcs://paladin.example.net:4111|Favorite hubs (this device): never a password.|[ Connect ] [ Edit ] [ Remove ]|wintermute|connects|asks for a pass|!Favorites last until you close the app"
  "in a shell, the favorites kept on this device too|--ready 1 --shell 1||Favorite hubs (this device): never a password.|A hub that asks for one asks each time you connect.|!Favorites last until you close the app"
  "alone, the favorites kept on this device|--ready 1||Favorite hubs (this device): never a password.|A hub that asks for one asks each time you connect.|!Favorites last until you close the app"
)
for backend in ftxui tvision; do
  for c in "${public_checks[@]}"; do
    IFS='|' read -r what args size want <<<"$c"
    size=${size:-80x24}
    out=$work/public-$backend-$(printf '%s' "$what" | tr -c 'A-Za-z0-9' _).txt
    # shellcheck disable=SC2086 # ARGS are words
    "$ari" snapshot --backend "$backend" --net --component-path "$client" --frames 10 --width "${size%x*}" \
      --height "${size#*x}" "$here/public_hubs_view.ari" $args >"$out" 2>&1
    missing=()
    IFS='|' read -ra wants <<<"$want"
    for w in "${wants[@]}"; do
      if [[ "$w" == !* ]]; then grep -qF -- "${w#!}" "$out" && missing+=("(not) ${w#!}")
      else grep -qF -- "$w" "$out" || missing+=("$w"); fi
    done
    if grep -q "warning" "$out"; then missing+=("(a warning)"); fi
    if [[ ${#missing[@]} -eq 0 ]]; then pass "$backend: Public hubs, $what"
    else fail "$backend: Public hubs, $what: missing ${missing[*]}"; cat "$out"; fi
  done
done

# The Hubs tab and a plain hub's view as a first-time user meets them (docs/CLIENT_MULTIHUB.md §5,
# P13), at 80x24: no hubs yet, a hub connecting, refused, waiting for the user while they look
# elsewhere, the interim line, and the view a run starts on. CASE|ARGS|what it must show|...; a
# want starting with ! must not show.
hubs_ux_checks=(
  "no hubs yet|--view hubs --none 1|No other hubs yet.|Pick one from Public hubs, or type an address in Quick connect.|[ Public hubs ]|!name state status"
  "the interim at Quick connect|--view hubs --none 1|Quick connect (dchub://, nmdcs://, or host:port)|This client can't connect to NMDC hubs until its libcvc update.|Use Copy address to open a hub in another DC client."
  "a hub connecting|--view hub --hub dchub___new_example_net_411 --prompts 1|Connecting as guest-1a2b…|Reconnect as|!a name picked for you|!with no TX.WTF site"
  "a hub closing, its private messages|--view pms --hub dchub___closing_example_net_411 --prompts 1|Closing: the hub closed the connection; reading what it sent first.|!Write: ["
  "a hub refused|--view hub --hub dchub___taken_example_net_411 --prompts 1|The hub refused the nick joe. It said: That nick is taken.|It won't connect again by itself.|[ Reconnect ]|Change nick|[ Reconnect as ]"
  "a hub waiting for you|--view hubs --prompts 1|Locked Example asks for your password, and 1 more [ Show ]|Locked  login"
  "the start: the launch sublevels hub|--view hubs --none 1 --start relay|Starts on Hub"
  "the start: the command line's first hub|--view hubs --none 1 --start addresses|Starts on Hub (dchub___first_example_net_411)"
  "the start: favorites that connect at start|--view hubs --none 1 --start favorites|Starts on Hubs"
  "the start: nothing given|--view hubs --none 1 --start nothing|Starts on Public hubs"
)
for backend in ftxui tvision; do
  for c in "${hubs_ux_checks[@]}"; do
    IFS='|' read -r what args want <<<"$c"
    out=$work/hubsux-$backend-$(printf '%s' "$what" | tr -c 'A-Za-z0-9' _).txt
    # shellcheck disable=SC2086 # ARGS are words
    "$ari" snapshot --backend "$backend" --component-path "$client" --frames 8 --width 80 --height 24 \
      "$here/hubs_view.ari" $args >"$out" 2>&1
    missing=()
    IFS='|' read -ra wants <<<"$want"
    for w in "${wants[@]}"; do
      if [[ "$w" == !* ]]; then grep -qF -- "${w#!}" "$out" && missing+=("(not) ${w#!}")
      else grep -qF -- "$w" "$out" || missing+=("$w"); fi
    done
    if grep -q "warning" "$out"; then missing+=("(a warning)"); fi
    if [[ ${#missing[@]} -eq 0 ]]; then pass "$backend: hubs at 80x24, $what"
    else fail "$backend: hubs at 80x24, $what: missing ${missing[*]}"; cat "$out"; fi
  done
done

# Many hubs at once (docs/CLIENT_MULTIHUB.md §4): the Hubs view with the relay's hub beside the
# plain ones, two plain hubs' views with their kind lines, and a hub asking for a password and one
# redirecting (P13 §2, §8). VIEW|ARGS|what it must show|...
hubs_checks=(
  "hubs|--view hubs --relay 1|Hubs: 4 (2 normal, 1 registered, 1 op)|Quick connect|[ Connect ]|Select a hub and press Enter, or Open, to show it.|Example Hub|(this hub's relay)|Gone Example|the hub didn't answer|disconnected|NMDC: Verlihub 1.7.0.0|registered|nmdcs://ptoka.example.org:411|op|sublevels, over NMDC"
  "verli|--view hub --hub dchub___verli_example_net_411|Verli Example is an NMDC hub (Verlihub 1.7.0.0) with no TX.WTF site: Messages from accounts, calls and TX.WTF storage are off there.|Hub: Verli Example|Topic: a Verlihub|alice: hello everyone|@mod"
  "thistle2|--view hub --hub dchub___thistle2_example_411|Thistle Two is a sublevels hub, on NMDC here: room DMs, Files through the hub and Hub admin need its relay, which comes later.|Hub: Thistle Two"
  "locked|--view hub --hub dchub___locked_example_net_411 --prompts 1|The hub asks for the password of joe. This hub takes the password without TLS.|Password|[ Send ]"
  "users|--view hub --hub dchub___verli_example_net_411 --tab Users|This hub's user table waits on a fix in libcvc (transfix/libcvc#2016).|The Chat tab lists everyone beside the chat"
  "pms|--view pms --hub dchub___verli_example_net_411|Private messages, kept in this client only while it runs|Write to|[ Open ]|alice|bob|With: alice|alice: are you on the other hub too?|joe: yes, as joe"
  "closing|--view hub --hub dchub___closing_example_net_411 --prompts 1|Closing: the hub closed the connection; reading what it sent first.|!Say: ["
  "saying|--view hub --hub dchub___verli_example_net_411|Say: ["
  "moving|--view hub --hub dchub___moving_example_net_411 --prompts 1|The hub asks you to move to dchub://new.example.org:411. It said: This hub has moved.|[ Follow ]|[ Don't follow ]"
)
for backend in ftxui tvision; do
  for c in "${hubs_checks[@]}"; do
    IFS='|' read -r name args want <<<"$c"
    out=$work/hubs-$backend-$name.txt
    # shellcheck disable=SC2086 # ARGS are words
    "$ari" snapshot --backend "$backend" --component-path "$client" --frames 8 --width 220 \
      --height 30 "$here/hubs_view.ari" $args >"$out" 2>&1
    missing=()
    IFS='|' read -ra wants <<<"$want"
    for w in "${wants[@]}"; do
      if [[ "$w" == !* ]]; then grep -qF -- "${w#!}" "$out" && missing+=("(not) ${w#!}")
      else grep -qF -- "$w" "$out" || missing+=("$w"); fi
    done
    if grep -q "warning" "$out"; then missing+=("(a warning)"); fi
    if [[ ${#missing[@]} -eq 0 ]]; then pass "$backend: hubs, $name"
    else fail "$backend: hubs, $name: missing ${missing[*]}"; cat "$out"; fi
  done
done
# A name the hub refuses for want of a sign-in (me.ari's sl_me_name_line), at 80x24: the hub's words
# with Sign in under them; none for any other refusal. In the shell (nicotina's app signs in there),
# which window, by the site's host as the catalog titles it, and the Windows menu's path to it.
# NAME|ARGS|what must show|...; a !TEXT must not.
signin_why="The nick HubAdmin belongs to a registered account. Choose another nick, or sign in on the sublevels app."
signin_checks=(
  "offer|--signin 1|[ Sign in ]|!Sign in in the|!(Windows ›"
  "other||![ Sign in ]|!Sign in in the"
  "shell|--signin 1 --shell 1|Sign in in the thistledown.sublevels.net window, then try the name again.|(Windows › nicotina › thistledown.sublevels.net › Sign in)|![ Sign in"
  "shell, another site|--signin 1 --shell 1 --instance https://Hub.Example.ORG:443|Sign in in the hub.example.org window, then try the name again.|(Windows › nicotina › hub.example.org › Sign in)"
  "shell, another refusal|--shell 1|!Sign in in the|!(Windows ›|![ Sign in"
)
for backend in ftxui tvision; do
  for c in "${signin_checks[@]}"; do
    IFS='|' read -r name args want <<<"$c"
    out=$work/signin-$backend-$(printf '%s' "$name" | tr -c 'A-Za-z0-9' _).txt
    # shellcheck disable=SC2086 # ARGS are words
    "$ari" snapshot --net --backend "$backend" --component-path "$client" --frames 4 --width 80 \
      --height 24 "$here/me_signin.ari" --error "$signin_why" $args >"$out" 2>&1
    missing=()
    IFS='|' read -ra wants <<<"$want"
    for w in "The nick HubAdmin belongs to a registered account" "${wants[@]}"; do
      if [[ $w == '!'* ]]; then grep -qF -- "${w#!}" "$out" && missing+=("(not) ${w#!}")
      else grep -qF -- "$w" "$out" || missing+=("$w"); fi
    done
    if grep -q "warning" "$out"; then missing+=("(a warning)"); fi
    if [[ ${#missing[@]} -eq 0 ]]; then pass "$backend: a refused name, $name"
    else fail "$backend: a refused name, $name: missing ${missing[*]}"; cat "$out"; fi
  done
done

# The view bar (components/sublevels/nav.ari): a button a view, the one shown pressed in ("[>Hubs<]"
# in both terminal backends) and the rest raised, at 80x24: each view shown in turn has exactly one
# pressed, its own; the counts beside their buttons; an admin's bar with both counts inside the
# frame; a hub view's own buttons. In a terminal they are words (the emoji are arigl's, below).
for backend in ftxui tvision; do
  for view in Hub Hubs "Public hubs" Files Messages; do
    out=$work/nav-$backend-${view// /_}.txt
    "$ari" snapshot --backend "$backend" --component-path "$client" --frames 6 --width 80 --height 24 \
      "$here/nav_view.ari" --view "$view" >"$out" 2>&1
    bar=$(grep -F "[ Files ]" "$out" || grep -F "[>Files<]" "$out" || true)
    pressed=$(grep -o '\[>[^<]*<\]' <<<"$bar" | tr '\n' '|')
    if [[ "$pressed" == "[>$view<]|" && "$bar" == *"Hub"*"Hubs"*"Public hubs"*"Files"*"Messages"* ]] \
       && ! grep -q "warning" "$out"; then
      pass "$backend: the view bar, $view pressed and only it"
    else fail "$backend: the view bar, $view: pressed ${pressed:-none}"; cat "$out"; fi
  done
done
nav_checks=(
  "the counts|--view Hubs --waiting 2 --unread 3|[ Hub ][>Hubs<](2 waiting)[ Public hubs ][ Files ][ Messages ](3)|![ Admin ]"
  "an op or an admin|--view Files --admin 1|[ Hub ][ Hubs ][ Public hubs ][>Files<][ Messages ][ Admin ]"
  "an admin, both counts, in 80 columns|--view Hubs --waiting 9 --unread 12 --admin 1|[ Hub ][>Hubs<](9 waiting)[ Public hubs ][ Files ][ Messages ](12)[ Admin ] │"
  "an admin, two-digit counts, in 80 columns|--view Hubs --waiting 12 --unread 12 --admin 1|[ Hub ][>Hubs<](12)[ Public hubs ][ Files ][ Messages ](12)[ Admin ]"
  "a hub view's own, Chat when unset|--view Hub|[>Chat<][ Users ][ Message of the day ][ Rules ]|Hub tab: Chat"
  "a hub view's own, Rules|--view Hub --hubtab Rules|[ Chat ][ Users ][ Message of the day ][>Rules<]"
)
for backend in ftxui tvision; do
  for c in "${nav_checks[@]}"; do
    IFS='|' read -r what args want <<<"$c"
    out=$work/nav-$backend-$(printf '%s' "$what" | tr -c 'A-Za-z0-9' _).txt
    # shellcheck disable=SC2086 # ARGS are words
    "$ari" snapshot --backend "$backend" --component-path "$client" --frames 6 --width 80 --height 24 \
      "$here/nav_view.ari" $args >"$out" 2>&1
    missing=()
    IFS='|' read -ra wants <<<"$want"
    for w in "${wants[@]}"; do
      if [[ "$w" == !* ]]; then grep -qF -- "${w#!}" "$out" && missing+=("(not) ${w#!}")
      else grep -qF -- "$w" "$out" || missing+=("$w"); fi
    done
    if grep -q "warning" "$out"; then missing+=("(a warning)"); fi
    if [[ ${#missing[@]} -eq 0 ]]; then pass "$backend: the view bar, $what"
    else fail "$backend: the view bar, $what: missing ${missing[*]}"; cat "$out"; fi
  done
done

# Files (CLIENT_FILES FU1): each sub-tab in the app's main window under app.ari's own header, at
# 80x24 (the 900x620 window, as the app opens it) and 140x44 (the window as wide as the terminal,
# --wide 1), in both terminal backends, over 120 results with real-length names, 39 downloads and
# 56 finished files; an account that can only search, and a guest. VIEW|SIZE|what it must show|...:
# VIEW is a sub-tab, or `search` or `guest` (--who), or `home` and `home-search`: Finished, and an
# account that can only search, signed in at a federated-style home site (--home), whose host the
# header and Files name instead of the hub's (Joe, 2026-12-12); a !TEXT must not show. At 80 columns a table
# shows its first columns (Search: name, size and users) and cuts the rest at the window's edge,
# its pager and actions on a line above it. No render may say NMDC, TTH, tag=Name, an exception's
# class or libcvc's own text for a call that failed.
files_checks=(
  "Search|80x24|Find: [dark side of the moon flac|Type: < Any type >|Size: < At least >|[ Search ]|[ Clear ]|Searching… 120 files from 8 users|[ < ]1-7 of 120[ > ]|[ Download ]|[ Other copies ]|name|size|users|- The Great Gig in the Sky.flac|29.0 MiB|2, 1 free|Files: 2 downloading, 14 %|1 finished|!audio|!Remaster]"
  "Search|140x44|type|folder|audio|…he Moon [2011 Remaster]|Folder: Music/Lossless/Pink Floyd/1973 - The Dark Side of the Moon [2011 Remaster]|Who has it: alice, bob (1 free slot)|File hash: LWPNACQDBZRYXW3VHJVCJ64QBZNGHOHHHZWCBBB101"
  "Transfers|80x24|Download into: [/Downloads]|[ Save ]|[ < ]1-7 of 39[ > ]|[ Retry now ]|[ Remove… ]|Downloading from 4 users|21 % of 57.2 MiB|No free slot, retry in 9 min|Queued #1|Failed: nobody has it any more|Failed: It took too long|!204.7 KiB/s"
  "Transfers|140x44|speed|time left|1.2 MiB/s|204.7 KiB/s|36 s|Status: No free slot, retry in 9 min|From: frank (no free slot), grace (couldn't connect)|Tried: 2 times|Uploads: 1 of 3 slots in use, 2 waiting|who|carol|Music/Album/01 Intro.flac|9.0 MiB of 22.0 MiB|1.0 MiB/s|uploading|file list"
  "Finished|80x24|Signed in to hub.example.org as tfx|Your storage on hub.example.org: 1.1 of 2.0 GiB used (60 %)|56 files, 14.9 GiB (the newest 60 of 75)|[ < ]1-7 of 56[ > ]|[ Save… ]|[ Delete… ]|finished (UTC)|2026-12-11 09:15|252.7 MiB|alice, bob|Pink Floyd - …Gig in the Sky.flac"
  "Finished|140x44|folder|…The Dark Side of the Moon|Finished (UTC): 2026-12-10 02:12|In: /Downloads/Music/Pink Floyd/1973 - The Dark Side of the Moon|[ Clear the list ]"
  "Share|80x24|Files you share here can be found and downloaded by anyone on this hub.|Your share: 412 files, 3.2 GiB, open to everyone on this hub|Left out: 3 files whose names can't be shared; 1 file that couldn't be read.|name in your share|Family trip (2019)|sublevels:downloads|Tag: [music|Name: [Music|[ Add ]|[ Rename ]|[ Remove ]|your tags|363 files"
  "Share|140x44|photos-from-the-2019-family-trip|Nothing is shared until you add it.|name in your share|left out|state|3 left out|ready|2.7 GiB|[ Refresh ]|your tags|41 files|Music: left out 3 files whose names can't be shared.|!TX.WTF tag|!Getting your share ready"
  "Browse|80x24|(*) Browse|alice: /|[ Up ]|[ Refresh ]|alice: 4 files, 355 B (as of 2 minutes ago)|Find in this list:|[ Download folder ]|Music/|3 files|readme.txt"
  "Browse|140x44|( ) Search  (*) Browse  ( ) Transfers|Music/|350 B|readme.txt|!Getting alice"
  "search|80x24|You can search here. To download, sign in to hub.example.org|[ Search ]|Searching… 120 files from 8 users|!( ) Transfers|!Files: |![ Download ]"
  "search|140x44|You can search here. To download, sign in to hub.example.org: files go to|folder|Pick a file to see more about it.|!Double-click|!( ) Transfers|![ Download ]"
  "guest|80x24|Sign in to search other people's files and download them.|!( ) Search|![ Search ]|!Files: "
  "guest|140x44|Sign in to search other people's files and download them.|!( ) Search|![ Search ]"
  "home|80x24|Signed in to home.example.net as tfx|Your storage on home.example.net: 1.1 of 2.0 GiB used (60 %)|!hub.example.org as|!storage on hub.example.org"
  "home-search|140x44|Signed in to home.example.net as tfx|To download, sign in to home.example.net: files go to|!sign in to hub.example.org"
)
for backend in ftxui tvision; do
  for c in "${files_checks[@]}"; do
    IFS='|' read -r view size want <<<"$c"
    out=$work/files-$backend-$view-$size.txt
    who=account tab=$view home=
    [[ $view == search || $view == guest ]] && who=$view tab=Search
    [[ $view == home ]] && tab=Finished home=https://home.example.net
    [[ $view == home-search ]] && who=search tab=Search home=https://home.example.net
    wide=; [[ $size == 140x44 ]] && wide=1
    "$ari" snapshot --net --backend "$backend" --component-path "$client" --frames 8 \
      --width "${size%x*}" --height "${size#*x}" "$here/files_view.ari" --tab "$tab" --who "$who" \
      --wide "$wide" --home "$home" >"$out" 2>&1
    missing=()
    IFS='|' read -ra wants <<<"$want"
    for w in "${wants[@]}"; do
      if [[ $w == '!'* ]]; then grep -qF -- "${w#!}" "$out" && missing+=("(not) ${w#!}")
      else grep -qF -- "$w" "$out" || missing+=("$w"); fi
    done
    if grep -q "warning" "$out"; then missing+=("(a warning)"); fi
    if grep -qE 'NMDC|\bTTH\b|tag=|[A-Za-z]+Error\b|[Rr]oom-call|Http:|TX\.WTF' "$out"; then
      missing+=("(NMDC, TTH, tag=, an exception's class, libcvc's own error text or TX.WTF)"); fi
    if [[ ${#missing[@]} -eq 0 ]]; then pass "$backend: Files, $view at $size"
    else fail "$backend: Files, $view at $size: missing ${missing[*]}"; cat "$out"; fi
  done
done
# Search's details while they are written (tests/files_detail.ari): a result shown before its
# plain-hubs line is (elsewhere unset), or with none (""), draws no "On other hubs" line; with one,
# it does. None says NMDC (Files' rule, above), the line shown or not. ELSEWHERE|shown (1) or not (0).
for backend in ftxui tvision; do
  for c in "unset|0" "empty|0" "yan (Plain Hub)|1"; do
    IFS='|' read -r e want <<<"$c"
    out=$work/files-detail-$backend-${e%% *}.txt
    "$ari" snapshot --net --backend "$backend" --component-path "$client" --frames 4 --width 80 \
      --height 24 "$here/files_detail.ari" --elsewhere "$e" >"$out" 2>&1
    if grep -qF "Who has it: alice, bob (1 free slot)" "$out" && ! grep -q "warning" "$out" \
       && ! grep -q "NMDC" "$out" && [[ $(grep -c "On other hubs" "$out") == "$want" ]] \
       && { [[ $want == 0 ]] || grep -qF "On other hubs: yan (Plain Hub)" "$out"; }; then
      pass "$backend: Files, Search's details with the plain-hubs line $e"
    else fail "$backend: Files, Search's details with the plain-hubs line $e"; cat "$out"; fi
  done
done

# Messages (DM1, docs/CLIENT_DMS.md): the TX.WTF DMs of a signed-in user, from the session the app
# keeps, against client/tests/stub_dms.py (tests/messages_view.ari writes the session as nicotina's
# session.ari keeps it). Natively with a key store of the case's own; "the page" with the page's
# dm_e2ee.ari in place of the native one, as client/web/build.sh stages it, and no store.
# CASE|USER|ARGS|what it must show|...; a want starting with ! must not show.
python3 -I -B "$here/stub_dms.py" --port 0 --port-file "$work/dmport" --log "$work/dm-stub.log" \
  2>"$work/dm-stub.err" &
dm_stub=$!
for _ in $(seq 100); do [[ -s "$work/dmport" ]] && break; sleep 0.05; done
dm_url="http://127.0.0.1:$(cat "$work/dmport")"
printf 'allow %s\ncredential txwtf %s\n' "$dm_url" "$dm_url" >"$work/dm.policy"
mkdir -p "$work/page"
cp -r "$client/components" "$work/page/"
cp "$work/page/components/sublevels/dm_e2ee_web.ari" "$work/page/components/sublevels/dm_e2ee.ari"
dm_checks=(
  "the list, one unread|ada|--unread 900|4 conversations, 1 unread|● grace (Grace Hopper)|Group: Engine crew (grace, charles)|charles (Charles Babbage)|mary (Mary Somerville)|· encrypted|Messages (1)|read here, with this device's keys"
  "no conversations|ivy||No conversations yet.|Open a conversation, or Message someone|from a hub's Users tab."
  "a thread, read|ada|--unread 900 --open 900|grace (Grace Hopper)|Not encrypted: the server can read these messages.|2026-10-31 08:58  grace|Ada, did you see Charles's engine post?|2026-10-31 09:02  you|Message:|!1 unread|!Messages (1)"
  "a group, as a group|ada|--open 905|Group: Engine crew (grace, charles)|2026-10-30 17:00  charles|The mill turns again.|2026-10-30 17:05  grace"
  "encrypted, no keys on this device|ada|--open 901|End-to-end encrypted: the server sees ciphertext only.|This device has no encryption keys|nicotina (127.0.0.1) makes them|!Message:"
  "encrypted, keys here: another device's messages|ada|--open 901|2026-10-29 12:00  charles|2026-10-29 12:05  you|(sent from another device: its text is there)|Its session is on another device: write from there.|!Message:"
  "encrypted, keys here: an empty one|ada|--open 902|mary (Mary Somerville)|End-to-end encrypted|No messages yet.|Message:"
  "encrypted, the page|ada|--open 901|These messages are end-to-end encrypted|a browser keeps no keys yet|in nicotina on your computer.|Encrypted conversations stay locked in a browser|!Message:"
  "a new message while Messages isn't shown: a notification|ada|--view Hub --news 1|Notified: Message from grace: Thursday at noon, then?|Messages (1)"
  "Message offered on a TX.WTF account's row|ada|--view Hub --pick carol|User: carol|[ Message ]"
  "Message on an NMDC login's row: their TX.WTF conversation, which the hub bridges (DM3a)|ada|--view Hub --pick alice|User: alice|[ Message ]"
  "no Message for a guest's row|ada|--view Hub --pick bob|User: bob|![ Message ]"
  "Message on an NMDC guest's row with a TX.WTF guest of its own (DM3b)|ada|--view Hub --pick zed|User: zed|[ Message ]"
  "an NMDC guest's conversation, named by its nick (DM3b)|carol||1 conversation|guest-ab12 · NMDC: zed|2026-12-13 10:01"
  "no Message for your own row|carol|--view Hub --pick carol|User: carol|![ Message ]"
  "no TX.WTF session: no Message|ada|--view Hub --pick carol --out 1|User: carol|![ Message ]"
  "no TX.WTF session: no TX.WTF conversations|ada|--out 1|Sign in to 127.0.0.1 for your direct messages there.|NMDC users' private messages are here either way.|No conversations yet|!grace|!TX.WTF"
  "Message: the 1:1 made and shown|ada|--view Hub --pick carol --message 1|5 conversations|carol (Carol Shaw)|No messages yet.|Message:"
  "a plain NMDC hub's private messages, its hub as a badge|ivy|--plain 1|1 conversation, 1 unread|● zed · Plain Hub|08:03"
  "a plain NMDC hub's conversation opened|ivy|--plain 1 --open p:ph:zed|zed · Plain Hub|On Plain Hub, a plain NMDC hub: kept in this client only while it runs.|[08:03] zed: are you there?|Message:"
  "a user who refuses DMs|ada|--with 7|Couldn't start the conversation: This user doesn't take direct messages (HTTP 403)"
)
for backend in ftxui tvision; do
  for c in "${dm_checks[@]}"; do
    IFS='|' read -r what user args rest <<<"$c"
    curl -fsS -o /dev/null -X POST "$dm_url/stub/reset"
    out=$work/dm-$backend-$(printf '%s' "$what" | tr -c 'A-Za-z0-9' _).txt
    store=$work/e2ee-$backend-$(printf '%s' "$what" | tr -c 'A-Za-z0-9' _)
    dir=$client keys=(--e2ee-store "$store")
    [[ "$what" == *"the page"* ]] && dir=$work/page keys=()
    # keys here: ada's identity in the case's store, its key published at the stub (as nicotina
    # would): the tab reads with them and makes none
    if [[ "$what" == *"keys here"* ]] && ! "$ari" test --e2ee-store "$store" --net-policy "$work/dm.policy" \
         --set "test.stub=$dm_url" "$here/e2ee_keys.ari" >"$out.keys" 2>&1; then
      fail "$backend: Messages, $what: the keys"; cat "$out.keys"; continue
    fi
    # shellcheck disable=SC2086  # ARGS are words
    (cd "$here" && STUB_TOKEN="stub-dm-token-for-$user" "$ari" snapshot --backend "$backend" \
       --net-policy "$work/dm.policy" --credential-env txwtf=STUB_TOKEN --component-path "$dir" \
       "${keys[@]}" --frames 40 --width 200 --height 40 messages_view.ari --instance "$dm_url" $args \
       >"$out" 2>&1)
    missing=()
    IFS='|' read -ra wants <<<"$rest"
    for w in "${wants[@]}"; do
      if [[ "$w" == !* ]]; then grep -qF -- "${w#!}" "$out" && missing+=("(not) ${w#!}")
      else grep -qF -- "$w" "$out" || missing+=("$w"); fi
    done
    if grep -q "warning" "$out"; then missing+=("(a warning)"); fi
    if [[ ${#missing[@]} -eq 0 ]]; then pass "$backend: Messages, $what"
    else fail "$backend: Messages, $what: missing ${missing[*]}"; cat "$out"; fi
  done
done
# What the tab asked TX.WTF, across the cases: Message asked for the 1:1 with carol's account (her
# row's, 8) as the signed-in user; names came from each conversation's participants, never
# /user/profile (UserListRead, and a view counted); no key was ever made or published; and an
# encrypted conversation that stayed locked (901) was never marked read, while one opened was (902).
log=$work/dm-stub.log
if grep -q '"path": "/social/dm/conversations", "query": "other_user_id=8", "user": "ada"' "$log" \
   && grep -q '"path": "/social/dm/conversations/905/participants"' "$log" \
   && ! grep -q '"path": "/user/profile' "$log" && ! grep -q '"path": "/e2ee/keys", \|"path": "/e2ee/keys/one-time"' "$log" \
   && ! grep -q '"path": "/social/dm/conversations/901/read"' "$log" \
   && grep -q '"path": "/social/dm/conversations/902/read"' "$log"; then
  pass "Messages asked TX.WTF only for what it should: Message's POST, participants, no profile, no keys made, no read of a locked conversation"
else fail "Messages' requests"; grep -E 'other_user_id|/user/profile|/e2ee/keys|/read' "$log" | head -20; fi
kill "$dm_stub" 2>/dev/null; wait "$dm_stub" 2>/dev/null

# The op's view: the same console, read-only where the server owns the setting.
"$ari" snapshot --net --component-path "$client" --frames 8 --width 140 --height 44 \
  "$here/admin_view.ari" --tab Hub --role op >"$work/op.txt" 2>&1
if grep -qF "Name: Example Hub" "$work/op.txt" && ! grep -qF "Save topic" "$work/op.txt" \
   && ! grep -qF "Save warning" "$work/op.txt" && ! grep -qF "Take hub passwords" "$work/op.txt"; then
  pass "an op sees the settings read-only"
else
  fail "an op sees the settings read-only"; cat "$work/op.txt"
fi

# 3. arigl, in a window
if [[ -x "$arigl" && -n "${DISPLAY:-}" ]]; then
  if "$arigl" snapshot --net --component-path "$client" --frames 12 --png "$work/admin.png" \
       "$here/admin_view.ari" --tab "Users online" >"$work/arigl.log" 2>&1 && [[ -s "$work/admin.png" ]] \
       && ! grep -q "warning" "$work/arigl.log"; then
    pass "arigl snapshot (Users online)"
    [[ -n "${CLIENT_OUT:-}" ]] && cp "$work/admin.png" "$CLIENT_OUT/admin-arigl.png"
  else
    fail "arigl snapshot"; cat "$work/arigl.log"
  fi
  for view in Search Browse Transfers Finished Share search guest; do
    who=account tab=$view
    [[ $view == search || $view == guest ]] && who=$view tab=Search
    if "$arigl" snapshot --net --component-path "$client" --frames 12 --png "$work/files-$view.png" \
         "$here/files_view.ari" --tab "$tab" --who "$who" >"$work/files-arigl-$view.log" 2>&1 \
       && [[ -s "$work/files-$view.png" ]] && ! grep -q "warning" "$work/files-arigl-$view.log"; then
      pass "arigl snapshot (Files, $view, the 900x620 window)"
      [[ -n "${CLIENT_OUT:-}" ]] && cp "$work/files-$view.png" "$CLIENT_OUT/files-$view-arigl.png"
    else
      fail "arigl snapshot (Files, $view)"; cat "$work/files-arigl-$view.log"
    fi
  done
  # Public hubs with no list yet: an empty table drew a warning (its rows unset) before the UX pass
  if "$arigl" snapshot --net --component-path "$client" --frames 12 --png "$work/public-empty.png" \
       "$here/public_hubs_view.ari" --empty 1 >"$work/public-empty-arigl.log" 2>&1 \
     && [[ -s "$work/public-empty.png" ]] && ! grep -q "warning" "$work/public-empty-arigl.log"; then
    pass "arigl snapshot (Public hubs, no list: no warning)"
  else
    fail "arigl snapshot (Public hubs, no list: no warning)"; cat "$work/public-empty-arigl.log"
  fi
  # the view bar as emoji, the one shown pressed in, with the counts; and Public hubs' actions
  # (📋 Copy address, ⭐ Add to favorites, 🔌 Connect)
  if "$arigl" snapshot --component-path "$client" --frames 12 --png "$work/nav.png" \
       "$here/nav_view.ari" --view Hubs --waiting 2 --unread 3 --admin 1 >"$work/nav-arigl.log" 2>&1 \
     && [[ -s "$work/nav.png" ]] && ! grep -q "warning" "$work/nav-arigl.log"; then
    pass "arigl snapshot (the view bar, emoji)"
    [[ -n "${CLIENT_OUT:-}" ]] && cp "$work/nav.png" "$CLIENT_OUT/nav-arigl.png"
  else
    fail "arigl snapshot (the view bar)"; cat "$work/nav-arigl.log"
  fi
  if "$arigl" snapshot --net --component-path "$client" --frames 12 --png "$work/public-ready.png" \
       "$here/public_hubs_view.ari" --ready 1 >"$work/public-ready-arigl.log" 2>&1 \
     && [[ -s "$work/public-ready.png" ]] && ! grep -q "warning" "$work/public-ready-arigl.log"; then
    pass "arigl snapshot (Public hubs, a hub selected: its actions as emoji)"
    [[ -n "${CLIENT_OUT:-}" ]] && cp "$work/public-ready.png" "$CLIENT_OUT/public-ready-arigl.png"
  else
    fail "arigl snapshot (Public hubs, a hub selected)"; cat "$work/public-ready-arigl.log"
  fi
  # many hubs: the Hubs view, and a plain hub's view with its kind line
  for view in hubs verli; do
    args=(--view hubs --relay 1); [[ $view == verli ]] && args=(--view hub --hub dchub___verli_example_net_411)
    if "$arigl" snapshot --component-path "$client" --frames 12 --png "$work/hubs-$view.png" \
         "$here/hubs_view.ari" "${args[@]}" >"$work/hubs-arigl-$view.log" 2>&1 \
       && [[ -s "$work/hubs-$view.png" ]] && ! grep -q "warning" "$work/hubs-arigl-$view.log"; then
      pass "arigl snapshot (hubs, $view)"
      [[ -n "${CLIENT_OUT:-}" ]] && cp "$work/hubs-$view.png" "$CLIENT_OUT/hubs-$view-arigl.png"
    else
      fail "arigl snapshot (hubs, $view)"; cat "$work/hubs-arigl-$view.log"
    fi
  done
else
  echo "client: SKIP arigl snapshot (no arigl or no DISPLAY)"
fi

# 4. the native adapter against a real hub
if [[ -n "${ARISRVX:-}" ]]; then
  read -r st me ws ht nm dc < <(python3 -c "
import socket
ss=[socket.socket() for _ in range(6)]
[s.bind(('127.0.0.1', 0)) for s in ss]
print(*[s.getsockname()[1] for s in ss])")
  token=$(head -c 24 /dev/urandom | base64 | tr -dc A-Za-z0-9 | head -c 32)  # this run's only
  server=$(cd "$client/../server" && pwd)
  # exec: $! is the hub itself, so the kill below stops it
  (cd "$server" && exec env -u PYTHONDONTWRITEBYTECODE PYTHONNOUSERSITE=1 SUBLEVELS_HTTP_LISTEN=127.0.0.1:$ht SUBLEVELS_NMDC_LISTEN=127.0.0.1:$nm \
     SUBLEVELS_NMDCS_LISTEN=off SUBLEVELS_ADMIN_TOKEN="$token" SUBLEVELS_DATA_DIR="$work/data" \
     SUBLEVELS_PUBLIC_ADDRESS=127.0.0.1:$nm SUBLEVELS_DC_PROXY_LISTEN=127.0.0.1:$dc \
     SUBLEVELS_TXWTF=off SUBLEVELS_HUBLISTS=off "$ARISRVX" --python main.py \
     --doc share/sublevels/server.ari --state-listen 127.0.0.1:$st --media-listen 127.0.0.1:$me \
     --ws-listen 127.0.0.1:$ws --shutdown-timeout 5 >"$work/hub.log" 2>&1) &
  hub=$!
  # shellcheck source=hub_wait.sh
  . "$here/hub_wait.sh"
  wait_hub "$hub" "http://127.0.0.1:$ht/healthz" "/healthz" "$work/hub.log" || fail "the hub's start"
  printf 'allow http://127.0.0.1:%s\ncredential sublevels-admin http://127.0.0.1:%s\n' "$ht" "$ht" >"$work/policy"
  sed "s#@HUB@#http://127.0.0.1:$ht#" "$here/admin_native.ari" >"$work/admin_native.ari"
  if SUBLEVELS_CLIENT_TOKEN=$token "$ari" test --net-policy "$work/policy" \
       --credential-env sublevels-admin=SUBLEVELS_CLIENT_TOKEN --component-path "$client" \
       "$work/admin_native.ari" >"$work/native.log" 2>&1; then
    pass "the native adapter against a real hub"
  else
    fail "the native adapter against a real hub"; cat "$work/native.log"; tail -20 "$work/hub.log"
  fi
  if SUBLEVELS_CLIENT_TOKEN=$token "$ari" snapshot --net-policy "$work/policy" \
       --credential-env sublevels-admin=SUBLEVELS_CLIENT_TOKEN --component-path "$client" \
       --prefix sublevels.client --frames 10 --width 140 --height 30 \
       "$client/share/sublevels-client/admin.ari" --hub "http://127.0.0.1:$ht" >"$work/app.txt" 2>&1 \
     && grep -qF "You are: admin" "$work/app.txt" && grep -qF "Transport: engine" "$work/app.txt"; then
    pass "the admin app against a real hub"
  else
    fail "the admin app against a real hub"; cat "$work/app.txt"
  fi
  # P2 §4 without TX.WTF: a hub account signs in on the relay (its name and password the relay
  # credential, from loopback), and `sublevels client` runs the console's calls as it.
  hpw="Aa1#$(head -c 12 /dev/urandom | base64 | tr -dc A-Za-z0-9)"   # this run's only, never echoed
  py=$prefix/bin/python3.12
  printf '%s\n' "$hpw" | (cd "$server" && PYTHONPATH=src SUBLEVELS_DB_URL="sqlite:///$work/data/sublevels.sqlite3" \
    "$py" -m sublevels.nmdc.accounts add localboss --role admin >"$work/acct.log" 2>&1) || true
  # FU2c part 2's two accounts, filesa and filesb (below)
  fpw="Aa1#$(head -c 12 /dev/urandom | base64 | tr -dc A-Za-z0-9)"   # this run's only, never echoed
  for who in filesa filesb; do
    printf '%s\n' "$fpw" | (cd "$server" && PYTHONPATH=src SUBLEVELS_DB_URL="sqlite:///$work/data/sublevels.sqlite3" \
      "$py" -m sublevels.nmdc.accounts add $who --role user >>"$work/acct.log" 2>&1) || true
  done
  sleep 6   # the hub reads its accounts again every 5 s
  hubcli() {  # hubcli OUT PASSWORD COMMAND...
    local out=$1 pw=$2; shift 2
    (cd "$server" && env -u SUBLEVELS_TOKEN -u SUBLEVELS_TXWTF_URL SUBLEVELS_USERNAME=localboss \
       SUBLEVELS_PASSWORD="$pw" SUBLEVELS_ARI="$ari" SUBLEVELS_RELAY="grpc://127.0.0.1:$st" \
       PYTHONPATH=src "$py" -m sublevels.client_cli --hub-account "$@" >"$out" 2>&1)
  }
  w=0 x=0 y=0
  hubcli "$work/hubcli-whoami.txt" "$hpw" whoami || w=$?
  hubcli "$work/hubcli-set.txt" "$hpw" set topic "set by a hub account" || x=$?
  hubcli "$work/hubcli-wrong.txt" "not-the-password" whoami || y=$?
  if [[ $w == 0 && $x == 0 && $y == 4 ]] && grep -q '"account:localboss"' "$work/hubcli-whoami.txt" \
     && grep -q '"set by a hub account"' "$work/hubcli-set.txt" \
     && ! grep -qF "$hpw" "$work"/hubcli-*.txt "$work/hub.log"; then
    pass "no TX.WTF: a hub account runs sublevels client (whoami, set); a wrong password is refused"
  else
    fail "a hub account on the relay ($w $x $y)"; cat "$work/acct.log" "$work"/hubcli-*.txt; grep identity: "$work/hub.log"
  fi
  # FU2c part 2 over the real relay, whose read scope (scope.py) is on with hub accounts: each
  # account's search is pushed to its own sublevels.files.<key>, which no other account's
  # connection, and no guest's, is sent. filesa searches; then filesb, while filesa's subtree is
  # there, holds nothing of it, and only its own once it searches; a guest holds no sublevels.files
  # at all; and filesa, joining again, has its own from the bootstrap.
  fkey() { (cd "$server" && PYTHONPATH=src "$py" -c "from sublevels.scope import files_key; print(files_key('account:$1'))"); }
  fscope() {  # fscope OUT WHO(filesa|filesb|guest) ARI-FLAGS...: files_scope.ari's line, as JSON
    local out=$1 who=$2; shift 2
    if [[ $who == guest ]]; then
      "$ari" test --relay "grpc://127.0.0.1:$st" --relay-room standup --timeout 40 \
        --component-path "$client" "$@" "$here/files_scope.ari" >"$out" 2>&1
    else
      FS_TOKEN=$(python3 -c "import base64,sys; print('slacct~' + base64.urlsafe_b64encode(sys.argv[1].encode()).decode().rstrip('='))" "$who:$fpw") \
        "$ari" test --net-policy "$work/fs-policy" --credential-env txwtf=FS_TOKEN \
        --relay "grpc://127.0.0.1:$st" --relay-room standup --relay-credential txwtf --timeout 40 \
        --component-path "$client" "$@" "$here/files_scope.ari" >"$out" 2>&1
    fi
    grep -h "FILES-SCOPE " "$out" | sed 's/.*FILES-SCOPE //' | tail -1
  }
  printf 'allow http://127.0.0.1:%s\ncredential txwtf http://127.0.0.1:%s\n' "$st" "$st" >"$work/fs-policy"
  ka=$(fkey filesa) kb=$(fkey filesb)
  fa=$(fscope "$work/fs-a.txt" filesa --set fs.search=1 --set "fs.other=$kb")
  fb=$(fscope "$work/fs-b.txt" filesb --set fs.search=1 --set "fs.other=$ka")
  fg=$(fscope "$work/fs-g.txt" guest --set "fs.other=$ka")
  fa2=$(fscope "$work/fs-a2.txt" filesa --set "fs.other=$kb" --set "fs.own=$ka")
  if python3 - "$ka" "$kb" "$fa" "$fb" "$fg" "$fa2" <<'PY' && ! grep -qF "$fpw" "$work"/fs-*.txt "$work/hub.log"
import json, sys
ka, kb = sys.argv[1:3]
a, b, g, a2 = (json.loads(x.rstrip('"')) for x in sys.argv[3:7])
assert a["before"] == "" and a["after"] == ka and a["own"] == a["id"] != "", a  # its own, pushed
assert a["path"] == f"sublevels.files.{ka}.search" and a["other"] == "/", a
assert a["browse"] in ("ready", "failed"), a  # FU3a: its list's state, pushed to it alone
assert a["push"] == f"sublevels.files.{ka}.browse", a  # where files.list says, read from there
assert (a["share_push"], a["uploads_push"]) == (f"sublevels.files.{ka}.share", f"sublevels.files.{ka}.uploads"), a  # FU4a
assert b["before"] == "" and b["other"] == "/", b  # nothing of filesa's, which is there (a2)
assert b["after"] == kb and b["own"] == b["id"] != "", b  # only its own, once it searches
assert b["browse"] in ("ready", "failed"), b
assert b["push"] == f"sublevels.files.{kb}.browse", b
assert (b["share_push"], b["uploads_push"]) == (f"sublevels.files.{kb}.share", f"sublevels.files.{kb}.uploads"), b
assert g["before"] == g["after"] == "" and g["other"] == "/", g  # a guest: no sublevels.files
assert a2["before"] == ka and a2["own"] == a["id"], a2  # filesa's own, from the bootstrap
PY
  then
    pass "FU2c, FU3a and FU4a over the real relay: each account's pushed results, list state and share and uploads paths are its own alone, none a guest's"
  else
    fail "FU2c's read scope over the real relay"; printf 'A %s\nB %s\nG %s\nA2 %s\n' "$fa" "$fb" "$fg" "$fa2"
    tail -5 "$work"/fs-*.txt; grep "dc proxy\|identity:" "$work/hub.log" | tail -5
  fi
  # A guest's view over the real relay (scope.py): the hub's user rows, list, names and chat, and the
  # room's chat (conf), but never the users' TX.WTF ids (users.rows_accounts), which a signed-in
  # account reads; on a hub for registered users only, none of them, and back once guests are on
  # again, on the same connection (the scope asked again). guest_view.ari prints what it holds.
  gview() {  # gview OUT WHO(filesa|guest) ARI-FLAGS...
    local out=$1 who=$2; shift 2
    if [[ $who == guest ]]; then
      stdbuf -oL "$ari" test --relay "grpc://127.0.0.1:$st" --relay-room standup --timeout 60 \
        --component-path "$client" "$@" "$here/guest_view.ari" >"$out" 2>&1
    else
      FS_TOKEN=$(python3 -c "import base64,sys; print('slacct~' + base64.urlsafe_b64encode(sys.argv[1].encode()).decode().rstrip('='))" "$who:$fpw") \
        stdbuf -oL "$ari" test --net-policy "$work/fs-policy" --credential-env txwtf=FS_TOKEN \
        --relay "grpc://127.0.0.1:$st" --relay-room standup --relay-credential txwtf --timeout 60 \
        --component-path "$client" "$@" "$here/guest_view.ari" >"$out" 2>&1
    fi
  }
  gline() { grep -h "$2 " "$1" | sed "s/.*$2 //" | tail -1; }
  gview "$work/gv-open.txt" guest
  s1=0 s2=0 s3=0
  hubcli "$work/gv-set1.txt" "$hpw" set allow_guests off || s1=$?
  gview "$work/gv-closed.txt" guest --set gv.wait=1 &
  gvp=$!
  for _ in $(seq 100); do grep -q "FILES-VIEW1 " "$work/gv-closed.txt" 2>/dev/null && break; sleep 0.3; done
  gview "$work/gv-account.txt" filesa  # signed in, on the registered-only hub
  hubcli "$work/gv-set2.txt" "$hpw" set allow_guests on || s2=$?
  wait "$gvp"
  if [[ $s1 == 0 && $s2 == 0 ]] && python3 - "$(gline "$work/gv-open.txt" FILES-VIEW1)" \
       "$(gline "$work/gv-closed.txt" FILES-VIEW1)" "$(gline "$work/gv-closed.txt" FILES-VIEW2)" \
       "$(gline "$work/gv-account.txt" FILES-VIEW1)" <<'PY'
import json, sys
open_, closed, again, acct = (json.loads(x.rstrip('"')) for x in sys.argv[1:5])
seen = ("rows", "list", "names", "chat", "room_chat")
assert open_["name"] and all(open_[k] for k in seen) and not open_["accounts"], open_
assert closed["name"] and closed["count"] and not any(closed[k] for k in seen), closed
assert not closed["accounts"], closed
assert all(again[k] for k in seen) and not again["accounts"], again  # the same connection
assert all(acct[k] for k in seen) and acct["accounts"], acct  # signed in: all, its ids too
PY
  then
    pass "a guest over the real relay: the hub's users and chat but no TX.WTF ids; none on a registered-only hub, back when guests are on"
  else
    fail "a guest's view over the real relay ($s1 $s2)"; tail -4 "$work"/gv-*.txt
  fi
  kill -TERM "$hub" 2>/dev/null; wait "$hub" 2>/dev/null
else
  echo "client: SKIP the native adapter (no ARISRVX)"
fi

# The hub's wait (tests/hub_wait.sh), with stand-ins for a hub: one that exits fails at once with
# its log's end; one that serves only after 3 s is waited for; one that never serves fails at the
# deadline (APP_HUB_START_SECONDS) with its log's last line
(
  # shellcheck source=hub_wait.sh
  . "$here/hub_wait.sh"
  read -r wp < <(python3 -c "import socket; s=socket.socket(); s.bind(('127.0.0.1', 0)); print(s.getsockname()[1])")
  printf 'importing txwtf.api\nboom\n' >"$work/wait-dead.log"
  sh -c 'exit 3' & dead=$!
  t0=$SECONDS; out1=$(wait_hub "$dead" "http://127.0.0.1:$wp/" "/healthz" "$work/wait-dead.log"); r1=$?; t1=$((SECONDS - t0))
  echo "still importing" >"$work/wait-slow.log"
  (sleep 3; exec python3 -m http.server --bind 127.0.0.1 "$wp") >/dev/null 2>&1 & slow=$!
  out2=$(wait_hub "$slow" "http://127.0.0.1:$wp/" "/healthz" "$work/wait-slow.log"); r2=$?
  kill "$slow" 2>/dev/null; wait "$slow" 2>/dev/null
  sleep 30 & stuck=$!
  out3=$(APP_HUB_START_SECONDS=2 wait_hub "$stuck" "http://127.0.0.1:$wp/" "/healthz" "$work/wait-slow.log"); r3=$?
  kill "$stuck" 2>/dev/null
  if [[ $r1 == 1 && $t1 -le 2 && "$out1" == *"exited before it served /healthz"* && "$out1" == *boom* \
        && $r2 == 0 && -z "$out2" \
        && $r3 == 1 && "$out3" == *"didn't serve /healthz in 2 s"*"its log's last line: still importing"* ]]; then
    exit 0
  fi
  printf '  exited: %s (%s, %s s)\n  slow: %s (%s)\n  stuck: %s (%s)\n' "$out1" "$r1" "$t1" "$out2" "$r2" "$out3" "$r3"
  exit 1
) && pass "the hub's wait: an exited hub fails at once with its log, a slow one is waited for, a stuck one fails at its deadline with its last line" \
  || fail "the hub's wait (tests/hub_wait.sh)"

# The launcher refuses what it cannot use, before it starts anything.
if ! "$client/bin/sublevels-client" admin --hub ftp://x >/dev/null 2>&1 \
   && ! "$client/bin/sublevels-client" admin --hub http://127.0.0.1:1 >/dev/null 2>&1 \
   && "$client/bin/sublevels-client" help >/dev/null 2>&1; then
  pass "the launcher checks its arguments"
else
  fail "the launcher checks its arguments"
fi

[[ -n "${CLIENT_OUT:-}" ]] && cp -r "$work"/*.txt "$work"/*.log "$CLIENT_OUT"/ 2>/dev/null
rm -rf "$work"
echo "client: $fails failure(s)"
exit $fails
