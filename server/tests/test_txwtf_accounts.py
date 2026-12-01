"""TX.WTF's accounts for NMDC clients (I3, #109): with TX.WTF on, every username is a registered
nick, logged in with an NMDC app password over TLS, checked off the hub's loop; revoked or removed
accounts are closed; hub-local accounts are inactive."""

import asyncio
import logging
import sys
import types

from nmdc_fakes import World, myinfo
from sublevels.nmdc import HubConfig
from sublevels.nmdc.accounts import Accounts, hash_password, main
from sublevels.nmdc.txwtf_accounts import OverHttp, TxwtfAccounts, in_process
from sublevels.reserved import ReservedNames, fold
from sublevels.txwtf_service import TxwtfPlan

JOE = {"username": "tfx", "enabled": True, "is_admin": True, "groups": [],
       "app_password_id": "ap1"}


class Passwords:
    """T2's checks, stubbed: tfx's NMDC app password is "app-pw-1"."""

    def __init__(self):
        self.revoked: set[str] = set()
        self.asked = 0

    async def check(self, username, password):
        self.asked += 1
        await asyncio.sleep(0)
        if fold(username) == "tfx" and password == "app-pw-1":
            return dict(JOE)
        return None

    async def valid(self, app_password_id):
        return app_password_id not in self.revoked


def names(*usernames):
    r = ReservedNames(None)
    r.names = {fold(n) for n in usernames}
    return r


def hub(passwords=None, **cfg):
    acc = TxwtfAccounts(names("tfx", "ada"), passwords if passwords is not None else Passwords())
    w = World(HubConfig(**cfg), accounts=acc)
    acc.hub = w.hub
    return w, acc


async def login(w, nick, password, *, tls=True):
    s, conn = w.connect("10.0.0.7", tls=tls)
    w.send(s, "$Supports NoHello|", f"$Key {w.key_for(conn)}|", f"$ValidateNick {nick}|")
    if password is not None:
        w.send(s, f"$MyPass {password}|")
        for _ in range(5):  # the check runs off the hub's loop
            await asyncio.sleep(0)
        w.send(s, "$Version 1,0091|", myinfo(nick))
    return s, conn


def test_a_txwtf_username_gets_getpass_and_logs_in_with_its_app_password():
    async def go():
        w, acc = hub()
        s, conn = await login(w, "TFX", None)
        assert conn.take()[-1] == "$GetPass|"  # not #94's refusal: it has an account now
        w.send(s, "$MyPass app-pw-1|")
        for _ in range(5):
            await asyncio.sleep(0)
        w.send(s, "$Version 1,0091|", myinfo("TFX"))
        assert s.online and s.account == "TFX" and s.role == "admin" and s.is_op
        bad, cb = await login(w, "ada", "not-it")
        assert "$BadPass|" in cb.take() and bad.state == "closed"
    asyncio.run(go())


def test_over_a_plain_connection_the_bot_points_at_nmdcs():
    async def go():
        w, acc = hub(nmdcs_address="nmdcs://hub.example:411")
        s, conn = await login(w, "tfx", None, tls=False)
        out = conn.messages()
        assert any("Log in over TLS" in m for m in out) and "$GetPass|" not in out
        assert s.state == "closed"
    asyncio.run(go())


def test_the_right_password_takes_over_a_live_login():
    async def go():
        w, acc = hub()
        a, ca = await login(w, "tfx", "app-pw-1")
        b, cb = await login(w, "tfx", "app-pw-1")
        assert b.online and a.state == "closed" and a.close_reason == "logged in again elsewhere"
    asyncio.run(go())


def test_revoked_app_passwords_and_removed_accounts_are_logged_out():
    async def go():
        p = Passwords()
        w, acc = hub(p)
        s, conn = await login(w, "tfx", "app-pw-1")
        assert await acc.recheck_now() == []
        p.revoked.add("ap1")
        assert await acc.recheck_now() == ["tfx"]
        assert s.state == "closed" and "revoked" in s.close_reason
        p.revoked.clear()
        s, conn = await login(w, "tfx", "app-pw-1")
        acc.names.names.discard("tfx")  # the account removed (or disabled) in TX.WTF
        assert await acc.recheck_now() == ["tfx"] and "gone" in s.close_reason
    asyncio.run(go())


