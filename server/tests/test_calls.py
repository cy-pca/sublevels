"""Calls through the hub's relay (docs/CALLS.md §9, C4): bin/sublevels gives arisrvx the call flags,
the hub sets the embedded TX.WTF's calls to its relay and keeps its call keys in the relay's file
(txwtf_calls.py), and the relay admits the call tokens TX.WTF mints.

- bin/sublevels' flags, with a stand-in arisrvx that prints what it was given;
- HubCalls against TX.WTF itself (txwtf-cp312, when it is installed) on SQLite;
- the hub as it is deployed, bin/sublevels running arisrvx with TX.WTF embedded (when arisrvx is
  beside this Python too): a token TX.WTF mints for a real call is admitted at the relay's
  WebSocket upgrade, one for another audience is refused, a rotated key reaches the relay with no
  restart, --no-guests turns calls.allow_anonymous off, and --no-calls clears calls.relay_url;
- the NMDC side (§9, C4's 3): a real call rings an NMDC login, told by the bot, and an NMDC
  guest, declined for at once;
- an app user's country reaching TX.WTF's call rules through the proxy, by the hub's own
  --geoip-db (C4's 4).

CI runs the TX.WTF ones in the step that installs TX.WTF, with SUBLEVELS_REQUIRE_TXWTF set."""

import asyncio
import base64
import json
import logging
import os
import secrets
import socket
import subprocess
import sys
import time

import pytest

from sublevels.txwtf_calls import CallsPlan, HubCalls, plan, relay_takes_hup

if os.environ.get("SUBLEVELS_REQUIRE_TXWTF"):
    import txwtf.api  # noqa: F401

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.dirname(HERE)
SUBLEVELS = os.path.join(SERVER, "bin", "sublevels")
ARISRVX = os.environ.get("SUBLEVELS_TEST_ARISRVX") or os.path.join(sys.prefix, "bin", "arisrvx")


def free_ports(n):
    socks = [socket.socket() for _ in range(n)]
    for s in socks:
        s.bind(("127.0.0.1", 0))
    ports = [s.getsockname()[1] for s in socks]
    for s in socks:
        s.close()
    return ports


# -- bin/sublevels' flags ----------------------------------------------------------------------

STAND_IN = """#!/bin/bash
for e in SUBLEVELS_CALLS SUBLEVELS_CALLS_URL SUBLEVELS_CALLS_ISSUER SUBLEVELS_CALL_KEYS_FILE \\
         SUBLEVELS_CALLS_OFF; do echo "$e=${!e-}"; done
echo "args: $*"
"""


def launch(tmp_path, *args, **env):
    """bin/sublevels serve ARGS with a stand-in arisrvx: (its environment's SUBLEVELS_CALL*
    values, its arguments)."""
    shim = tmp_path / "bin"
    shim.mkdir(exist_ok=True)
    (shim / "arisrvx").write_text(STAND_IN)
    (shim / "arisrvx").chmod(0o755)
    e = {"HOME": str(tmp_path), "PATH": f"{shim}{os.pathsep}/usr/bin{os.pathsep}/bin", **env}
    r = subprocess.run(["bash", SUBLEVELS, "serve", *args], capture_output=True, text=True, env=e,
                       timeout=60)
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    got = dict(line.split("=", 1) for line in lines if line.startswith("SUBLEVELS_"))
    argv = next(line for line in lines if line.startswith("args: "))[6:].split()
    return got, argv


def flags(argv):
    """The --call-* flags in ARGV, by name."""
    return {a: argv[i + 1] for i, a in enumerate(argv) if a.startswith("--call-")}


def test_the_relay_is_given_the_call_flags_from_the_hubs_domain(tmp_path):
    data = tmp_path / "data"
    got, argv = launch(tmp_path, "--data-dir", str(data), TXWTF_LOCAL_DOMAIN="hub.example")
    keys = str(data / "call-keys.json")
    assert flags(argv) == {"--call-keys": keys, "--call-issuer": "https://hub.example",
                           "--call-audience": "wss://hub.example/relay-ws"}
    assert got["SUBLEVELS_CALLS"] == "on"
    assert (got["SUBLEVELS_CALLS_URL"], got["SUBLEVELS_CALLS_ISSUER"],
            got["SUBLEVELS_CALL_KEYS_FILE"]) == ("wss://hub.example/relay-ws",
                                                 "https://hub.example", keys)
    # arisrvx won't start on a missing key file: an empty set until the hub writes TX.WTF's
    assert json.loads((data / "call-keys.json").read_text()) == {"keys": []}
    # ... and a set already there (the last run's) is left for the hub to replace
    (data / "call-keys.json").write_text('{"keys": [{"kid": "kept"}]}\n')
    launch(tmp_path, "--data-dir", str(data), TXWTF_LOCAL_DOMAIN="hub.example")
    assert "kept" in (data / "call-keys.json").read_text()


