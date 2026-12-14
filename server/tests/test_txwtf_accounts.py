"""TX.WTF's accounts for NMDC clients (P2 §4, ID-D3, spec #112): the hub logs in to TX.WTF's own
HTTP API as the user, holds the session token for that connection only, re-checks it, and logs out
when the connection closes. A stub TX.WTF answers at the HTTP level (httpx's MockTransport)."""

import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

import httpx

from nmdc_fakes import World, myinfo
from sublevels.nmdc import HubConfig
from sublevels.nmdc.accounts import Accounts, hash_password, main
from sublevels.nmdc.txwtf_accounts import TxwtfAccounts, ended_line, two_factor_line
from sublevels.reserved import ReservedNames, fold
from sublevels.txwtf_service import TxwtfPlan

ROLES = {"sublevels-ops": "op"}


class StubTxwtf:
    """POST /user/login, GET /user/, POST /user/logout and webfinger, as TX.WTF answers them."""

    def __init__(self):
        self.users = {"tfx": {"id": 1, "password": "tx-pw-1", "is_admin": True, "groups": [],
                              "2fa": False},
                      "dora": {"id": 2, "password": "dora-pw-1", "is_admin": False,
                               "groups": ["sublevels-ops"], "2fa": False},
                      "ada": {"id": 3, "password": "ada-pw-1", "is_admin": False, "groups": [],
                              "2fa": True}}
        self.tokens: dict[str, str] = {}  # live token -> username
        self.requests: list[httpx.Request] = []
        self.expires_in = None  # seconds, to cap expire_delta as TX.WTF might
        self.made = 0

    def user_json(self, name):
        u = self.users[name]
        return {"id": u["id"], "username": name, "enabled": True, "is_admin": u["is_admin"],
                "groups": [{"group_id": 1, "group_name": g, "is_group_admin": False}
                           for g in u["groups"]]}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        token = request.headers.get("authorization", "")[len("Bearer "):]
        if path == "/user/login":
            body = json.loads(request.content)
            u = self.users.get(body["username"])  # exactly, as TX.WTF matches a username
            if u is None or body["password"] != u["password"]:
                return httpx.Response(401, json={"detail": "Invalid username or password"})
            if u["2fa"]:
                return httpx.Response(200, json={"two_factor_required": True, "method": "email",
                                                 "challenge": "c", "expires_in": 300})
            self.made += 1
            t = f"tok{self.made}"
            self.tokens[t] = body["username"]
            secs = self.expires_in if self.expires_in is not None else body["expire_delta"]
            expires = datetime.fromtimestamp(time.time() + secs, timezone.utc).isoformat()
            return httpx.Response(200, json={"user": self.user_json(self.tokens[t]), "token": t,
                                             "expires": expires, "session_uuid": "u"})
        if path == "/user/" and request.method == "GET":
            name = self.tokens.get(token)
            return httpx.Response(200, json=self.user_json(name)) if name else \
                httpx.Response(401, json={"detail": "Not authenticated"})
        if path == "/user/logout":
            self.tokens.pop(token, None)
            return httpx.Response(200, json={})
        if path == "/.well-known/webfinger":
            res = parse_qs(urlsplit(str(request.url)).query)["resource"][0]
            name = res[len("acct:"):].split("@")[0].casefold()
            return httpx.Response(200 if name in self.users else 404, json={})
        return httpx.Response(404)

    def seen(self, path):
        return [r for r in self.requests if r.url.path == path]


def names(*usernames):
    r = ReservedNames(None)
    r.names = {fold(n) for n in usernames}
    r.spellings = {fold(n): n for n in usernames}
    return r


def hub(stub=None, listed=True, **cfg):
    stub = stub or StubTxwtf()
    acc = TxwtfAccounts("http://127.0.0.1:8086", names(*stub.users) if listed
                        else ReservedNames(None), ROLES, domain="tx.example", host="tx.example",
                        session_seconds=cfg.pop("session", 3600),
                        transport=httpx.MockTransport(stub))
    w = World(HubConfig(**cfg), accounts=acc)
    acc.hub = w.hub
    return w, acc, stub


