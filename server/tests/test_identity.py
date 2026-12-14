"""docs/IDENTITY.md §3 (I2): the relay's authenticate hook. TX.WTF sessions become principals with
roles, guests and the room token are judged as the relay would, and the admin room-calls follow."""

import asyncio
from types import SimpleNamespace

import pytest

from sublevels.identity import (Authenticator, local_url, parse_roles, provider_host, roles_of,
                                signed_in, txwtf_id, url_host)

JWT = "eyJhbGciOiJIUzI1NiJ9.eyJ1c2VyX2lkIjoxfQ.c2lnbmF0dXJl"  # the shape only: TX.WTF judges it
OTHER = "eyJhbGciOiJIUzI1NiJ9.eyJ1c2VyX2lkIjoyfQ.b3RoZXI"


class FakeTxwtf:
    """TX.WTF's ``GET /user/``: the users its sessions belong to."""

    def __init__(self, users=None, down=False):
        self.users = users or {}
        self.down = down
        self.asked = []

    async def __call__(self, url, token):
        self.asked.append((url, token))
        if self.down:
            raise OSError("connection refused")
        user = self.users.get(token)
        return (200, user) if user is not None else (401, {"detail": "Invalid token"})


ADMIN = {"id": 1, "username": "joe", "enabled": True, "is_admin": True, "groups": []}
OP = {"id": 2, "username": "dora", "enabled": True, "is_admin": False,
      "groups": [{"group_id": 7, "group_name": "sublevels-ops", "is_group_admin": False}]}


def cred(bearer="", transport="ws", peer="198.51.100.7:5555"):
    return SimpleNamespace(bearer=bearer, transport=transport, peer=peer)


def run(coro):
    return asyncio.run(coro)


def test_a_session_becomes_a_principal_with_its_roles():
    tx = FakeTxwtf({JWT: ADMIN, OTHER: OP})
    auth = Authenticator("http://127.0.0.1:8086", fetch=tx,
                         roles=parse_roles("sublevels-ops=op"))
    p = run(auth(cred(JWT)))
    assert p["id"] == "txwtf:1" and p["name"] == "joe" and p["account"] == "1"
    assert p["roles"] == ["admin", "op"] and len(p["session"]) == 16
    assert JWT not in str(p)  # the token is never kept in the principal
    assert run(auth(cred(OTHER)))["roles"] == ["op"]
    assert tx.asked[0] == ("http://127.0.0.1:8086/user/", JWT)


def test_a_txwtf_guest_is_a_guest_of_the_hubs():
    """DM3c: TX.WTF's GET /user/ says is_guest (a device-key guest, the app's): a txguest:
    principal, a guest of the hub's (no roles whatever its groups, not signed in), with its
    TX.WTF id for its DMs."""
    guest = {"id": 9, "username": "guest-0123456789ab", "enabled": True, "is_admin": False,
             "is_guest": True,
             "groups": [{"group_id": 7, "group_name": "sublevels-ops", "is_group_admin": False}]}
    auth = Authenticator("http://127.0.0.1:8086", fetch=FakeTxwtf({JWT: guest}),
                         roles=parse_roles("sublevels-ops=op"))
    p = run(auth(cred(JWT)))
    assert p["id"] == "txguest:9" and p["account"] == "9" and p["guest"] is True
    assert p["roles"] == [] and p["name"] == "guest-0123456789ab"
    assert not signed_in(p["id"]) and txwtf_id(p) == 9
    assert JWT not in str(p)
    assert txwtf_id({"id": "txwtf:1", "account": "1"}) == 1
    assert txwtf_id({"id": "guest:ws:127.0.0.1:1"}) is None
    assert txwtf_id({"id": "account:Hubby", "account": "Hubby"}) is None