def test_the_calls_url_and_issuer_may_be_given(tmp_path):
    got, argv = launch(tmp_path, "--data-dir", str(tmp_path / "d"), "--calls-url",
                       "ws://127.0.0.1:7702", "--calls-issuer", "https://localhost")
    assert flags(argv)["--call-audience"] == "ws://127.0.0.1:7702"
    assert flags(argv)["--call-issuer"] == "https://localhost"
    got, argv = launch(tmp_path, "--data-dir", str(tmp_path / "d"),
                       SUBLEVELS_CALLS_URL="wss://other.example/relay-ws",
                       TXWTF_LOCAL_DOMAIN="hub.example")
    assert flags(argv)["--call-audience"] == "wss://other.example/relay-ws"
    assert flags(argv)["--call-issuer"] == "https://hub.example"


def test_no_calls_gives_the_relay_no_call_flags(tmp_path):
    for args, env, why in (
            (["--no-calls"], {"TXWTF_LOCAL_DOMAIN": "hub.example"}, "--no-calls"),
            ([], {"TXWTF_LOCAL_DOMAIN": "hub.example", "SUBLEVELS_CALLS": "off"}, "--no-calls"),
            (["--no-txwtf"], {"TXWTF_LOCAL_DOMAIN": "hub.example"},
             "calls need the hub's own TX.WTF (--txwtf embedded)"),
            (["--txwtf", "https://tx.example"], {"TXWTF_LOCAL_DOMAIN": "hub.example"},
             "calls need the hub's own TX.WTF (--txwtf embedded)"),
            ([], {}, "no --calls-url (the relay's public WebSocket URL), nor TXWTF_LOCAL_DOMAIN "
                     "for wss://<domain>/relay-ws")):
        got, argv = launch(tmp_path, "--data-dir", str(tmp_path / "off"), *args, **env)
        assert flags(argv) == {}, args
        assert (got["SUBLEVELS_CALLS"], got["SUBLEVELS_CALLS_OFF"]) == ("off", why), args
    assert not (tmp_path / "off" / "call-keys.json").exists()
    # --calls after --no-calls: the last one says
    got, argv = launch(tmp_path, "--data-dir", str(tmp_path / "on"), "--no-calls", "--calls",
                       TXWTF_LOCAL_DOMAIN="hub.example")
    assert got["SUBLEVELS_CALLS"] == "on" and flags(argv)


# -- the plan the program reads ------------------------------------------------------------------

def test_the_plan_is_what_bin_sublevels_gave_the_relay():
    on = {"SUBLEVELS_CALLS": "on", "SUBLEVELS_CALLS_URL": "wss://h/relay-ws",
          "SUBLEVELS_CALLS_ISSUER": "https://h", "SUBLEVELS_CALL_KEYS_FILE": "/d/call-keys.json"}
    assert plan(on) == CallsPlan(True, "wss://h/relay-ws", "https://h", "/d/call-keys.json")
    assert plan({**on, "SUBLEVELS_ALLOW_GUESTS": "0"}).no_guests
    assert plan({"SUBLEVELS_CALLS": "off", "SUBLEVELS_CALLS_OFF": "--no-calls"}) == CallsPlan(
        False, why="--no-calls")
    assert plan(on, txwtf_mode="external").why == \
        "calls need the hub's own TX.WTF (--txwtf embedded)"
    # arisrvx run without bin/sublevels (no flags given): off, and said why
    assert not plan({}).on and "bin/sublevels" in plan({}).why