async def settle():
    for _ in range(30):
        await asyncio.sleep(0)


async def login(w, nick, password, *, tls=True, ip="10.0.0.7"):
    s, conn = w.connect(ip, tls=tls)
    w.send(s, "$Supports NoHello|", f"$Key {w.key_for(conn)}|", f"$ValidateNick {nick}|")
    await settle()
    if password is not None and s.state != "closed":
        w.send(s, f"$MyPass {password}|")
        await settle()
        w.send(s, "$Version 1,0091|", myinfo(nick))
    return s, conn


def test_a_txwtf_login_with_its_own_password(caplog):
    async def go():
        w, acc, stub = hub()
        s, conn = await login(w, "TFX", None)
        assert conn.take()[-1] == "$GetPass|"
        with caplog.at_level(logging.DEBUG):
            w.send(s, "$MyPass tx-pw-1|")
            await settle()
        w.send(s, "$Version 1,0091|", myinfo("TFX"))
        assert s.online and s.account == "TFX" and s.role == "admin" and s.is_op
        (req,) = stub.seen("/user/login")
        assert req.headers["x-forwarded-for"] == "10.0.0.7"  # TX.WTF's limit counts the user
        # as TX.WTF spells the account (it matches exactly; the client typed TFX)
        assert json.loads(req.content) == {"username": "tfx", "password": "tx-pw-1",
                                           "expire_delta": 3600}
        assert s.grant.token in stub.tokens and s.grant.expires > time.time() + 3500
        d, cd = await login(w, "dora", "dora-pw-1")
        assert d.online and d.role == "op"  # a mapped group
        # the token and the password: in memory only, never logged
        assert "tx-pw-1" not in caplog.text and s.grant.token not in caplog.text
        assert not any(s.grant.token in str(e) or "tx-pw-1" in str(e) for e in w.hub.actions)
    asyncio.run(go())


def test_a_txwtf_logins_user_row_carries_its_account():
    """DM1: the app's Message opens a TX.WTF DM with a row's ``account``, the TX.WTF user id the
    login's own GET /user/ gave. A guest's row has none."""
    class Tree:
        def __init__(self):
            self.values = {}

        def set_tree(self, key, value):
            self.values[key] = value

    async def go():
        w, acc, stub = hub()
        w.hub.tree = tree = Tree()
        w.hub.read_scoped = True  # the relay scopes reads: the accounts are written
        d, _ = await login(w, "dora", "dora-pw-1")
        assert d.online and d.grant.user_id == "2"
        g, _ = await login(w, "visitor", None, ip="10.0.0.8")
        w.send(g, "$Version 1,0091|", myinfo("visitor"))
        assert g.online and not g.account
        w.hub.publish()
        users = tree.values[w.hub.tree_path]["users"]
        at = {r["nick"]: str(i) for i, r in enumerate(users["rows"])}
        assert users["rows_accounts"][at["dora"]] == "2"  # beside the rows (signed-in readers')
        assert at["visitor"] not in users["rows_accounts"]
        assert at[w.hub.config.bot_nick] not in users["rows_accounts"]
        assert all("account" not in r for r in users["rows"])
    asyncio.run(go())


def test_a_wrong_password_is_badpass_and_two_factor_says_why():
    async def go():
        w, acc, stub = hub()
        s, conn = await login(w, "tfx", "nope")
        assert "$BadPass|" in conn.messages() and s.state == "closed"
        s, conn = await login(w, "ada", "ada-pw-1")
        out = conn.messages()
        said = ("<sublevels> This account uses email two-factor sign-in, which DC clients can't "
                "answer. Use the sublevels app, or turn it off at tx.example.|")
        assert said in out and "$BadPass|" in out
        assert out.index(said) < out.index("$BadPass|")
        assert not stub.tokens
    asyncio.run(go())