def test_refusals():
    tx = FakeTxwtf({JWT: ADMIN})
    auth = Authenticator("http://127.0.0.1:8086", fetch=tx)
    assert run(auth(cred(OTHER))) is None  # TX.WTF says 401: signed out or expired
    assert run(auth(cred("not-a-session"))) is None  # in an open room, a bad bearer is no guest
    disabled = Authenticator("http://t", fetch=FakeTxwtf({JWT: {**ADMIN, "enabled": False}}))
    assert run(disabled(cred(JWT))) is None
    down = Authenticator("http://t", fetch=FakeTxwtf(down=True))
    assert run(down(cred(JWT))) is None  # no TX.WTF, no session admitted
    assert Authenticator("", fetch=tx).counts["refused"] == 0
    assert run(Authenticator("", fetch=tx)(cred(JWT))) is None  # no TX.WTF to ask


def test_guests_and_the_room_token():
    open_room = Authenticator("http://t", fetch=FakeTxwtf())
    g = run(open_room(cred("")))
    assert g == {"id": "guest:ws:198.51.100.7:5555", "name": "guest", "roles": []}
    closed = Authenticator("http://t", room_token="s3cret-room-token", fetch=FakeTxwtf())
    assert run(closed(cred(""))) is None  # the room has a token: no bearer, no entry
    assert run(closed(cred("s3cret-room-token")))["roles"] == []
    assert run(closed(cred("wrong-token"))) is None


def test_sessions_are_asked_once_a_minute():
    tx = FakeTxwtf({JWT: ADMIN})
    now = [100.0]
    auth = Authenticator("http://t", fetch=tx, clock=lambda: now[0])
    for _ in range(3):
        run(auth(cred(JWT)))
    assert len(tx.asked) == 1 and auth.counts["cached"] == 2
    now[0] += 61
    tx.users.clear()  # signed out since
    assert run(auth(cred(JWT))) is None and len(tx.asked) == 2


def test_roles_and_settings():
    assert parse_roles("") == {}
    assert parse_roles(" sublevels-ops=op , hub-admins=admin ") == \
        {"sublevels-ops": "op", "hub-admins": "admin"}
    for bad in ("ops", "ops=root", "=op"):
        with pytest.raises(ValueError, match="SUBLEVELS_TXWTF_ROLES"):
            parse_roles(bad)
    assert roles_of({"is_admin": False, "groups": []}, {}) == []
    assert roles_of({"groups": [{"group_name": "hub-admins"}]}, {"hub-admins": "admin"}) == \
        ["admin", "op"]
    assert local_url("http://0.0.0.0:8086/") == "http://127.0.0.1:8086"
    assert local_url("https://tx.example") == "https://tx.example"


def test_the_host_the_lines_name_the_hubs_txwtf_by():
    """As nicotina names a site (its site-host): lower case, the port unless the scheme's own."""
    assert url_host("https://Tx.Example:443/app") == "tx.example"
    assert url_host("http://127.0.0.1:8086") == "127.0.0.1:8086"
    assert url_host("https://user@[2001:db8::1]:8443/") == "[2001:db8::1]:8443"
    assert url_host("") == ""
    assert provider_host("embedded", "http://127.0.0.1:8086", {"TXWTF_LOCAL_DOMAIN": " Tx.Example "},
                         "hub.example:411") == "tx.example"
    assert provider_host("external", "https://social.example/", {}) == "social.example"
    assert provider_host("embedded", "http://127.0.0.1:8086", {}, "hub.example:411") == "hub.example"
    assert provider_host("embedded", "http://127.0.0.1:8086", {}, "[2001:db8::5]:411") == "[2001:db8::5]"
    assert provider_host("embedded", "http://127.0.0.1:8086", {}, "") == ""  # never the loopback
    assert provider_host("off", "", {}, "hub.example:411") == ""


def test_the_room_token_file(tmp_path):
    f = tmp_path / "room.token"
    f.write_text("from-the-file\n")
    auth = Authenticator.from_env("http://t", {"SUBLEVELS_ROOM_TOKEN_FILE": str(f),
                                               "SUBLEVELS_TXWTF_ROLES": "ops=op"})
    assert auth.room_token == "from-the-file" and auth.roles == {"ops": "op"}


