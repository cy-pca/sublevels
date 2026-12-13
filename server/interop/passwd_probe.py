"""Migration gap G4 with real clients: `+passwd` (P6 §3), as a registered user changes a one-time
password (docs/MIGRATION_FROM_VERLIHUB.md 3.2 option B), with the clients as black boxes.

    python interop/passwd_probe.py [--airdcppd PATH] [--ncdc PATH] [--out DIR]

The hub (tools/run_hub.py, on NMDCS and on plain NMDC) has one account per client, each with a
one-time password. Each client logs in over nmdcs:// with ?kp= and its password, types
`+passwd <one-time> <new>` in main chat, and reads the bot's answer. It then logs in again with the
new password, and once more with the old one, which the hub refuses. Then it logs in with its
registered nick and the new password over plain NMDC, as a regular client's dchub:// favorite
does: the hub takes it for its own accounts (P2 §4, Joe 2026-12-11) and its bot warns, pointing at
nmdcs://.

Last, a second hub whose accounts stand for TX.WTF's (run_hub.py --accounts-source txwtf): a
TX.WTF account's password is taken over TLS only, always (Joe, 2026-12-11: "TX.WTF accounts stay
TLS"). Each client opens it over plain NMDC with such a nick: the hub asks for no password, and
answers with a bot line and $ForceMove to its nmdcs:// address (checked on the hub's counts).
AirDC++ follows it by itself and logs in there with its password; ncdc's screen is recorded.
Neither hub's log may hold a password.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(SERVER, "tools"))
sys.path.insert(0, os.path.join(SERVER, "src"))
sys.path.insert(0, HERE)

from ncdc_interop import check, free_ports, results  # noqa: E402


class Hub:
    def __init__(self, out, accounts, cert, key, tag="", source=""):
        self.port, self.plain = free_ports(2)
        self.stats_path = os.path.join(out, f"hub{tag}-stats.json")
        env = dict(os.environ, SUBLEVELS_NMDC_LISTEN=f"127.0.0.1:{self.plain}",
                   SUBLEVELS_NMDCS_ADDRESS=f"nmdcs://127.0.0.1:{self.port}",
                   SUBLEVELS_NMDCS_LISTEN=f"127.0.0.1:{self.port}", SUBLEVELS_TLS_CERT=cert,
                   SUBLEVELS_TLS_KEY=key, SUBLEVELS_HUBLISTS="off",
                   SUBLEVELS_ACCOUNTS_FILE=accounts, SUBLEVELS_HUB_NAME="passwd probe")
        self.log_path = os.path.join(out, f"hub{tag}.log")
        self.log = open(self.log_path, "w")
        self.proc = subprocess.Popen([sys.executable, os.path.join(SERVER, "tools", "run_hub.py"),
                                      "--stats", self.stats_path]
                                     + (["--accounts-source", source] if source else []),
                                     env=env, stdout=self.log, stderr=subprocess.STDOUT)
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

    def refused(self, why: str) -> int:
        return self.stats().get("refusals", {}).get(why, 0)

    def stop(self):
        self.proc.send_signal(signal.SIGTERM)
        try:
            self.proc.wait(15)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.log.close()


def airdcpp(binary, root, url, nick, one_time, new, findings, hub, tx=None) -> None:
    from airdcpp_interop import Airdcpp

    tcp, udp, tls, http = free_ports(4)
    dc = Airdcpp(binary, os.path.join(root, "airdcpp"), http)
    try:
        if not check("AirDC++: its API answers", dc.wait_up()):
            return
        dc.api("POST", "/settings/set", {
            "nick": nick, "tcp_port": tcp, "udp_port": udp, "tls_port": tls,
            "connection_auto_v4": False, "connection_mode_v4": 0,
            "connection_ip_v4": "127.0.0.1", "connection_mode_v6": -1})

        def session(password):
            sid = dc.api("POST", "/hubs", {"hub_url": url})["id"]
            st = dc.poll(lambda: (s := dc.api("GET", f"/hubs/{sid}")["connect_state"]["id"])
                         in ("password", "connected", "disconnected") and s, 30)
            if st == "password":
                dc.api("POST", f"/hubs/{sid}/password", {"password": password})
                st = dc.poll(lambda: (s := dc.api("GET", f"/hubs/{sid}")["connect_state"]["id"])
                             in ("connected", "disconnected", "password") and s != "password"
                             and s, 30)
            return sid, st

        def texts(sid):
            out = []
            for m in dc.api("GET", f"/hubs/{sid}/messages/0"):
                body = m.get("chat_message") or m.get("status_message") or {}
                out.append(str(body.get("text", "")))
            return out

        sid, st = session(one_time)
        check("AirDC++: logs in over nmdcs:// with its one-time password", st == "connected",
              str(st))
        dc.api("POST", f"/hubs/{sid}/chat_message", {"text": f"+passwd {one_time} {new}"})
        said = dc.poll(lambda: next((t for t in texts(sid) if "Password changed" in t
                                     or "password" in t.lower() and "+passwd" not in t), None),
                       15)
        check("AirDC++: +passwd answers that the password changed",
              bool(said and "Password changed" in said), str(said))
        echoed = [t for t in texts(sid) if one_time in t or new in t]
        findings.append(f"- AirDC++ 2.14.0: the bot answered {said!r}; lines in its hub window "
                        f"with either password: {len(echoed)} (its own typed line, if it echoes)")
        dc.api("DELETE", f"/hubs/{sid}")
        time.sleep(1.5)
        sid, st = session(new)
        check("AirDC++: logs in again with the new password", st == "connected", str(st))
        dc.api("DELETE", f"/hubs/{sid}")
        time.sleep(1.5)
        before = hub.stats().get("refusals", {}).get("bad_password", 0)
        sid, st = session(one_time)
        after = before
        for _ in range(10):  # the hub's own count: $BadPass sent for this login
            after = hub.stats().get("refusals", {}).get("bad_password", 0)
            if after > before:
                break
        check("AirDC++: the one-time password is refused now", st != "connected"
              and after == before + 1, f"state {st}, the hub's bad_password {before} -> {after}")
        findings.append(f"- AirDC++: the new password logs in; the old one leaves it {st!r}")
        dc.api("DELETE", f"/hubs/{sid}")
        time.sleep(1.5)
        # its registered nick over plain NMDC (an address with no scheme is an NMDC hub)
        sid = dc.api("POST", "/hubs", {"hub_url": f"127.0.0.1:{hub.plain}"})["id"]
        st = dc.poll(lambda: (s := dc.api("GET", f"/hubs/{sid}")["connect_state"]["id"])
                     in ("password", "connected", "disconnected") and s, 30)
        if st == "password":
            dc.api("POST", f"/hubs/{sid}/password", {"password": new})
            st = dc.poll(lambda: (s := dc.api("GET", f"/hubs/{sid}")["connect_state"]["id"])
                         in ("connected", "disconnected", "password") and s != "password" and s,
                         30)
        check("AirDC++: logs in with its registered nick over plain NMDC", st == "connected", str(st))
        warned = dc.poll(lambda: next((t for t in texts(sid) if "unencrypted" in t), None), 15)
        check("AirDC++: the bot warns it to connect over nmdcs://",
              bool(warned and f"nmdcs://127.0.0.1:{hub.port}" in warned), str(warned))
        findings.append(f"- AirDC++ over plain NMDC: {st!r}, warned {warned!r}")
        dc.api("DELETE", f"/hubs/{sid}")
        if tx is not None:
            time.sleep(1.5)
            airdcpp_txwtf(dc, *tx, findings)
    finally:
        dc.stop()


def airdcpp_txwtf(dc, hub, nick, password, findings) -> None:
    """A TX.WTF account's nick over plain NMDC: the hub refuses it before any password and sends
    $ForceMove to nmdcs://. AirDC++ 2.14.0 follows that by itself (in CI it went straight from
    connecting to password, on the NMDCS connection); a client that stops at its redirect state is
    sent on through the API. Either way it logs in over NMDCS with its password. The checks are the
    hub's: its counts say which connection was refused and which was taken, since AirDC++'s state
    doesn't say which transport it is on.

    The password is given once, and only on the NMDCS connection: AirDC++'s API can show the
    password state while its hub address still reads the plain one (CI, engine lane, 8c70948), and
    a password given then is lost. So it waits for the address to read nmdcs:// and for the hub to
    count the NMDCS connection."""
    def counts():
        st = hub.stats()
        t = st.get("totals", {})
        return (st.get("refusals", {}).get("password_needs_tls", 0),
                t.get("connections.nmdc", 0), t.get("connections.nmdcs", 0))

    dc.api("POST", "/settings/set", {"nick": nick})
    refused0, plain0, tls0 = counts()
    dc.api("POST", "/hubs", {"hub_url": f"127.0.0.1:{hub.plain}"})
    seen, moved_to, answered = [], [], []

    def logged_in():
        for h in dc.api("GET", "/hubs"):
            st = h["connect_state"]
            url = h["hub_url"]
            step = f"{st['id']}@{url.split('://', 1)[0] if '://' in url else 'plain'}"
            if not seen or seen[-1] != step:
                seen.append(step)
            if st["id"] == "redirect":
                moved_to.append(st.get("data", {}).get("hub_url", ""))
                dc.api("POST", f"/hubs/{h['id']}/redirect")
            elif st["id"] == "password" and not answered and url.startswith("nmdcs://") \
                    and counts()[2] > tls0:
                answered.append(url)
                dc.api("POST", f"/hubs/{h['id']}/password", {"password": password})
            elif st["id"] == "connected":
                return h["hub_url"]
        return None

    there = dc.poll(logged_in, 45, every=0.2)
    refused, plain, tls = (a - b for a, b in zip(counts(), (refused0, plain0, tls0)))
    online = hub.stats().get("users", 0)
    check("AirDC++: the TX.WTF hub refuses its plain login before any password, with $ForceMove "
          "(password_needs_tls)", refused == 1 and plain == 1,
          f"plain connections {plain}, refused {refused}")
    check("AirDC++: moves to nmdcs:// and logs in there with its password", bool(there)
          and tls >= 1 and online == 1,
          f"{there}; NMDCS connections {tls}, online {online}; states {' -> '.join(seen)}")
    findings.append(f"- AirDC++, a TX.WTF account over plain NMDC: refused {refused} of {plain} "
                    f"plain connection(s); its states {' -> '.join(seen)}"
                    + (f", redirect state to {moved_to[-1]!r}" if moved_to else
                       ", no redirect state (it followed $ForceMove itself)")
                    + f"; its password given on {answered[0] if answered else 'none'}; then "
                    f"{'logged in on ' + there if there else 'not in'} ({tls} NMDCS connection(s))")
    for h in dc.api("GET", "/hubs"):
        dc.api("DELETE", f"/hubs/{h['id']}")


def ncdc(binary, root, url, nick, one_time, new, out, findings, hub, tx=None) -> None:
    from ncdc_interop import Ncdc

    def login(password, again=False, where_to=None):
        where = os.path.join(root, again or "first")  # ncdc's own directory each
        os.makedirs(where, exist_ok=True)
        n = Ncdc(nick, binary, where)
        n.cmd(f"/set nick {nick}")
        n.cmd("/set active false")
        n.cmd(f"/open h {where_to or url}", 1.5)
        asked = n.wait_screen(r"[Pp]assword", 20)
        n.cmd(f"/password {password}", 2.0)
        return n, asked

    n, asked = login(one_time)
    try:
        check("ncdc: is asked for its password", asked)
        n.cmd(f"+passwd {one_time} {new}", 2.0)
        changed = n.wait_screen(r"Password changed", 15)
        check("ncdc: +passwd answers that the password changed", changed)
        findings.append(f"- ncdc: asked for a password {asked}; +passwd answered {changed}")
    finally:
        n.stop(out)
    n, _ = login(new, again="second")
    try:
        users = 0
        for _ in range(10):
            users = hub.stats().get("users", 0)
            if users:
                break
        check("ncdc: logs in again with the new password", users == 1, f"{users} online")
    finally:
        n.stop(out)
    # its registered nick over plain NMDC: taken, and warned
    n, asked = login(new, again="third", where_to=f"127.0.0.1:{hub.plain}")
    try:
        warned = n.wait_screen(r"unencrypted", 15)
        check("ncdc: logs in with its registered nick over plain NMDC, and is warned",
              asked and warned, f"asked {asked}, warned {warned}")
        findings.append(f"- ncdc over plain NMDC: asked for its password {asked}; warned {warned}")
    finally:
        n.stop(out)
    if tx is None:
        return
    # a TX.WTF account's nick over plain NMDC: refused before $GetPass, told, and moved
    txhub, txnick, _ = tx
    before = txhub.refused("password_needs_tls")
    where = os.path.join(root, "txwtf")
    os.makedirs(where, exist_ok=True)
    n = Ncdc(txnick, binary, where)
    try:
        n.cmd(f"/set nick {txnick}")
        n.cmd("/set active false")
        n.cmd(f"/open htx 127.0.0.1:{txhub.plain}", 1.5)
        told = n.wait_screen(r"Log in over TLS", 20)
        time.sleep(3.0)  # whatever it makes of the $ForceMove
        after = txhub.refused("password_needs_tls")
        check("ncdc: a TX.WTF account's nick over plain NMDC is refused before any password",
              after > before, f"the hub's password_needs_tls {before} -> {after}")
        screen = "\n".join(line for line in n.screen().splitlines()
                           if any(k in line.lower() for k in ("redirect", "nmdcs", "tls",
                                                              "password")))[-800:]
        findings += [f"- ncdc, a TX.WTF account over plain NMDC: told {told}; its screen's lines "
                     "on it:", "", "```", screen, "```"]
    finally:
        n.stop(out)


def main(args) -> int:
    out = os.path.abspath(args.out)
    os.makedirs(out, exist_ok=True)
    root = tempfile.mkdtemp(prefix="sublevels-passwd-")
    cert, key = os.path.join(root, "hub.crt"), os.path.join(root, "hub.key")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=127.0.0.1", "-keyout", key, "-out", cert], check=True,
                   capture_output=True)
    from sublevels.nmdc.accounts import hash_password

    clients = {"dcdora": "airdcpp", "ncnick": "ncdc"}
    one_time = {n: secrets.token_urlsafe(12) for n in clients}  # this run's only
    new = {n: secrets.token_urlsafe(12) for n in clients}
    accounts = os.path.join(root, "accounts.json")
    with open(accounts, "w") as f:
        json.dump({"accounts": {n: {"password": hash_password(p), "role": "user"}
                                for n, p in one_time.items()}}, f)
    tx_pw = {"txdora": secrets.token_urlsafe(12), "txnick": secrets.token_urlsafe(12)}
    tx_accounts = os.path.join(root, "txwtf-accounts.json")
    with open(tx_accounts, "w") as f:
        json.dump({"accounts": {n: {"password": hash_password(p), "role": "user"}
                                for n, p in tx_pw.items()}}, f)
    hub = Hub(out, accounts, cert, key)
    txhub = Hub(out, tx_accounts, cert, key, tag="-txwtf", source="txwtf")
    findings = ["# +passwd with real clients (G4)", ""]
    try:
        kp = hub.stats().get("nmdcs_keyprint", "")
        url = f"nmdcs://127.0.0.1:{hub.port}/?kp={kp}"
        if args.airdcppd:
            airdcpp(args.airdcppd, root, url, "dcdora", one_time["dcdora"], new["dcdora"],
                    findings, hub, tx=(txhub, "txdora", tx_pw["txdora"]))
        if args.ncdc:
            ncdc(args.ncdc, root, url, "ncnick", one_time["ncnick"], new["ncnick"], out,
                 findings, hub, tx=(txhub, "txnick", tx_pw["txnick"]))
    finally:
        hub.stop()
        txhub.stop()
    log = open(hub.log_path).read() + open(txhub.log_path).read()
    leaked = [p for p in list(one_time.values()) + list(new.values()) + list(tx_pw.values())
              if p in log]
    check("the hubs' logs hold no password", not leaked)
    passed = sum(1 for _, ok, _ in results if ok)
    findings += ["", f"Checks: {passed}/{len(results)} passed."]
    with open(os.path.join(out, "findings.md"), "w") as f:
        f.write("\n".join(findings) + "\n")
    print("\n".join(findings), flush=True)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--airdcppd", default="")
    ap.add_argument("--ncdc", default="")
    ap.add_argument("--out", default="passwd-out")
    sys.exit(main(ap.parse_args()))