def test_over_a_plain_connection_the_bot_points_at_nmdcs_and_moves_the_client_there():
    # P2 §4 (Joe, 2026-12-11: "TX.WTF accounts stay TLS"): a TX.WTF account's password never
    # crosses unencrypted, with password_requires_tls off (the default) as with it on
    async def go():
        for requires in (False, True):
            w, acc, stub = hub(nmdcs_address="nmdcs://hub.example:411",
                               password_requires_tls=requires)
            assert w.hub.config.password_requires_tls is requires
            s, conn = await login(w, "tfx", "tx-pw-1", tls=False)
            out = conn.messages()
            assert "$GetPass|" not in out and not s.online and s.state == "closed"
            assert any("Log in over TLS at nmdcs://hub.example:411" in m for m in out)
            assert out[-1] == "$ForceMove nmdcs://hub.example:411|"  # the client moves itself
            assert not stub.seen("/user/login")
        # no NMDCS address to move it to: the bot line alone
        w, acc, stub = hub()
        s, conn = await login(w, "TFX", None, tls=False)
        out = conn.messages()
        assert any("Log in over TLS (nmdcs://)" in m for m in out)
        assert not any(m.startswith("$ForceMove") for m in out) and s.state == "closed"
    asyncio.run(go())


def test_the_recheck_ends_revoked_sessions_and_follows_role_changes():
    async def go():
        w, acc, stub = hub()
        s, conn = await login(w, "dora", "dora-pw-1")
        assert await acc.recheck_now() == [] and s.role == "op"
        stub.users["dora"]["is_admin"] = True
        assert await acc.recheck_now() == [] and s.role == "admin"
        stub.tokens.clear()  # revoked in TX.WTF (or expired, or the account disabled)
        assert await acc.recheck_now() == ["dora"]
        assert "<sublevels> Your session on tx.example ended. Reconnect to sign in again.|" \
            in conn.messages() and s.state == "closed"
    asyncio.run(go())


def test_the_session_ends_at_its_expiry():
    async def go():
        stub = StubTxwtf()
        stub.expires_in = 30  # TX.WTF caps it: its expires is the authority
        w, acc, _ = hub(stub)
        s, conn = await login(w, "tfx", "tx-pw-1")
        assert s.online
        w.clock.advance(31)
        assert s.state == "closed" and f"<sublevels> {ended_line('tx.example')}|" in conn.messages()
    asyncio.run(go())


def test_closing_logs_the_session_out_and_a_takeover_ends_the_old_one():
    async def go():
        w, acc, stub = hub()
        a, ca = await login(w, "tfx", "tx-pw-1")
        first = a.grant.token
        b, cb = await login(w, "tfx", "tx-pw-1")
        await settle()
        assert b.online and a.state == "closed" and first not in stub.tokens
        assert [r.headers["authorization"] for r in stub.seen("/user/logout")] == [
            f"Bearer {first}"]
        second = b.grant.token
        w.hub.close(b, "closed by the client")
        await settle()
        assert second not in stub.tokens and b.grant is None
    asyncio.run(go())


def test_without_the_list_the_hub_asks_webfinger():
    async def go():
        w, acc, stub = hub(listed=False)
        s, conn = await login(w, "tfx", None)
        assert conn.take()[-1] == "$GetPass|"
        (wf,) = stub.seen("/.well-known/webfinger")
        assert parse_qs(urlsplit(str(wf.url)).query)["resource"] == ["acct:tfx@tx.example"]
        g, cg = await login(w, "someguest", None)
        assert "$Hello someguest|" in cg.messages()  # 404: no account, a guest
    asyncio.run(go())


