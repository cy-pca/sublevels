"""Downloads through the hub's DC proxy from real NMDC clients (D20 F1, P8, P5 §6), as black boxes.

    python interop/dc_proxy.py --airdcppd PATH [--ncdc PATH] [--eiskaltdcpp-driver PATH] [--out DIR]

The hub runs in this process (plain asyncio, its own thread) with its DC proxy listener and a
signed-in account's proxy (``proxied``), TLS required between peers (``p2p_tls = require``), and
the hub's capture on: NMDC captures and the proxy's P8 captures (P8 §9.1). The clients share one
file each, 3 MiB and a bit of random bytes, larger than a tree block so that it is fetched with
its tree, in segments:

  ncdcA     ncdc, active
  ncdcC     ncdc, passive
  airdcpp   the AirDC++ web client, active
  eiskaltA  EiskaltDC++ through eiskaltdcpp-interop, active    (with --eiskaltdcpp-driver)
  eiskaltP  EiskaltDC++, passive                               (with --eiskaltdcpp-driver)

For each, the proxy downloads the file: the hub sends the client ``$ConnectToMe proxied
<proxy>:<port>S`` and the client connects in over TLS, active or passive. Checks:
  1. every client's file is found by the proxy's search for its TTH: the proxy searches actively
     (P5 §6.3), so passive clients answer too, by UDP to the proxy's port;
  2. the download completes, over TLS, with the tree (tthl) and every block checked against it;
  3. the file's SHA-256 and TTH equal the source's.
findings.md says, per client, what the P8 captures show (the handshake, the features, the
requests and their sizes, the TLS version and cipher), for P8's "To capture".
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(SERVER, "tools"))
sys.path.insert(0, os.path.join(SERVER, "src"))
sys.path.insert(0, HERE)

from ncdc_interop import Ncdc, check, free_ports, results  # noqa: E402

from sublevels.dc import tth as T  # noqa: E402

SIZE = 3 * (1 << 20) + 12345
ACCOUNT = {"id": "txwtf:1", "account": "1", "name": "proxied"}


def payload(share: str, nick: str) -> tuple[str, bytes]:
    name = f"{nick.lower()}-payload.bin"
    data = os.urandom(SIZE)
    with open(os.path.join(share, name), "wb") as f:
        f.write(data)
    return name, data


class HubThread:
    """The hub and its DC proxy on an event loop of their own, in a thread: the clients' helpers
    block, and the hub must not."""

    def __init__(self, cfg, cert: str, key: str):
        self.cfg, self.cert, self.key = cfg, cert, key
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self.hub = self.dc = self.proxy = self.listeners = self.keeper = None
        self.call(self._start(), 60)

    def call(self, coro, timeout: float):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    async def _start(self):
        from sublevels.dc.proxy import ProxyManager
        from sublevels.nmdc import Hub, start_listeners

        self.hub = Hub(self.cfg)
        await self.hub.load_async()
        self.listeners = await start_listeners(self.hub)
        self.dc = ProxyManager(self.hub, cert=self.cert, key=self.key)
        await self.dc.start()
        self.hub.dc = self.dc
        self.proxy, why = self.dc.open(ACCOUNT)
        if self.proxy is None:
            raise RuntimeError(f"no proxy: {why}")

        async def keep_alive():  # as the client's whoami does every 30 s
            while True:
                await asyncio.sleep(20)
                self.dc.touch(ACCOUNT)
        self.keeper = self.loop.create_task(keep_alive())

    async def _online(self, nick: str, timeout: float) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            u = self.hub.users.get(nick.casefold())
            if u is not None and u.info is not None:
                return True
            await asyncio.sleep(0.25)
        return False

    async def _fetch(self, nick: str, root: bytes, size: int, path: str, search: bool) -> dict:
        got = {"online": await self._online(nick, 60), "found": None}
        if not got["online"]:
            return got
        u = self.hub.users[nick.casefold()]
        got["flag"] = u.info.flag
        if search:
            got["found"] = False
            for _ in range(3):
                sid = self.proxy.search(tth=T.base32(root))
                end = time.monotonic() + 15
                while time.monotonic() < end and not got["found"]:
                    got["found"] = any(r.nick == nick and r.tth == T.base32(root)
                                       for r in self.proxy.results_of(sid))
                    await asyncio.sleep(0.25)
                if got["found"]:
                    break
        t0 = time.monotonic()
        got["outcome"] = await self.proxy.download(root, size, path, [nick])
        got["seconds"] = round(time.monotonic() - t0, 2)
        return got

    async def _probe(self, nick: str, root: bytes, size: int, length: int = 65536) -> dict:
        """One more connection to NICK (P8 "To capture"): ``list /`` and a file range of LENGTH,
        each with ZL1 when it lists ZLIG; what came back (ZL1 or not, sizes, or the refusal).
        Over a mini-slot's size (64 KiB; AirDC++'s 65,792 bytes), a range needs a normal slot."""
        from sublevels.dc import peer as P
        from sublevels.dc.proxy import Source

        out: dict = {}
        try:
            peer = await Source(self.proxy, nick).open()
        except Exception as e:  # noqa: BLE001 - a finding
            return {"connect": f"{type(e).__name__}: {e}"}
        out["zlig"] = peer.has("ZLIG")
        for what, args in (("list /", ("list", "/", 0, -1)),
                           (f"file 0+{min(length, size)}", ("file", "TTH/" + T.base32(root), 0,
                                                            min(length, size)))):
            got = bytearray()
            try:
                snd = await peer.get(*args, got.extend, zl1=True)
                out[what] = f"$ADCSND {snd.count} bytes{' ZL1' if snd.zl1 else ' (no ZL1)'}"
            except P.NotAvailable as e:
                out[what] = f"$Error {e}"
            except P.MaxedOut as e:
                out[what] = f"$MaxedOut{' ' + str(e.position) if e.position else ''}"
                break
            except P.PeerError as e:
                out[what] = f"{type(e).__name__}: {e}"
                break
        await peer.close()
        return out

    async def _concurrent(self, nick: str, root: bytes, size: int, dl: str) -> dict:
        """Two more proxies download NICK's file at once: the first at 256 KiB/s, so that it
        holds a slot while the second asks 3 s later (its $MaxedOut, P8 §4.6, in the captures)."""
        out = {}
        first, why = self.dc.open({"id": "txwtf:2", "account": "2", "name": "proxied2"})
        second, why2 = self.dc.open({"id": "txwtf:3", "account": "3", "name": "proxied3"})
        if first is None or second is None:
            return {"error": why or why2}
        first.bucket.rate = 256 * 1024
        slow = asyncio.ensure_future(first.download(root, size, os.path.join(dl, "slow.bin"),
                                                    [nick]))
        await asyncio.sleep(3)
        b = await second.download(root, size, os.path.join(dl, "second.bin"), [nick])
        a = await slow
        out["first (slowed)"] = f"complete={a.complete} failed={a.failed}"
        out["second"] = f"complete={b.complete} failed={b.failed}"
        return out

    def concurrent(self, nick: str, root: bytes, size: int, dl: str) -> dict:
        return self.call(self._concurrent(nick, root, size, dl), 300)

    def probe(self, nick: str, root: bytes, size: int, length: int = 65536) -> dict:
        return self.call(self._probe(nick, root, size, length), 200)

    def fetch(self, nick: str, root: bytes, size: int, path: str, search: bool) -> dict:
        return self.call(self._fetch(nick, root, size, path, search), 400)

    async def _stop(self):
        if self.keeper is not None:
            self.keeper.cancel()
        await self.dc.close()
        await self.listeners.close(self.hub)

    def stop(self) -> None:
        try:
            self.call(self._stop(), 30)
        finally:
            self.loop.call_soon_threadsafe(self.loop.stop)
            self.thread.join(10)


def airdcpp_slots(dc) -> dict:
    """What AirDC++'s settings API answers when asked for its setting definitions and for a few
    candidate slot keys (black box): each request's status and the start of its answer."""
    import json
    import urllib.error

    out = {}
    for method, path, body in (("GET", "/settings/definitions", None),
                               ("POST", "/settings/definitions", {}),
                               ("POST", "/settings/get", {"keys": ["upload_slots"]}),
                               ("POST", "/settings/get", {"keys": ["slots"]}),
                               ("POST", "/settings/get", {"keys": ["upload_slots_count"]})):
        label = f"{method} {path} {json.dumps(body) if body is not None else ''}".strip()
        try:
            got = dc.api(method, path, body, retries=0)
            text = json.dumps(got)
            hits = sorted({m for m in __import__("re").findall(r'"([a-z_]*slot[a-z_]*)"', text)})
            out[label] = f"ok; slot keys seen: {', '.join(hits) or 'none'}; {text[:160]}"
        except urllib.error.HTTPError as e:
            out[label] = f"HTTP {e.code}"
        except Exception as e:  # noqa: BLE001 - a finding
            out[label] = f"{type(e).__name__}: {e}"
    return out


