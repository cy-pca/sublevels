"""An NMDC user beside the app's pump (client/tests/app.sh, with tests/pump_live.ari): it logs in to
the hub at HOST:PORT as NICK, waits for TARGET in the user list, writes TARGET a private message,
and waits for TARGET's answer. Each step is a line on stdout; it exits 0 once the answer came, 1
when TIMEOUT seconds pass first.

    python3 -I nmdc_peer.py HOST PORT NICK TARGET TIMEOUT
"""

import asyncio
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "server", "tools"))

from nmdc_client import Client  # noqa: E402


async def main(host: str, port: int, nick: str, target: str, timeout: float) -> int:
    c = Client(nick)
    await c.connect(host, port)
    await c.login()
    print(f"{nick}: logged in", flush=True)
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    # TARGET may be online first: its $MyINFO then came in the user list, which login() read
    mine = f"$MyINFO $ALL {target} "
    listed = any(m.startswith(mine) for m in c.received)
    if listed:
        print(f"{nick}: {target} is listed", flush=True)
    wrote = False
    try:
        while loop.time() < end:
            try:
                m = await c.read(timeout=1.0)
            except (TimeoutError, asyncio.TimeoutError):
                m = ""
            if m.startswith(mine) and not listed:
                listed = True
                print(f"{nick}: {target} is listed", flush=True)
            if listed and not wrote:
                c.send(f"$To: {target} From: {nick} $<{nick}> hello from {nick}|")
                wrote = True
                print(f"{nick}: wrote to {target}", flush=True)
            if m.startswith(f"$To: {nick} From: {target} "):
                print(f"{nick}: got {m!r}", flush=True)
                return 0
        print(f"{nick}: no answer from {target} in {timeout:.0f} s", flush=True)
        return 1
    finally:
        await c.close()


if __name__ == "__main__":
    host, port, nick, target, timeout = sys.argv[1:]
    sys.exit(asyncio.run(main(host, int(port), nick, target, float(timeout))))
