"""TLS and plain NMDC on one port (P7 §1; docs/MIGRATION_FROM_VERLIHUB.md G1), with real clients as
black boxes: legacy users reach the same hub as dchub://host:411 and nmdcs://host:411.

    python interop/shared_port.py [--ncdc PATH] [--airdcppd PATH] [--eiskaltdcpp-driver PATH]
                                  [--detect-ms MS] [--out DIR]

The hub (tools/run_hub.py) runs on the native engine with SUBLEVELS_DETECT_TLS on, and one port.
An observer (this repository's test client, plain) watches who logs in. For each client given:

  - plain:          127.0.0.1:P                      -> logs in, as nmdc
  - TLS, pinned:    nmdcs://127.0.0.1:P/?kp=<keyprint> -> logs in, as nmdcs
  - wrong keyprint: nmdcs://127.0.0.1:P/?kp=<another> -> refused by the client, never logs in

Each client's first nmdcs:// connection goes to a listener of our own first, which times how soon
after connecting it sends its ClientHello. Then the hub runs TLS-only on the same port (SUBLEVELS_TLS_REQUIRED): a plain client gets
the bot's line and $ForceMove nmdcs://…/?kp=, and the clients that follow redirects log in again
over TLS, on the same port.

Also measured, with the repository's client: a plain login's wait for $Lock with detection on and
off (the latency it adds), a plain client whose first byte arrives inside the wait (no wait), and a
TLS client that sends its ClientHello only after the wait (it meets a plain $Lock and fails, as P7
§1 says). The numbers go to findings.md.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import socket
import ssl
import statistics
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(SERVER, "tools"))
sys.path.insert(0, HERE)

from ncdc_interop import check, free_ports, results  # noqa: E402
from nmdc_client import Client  # noqa: E402

BAD_KP = "SHA256/" + "A" * 52


class Hub:
    def __init__(self, out, tag, cert, key, detect_ms, extra=None):
        self.port, = free_ports(1)
        self.stats_path = os.path.join(out, f"hub-{tag}-stats.json")
        env = dict(os.environ, SUBLEVELS_NMDC_LISTEN=f"127.0.0.1:{self.port}",
                   SUBLEVELS_NMDCS_LISTEN="off", SUBLEVELS_TLS_CERT=cert, SUBLEVELS_TLS_KEY=key,
                   SUBLEVELS_NMDC_TRANSPORT="engine", SUBLEVELS_HUBLISTS="off",
                   SUBLEVELS_HUB_NAME=f"shared port {tag}")
        if detect_ms > 0:
            env.update(SUBLEVELS_DETECT_TLS="1", SUBLEVELS_DETECT_TLS_MS=str(detect_ms))
        env.update(extra or {})
        self.log = open(os.path.join(out, f"hub-{tag}.log"), "w")
        self.proc = subprocess.Popen([sys.executable, os.path.join(SERVER, "tools", "run_hub.py"),
                                      "--stats", self.stats_path], env=env, stdout=self.log,
                                     stderr=subprocess.STDOUT)
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", self.port), 0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        time.sleep(1.2)

    def stats(self) -> dict:
        time.sleep(1.2)
        try:
            return json.load(open(self.stats_path))
        except (OSError, ValueError):
            return {}

    def stop(self):
        self.proc.send_signal(signal.SIGTERM)
        try:
            self.proc.wait(15)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.log.close()


class Observer(Client):
    """The repository's client, logged in plain, keeping every nick whose $MyINFO it has seen."""

    nicks: set

    async def seen(self, nick: str, timeout: float) -> bool:
        if not hasattr(self, "nicks"):
            self.nicks = set()
        end = time.monotonic() + timeout
        while nick not in self.nicks and time.monotonic() < end:
            try:
                m = await self.read(timeout=1.0)
            except (TimeoutError, asyncio.TimeoutError):
                continue
            if m.startswith("$MyINFO $ALL "):
                self.nicks.add(m.split(" ", 3)[2])
        return nick in self.nicks