def test_sighup_goes_only_to_a_relay_given_the_key_file(tmp_path):
    """arisrvx takes SIGHUP on a thread of its own only with --call-keys; to anything else it is
    fatal, so the hub sends it only to a process whose command line has the flag for its file."""
    def cmdline(*argv):
        f = tmp_path / "cmdline"
        f.write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
        return str(f)

    relay = cmdline("arisrvx", "--python", "main.py", "--call-keys", "/d/call-keys.json",
                    "--call-issuer", "https://h")
    assert relay_takes_hup("/d/call-keys.json", relay)
    assert not relay_takes_hup("/other/call-keys.json", relay)
    assert not relay_takes_hup("/d/call-keys.json", cmdline("python3", "-m", "pytest"))
    assert not relay_takes_hup("/d/call-keys.json", cmdline("arisrvx", "--call-keys"))
    assert not relay_takes_hup("/d/call-keys.json", str(tmp_path / "none"))


# -- HubCalls against TX.WTF itself --------------------------------------------------------------

@pytest.fixture
def txwtf_db(tmp_path, monkeypatch):
    """A fresh TX.WTF database on SQLite, its tables made (txwtf init-db): its URL."""
    pytest.importorskip("txwtf.api")
    db = f"sqlite+aiosqlite:///{tmp_path / 'txwtf.sqlite3'}"
    for k, v in {"TXWTF_DB_URL": db, "TXWTF_API_DB_URL": db,
                 "TXWTF_STORAGE_PATH": str(tmp_path / "storage")}.items():
        monkeypatch.setenv(k, v)
    (tmp_path / "storage").mkdir()
    subprocess.run([sys.executable, "-m", "txwtf", "init-db", "--skip-root-user"], check=True,
                   capture_output=True, cwd=tmp_path)
    return db


async def calls_settings(db):
    """TX.WTF's calls settings in force (core.calls.call_settings), as its /calls/config gives."""
    from txwtf.core import calls
    from txwtf.core.db import SYSTEM_USER_ID, get_engine, get_session

    engine = get_engine(db)
    try:
        async with get_session(engine, user_id=SYSTEM_USER_ID) as session:
            return await calls.call_settings(session)
    finally:
        await engine.dispose()


async def published(db):
    from txwtf.core import call_tokens
    from txwtf.core.db import SYSTEM_USER_ID, get_engine, get_session

    engine = get_engine(db)
    try:
        async with get_session(engine, user_id=SYSTEM_USER_ID) as session:
            await call_tokens.ensure_call_signing_key(session)
            await session.commit()
            return await call_tokens.call_keys_jwks(session)
    finally:
        await engine.dispose()


def on_plan(tmp_path, **kw):
    return CallsPlan(True, "ws://127.0.0.1:9/relay", "https://localhost",
                     str(tmp_path / "call-keys.json"), **kw)


def test_the_hub_sets_txwtfs_relay_and_writes_its_key_set(txwtf_db, tmp_path, caplog):
    caplog.set_level(logging.INFO, "sublevels")
    jwks = asyncio.run(published(txwtf_db))  # TX.WTF makes its first key at its start
    assert jwks["keys"]
    p = on_plan(tmp_path)

    async def go():
        calls = HubCalls(p, txwtf_db)
        await calls.step()
        assert calls.set_up and p.on
        assert not await calls.refresh()  # nothing changed: nothing written
        await calls.close()

    asyncio.run(go())
    s = asyncio.run(calls_settings(txwtf_db))
    assert (s["enabled"], s["relay_url"]) == (True, "ws://127.0.0.1:9/relay")
    assert s["allow_anonymous"] is True  # left as the admin set it (TX.WTF's default, on)
    assert json.loads((tmp_path / "call-keys.json").read_text()) == jwks
    assert "calls: on, at ws://127.0.0.1:9/relay" in caplog.text


def test_no_guests_turns_allow_anonymous_off(txwtf_db, tmp_path):
    asyncio.run(published(txwtf_db))

    async def go():
        calls = HubCalls(on_plan(tmp_path, no_guests=True), txwtf_db)
        await calls.step()
        await calls.close()

    asyncio.run(go())
    s = asyncio.run(calls_settings(txwtf_db))
    assert s["enabled"] and s["allow_anonymous"] is False


def test_calls_off_clears_txwtfs_relay(txwtf_db, tmp_path, caplog):
    caplog.set_level(logging.INFO, "sublevels")
    asyncio.run(published(txwtf_db))

    async def go(p):
        calls = HubCalls(p, txwtf_db)
        await calls.step()
        await calls.close()

    asyncio.run(go(on_plan(tmp_path)))
    assert asyncio.run(calls_settings(txwtf_db))["enabled"]
    os.unlink(tmp_path / "call-keys.json")
    asyncio.run(go(CallsPlan(False, why="--no-calls")))
    s = asyncio.run(calls_settings(txwtf_db))
    assert (s["enabled"], s["relay_url"]) == (False, None)
    assert "calls: off (--no-calls); TX.WTF's calls.relay_url cleared (was ws://127.0.0.1:9/relay)" \
        in caplog.text
    assert not (tmp_path / "call-keys.json").exists()  # off: no key set written


