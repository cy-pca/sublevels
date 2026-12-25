# hub_wait.sh, sourced by client/tests/app.sh and run.sh: waiting for a hub they started.
#
#   wait_hub PID URL WHAT LOG   0 once URL answers; else 1, with a line saying why
#
# A hub's start is slow, not stuck: arisrvx runs main.py's imports, the migrations and TX.WTF's app
# on its script thread before anything binds, which took over 100 s on a cold cache and a busy
# disk. So the wait has a deadline the user can raise, APP_HUB_START_SECONDS (300 by default). It
# fails at once when PID has gone, with LOG's end, and on the deadline it gives LOG's last line, so
# a hub still importing reads differently from one that died.
wait_hub() {
  local pid=$1 url=$2 what=$3 log=$4 limit=${APP_HUB_START_SECONDS:-300} start=$SECONDS
  while ! curl -fsS -o /dev/null "$url" 2>/dev/null; do
    if ! kill -0 "$pid" 2>/dev/null; then
      echo "the hub exited before it served $what; its log's end:"
      tail -n 40 "$log"
      return 1
    fi
    if (( SECONDS - start >= limit )); then
      echo "the hub didn't serve $what in $limit s (APP_HUB_START_SECONDS raises it); its log's last line: $(tail -n 1 "$log")"
      return 1
    fi
    sleep 0.5
  done
}