class Probe:
    """A listener that only times each connection's first byte, and says whether it is a TLS
    ClientHello (0x16): how long a real client takes, after connecting, to start TLS."""

    def __init__(self):
        self.port, = free_ports(1)
        self.seen: list[tuple[float, bool]] = []

    async def start(self):
        self.server = await asyncio.start_server(self.on, "127.0.0.1", self.port)

    async def on(self, reader, writer):
        t0 = time.monotonic()
        try:
            b = await asyncio.wait_for(reader.read(1), 5)
            if b:
                self.seen.append(((time.monotonic() - t0) * 1000, b[0] == 0x16))
        except (asyncio.TimeoutError, ConnectionError):
            pass
        writer.close()

    def first(self, since: int) -> str:
        got = self.seen[since:]
        if not got:
            return "no first byte"
        ms, hello = got[0]
        return f"{'ClientHello' if hello else 'a non-TLS byte'} after {ms:.1f} ms"


async def time_to_lock(port: int, *, first: bytes = b"") -> float:
    """Seconds from connect to the hub's first byte, for a plain client (that sends FIRST first)."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    t0 = time.monotonic()
    if first:
        writer.write(first)
        await writer.drain()
    await asyncio.wait_for(reader.readexactly(1), 10)
    dt = time.monotonic() - t0
    writer.close()
    return dt


async def late_tls(port: int, delay: float) -> str:
    """A TLS client that waits DELAY before its ClientHello: what happens."""
    sock = socket.create_connection(("127.0.0.1", port), 5)
    await asyncio.sleep(delay)
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        s = ctx.wrap_socket(sock, server_hostname="127.0.0.1")
        s.settimeout(5)
        data = s.recv(64)
        s.close()
        return f"handshake completed, then {data[:20]!r}"
    except (ssl.SSLError, OSError) as e:
        return f"handshake failed ({type(e).__name__}: {str(e)[:80]})"


async def run(args, out: str) -> int:
    root = tempfile.mkdtemp(prefix="sublevels-shared-")
    cert, key = os.path.join(root, "hub.crt"), os.path.join(root, "hub.key")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=127.0.0.1", "-keyout", key, "-out", cert], check=True,
                   capture_output=True)
    ms = args.detect_ms
    findings = ["# TLS and plain NMDC on one port", "",
                f"Detection wait: {ms} ms (SUBLEVELS_DETECT_TLS_MS), on the native engine.", ""]

    # -- latency ------------------------------------------------------------------------------
    off = Hub(out, "off", cert, key, 0)
    on = Hub(out, "on", cert, key, ms)
    try:
        base = [await time_to_lock(off.port) for _ in range(10)]
        waited = [await time_to_lock(on.port) for _ in range(10)]
        early = [await time_to_lock(on.port, first=b"|") for _ in range(10)]
        late = await late_tls(on.port, ms / 1000 + 0.3)
    finally:
        off.stop()
        on.stop()
    med = lambda xs: statistics.median(xs) * 1000  # noqa: E731
    added = med(waited) - med(base)
    check("a plain login waits about the detection time", ms * 0.8 <= added <= ms + 150,
          f"{added:.0f} ms added")
    check("a first byte inside the wait ends it at once", med(early) < ms / 2,
          f"{med(early):.0f} ms")
    findings += ["## Latency", "",
                 "| | median time to the hub's first byte |", "|---|---|",
                 f"| detection off | {med(base):.1f} ms |",
                 f"| detection on, a plain client (waits for `$Lock`) | {med(waited):.1f} ms |",
                 f"| detection on, a plain client that sends a byte first | {med(early):.1f} ms |",
                 "", f"Added to a plain login: **{added:.0f} ms**.",
                 f"A TLS client that sends its ClientHello {ms + 300} ms after connecting: {late}.",
                 ""]

    # -- the clients -------------------------------------------------------------------------
    hub = Hub(out, "shared", cert, key, ms)
    kp = hub.stats().get("nmdcs_keyprint", "")
    check("the shared port publishes its keyprint", kp.startswith("SHA256/"), kp)
    url = f"127.0.0.1:{hub.port}"
    tls_url = f"nmdcs://127.0.0.1:{hub.port}/?kp={kp}"
    bad_url = f"nmdcs://127.0.0.1:{hub.port}/?kp={BAD_KP}"
    obs = Observer("observer")
    await obs.connect("127.0.0.1", hub.port)
    await obs.login()
    probe = Probe()
    await probe.start()
    probe_url = f"nmdcs://127.0.0.1:{probe.port}/?kp={kp}"
    hellos = {}
    findings += ["## Clients on one port", ""]
    cleanups = []
    try:
        if args.eiskaltdcpp_driver:
            from eiskaltdcpp_interop import Driver
            ds = {n: Driver(args.eiskaltdcpp_driver, n, root, log_dir=out)
                  for n in ("eiPlain", "eiTls", "eiBad")}
            cleanups += [d.quit for d in ds.values()]
            for d in ds.values():
                d.wait(lambda e: e.get("event") in ("ready", "error"), 300)
            n0 = len(probe.seen)
            ds["eiBad"].send(op="connect", url=probe_url)
            await asyncio.sleep(3)
            hellos["EiskaltDC++ 2.6.2"] = probe.first(n0)
            ds["eiBad"].send(op="disconnect", url=probe_url)
            for n, u in (("eiPlain", url), ("eiTls", tls_url), ("eiBad", bad_url)):
                ds[n].send(op="connect", url=u)
            ok_plain = await obs.seen("eiPlain", 30)
            ok_tls = await obs.seen("eiTls", 30)
            bad = ds["eiBad"].wait(lambda e: e.get("event") == "hub" and e.get("url") == bad_url,
                                   20)
            check("EiskaltDC++: plain on the shared port", ok_plain)
            check("EiskaltDC++: nmdcs:// with ?kp= on the shared port", ok_tls)
            check("EiskaltDC++: a wrong keyprint is refused",
                  bool(bad and bad["state"] == "error" and "eyprint" in (bad["detail"] or "")),
                  json.dumps(bad))
            findings.append(f"- EiskaltDC++ 2.6.2: plain {'in' if ok_plain else 'NOT in'}, "
                            f"TLS pinned {'in' if ok_tls else 'NOT in'}, wrong keyprint: "
                            f"`{json.dumps(bad)}`")
        if args.airdcppd:
            from airdcpp_interop import Airdcpp
            tcp, udp, tlsp, http = free_ports(4)
            dc = Airdcpp(args.airdcppd, os.path.join(root, "airdcpp"), http)
            cleanups.append(dc.stop)
            if check("AirDC++: its API answers", dc.wait_up()):
                dc.api("POST", "/settings/set", {
                    "nick": "dcPlain", "tcp_port": tcp, "udp_port": udp, "tls_port": tlsp,
                    "connection_auto_v4": False, "connection_mode_v4": 0,
                    "connection_ip_v4": "127.0.0.1", "connection_mode_v6": -1})
                n0 = len(probe.seen)
                sid = dc.api("POST", "/hubs", {"hub_url": probe_url})["id"]
                await asyncio.sleep(3)
                hellos["AirDC++ 2.14.0"] = probe.first(n0)
                dc.api("DELETE", f"/hubs/{sid}")
                states = {}
                for tag, u in (("plain", url), ("tls", tls_url), ("bad", bad_url)):
                    sid = dc.api("POST", "/hubs", {"hub_url": u})["id"]
                    states[tag] = dc.poll(lambda sid=sid: (s := dc.api("GET", f"/hubs/{sid}")
                                                          ["connect_state"]["id"]) in
                                          ("connected", "keyprint_mismatch", "disconnected")
                                          and s, 30)
                    if tag != "bad":
                        await obs.seen("dcPlain", 10)
                        states[tag + "_seen"] = "dcPlain" in obs.nicks
                        obs.nicks.discard("dcPlain")
                    dc.api("DELETE", f"/hubs/{sid}")
                    time.sleep(1.5)
                check("AirDC++: plain on the shared port", states["plain"] == "connected" and states["plain_seen"],
                      str(states["plain"]))
                check("AirDC++: nmdcs:// with ?kp= on the shared port",
                      states["tls"] == "connected" and states["tls_seen"], str(states["tls"]))
                check("AirDC++: a wrong keyprint is refused",
                      states["bad"] in ("keyprint_mismatch", "disconnected"), str(states["bad"]))
                findings.append(f"- AirDC++ 2.14.0: {json.dumps(states)} (one at a time, one nick)")
        if args.ncdc:
            from ncdc_interop import Ncdc
            n = Ncdc("ncProbe", args.ncdc, root)
            cleanups.append(lambda n=n: n.stop(out))
            n.cmd("/set nick ncProbe")
            n.cmd("/set active false")
            n0 = len(probe.seen)
            n.cmd(f"/open p {probe_url}", 1.0)
            for _ in range(20):
                if len(probe.seen) > n0:
                    break
                await asyncio.sleep(0.5)
            hellos["ncdc"] = probe.first(n0)
            got = {}
            for nick, u in (("ncPlain", url), ("ncTls", tls_url), ("ncBad", bad_url)):
                n = Ncdc(nick, args.ncdc, root)
                cleanups.append(lambda n=n: n.stop(out))
                n.cmd(f"/set nick {nick}")
                n.cmd("/set active false")
                n.cmd(f"/open h {u}", 1.5)
                got[nick] = await obs.seen(nick, 10 if nick == "ncBad" else 30)
            check("ncdc: plain on the shared port", got["ncPlain"])
            check("ncdc: nmdcs:// with ?kp= on the shared port", got["ncTls"])
            check("ncdc: a wrong keyprint is refused (never logs in)", not got["ncBad"])
            findings.append(f"- ncdc: {json.dumps(got)} (logged in or not)")
        if hellos:
            findings += ["", "How soon each client starts TLS, timed by a listener of our own "
                         "(loopback): " + "; ".join(f"{k}: {v}" for k, v in hellos.items()) + "."]
        st = hub.stats()
        findings += ["", f"The hub's count: `{json.dumps(st.get('connections'))}`, "
                         f"{st.get('tls_connections')} over TLS.", ""]
    finally:
        for c in cleanups:
            try:
                c()
            except Exception:
                pass
        await obs.close()
        probe.server.close()
        hub.stop()

    # -- TLS only, on the same port ----------------------------------------------------------
    p, = free_ports(1)
    only = Hub(out, "tlsonly", cert, key, ms,
               {"SUBLEVELS_NMDC_LISTEN": f"127.0.0.1:{p}", "SUBLEVELS_TLS_REQUIRED": "1",
                "SUBLEVELS_NMDCS_ADDRESS": f"nmdcs://127.0.0.1:{p}"})
    try:
        kp2 = only.stats().get("nmdcs_keyprint", "")
        c = Client("plainone")
        await c.connect("127.0.0.1", p)
        got = []
        try:
            for _ in range(5):
                got.append(await c.read(timeout=3))
        except (TimeoutError, asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError):
            pass
        await c.close()
        move = next((m for m in got if m.startswith("$ForceMove ")), "")
        check("TLS-only: a plain client on the shared port is moved to its nmdcs:// with ?kp=",
              move == f"$ForceMove nmdcs://127.0.0.1:{p}/?kp={kp2}|", move or repr(got))
        check("TLS-only: with the bot's line first",
              any(m.startswith("<sublevels> This hub takes TLS connections only") for m in got))
        if args.eiskaltdcpp_driver:
            from eiskaltdcpp_interop import Driver
            d = Driver(args.eiskaltdcpp_driver, "eiMoved", root, log_dir=out)
            try:
                d.wait(lambda e: e.get("event") in ("ready", "error"), 300)
                d.send(op="connect", url=f"127.0.0.1:{p}")
                r = d.wait(lambda e: e.get("event") == "hub" and e.get("state") == "redirect", 20)
                c2 = d.wait(lambda e: e.get("event") == "hub" and e.get("state") in
                            ("connected", "error"), 30)
                check("TLS-only: EiskaltDC++ follows $ForceMove to TLS on the same port",
                      bool(c2 and c2["state"] == "connected"), json.dumps([r, c2]))
                findings.append(f"- TLS only, EiskaltDC++ plain: `{json.dumps(r)}` then "
                                f"`{json.dumps(c2)}`")
            finally:
                d.quit()
    finally:
        only.stop()

    passed = sum(1 for _, ok, _ in results if ok)
    findings += ["", f"Checks: {passed}/{len(results)} passed."]
    with open(os.path.join(out, "findings.md"), "w") as f:
        f.write("\n".join(findings) + "\n")
    print("\n".join(findings), flush=True)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--ncdc", default="")
    ap.add_argument("--airdcppd", default="")
    ap.add_argument("--eiskaltdcpp-driver", default="")
    ap.add_argument("--detect-ms", type=int, default=300)
    ap.add_argument("--out", default="shared-port-out")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    sys.exit(asyncio.run(run(a, os.path.abspath(a.out))))