def test_turning_txwtf_on_makes_local_accounts_inactive(caplog):
    from sublevels.server import use_txwtf_accounts

    local = Accounts()
    local.accounts = {}
    local.put("Dora", hash_password("one-time-pw"), "op")
    w = World(HubConfig(), accounts=local)
    with caplog.at_level(logging.WARNING, logger="sublevels"):
        use_txwtf_accounts(w.hub, TxwtfPlan("embedded", "http://0.0.0.0:8086", "0.0.0.0:8086"),
                           names("tfx"), env={"TXWTF_LOCAL_DOMAIN": "tx.example"})
    acc = w.hub.accounts
    assert isinstance(acc, TxwtfAccounts) and acc.hub is w.hub
    assert acc.base == "http://127.0.0.1:8086" and acc.domain == "tx.example"  # loopback
    assert acc.session_seconds == 43200
    assert "inactive: Dora" in caplog.text
    assert not acc.is_registered("dora") and acc.is_registered("TFX")
    s, conn = w.login("alice", tls=True)
    conn.take()
    w.hub.users["alice"].role, w.hub.users["alice"].is_op = "admin", True
    w.send(s, "<alice> !reg bob|", "<alice> +passwd new-password-1|")
    said = [m for m in conn.take() if m.startswith("<sublevels>")]
    # each names the site by its host (Joe, 2026-12-12), never "TX.WTF"
    assert said == ["<sublevels> This hub's accounts are on tx.example: register there, and log in "
                    "here with that account's password.|",
                    "<sublevels> Your password is your account's on tx.example: change it there.|"], said
    assert w.hub.txwtf_host == "tx.example" and acc.host == "tx.example"
    assert w.hub.settings()["tls"]["txwtf_host"] == "tx.example"  # the admin console's line


def test_the_lines_name_the_hubs_site_by_its_host(caplog):
    """The host the bot names (identity.provider_host): TXWTF_LOCAL_DOMAIN, else a separate
    TX.WTF's URL host, else, embedded, the hub's public address's host; with none, no host."""
    from sublevels.server import use_txwtf_accounts

    def turned_on(plan, env, **cfg):
        w = World(HubConfig(**cfg), accounts=Accounts())
        use_txwtf_accounts(w.hub, plan, names("tfx"), env=env)
        return w
    embedded = TxwtfPlan("embedded", "http://127.0.0.1:8086", "127.0.0.1:8086")
    w = turned_on(TxwtfPlan("external", "https://Home.Example:443/"), {})
    assert w.hub.txwtf_host == "home.example" and w.hub.accounts.domain == "home.example"
    w = turned_on(embedded, {}, public_address="Thistledown.Example.net:411")
    assert w.hub.txwtf_host == "thistledown.example.net"  # not the NMDC port, nor 127.0.0.1
    assert w.hub.accounts.domain == "127.0.0.1"  # webfinger's, as before
    w = turned_on(embedded, {"TXWTF_LOCAL_DOMAIN": "tx.example"}, public_address="hub.example:411")
    assert w.hub.txwtf_host == "tx.example"
    with caplog.at_level(logging.INFO, logger="sublevels"):
        w = turned_on(embedded, {})
    assert w.hub.txwtf_host == "" and "the bot names it by no host" in caplog.text
    s, conn = w.login("alice", tls=True)
    conn.take()
    w.hub.users["alice"].role, w.hub.users["alice"].is_op = "admin", True
    w.send(s, "<alice> !reg bob|", "<alice> +passwd new-password-1|")
    said = [m for m in conn.take() if m.startswith("<sublevels>")]
    assert said == ["<sublevels> This hub's accounts are on the hub's website: register there, and "
                    "log in here with that account's password.|",
                    "<sublevels> Your password is your account's on the hub's website: change it "
                    "there.|"], said
    assert two_factor_line("").endswith("Use the sublevels app, or turn it off.")
    assert ended_line("") == "Your sign-in ended. Reconnect to sign in again."
    assert not any("TX.WTF" in m for m in said + [two_factor_line(""), ended_line("")])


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