def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def judge(label: str, nick: str, data: bytes, path: str, got: dict, search: bool) -> None:
    check(f"{label}: online with TLS in its $MyINFO (flag 0x10)",
          got.get("online", False) and bool(got.get("flag", 0) & 0x10), f"flag {got.get('flag')}")
    if search:
        check(f"{label}: found by the proxy's search for its TTH", bool(got.get("found")))
    out = got.get("outcome")
    if out is None:
        check(f"{label}: downloaded", False, "never started")
        return
    peer = out.peers.get(nick, {})
    check(f"{label}: downloaded through the proxy", out.complete,
          f"{out.bytes} bytes in {got.get('seconds')} s; failed {out.failed}")
    check(f"{label}: over TLS, the source listing ADCGet TTHF TTHL",
          bool(peer.get("tls")) and {"ADCGet", "TTHF", "TTHL"} <= set(peer.get("supports", ())),
          f"{peer}")
    check(f"{label}: with the tree, every block checked", out.tree)
    if out.complete:
        want = hashlib.sha256(data).hexdigest()
        have = sha256_of(path)
        check(f"{label}: SHA-256 and TTH equal the source's",
              have == want and T.hash_file(path).root == T.tth(data), f"sha256 {have}")


def p8_findings(cap: str) -> list[str]:
    """Per P8 capture: the peer, its TLS, lock and Pk=, $Supports, $Direction, and requests."""
    lines = []
    for name in sorted(f for f in os.listdir(cap) if f.startswith("p8-")):
        text = open(os.path.join(cap, name), encoding="ascii", errors="replace").read()
        nick = re.search(r"< b'\$MyNick ([^|']+)\|'", text)
        if not nick:
            continue
        tls = re.search(r"^# (TLSv[\d.]+ \S+)", text, re.M)
        lock = re.search(r"< b'\$Lock (\S+) (Pk=[^|']*)\|'", text)
        sup = re.search(r"< b'\$Supports ([^|']*)\|'", text)
        dirn = re.search(r"< b'\$Direction ([^|']*)\|'", text)
        gets = re.findall(r"> b'\$ADCGET (\S+) \S+ (\d+) (-?\d+)", text)
        snds = re.findall(r"< b'\$ADCSND (\S+) \S+ (\d+) (\d+)( ZL1)?\|'", text)
        errs = re.findall(r"< b'\$(?:Error|MaxedOut)[^']*'", text)
        lines += [f"### {nick.group(1)} ({name})", "",
                  f"- TLS: {tls.group(1) if tls else 'none'}",
                  f"- `$Lock`: `{lock.group(1)[:40] if lock else '?'}`, `{lock.group(2) if lock else '?'}`",
                  f"- `$Supports`: `{sup.group(1) if sup else '(none)'}`",
                  f"- `$Direction`: `{dirn.group(1) if dirn else '?'}`",
                  f"- requests: {len(gets)} ({', '.join(f'{t} {s}+{n}' for t, s, n in gets[:6])}"
                  f"{', …' if len(gets) > 6 else ''})",
                  f"- answers: {len(snds)}, ZL1 on {sum(1 for x in snds if x[3])}",
                  f"- refusals: {', '.join(errs) or 'none'}", ""]
    return lines


