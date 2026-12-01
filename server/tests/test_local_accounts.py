"""Hub-local accounts (#109, P2 §4, P6 §3): argon2id, checked off the hub's loop; !reg, !unreg and
!setrole; a password in no log or capture."""

import asyncio

import pytest

from nmdc_fakes import World
from sublevels.nmdc import HubConfig
from sublevels.nmdc.accounts import Accounts
from sublevels.nmdc.capture import Capture
from sublevels.nmdc.passwords import (_scrypt, argon2_available, hash_password, needs_rehash,
                                      verify_password)
from test_passwd import login

needs_argon2 = pytest.mark.skipif(not argon2_available(), reason="no libsodium here")


def admin_hub():
    a = Accounts()
    a.accounts = {}
    a.put("Ada", hash_password("admin-pw-1"), "admin")
    a.put("Oscar", hash_password("ops-pw-123"), "op")
    return World(HubConfig(), accounts=a), a


@needs_argon2
def test_new_hashes_are_argon2id_and_old_scrypt_ones_still_work():
    h = hash_password("correct horse")
    assert h.startswith("$argon2id$v=19$") and verify_password("correct horse", h)
    assert not verify_password("wrong horse", h)
    old = _scrypt("legacy pw")
    assert verify_password("legacy pw", old) and needs_rehash(old) and not needs_rehash(h)


@needs_argon2
def test_a_good_login_on_an_old_hash_rehashes_it_with_argon2id():
    a = Accounts()
    a.accounts = {}
    a.put("dora", _scrypt("legacy pw"), "user", True)
    assert asyncio.run(a.check_async("Dora", "legacy pw"))
    assert a.accounts["dora"]["password"].startswith("$argon2id$")
    assert a.role("dora") == "user" and a.location_exempt("dora")  # kept
    assert not asyncio.run(a.check_async("dora", "nope"))
    assert asyncio.run(a.check_async("dora", "legacy pw"))


def test_reg_sends_the_password_to_the_admin_alone_once():
    w, acc = admin_hub()
    s, conn = login(w, "Ada", "admin-pw-1")
    x, cx = login(w, "Oscar", "ops-pw-123")
    conn.take()
    cx.take()
    w.send(s, "<Ada> !reg newbie op|")
    out = conn.take()
    pm = [m for m in out if m.startswith("$To: Ada From: sublevels $<sublevels> newbie's password")]
    assert len(pm) == 1 and "<sublevels> Registered newbie (op).|" in out
    password = pm[0].split("shown this once: ")[1].split(" ")[0]
    assert acc.role("newbie") == "op" and acc.check("newbie", password)
    assert not any(password in m for m in cx.take())  # no one else
    assert not any(password in str(e) for e in w.hub.actions)  # nor the oplog
    assert [e["action"] for e in w.hub.actions][-1] == "register"
    n, cn = login(w, "newbie", password)
    assert n.state == "online" and n.is_op


def test_reg_unreg_and_setrole_are_for_admins():
    w, acc = admin_hub()
    o, co = login(w, "Oscar", "ops-pw-123")
    co.take()
    w.send(o, "<Oscar> !reg someone|")
    assert "<sublevels> Only an admin may do that.|" in co.take()
    s, conn = login(w, "Ada", "admin-pw-1")
    conn.take()
    w.send(s, "<Ada> !setrole Oscar admin|")
    assert "<sublevels> Oscar is admin now.|" in conn.take() and acc.role("oscar") == "admin"
    assert w.hub.users["oscar"].role == "admin"  # online, at once
    w.send(s, "<Ada> !setrole Oscar boss|", "<Ada> !reg Oscar|", "<Ada> !unreg nobody|")
    assert [m for m in conn.take() if m.startswith("<sublevels>")] == [
        "<sublevels> A role is one of user, op, admin.|",
        "<sublevels> Oscar is registered already: !setrole changes its role.|",
        "<sublevels> nobody has no account.|"]
    w.send(s, "<Ada> !unreg oscar|")
    assert "<sublevels> Removed oscar's account.|" in conn.take()
    assert not acc.is_registered("Oscar") and w.hub.users["oscar"].role == "user"