@pytest.fixture
def hooked(server, harness):
    """The service's Host with the hook in place, as serve() puts it there with a TX.WTF."""
    tx = FakeTxwtf({JWT: ADMIN, OTHER: {**OP, "groups": []}})
    auth = Authenticator("http://127.0.0.1:8086", fetch=tx)
    old = server.host._authenticate
    server.host.authenticate(auth)
    try:
        yield harness
    finally:
        server.host._authenticate = old


def test_whoami_and_the_admin_calls_over_room_call(hooked):
    from pycvc.ariadne.testing import CallError, Refused

    from sublevels.rpc import WHOAMI

    admin = hooked.connect(JWT, transport="ws")
    got = admin.call(WHOAMI)
    assert {k: got[k] for k in ("id", "name", "account", "roles", "guest")} == {
        "id": "txwtf:1", "name": "joe", "account": "1", "roles": ["admin", "op"], "guest": False}
    assert admin.call("sublevels.bans", "")["ok"]  # an admin's room-call, no shared token
    user = hooked.connect(OTHER, transport="ws")
    assert user.call(WHOAMI)["roles"] == []
    with pytest.raises(CallError) as e:
        user.call("sublevels.bans", "")
    assert e.value.code == "forbidden"
    guest = hooked.connect("", transport="ws")
    assert guest.call(WHOAMI)["id"].startswith("guest:") and guest.call(WHOAMI)["roles"] == []
    assert guest.call(WHOAMI)["guest"] is True
    with pytest.raises(Refused):
        hooked.connect("eyJ.not.this", transport="ws")