def test_an_issuer_not_txwtfs_turns_calls_off(txwtf_db, tmp_path, caplog):
    """The relay refuses every token of another issuer: calls off, and how to fix it said."""
    asyncio.run(published(txwtf_db))
    p = CallsPlan(True, "ws://127.0.0.1:9/relay", "https://hub.example",
                  str(tmp_path / "call-keys.json"))

    async def go():
        calls = HubCalls(p, txwtf_db)
        await calls.step()
        await calls.close()

    asyncio.run(go())
    assert not p.on and "https://localhost" in p.why
    assert not asyncio.run(calls_settings(txwtf_db))["enabled"]
    assert "--calls-issuer https://localhost" in caplog.text


def test_a_rotated_key_is_written_for_the_relay(txwtf_db, tmp_path, caplog):
    caplog.set_level(logging.INFO, "sublevels")
    asyncio.run(published(txwtf_db))

    async def go():
        calls = HubCalls(on_plan(tmp_path), txwtf_db)
        await calls.step()
        before = json.loads((tmp_path / "call-keys.json").read_text())
        subprocess.run([sys.executable, "-m", "txwtf", "rotate-call-key", "--db-url", txwtf_db],
                       check=True, capture_output=True, cwd=tmp_path)
        assert await calls.refresh()
        after = json.loads((tmp_path / "call-keys.json").read_text())
        await calls.close()
        return before, after

    before, after = asyncio.run(go())
    kids = [k["kid"] for k in after["keys"]]
    assert len(kids) == len(before["keys"]) + 1 and before["keys"][0]["kid"] in kids
    assert "TX.WTF's call keys changed" in caplog.text


def test_a_failure_is_logged_once_and_never_stops_the_hub(tmp_path, caplog):
    class Broken:
        async def get_setting(self, *a, **k):
            raise RuntimeError("database is down")

    class Db:
        SYSTEM_USER_ID = 0

        def get_engine(self, url):
            return object()

        def get_session(self, engine, user_id):
            class S:
                async def __aenter__(self):
                    return self

                async def __aexit__(self, *a):
                    return False
            return S()

    class Oidc:
        async def oidc_issuer(self, session):
            raise RuntimeError("database is down\nwith its statement")

    calls = HubCalls(on_plan(tmp_path), "postgresql://h/db", core=Broken(), db=Db(),
                     tokens=object(), oidc=Oidc())
    asyncio.run(calls.step())
    asyncio.run(calls.step())
    assert not calls.set_up
    assert caplog.text.count("could not set TX.WTF's calls") == 1
    assert "with its statement" not in caplog.text


# -- the hub as deployed: bin/sublevels, arisrvx, TX.WTF embedded ---------------------------------

def upgrade(port, protocols):
    """A WebSocket upgrade to the relay offering PROTOCOLS: (status, body)."""
    key = base64.b64encode(os.urandom(16)).decode()
    with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
        s.sendall((f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\n"
                   f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                   f"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Protocol: {protocols}\r\n\r\n"
                   ).encode())
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = s.recv(4096)
            if not chunk:
                break
            data += chunk
        head, _, body = data.partition(b"\r\n\r\n")
        if not head.startswith(b"HTTP/1.1 101"):
            s.settimeout(2)
            try:
                while chunk := s.recv(4096):
                    body += chunk
            except OSError:
                pass
    status = int(head.split()[1]) if head else 0
    return status, body.decode(errors="replace").strip()


def call_offer(token):
    return f"cvc.v1,cvc-call.{token}"