def test_a_mypass_is_never_in_a_capture(tmp_path):
    c = Capture(str(tmp_path), 1, "nmdcs", ("10.0.0.1", 5))
    c.received(b"$ValidateNick dora|")
    c.received(b"$MyPass hunter2-secret|")
    c.close("by the client")
    (f,) = tmp_path.glob("*.log")
    text = f.read_text()
    assert "hunter2-secret" not in text and "$MyPass <redacted>|" in text


def test_the_password_is_checked_off_the_loop_on_real_sockets():
    from nmdc_client import Client
    from sublevels.nmdc.hub import Hub
    from sublevels.nmdc.listener import start_listeners

    acc = Accounts()
    acc.accounts = {}
    acc.put("Dora", hash_password("one-time-pw"), "user")

    async def go():
        hub = Hub(HubConfig(nmdc_listen="127.0.0.1:0", nmdcs_listen="off", transport="asyncio",
                            password_requires_tls=False), accounts=acc)
        listeners = await start_listeners(hub)
        port = next(n for p, _, n in listeners.addresses() if p == "nmdc")
        try:
            c = Client("Dora")
            await c.connect("127.0.0.1", port)
            await c.login(password="one-time-pw")
            await c.close()
            bad = Client("dora")
            await bad.connect("127.0.0.1", port)
            with pytest.raises(RuntimeError, match="BadPass"):
                await bad.login(password="wrong-pw-1", timeout=5)
            await bad.close()
            return hub.counters.snapshot()
        finally:
            await listeners.close(hub)

    snap = asyncio.run(go())
    assert snap["totals"]["logins"] >= 1


def test_the_cli_makes_a_password_and_prints_it_once(tmp_path, capsys):
    from sublevels.nmdc.accounts import main

    f = str(tmp_path / "accounts.json")
    assert main([f, "add", "newbie", "--role", "op", "--generate"]) == 0
    password = capsys.readouterr().out.strip()
    assert len(password) >= 12 and "|" not in password and "$" not in password
    acc = Accounts.from_json(f)
    assert acc.role("newbie") == "op" and acc.check("newbie", password)
    assert password not in open(f).read()  # only its hash is kept


def test_admins_manage_accounts_over_room_call(server, harness):
    """The console's way (#109): an admin adds one and gets its password in the reply alone."""
    from pycvc.ariadne import CallError

    from sublevels.identity import Authenticator
    from sublevels.rpc import ACCOUNTS
    from test_identity import ADMIN, JWT, OP, OTHER, FakeTxwtf

    hub = server.hub
    old_acc, old_auth = hub.accounts, server.host._authenticate
    acc = Accounts()
    acc.accounts = {}
    hub.accounts = acc
    server.host.authenticate(Authenticator("http://127.0.0.1:8086", fetch=FakeTxwtf(
        {JWT: ADMIN, OTHER: {**OP, "groups": []}})))
    try:
        admin = harness.connect(JWT, transport="ws")
        r = admin.call(ACCOUNTS[1], "newbie", "op")
        assert r["ok"] and r["role"] == "op" and acc.check("newbie", r["password"])
        assert not any(r["password"] in str(e) for e in hub.actions)
        assert admin.call(ACCOUNTS[1], "newbie")["ok"] is False  # registered already
        assert admin.call(ACCOUNTS[0])["accounts"] == [
            {"nick": "newbie", "role": "op", "location_exempt": False}]
        assert admin.call(ACCOUNTS[3], "newbie", "admin")["role"] == "admin"
        assert admin.call(ACCOUNTS[2], "newbie")["ok"] and not acc.is_registered("newbie")
        user = harness.connect(OTHER, transport="ws")
        for name, args in ((ACCOUNTS[0], ()), (ACCOUNTS[1], ("x",)), (ACCOUNTS[2], ("x",)),
                           (ACCOUNTS[3], ("x", "op"))):
            with pytest.raises(CallError) as e:
                user.call(name, *args)
            assert e.value.code == "forbidden", name
    finally:
        hub.accounts, server.host._authenticate = old_acc, old_auth