def test_without_t2_no_password_is_accepted():
    async def go():
        w, acc = hub(passwords=False)
        acc.passwords = None
        s, conn = await login(w, "tfx", "app-pw-1")
        assert s.state == "closed" and "$BadPass|" in conn.messages()
    asyncio.run(go())


def test_turning_txwtf_on_makes_local_accounts_inactive(caplog):
    from sublevels.server import use_txwtf_accounts

    local = Accounts()
    local.accounts = {}
    local.put("Dora", hash_password("one-time-pw"), "op")
    w = World(HubConfig(), accounts=local)
    with caplog.at_level(logging.WARNING, logger="sublevels"):
        use_txwtf_accounts(w.hub, TxwtfPlan("external", "https://tx.example"), names("tfx"),
                           env={"SUBLEVELS_TXWTF_SERVICE_TOKEN": "svc"})
    assert isinstance(w.hub.accounts, TxwtfAccounts) and w.hub.accounts.hub is w.hub
    assert "inactive: Dora" in caplog.text
    assert not w.hub.accounts.is_registered("dora") and w.hub.accounts.is_registered("TFX")
    s, conn = w.login("alice", tls=True)
    conn.take()
    w.hub.users["alice"].role, w.hub.users["alice"].is_op = "admin", True
    w.send(s, "<alice> !reg bob|", "<alice> +passwd new-password-1|")
    said = [m for m in conn.take() if m.startswith("<sublevels>")]
    assert len(said) == 2 and all("TX.WTF's" in m for m in said), said


def test_accounts_list_marks_local_ones_inactive_when_txwtf_is_on(tmp_path, capsys, monkeypatch):
    f = str(tmp_path / "accounts.json")
    monkeypatch.setenv("SUBLEVELS_TXWTF", "off")
    main([f, "add", "dora", "--generate"])
    capsys.readouterr()
    main([f, "list"])
    assert capsys.readouterr().out == "dora\tuser\n"
    monkeypatch.setenv("SUBLEVELS_TXWTF", "https://tx.example")
    main([f, "list"])
    assert capsys.readouterr().out == "dora\tuser\tinactive (TX.WTF is on)\n"


def test_the_adapters():
    async def go():
        calls = []

        async def post(url, token, body):
            calls.append((url, token, body))
            return (200, dict(JOE)) if body["password"] == "app-pw-1" else (401, None)

        async def get(url, token):
            calls.append((url, token))
            return (404, None) if "/gone/" in url else (200, {"valid": True})

        h = OverHttp("https://tx.example/", "svc", post=post, get=get)
        assert (await h.check("tfx", "app-pw-1"))["username"] == "tfx"
        assert await h.check("tfx", "nope") is None
        assert calls[0] == ("https://tx.example/user/app-passwords/check", "svc",
                            {"username": "tfx", "password": "app-pw-1", "scope": "nmdc"})
        assert await h.valid("ap1") and not await h.valid("gone")

        mod = types.ModuleType("fake_txwtf_t2")

        async def check_app_password(username, password, scope):
            assert scope == "nmdc"
            return dict(JOE) if password == "app-pw-1" else None

        async def app_password_valid(app_password_id):
            return app_password_id == "ap1"
        mod.check_app_password = check_app_password
        mod.app_password_valid = app_password_valid
        sys.modules["fake_txwtf_t2"] = mod
        p = in_process("fake_txwtf_t2")
        assert (await p.check("tfx", "app-pw-1"))["is_admin"] and await p.valid("ap1")
        assert not await p.valid("ap2")
        assert in_process("no_such_module_t2") is None
    asyncio.run(go())