class Hub:
    """bin/sublevels serve, as deployed, on loopback ports, with TX.WTF embedded on SQLite; ENV
    added to its environment."""

    def __init__(self, tmp_path, *args, **env):
        self.tmp = tmp_path
        self.state, self.media, self.ws, self.nmdc, self.http, self.tx = free_ports(6)
        self.db = f"sqlite+aiosqlite:///{tmp_path / 'txwtf.sqlite3'}"
        self.env = {**os.environ, "PATH": f"{os.path.dirname(ARISRVX)}{os.pathsep}"
                                          f"{os.environ.get('PATH', '')}",
                    "TXWTF_DB_URL": self.db, "TXWTF_API_DB_URL": self.db,
                    "TXWTF_STORAGE_PATH": str(tmp_path / "storage"),
                    "TXWTF_API_JWT_SECRET": secrets.token_urlsafe(24),  # this run's only
                    "TXWTF_RATE_LIMIT_EXEMPT_IPS": "127.0.0.1",
                    "SUBLEVELS_HUBLISTS": "off", "SUBLEVELS_NMDCS_LISTEN": "off",
                    "SUBLEVELS_HUB_NAME": "Calls Hub", "PYTHONNOUSERSITE": "1"}
        for k in ("TXWTF_LOCAL_DOMAIN", "SUBLEVELS_CALLS", "SUBLEVELS_CALLS_URL",
                  "SUBLEVELS_CALLS_ISSUER", "SUBLEVELS_DB_URL"):
            self.env.pop(k, None)
        self.env.update(env)
        (tmp_path / "storage").mkdir(exist_ok=True)
        if not (tmp_path / "txwtf.sqlite3").exists():
            subprocess.run([sys.executable, "-m", "txwtf", "init-db", "--skip-root-user"],
                           check=True, capture_output=True, cwd=tmp_path, env=self.env)
        self.url = f"ws://127.0.0.1:{self.ws}"
        self.log = tmp_path / f"hub-{len(list(tmp_path.glob('hub-*.log')))}.log"
        cmd = ["bash", SUBLEVELS, "serve", "--room", "calls",
               "--state-listen", f"127.0.0.1:{self.state}",
               "--media-listen", f"127.0.0.1:{self.media}", "--ws-listen", f"127.0.0.1:{self.ws}",
               "--nmdc", f"127.0.0.1:{self.nmdc}", "--http", f"127.0.0.1:{self.http}",
               "--txwtf", "embedded", "--txwtf-listen", f"127.0.0.1:{self.tx}",
               "--data-dir", str(tmp_path / "data"), "--calls-url", self.url, *args,
               "--", "--shutdown-timeout", "5"]
        self.out = open(self.log, "w")
        self.proc = subprocess.Popen(cmd, stdout=self.out, stderr=subprocess.STDOUT, env=self.env,
                                     cwd=tmp_path)
        self.base = f"http://127.0.0.1:{self.tx}"

    def text(self):
        return self.log.read_text(errors="replace")

    def wait_for(self, what, seconds=120):
        deadline = time.time() + seconds
        while time.time() < deadline:
            if what in self.text():
                return True
            if self.proc.poll() is not None:
                break
            time.sleep(0.25)
        raise AssertionError(f"no {what!r} in the hub's log:\n{self.text()[-4000:]}")

    def health(self):
        import httpx

        return httpx.get(f"http://127.0.0.1:{self.http}/healthz", timeout=5).json()

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(30)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.out.close()


@pytest.fixture
def deployed(tmp_path):
    pytest.importorskip("txwtf.api")
    if not os.access(ARISRVX, os.X_OK):
        pytest.skip(f"no arisrvx at {ARISRVX} (SUBLEVELS_TEST_ARISRVX)")
    hubs = []

    def start(*args, **env):
        hub = Hub(tmp_path, *args, **env)
        hubs.append(hub)
        return hub

    yield start
    for hub in hubs:
        if hub.proc.poll() is None:
            hub.stop()


def account(base, name, password):
    """A TX.WTF account registered and signed in: (its id, its session token)."""
    import httpx

    body = {"username": name, "password": password, "verify_password": password,
            "name": name.title(), "email": f"{name}@example.org"}
    r = httpx.post(f"{base}/user/register", json=body, timeout=30)
    assert r.status_code in (200, 201), r.text
    token = httpx.post(f"{base}/user/login", json={"username": name, "password": password},
                       timeout=30).json()["token"]
    me = httpx.get(f"{base}/user/", headers={"Authorization": f"Bearer {token}"}, timeout=30)
    return me.json()["id"], token


def device_key():
    return base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode()


