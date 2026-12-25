#!/usr/bin/env python3
"""client/tests/nmdc_dms.py PREFIX ARI [OUT]: DM2 end to end. NMDC users' private messages in the
hub app's Messages, over room DMs, through the hub's bridge (docs/CLIENT_DMS.md, P3 §5).

`sublevels serve` runs the relay and the NMDC hub in one arisrvx (PREFIX's: arisrvx, pycvc and the
service's Python), with no TX.WTF; an NMDC client, zed, logs in. ARI, an ari whose `relay:`
documents have the room and chat verbs (libcvc's CR2a, transfix/libcvc#1807), runs
client/tests/messages_nmdc.ari as a guest of the relay's room. Then:

  1. once the app says it reads room DMs, zed's $To: to dmapp is a room DM, not the bot's "can't
     receive private messages yet" (the hub's DM2 routing);
  2. the app lists zed's conversation, opens it with Message on zed's row, and replies;
  3. zed gets the reply as $To: zed From: dmapp.

It prints PASS or FAIL and exits 0 or 1.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CLIENT = os.path.dirname(HERE)
SERVER = os.path.join(os.path.dirname(CLIENT), "server")
sys.path.insert(0, os.path.join(SERVER, "tools"))

from nmdc_client import Client  # noqa: E402

ROOM = "standup"
CANT = "can't receive private messages yet"


def free_ports(n):
    socks = [socket.socket() for _ in range(n)]
    for s in socks:
        s.bind(("127.0.0.1", 0))
    out = [s.getsockname()[1] for s in socks]
    for s in socks:
        s.close()
    return out


async def zed(port: int, log: list, done: asyncio.Event) -> None:
    """The NMDC side: wait for dmapp in the user list, write to it until it reads room DMs (the
    bot answers for it until its hello says so), then wait for its reply."""
    c = Client("zed")
    await c.connect("127.0.0.1", port)
    await c.login()
    log.append("zed: logged in")
    listed = False
    sent_at = None
    while not done.is_set():
        try:
            m = await c.read(timeout=1.0)
        except (TimeoutError, asyncio.TimeoutError):
            m = ""
        if m.startswith("$MyINFO $ALL dmapp ") and not listed:
            listed = True
            log.append("zed: dmapp is listed")
        if CANT in m:
            log.append(f"zed: the bot answered {m!r}")
            sent_at = None  # not yet: write again
        if m.startswith("$To: zed From: dmapp "):
            log.append(f"zed: got {m!r}")
            done.set()
        now = asyncio.get_running_loop().time()
        if listed and (sent_at is None or now - sent_at > 20) and "zed: got" not in " ".join(log):
            if sent_at is None:
                await asyncio.sleep(1.0)
            c.send("$To: dmapp From: zed $<zed> hello app|")
            sent_at = now
            log.append("zed: wrote to dmapp")
    await c.close()


def hub_log(out: str) -> int:
    """The hub's log's end, for a failure that came before the app ran: 1."""
    with open(os.path.join(out, "hub.log"), errors="replace") as f:
        print("".join(f.readlines()[-20:]), flush=True)
    return 1


async def run(prefix: str, ari: str, out: str) -> int:
    os.makedirs(out, exist_ok=True)
    state, media, ws, http, nmdc = free_ports(5)
    # the hub's data in this run's own directory, never the user's (~/.local/share/sublevels); its
    # bytecode kept, so the next start reads it
    env = dict(os.environ, PYTHONNOUSERSITE="1", SUBLEVELS_DATA_DIR=os.path.join(out, "data"),
               PATH=os.path.join(prefix, "bin") + os.pathsep + os.environ.get("PATH", ""))
    env.pop("PYTHONDONTWRITEBYTECODE", None)
    srv_log = open(os.path.join(out, "hub.log"), "w")
    srv = subprocess.Popen(
        [os.path.join(SERVER, "bin", "sublevels"), "serve", "--room", ROOM,
         "--state-listen", f"127.0.0.1:{state}", "--media-listen", f"127.0.0.1:{media}",
         "--ws-listen", f"127.0.0.1:{ws}", "--nmdc", f"127.0.0.1:{nmdc}", "--nmdcs", "off",
         "--http", f"127.0.0.1:{http}", "--no-txwtf"],
        env=env, stdout=srv_log, stderr=subprocess.STDOUT)
    log: list[str] = []
    try:
        # a slow start isn't a stuck one (tests/hub_wait.sh): APP_HUB_START_SECONDS, 300 by default
        deadline = time.monotonic() + float(os.environ.get("APP_HUB_START_SECONDS") or 300)
        while True:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{http}/healthz", timeout=1) as r:
                    json.load(r)
                break
            except OSError:
                if srv.poll() is not None:
                    print(f"nmdc_dms: the hub exited ({srv.returncode}) before it served",
                          flush=True)
                    return hub_log(out)
                if time.monotonic() >= deadline:
                    print("nmdc_dms: the hub didn't serve /healthz in time "
                          "(APP_HUB_START_SECONDS raises it)", flush=True)
                    return hub_log(out)
                await asyncio.sleep(0.1)
        done = asyncio.Event()
        z = asyncio.create_task(zed(nmdc, log, done))
        await asyncio.sleep(1.0)
        app = await asyncio.create_subprocess_exec(
            ari, "snapshot", "--net", "--relay", f"grpc://127.0.0.1:{state}", "--relay-room", ROOM,
            "--component-path", CLIENT, "--frames", "1000000", "--width", "200", "--height", "40",
            "messages_nmdc.ari", cwd=HERE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT)
        text = (await asyncio.wait_for(app.communicate(), 120))[0].decode(errors="replace")
        with open(os.path.join(out, "app.log"), "w") as f:
            f.write(text)
        try:
            await asyncio.wait_for(done.wait(), 10)
        except asyncio.TimeoutError:
            pass
        done.set()
        await asyncio.wait_for(z, 10)
        lines = [ln for ln in text.splitlines() if "nmdc_dms" in ln or "sublevels:" in ln]
        print("\n".join(log + lines), flush=True)
        ok = (app.returncode == 0 and "nmdc_dms: ok" in text
              and any(x.startswith("zed: got '$To: zed From: dmapp $<dmapp> hi zed|'") for x in log)
              and "zed · NMDC" in text and "● zed · NMDC" in text
              and "warning" not in text)
        print(f"nmdc_dms: {'PASS' if ok else 'FAIL'} (ari exit {app.returncode})", flush=True)
        if not ok:
            print(text[-3000:], flush=True)
        return 0 if ok else 1
    finally:
        srv.send_signal(signal.SIGTERM)
        try:
            srv.wait(30)
        except subprocess.TimeoutExpired:
            srv.kill()
        srv_log.close()


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__.splitlines()[0])
    out = sys.argv[3] if len(sys.argv) > 3 else tempfile.mkdtemp(prefix="nmdc_dms.")
    sys.exit(asyncio.run(run(os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2]), out)))