def run(airdcppd: str, ncdc_bin: str, eiskalt: str, out: str) -> int:
    from sublevels.nmdc import HubConfig
    from sublevels.nmdc.limits import Limits

    root = tempfile.mkdtemp(prefix="sublevels-dcproxy-")
    cap = os.path.join(out, "capture")
    os.makedirs(cap, exist_ok=True)
    nmdc, proxy_port, pa, http, tcp, udp, tlsp, ea = free_ports(8)
    cert, key = os.path.join(root, "hub.crt"), os.path.join(root, "hub.key")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=127.0.0.1", "-keyout", key, "-out", cert], check=True,
                   capture_output=True)
    cfg = HubConfig(name="sublevels dc proxy", transport="asyncio",
                    nmdc_listen=f"127.0.0.1:{nmdc}", nmdcs_listen="off", tls_cert=cert,
                    tls_key=key, public_address=f"127.0.0.1:{nmdc}", capture_dir=cap,
                    dc_proxy_listen=f"127.0.0.1:{proxy_port}", dc_proxy_allow_private=True,
                    hublists=(), limits=Limits(search_count=100, search_burst=100))
    hub = HubThread(cfg, cert, key)
    print(f"dc_proxy: hub at 127.0.0.1:{nmdc}, the proxy listener at {hub.dc.address}",
          flush=True)
    url = f"127.0.0.1:{nmdc}"
    clients: list[Ncdc] = []
    dc = None
    drivers = []
    sources = []  # (label, nick, data, active)
    probes: list[tuple[str, dict]] = []  # (what, outcome), for findings.md
    try:
        # ncdc, active and passive
        for name, active in (("ncdcA", True), ("ncdcC", False)):
            n = Ncdc(name, ncdc_bin, root)
            clients.append(n)
            n.cmd(f"/set nick {name}")
            n.cmd("/set local_address 127.0.0.1")
            n.cmd("/set tls_policy prefer")
            if active:
                n.cmd("/set active_ip 127.0.0.1")
                n.cmd(f"/set active_port {pa}")
                n.cmd("/set active true")
            else:
                n.cmd("/set active false")
            for old in os.listdir(n.share):
                os.remove(os.path.join(n.share, old))
            _, data = payload(n.share, name)
            n.cmd(f"/share files {n.share}", 1.0)
            n.cmd(f"/open hub {url}", 1.5)
            sources.append((f"ncdc {'active' if active else 'passive'}", name, data, active))

        # AirDC++, active
        from airdcpp_interop import Airdcpp
        dc = Airdcpp(airdcppd, root, http)
        if check("airdcppd's API answers", dc.wait_up()):
            for old in os.listdir(dc.share):
                os.remove(os.path.join(dc.share, old))
            _, data = payload(dc.share, "airdcpp")
            dc.api("POST", "/settings/set", {
                "nick": "airdcpp", "tcp_port": tcp, "udp_port": udp, "tls_port": tlsp,
                "connection_auto_v4": False, "connection_mode_v4": 0,
                "connection_ip_v4": "127.0.0.1", "connection_mode_v6": -1})
            dc.api("POST", "/share_roots", {"path": dc.share + "/"})
            check("airdcppd listens on the ports it was given",
                  dc.wait_listening(tcp, udp, tlsp), dc.listening)
            dc.api("POST", "/hubs", {"hub_url": url})
            dc.api("POST", "/share/refresh", {})
            check("airdcpp has hashed its share", bool(dc.poll(lambda: dc.api(
                "POST", "/share/search", {"query": {"pattern": "airdcpp-payload"}}), 90)))
            sources.append(("AirDC++ active", "airdcpp", data, True))

        # EiskaltDC++, active and passive
        if eiskalt:
            from eiskaltdcpp_interop import Driver
            for nick, port in (("eiskaltA", ea), ("eiskaltP", 0)):
                d = Driver(eiskalt, nick, root, port=port, log_dir=out)
                drivers.append(d)
            for d in drivers:
                r = d.wait(lambda e: e.get("event") in ("ready", "error"), 300)
                check(f"{d.nick}: the driver is ready", bool(r and r["event"] == "ready"), str(r))
                d.send(op="connect", url=url)
            for d in drivers:
                e = d.wait(lambda e: e.get("event") == "hub" and e.get("state") in
                           ("connected", "error"), 30)
                if check(f"{d.nick} logs in", bool(e and e["state"] == "connected"), str(e)):
                    data = open(os.path.join(d.share, d.file), "rb").read()
                    sources.append((f"EiskaltDC++ {'active' if d.nick == 'eiskaltA' else 'passive'}",
                                    d.nick, data, d.nick == "eiskaltA"))
        time.sleep(5)  # ncdc hashes its share in the background

        dl = os.path.join(root, "dl")
        os.makedirs(dl)
        for label, nick, data, active in sources:
            path = os.path.join(dl, f"{nick}.bin")
            got = hub.fetch(nick, T.tth(data), len(data), path, search=True)
            judge(label, nick, data, path, got, True)

        # ZL1 (P8 §4.5): what each source answers to list / and a file range asked with ZL1
        for label, nick, data, _ in sources:
            probes.append((f"{label} ({nick}), ZL1 asked", hub.probe(nick, T.tth(data), len(data))))
        # $MaxedOut (P8 §4.6, §5): ncdcA with one upload slot, and two proxies downloading its
        # file at once, the first slowed so that it holds the slot while the second asks
        ncdc_a = next((n for n in clients if n.name == "ncdcA"), None)
        if ncdc_a is not None:
            ncdc_a.cmd("/set slots 1", 1.0)
            ncdc_a.cmd("/set minislots 0", 1.0)  # if ncdc has it; else ncdc says so, harmlessly
            data = next(d for _, n, d, _ in sources if n == "ncdcA")
            probes.append(("ncdc with 1 upload slot, two proxies at once",
                           hub.concurrent("ncdcA", T.tth(data), len(data), dl)))
        # AirDC++'s slot setting's real name: what its settings API says (black box)
        if dc is not None:
            probes.append(("AirDC++ settings API, looking for the slot setting", airdcpp_slots(dc)))
    finally:
        for d in drivers:
            d.quit()
        for n in clients:
            n.stop(out)
        if dc is not None:
            dc.stop()
            shutil.copy(os.path.join(root, "airdcppd.log"), os.path.join(out, "airdcppd.log"))
        totals = dict(hub.hub.counters.totals) if hub.hub is not None else {}
        hub.stop()
        shutil.rmtree(root, ignore_errors=True)

    check("the proxy asked through the hub ($ConnectToMe), and counted its bytes",
          totals.get("proxy_ctm", 0) > 0 and totals.get("bytes_relay.proxy", 0) > 0,
          f"proxy_ctm={totals.get('proxy_ctm', 0)} bytes={totals.get('bytes_relay.proxy', 0)}")
    lines = ["# DC proxy interop: downloads from NMDC clients through the hub's proxy", "",
             "What each client's P8 connection with the proxy showed (P8's \"To capture\"). The",
             "proxy is the accepting side and the downloader; the client connected in over TLS.", "",
             *p8_findings(cap), "## Probes (ZL1, $MaxedOut)", "",
             *[f"- {what}: " + "; ".join(f"{k}: {v}" for k, v in res.items())
               for what, res in probes], "", "## Checks", ""]
    lines += [f"- {'PASS' if ok else 'FAIL'} {name}{': ' + detail if detail else ''}"
              for name, ok, detail in results]
    with open(os.path.join(out, "findings.md"), "w") as f:
        f.write("\n".join(lines) + "\n")
    failed = [r for r in results if not r[1]]
    print(f"dc_proxy: {len(results) - len(failed)}/{len(results)} passed", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--airdcppd", required=True)
    p.add_argument("--ncdc", default=shutil.which("ncdc") or "ncdc")
    p.add_argument("--eiskaltdcpp-driver", default="")
    p.add_argument("--out", default="dc-proxy-out")
    a = p.parse_args()
    os.makedirs(a.out, exist_ok=True)
    sys.exit(run(a.airdcppd, a.ncdc, a.eiskaltdcpp_driver, os.path.abspath(a.out)))