def a_call(base):
    """ada calls grace, and accepts on this device: (the call's id, ada's call token, ada's
    session token)."""
    import httpx

    password = f"Aa1#{secrets.token_urlsafe(9)}"  # this run's only
    ada, ada_token = account(base, "ada", password)
    grace, _ = account(base, "grace", password)
    auth = {"Authorization": f"Bearer {ada_token}"}
    conv = httpx.post(f"{base}/social/dm/conversations", params={"other_user_id": grace},
                      headers=auth, timeout=30).json()["id"]
    call = httpx.post(f"{base}/calls", json={"conversation_id": conv}, headers=auth, timeout=30)
    assert call.status_code == 200, call.text
    cid = call.json()["id"]
    a = httpx.post(f"{base}/calls/{cid}/accept", json={"device_key": device_key(),
                                                      "media": "audio"}, headers=auth, timeout=30)
    assert a.status_code == 200, a.text
    return cid, a.json()["token"], ada_token


def signed_with(db, audience, call_id, newest=False):
    """A call token signed by TX.WTF's own call key, for AUDIENCE: the newest published key with
    NEWEST (a rotated one, before its not_before), else the one signing."""
    from txwtf.core import call_tokens, oidc
    from txwtf.core.db import SYSTEM_USER_ID, get_engine, get_session

    async def go():
        engine = get_engine(db)
        try:
            async with get_session(engine, user_id=SYSTEM_USER_ID) as session:
                issuer = await oidc.oidc_issuer(session)
                keys = await oidc.get_publishable_keys(session, oidc.PURPOSE_CALLS)
                if newest:
                    k = max(keys, key=lambda k: k.created_time)
                else:
                    k = await oidc.get_active_signing_key(session, oidc.PURPOSE_CALLS)
                claims = call_tokens.call_claims(
                    issuer=issuer, audience=audience, call_id=call_id, subject="1", name="ada",
                    guest=False, device_key=device_key(), max_members=8, media="audio",
                    issued_at=int(time.time()), lifetime=120)
                return call_tokens.sign_call_token(oidc.load_signing_key(k), k.kid, claims), k.kid
        finally:
            await engine.dispose()

    return asyncio.run(go())


def test_the_relay_admits_txwtfs_call_tokens_and_refuses_another_audiences(deployed, tmp_path):
    hub = deployed("--no-guests")
    hub.wait_for("calls: on, at ws://127.0.0.1:")
    # the key set written, then the relay told (SIGHUP), before TX.WTF offers a call
    hub.wait_for("call key(s) in")
    hub.wait_for("[arisrv] calls: SIGHUP: 1 key(s) from")
    assert hub.health()["calls"] == "on"
    import httpx

    config = httpx.get(f"{hub.base}/calls/config", timeout=10).json()
    assert (config["enabled"], config["relay_url"]) == (True, hub.url)
    # --no-guests: a hub that admits no guests rings none
    assert config["allow_anonymous"] is False
    assert "and calls.allow_anonymous off (--no-guests)" in hub.text()
    assert "calls: on | " in hub.text()  # the relay's own line: its call gate is on

    # a token TX.WTF minted for a real call, on its accept: admitted
    cid, token, _ = a_call(hub.base)
    status, body = upgrade(hub.ws, call_offer(token))
    assert status == 101, body
    # one signed by the same key for another audience: refused
    other, _ = signed_with(hub.db, "wss://elsewhere.example/relay-ws", cid)
    status, body = upgrade(hub.ws, call_offer(other))
    assert status == 401, body  # the caller is told only "refused"; the relay's log says why
    hub.wait_for(f"call {cid}: 1 refused (refused) over ws from 127.0.0.1:", 10)
    assert f"aud is not {hub.url}" in hub.text()
    # the same, for this relay's audience: admitted (the test's own minting is TX.WTF's)
    same, _ = signed_with(hub.db, hub.url, cid)
    assert upgrade(hub.ws, call_offer(same))[0] == 101

    # a rotation: the new key is in the relay's file within the hub's next pass, and the relay
    # admits a token it signs within its 10 s re-read, with no restart
    subprocess.run([sys.executable, "-m", "txwtf", "rotate-call-key", "--db-url", hub.db],
                   check=True, capture_output=True, cwd=tmp_path, env=hub.env)
    rotated, kid = signed_with(hub.db, hub.url, cid, newest=True)
    keys = tmp_path / "data" / "call-keys.json"
    deadline = time.time() + 90
    while time.time() < deadline and kid not in keys.read_text():
        time.sleep(1)
    assert kid in keys.read_text(), hub.text()[-3000:]
    deadline = time.time() + 30
    status = 0
    while time.time() < deadline:
        status, body = upgrade(hub.ws, call_offer(rotated))
        if status == 101:
            break
        time.sleep(1)
    assert status == 101, body
    assert hub.proc.poll() is None  # the same relay, never restarted


