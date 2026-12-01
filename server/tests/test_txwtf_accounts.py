"""TX.WTF's accounts for NMDC clients (I3, #109): with TX.WTF on, every username is a registered
nick, logged in with an NMDC app password over TLS, checked off the hub's loop; revoked or removed
accounts are closed; hub-local accounts are inactive."""

import asyncio
import base64
import logging
import sys
import types
from dataclasses import dataclass

from nmdc_fakes import World, myinfo
from sublevels.nmdc import HubConfig
from sublevels.nmdc.accounts import Accounts, hash_password, main
from sublevels.nmdc.txwtf_accounts import OverHttp, TxwtfAccounts, in_process
from sublevels.reserved import ReservedNames, fold
from sublevels.txwtf_service import TxwtfPlan

JOE = {"username": "tfx", "groups": ["sublevels-admins"], "app_password_id": "1",
       "user_id": "7"}
ROLES = {"sublevels-admins": "admin", "sublevels-ops": "op"}


@dataclass(frozen=True)
class Rev:  # T2's AppPasswordRevocation
    user_id: int
    username: str
    app_password_ids: tuple
    scopes: tuple
    reason: str


class Passwords:
    """T2's check, stubbed: tfx's NMDC app password is "app-pw-1"."""

    async def check(self, username, password):
        await asyncio.sleep(0)
        if fold(username) == "tfx" and password == "app-pw-1":
            return dict(JOE)
        return None


def names(*usernames):
    r = ReservedNames(None)
    r.names = {fold(n) for n in usernames}
    return r


def hub(passwords=None, **cfg):
    acc = TxwtfAccounts(names("tfx", "ada"), passwords if passwords is not None else Passwords(),
                        ROLES)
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


def test_revocations_and_removed_accounts_log_out():
    async def go():
        w, acc = hub()
        s, conn = await login(w, "tfx", "app-pw-1")
        assert acc.revoked(Rev(7, "tfx", (2,), ("nmdc",), "revoked")) == []  # another app password
        assert acc.revoked(Rev(7, "tfx", (1,), ("nmdc",), "revoked")) == ["tfx"]
        assert s.state == "closed" and "revoked" in s.close_reason
        assert any("Logged out: its NMDC app password was revoked." in m for m in conn.messages())
        s, conn = await login(w, "tfx", "app-pw-1")
        assert acc.revoked(Rev(7, "tfx", (), (), "account_disabled")) == ["tfx"]
        assert "disabled" in s.close_reason
        s, conn = await login(w, "tfx", "app-pw-1")
        assert await acc.recheck_now() == []
        acc.names.names.discard("tfx")  # removed in TX.WTF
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
                           env={"SUBLEVELS_TXWTF_CLIENT_ID": "hub"})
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

        async def post(url, auth, form):
            calls.append((url, auth, form))
            if form["password"] == "app-pw-1":
                return 200, {"active": True, "user_id": 7, "username": "tfx",
                             "groups": ["sublevels-ops"], "scope": "nmdc", "app_password_id": 1}
            return 401, {"active": False}

        h = OverHttp("https://tx.example/", "hub-client", "s3cret", post=post)
        got = await h.check("tfx", "app-pw-1")
        assert got == {"username": "tfx", "groups": ["sublevels-ops"], "app_password_id": "1",
                       "user_id": "7", "is_admin": False}
        assert await h.check("tfx", "nope") is None
        url, auth, form = calls[0]
        assert url == "https://tx.example/oauth/app-passwords/check"
        assert auth == "Basic " + base64.b64encode(b"hub-client:s3cret").decode()
        assert form == {"username": "tfx", "password": "app-pw-1", "scope": "nmdc"}

        @dataclass(frozen=True)
        class AppPasswordAccount:
            user_id: int
            username: str
            groups: tuple
            app_password_id: int
            scope: str

        listeners = []
        mod = types.ModuleType("fake_txwtf_t2")

        async def check_app_password(username, password, scope="nmdc", *, engine=None):
            assert scope == "nmdc"
            if password == "app-pw-1":
                return AppPasswordAccount(7, "tfx", ("sublevels-admins",), 1, "nmdc")
            return None

        def add_revocation_listener(cb):
            listeners.append(cb)
            return lambda: listeners.remove(cb)
        mod.check_app_password = check_app_password
        mod.add_revocation_listener = add_revocation_listener
        sys.modules["fake_txwtf_t2"] = mod
        p = in_process("fake_txwtf_t2")
        assert (await p.check("tfx", "app-pw-1"))["groups"] == ["sublevels-admins"]
        assert await p.check("tfx", "x") is None
        assert in_process("no_such_module_t2") is None
        assert (await in_process("fake_txwtf_t2:check_app_password").check("tfx", "app-pw-1"))
        assert in_process("fake_txwtf_t2:no_such_function") is None
        acc = TxwtfAccounts(names("tfx"), p, ROLES)
        acc.start(lambda delay, fn: None, asyncio.get_running_loop())
        assert listeners == [acc.revoked]
        acc.stop()
        assert listeners == []
    asyncio.run(go())


def test_a_site_admin_is_admin_whatever_its_groups():
    from sublevels.nmdc.txwtf_accounts import account_dict, roles_from_groups

    @dataclass(frozen=True)
    class WithAdmin:
        user_id: int
        username: str
        groups: tuple
        app_password_id: int
        scope: str
        is_admin: bool

    a = account_dict(WithAdmin(1, "tfx", (), 3, "nmdc", True))
    assert a["is_admin"] and roles_from_groups(a["groups"], ROLES, a["is_admin"]) == ["admin", "op"]
    assert account_dict({"active": True, "username": "x", "groups": ["sublevels-ops"],
                         "is_admin": True})["is_admin"]
    assert roles_from_groups(["sublevels-ops"], ROLES) == ["op"]
    assert roles_from_groups(["other"], ROLES) == []