def test_against_a_real_txwtf(tmp_path, monkeypatch):
    """The hook against TX.WTF itself (txwtf-cp312, when it is installed): a registered admin's
    session token becomes an admin principal, a user's has no roles, and a signed-out session
    is refused."""
    pytest.importorskip("txwtf.api")
    import secrets
    import socket
    import subprocess
    import sys
    import threading
    import time

    import httpx
    import uvicorn

    db = f"sqlite+aiosqlite:///{tmp_path / 'txwtf.sqlite3'}"
    for k, v in {"TXWTF_DB_URL": db, "TXWTF_STORAGE_PATH": str(tmp_path / "storage"),
                 "TXWTF_API_JWT_SECRET": secrets.token_urlsafe(24)}.items():
        monkeypatch.setenv(k, v)
    (tmp_path / "storage").mkdir()
    subprocess.run([sys.executable, "-m", "txwtf", "init-db", "--skip-root-user"], check=True,
                   capture_output=True, cwd=tmp_path)
    from txwtf.api import create_app

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(create_app(), host="127.0.0.1", port=port,
                                        log_level="warning"))
    threading.Thread(target=srv.run, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                httpx.get(base + "/docs", timeout=1)
                break
            except httpx.HTTPError:
                time.sleep(0.1)
        token = {}
        for user in ("hubadmin", "plainuser"):  # the first account is TX.WTF's site admin
            pw = "Aa1$" + secrets.token_urlsafe(12)
            r = httpx.post(base + "/user/register", timeout=10, json={
                "username": user, "password": pw, "verify_password": pw, "name": user,
                "email": f"{user}@example.org"})
            assert r.status_code == 200, r.text
            r = httpx.post(base + "/user/login", json={"username": user, "password": pw},
                           timeout=10)
            token[user] = r.json()["token"]
        auth = Authenticator(base)
        admin = run(auth(cred(token["hubadmin"])))
        assert admin["name"] == "hubadmin" and admin["roles"] == ["admin", "op"]
        assert run(auth(cred(token["plainuser"])))["roles"] == []
        httpx.post(base + "/user/logout", timeout=10,
                   headers={"Authorization": f"Bearer {token['plainuser']}"})
        auth.cache.clear()
        assert run(auth(cred(token["plainuser"]))) is None
    finally:
        srv.should_exit = True


def test_the_admin_console_over_room_call(hooked):
    """C1's console for a TX.WTF admin with no admin token: its tree and its edits."""
    from pycvc.ariadne.testing import CallError

    admin = hooked.connect(JWT, transport="ws")
    got = admin.call("sublevels.console", 0, 10)
    assert got["ok"] and got["tree"]["role"] == "admin" and "settings" in got["tree"]
    assert admin.call("sublevels.set", "topic", "set over room-call")["ok"]
    assert admin.call("sublevels.console")["tree"]["settings"]["topic"] == "set over room-call"
    assert admin.call("sublevels.set", "nope", "x")["ok"] is False
    assert admin.call("sublevels.save_doc", "motd", "hello from the browser")["ok"]
    assert admin.call("sublevels.console")["tree"]["docs"]["motd"] == "hello from the browser"
    assert admin.call("sublevels.save_doc", "faq", "x")["ok"] is False
    user = hooked.connect(OTHER, transport="ws")
    for name, args in (("sublevels.console", ()), ("sublevels.set", ("topic", "x")),
                       ("sublevels.save_doc", ("motd", "x")), ("sublevels.register_lists", ())):
        with pytest.raises(CallError) as e:
            user.call(name, *args)
        assert e.value.code == "forbidden", name


def test_an_op_acts_over_room_call_under_p6s_rules(server, harness):
    """P6 §6 (the hub view's user menu, C2): ops as well as admins may kick, redirect, ban, unban,
    list bans and look a user up, each with its own role's rules: an op may not ban for good."""
    op = harness.client({"id": "txwtf:7", "name": "olive", "roles": ["op"]})
    refused = op.call("sublevels.ban", "ip:198.51.100.77", "perm", "for good")
    assert refused["ok"] is False and "admin" in refused["error"]
    got = op.call("sublevels.ban", "ip:198.51.100.77", "1h", "an hour")
    assert got["ok"], got
    assert any(b["target"] == "ip:198.51.100.77" and b["by"] == "olive"
               for b in op.call("sublevels.bans", "")["bans"])
    assert op.call("sublevels.unban", "ip:198.51.100.77")["ok"]  # its own ban
    assert op.call("sublevels.info", "nobody-here")["ok"]
    # op_max_ban (a day by default) holds on this path too: two days is refused.
    two_days = op.call("sublevels.ban", "ip:198.51.100.78", "2d", "too long")
    assert two_days["ok"] is False and "at most" in two_days["error"]
    # P11 §6.6: the console and analytics are an op's to read; the settings stay an admin's.
    assert op.call("sublevels.analytics", "sessions.active", "10s")["ok"]
    tree = op.call("sublevels.console")["tree"]
    assert tree["role"] == "op" and "settings" in tree
    from pycvc.ariadne.testing import CallError

    for name, args in (("sublevels.set", ("topic", "x")), ("sublevels.save_doc", ("motd", "x")),
                       ("sublevels.register_lists", ())):
        with pytest.raises(CallError) as e:
            op.call(name, *args)
        assert e.value.code == "forbidden", name


def test_whoami_notes_no_account_for_an_unverified_record(server, harness):
    """DM1: a relay row's account comes from that connection's own whoami, keyed by the relay's
    record of the caller (ctx.client, libcvc 4.0.14), and only for a record whose device proved
    its key with one connection open (Hub.note_client; test_participants has the rest). A
    harness client's record is unverified: whoami still says the account, and no row gets it."""
    hub = server.hub
    ada = harness.client({"id": "txwtf:42", "account": "42", "name": "ada", "roles": []})
    assert ada.client["verified"] is False
    assert ada.call("sublevels.whoami")["account"] == "42"
    assert hub.client_account(ada.client["client_id"]) == ""