def test_no_calls_leaves_txwtfs_calls_off(deployed, tmp_path):
    import httpx

    hub = deployed()
    hub.wait_for("calls: on, at ws://127.0.0.1:")
    assert httpx.get(f"{hub.base}/calls/config", timeout=10).json()["enabled"]
    hub.stop()
    # the same database, run again with --no-calls: TX.WTF's relay_url cleared, no call gate
    hub = deployed("--no-calls")
    hub.wait_for("calls: off (--no-calls); TX.WTF's calls.relay_url cleared")
    config = httpx.get(f"{hub.base}/calls/config", timeout=10).json()
    assert (config["enabled"], config["relay_url"]) == (False, None)
    assert hub.health()["calls"] == "off"
    assert "calls: on | " not in hub.text()  # the relay was given no call flags


def self_signed(tmp_path):
    """This run's own certificate and key for the hub's NMDCS, since TX.WTF passwords go over TLS
    only."""
    import shutil

    if shutil.which("openssl") is None:
        pytest.skip("no openssl for the NMDCS certificate")
    cert, key = tmp_path / "hub.crt", tmp_path / "hub.key"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=127.0.0.1", "-keyout", str(key), "-out", str(cert)],
                   check=True, capture_output=True)
    return str(cert), str(key)


def test_a_call_rings_an_nmdc_login_as_a_bot_pm_and_an_nmdc_guests_is_declined(deployed, tmp_path):
    import httpx

    sys.path.insert(0, os.path.join(SERVER, "tools"))
    from nmdc_client import Client

    cert, key = self_signed(tmp_path)
    (nmdcs,) = free_ports(1)
    password = f"Aa1#{secrets.token_urlsafe(9)}"  # this run's only
    pw = tmp_path / "hubsvc.pw"
    pw.write_text(password + "\n")
    pw.chmod(0o600)
    hub = deployed(SUBLEVELS_NMDCS_LISTEN=f"127.0.0.1:{nmdcs}",
                   SUBLEVELS_NMDCS_ADDRESS=f"nmdcs://127.0.0.1:{nmdcs}",
                   SUBLEVELS_TLS_CERT=cert, SUBLEVELS_TLS_KEY=key,
                   SUBLEVELS_PUBLIC_ADDRESS="127.0.0.1:411",
                   SUBLEVELS_TXWTF_HUB_ACCOUNT="hubsvc", SUBLEVELS_TXWTF_HUB_PASSWORD_FILE=str(pw))
    hub.wait_for("calls: on, at ws://127.0.0.1:")
    account(hub.base, "hubsvc", password)  # TX.WTF's first account, its admin: signs guests in
    grace, _ = account(hub.base, "grace", password)
    _, ada_token = account(hub.base, "ada", password)
    auth = {"Authorization": f"Bearer {ada_token}"}

    async def waited(what):
        for _ in range(240):
            if what in hub.text():
                return
            await asyncio.sleep(0.25)
        raise AssertionError(f"no {what!r} in the hub's log:\n{hub.text()[-3000:]}")

    async def pm(c, nick, has):
        return await c.read_until(lambda m: m.startswith(f"$To: {nick} From: sublevels ")
                                  and has in m, 30)

    async def go():
        # grace, logged in over NMDCS with her TX.WTF password: ada's call rings her socket. The
        # hub reads TX.WTF's usernames again about 2 s after an account is made, and until then
        # it takes grace for a guest: in again, until it asks for her password.
        for _ in range(20):
            g = Client("grace")
            await g.connect("127.0.0.1", nmdcs, tls=True)
            await g.login(timeout=15, password=password)
            if "$GetPass|" in g.received:
                break
            await g.close()
            await asyncio.sleep(1)
        assert "$GetPass|" in g.received, "grace's username isn't reserved yet"
        await waited("txwtf dms: grace's event socket is up")
        conv = httpx.post(f"{hub.base}/social/dm/conversations", params={"other_user_id": grace},
                          headers=auth, timeout=30).json()["id"]
        r = httpx.post(f"{hub.base}/calls", json={"conversation_id": conv, "video": True},
                       headers=auth, timeout=30)
        assert r.status_code == 200, r.text
        cid = r.json()["id"]
        m = await pm(g, "grace", "is calling you")
        assert m == ("$To: grace From: sublevels $<sublevels> ada is calling you (video). Answer "
                     f"in the sublevels app or on 127.0.0.1: https://127.0.0.1/app/messages/"
                     f"{conv}|")
        # it rings on: the hub never declines for a login (another device may answer)
        assert httpx.get(f"{hub.base}/calls/{cid}", headers=auth, timeout=30).json()["state"] \
            == "ringing"
        # ada hangs up before anyone answers: its end
        assert httpx.post(f"{hub.base}/calls/{cid}/leave", headers=auth,
                          timeout=30).status_code == 200
        await pm(g, "grace", "The call from ada ended.")
        await g.close()
        theirs = conv

        # zed, an NMDC guest, a TX.WTF guest of its own: its call is declined at once
        z = Client("zed")
        await z.connect("127.0.0.1", hub.nmdc)
        await z.login(timeout=15)
        await waited("txwtf guests: zed is a TX.WTF guest")
        await waited("txwtf dms: zed's event socket is up")
        z.send("$To: ada From: zed $<zed> hello from a guest|")
        conv = None
        for _ in range(60):
            for cv in httpx.get(f"{hub.base}/social/dm/conversations", headers=auth,
                                timeout=30).json():
                if cv["id"] != theirs:
                    conv = cv["id"]
            if conv is not None:
                break
            await asyncio.sleep(0.25)
        assert conv is not None, "no conversation with zed's guest"
        r2 = httpx.post(f"{hub.base}/calls", json={"conversation_id": conv}, headers=auth,
                        timeout=30)
        assert r2.status_code == 200, r2.text
        m = await pm(z, "zed", "tried to call you")
        assert m.endswith("ada tried to call you. Calls need the app; sign in there to take "
                          "them.|")
        view = httpx.get(f"{hub.base}/calls/{r2.json()['id']}", headers=auth, timeout=30).json()
        assert view["state"] == "ended", view
        await z.close()

    asyncio.run(go())
    assert password not in hub.text()


def test_an_app_users_country_reaches_txwtfs_call_rules_through_the_proxy(deployed, tmp_path):
    """C-D7's country rules for a caller who reaches the hub's TX.WTF as an app user does: through
    Apache, which appends the client's address to X-Forwarded-For (SERVER_SETUP §8), from
    loopback, which TX.WTF trusts. TX.WTF places the address by the hub's own --geoip-db, which
    the hub hands it (txwtf_service.geo_env): without it, every caller would be ZZ."""
    import httpx

    sys.path.insert(0, HERE)
    import mmdb_writer

    db = tmp_path / "city.mmdb"
    mmdb_writer.write(str(db), {"81.2.69.0/24": mmdb_writer.city("GB", "London"),
                                "2.16.0.0/16": mmdb_writer.city("DE", "Berlin")})
    hub = deployed("--geoip-db", str(db))
    hub.wait_for("calls: on, at ws://127.0.0.1:")
    assert f"TX.WTF: its GeoIP database is the hub's, {db}" in hub.text()
    password = f"Aa1#{secrets.token_urlsafe(9)}"  # this run's only
    grace, grace_token = account(hub.base, "grace", password)
    _, ada_token = account(hub.base, "ada", password)
    # grace takes no calls from Germany
    r = httpx.put(f"{hub.base}/calls/policy", json={"countries_mode": "deny", "countries": ["DE"]},
                  headers={"Authorization": f"Bearer {grace_token}"}, timeout=30)
    assert r.status_code == 200, r.text
    auth = {"Authorization": f"Bearer {ada_token}"}
    conv = httpx.post(f"{hub.base}/social/dm/conversations", params={"other_user_id": grace},
                      headers=auth, timeout=30).json()["id"]

    def call(addr):
        return httpx.post(f"{hub.base}/calls", json={"conversation_id": conv},
                          headers={**auth, "X-Forwarded-For": addr}, timeout=30)

    r = call("2.16.4.4")  # ada in Berlin, as Apache forwards her
    assert r.status_code == 403, r.text  # refused, and never told why
    r = call("81.2.69.7")  # ... and in London: it rings
    assert r.status_code == 200, r.text
