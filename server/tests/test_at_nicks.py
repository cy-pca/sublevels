"""`@` is for accounts from federated servers (P2 §3, ROADMAP D19): a nick with `@` that isn't an
account's is refused on NMDC, in the app and at !reg; a TX.WTF shadow account (`user@home`) is a
registered nick like any other; and a federated sign-in reads TX.WTF's usernames again."""

import asyncio

import pytest

from nmdc_fakes import World
from sublevels.nmdc import HubConfig
from sublevels.nmdc.accounts import Accounts
from sublevels.nmdc.passwords import hash_password
from sublevels.reserved import AT_REFUSAL, ReservedNames, install_refresh_hook, refusal
from test_reserved import names, nmdc_login, world


def run(c):
    return asyncio.run(c)


@pytest.mark.parametrize("nick", ["tfx@social.sublevels.net", "a@b", "@", "x@"])
def test_an_at_nick_is_refused_on_nmdc(nick):
    r = names()
    run(r.refresh())
    w = world(r)
    s, conn = nmdc_login(w, nick)
    out = conn.take()
    assert f"<sublevels> {AT_REFUSAL}|" in out and out[-1] == f"$ValidateDenide {nick}|"
    assert s.state == "closed" and w.hub.counters.snapshot()["refusals"]["nick_at"] == 1


def test_with_no_list_an_at_nick_is_still_refused():
    s, conn = nmdc_login(world(ReservedNames(None)), "someone@elsewhere")
    assert s.state == "closed" and f"<sublevels> {AT_REFUSAL}|" in conn.take()


def test_a_shadow_account_is_a_registered_nick():
    # TX.WTF's shadow account for a peer server's user: registered, so a guest gets the registered
    # account's line (and, with TX.WTF's accounts, $GetPass), never the @ refusal
    r = names("tfx@social.sublevels.net")
    run(r.refresh())
    w = world(r)
    s, conn = nmdc_login(w, "tfx@social.sublevels.net")
    out = conn.take()
    assert f"<sublevels> {refusal('tfx@social.sublevels.net')}|" in out
    assert f"<sublevels> {AT_REFUSAL}|" not in out
    assert w.hub.counters.snapshot()["refusals"].get("nick_at", 0) == 0
    # a hub account with @ (made before this rule, or by hand) logs in with its password
    acc = Accounts()
    acc.accounts = {}
    acc.put("old@name", hash_password("an-old-password"), "user")
    w = World(HubConfig(), accounts=acc)
    s, conn = nmdc_login(w, "old@name")
    out = conn.take()  # its password is asked for (here: over TLS only), not the @ refusal
    assert any("old@name is registered" in m for m in out)
    assert f"<sublevels> {AT_REFUSAL}|" not in out


def test_the_app_refuses_an_at_name_and_keeps_an_accounts_own():
    r = names("tfx@social.sublevels.net")
    run(r.refresh())
    w = world(r, allow_guests=True)
    assert w.hub.native_name({"id": "guest:ws:1"}, "me@there") == ("", AT_REFUSAL)
    got, why = w.hub.native_name({"id": "guest:ws:1"}, "tfx@social.sublevels.net")
    assert got == "" and why == refusal("tfx@social.sublevels.net")  # an account's: its line
    assert w.hub.native_name({"id": "txwtf:7", "name": "tfx@social.sublevels.net"}) == (
        "tfx@social.sublevels.net", "")  # signed in as it: its own
    assert w.hub.native_name({"id": "guest:ws:1"}, "visitor") == ("visitor", "")


def test_reg_refuses_an_at_nick():
    acc = Accounts()
    acc.accounts = {}
    acc.put("Ada", hash_password("admin-pw-1"), "admin")
    w = World(HubConfig(), accounts=acc)
    from test_passwd import login

    s, conn = login(w, "Ada", "admin-pw-1")
    conn.take()
    w.send(s, "<Ada> !reg someone@else|")
    assert f"<sublevels> {AT_REFUSAL}|" in conn.take()
    assert not acc.is_registered("someone@else")
    assert w.hub.ops.new_account_problem("x@y", "user") == AT_REFUSAL  # the console's too


def test_a_federated_sign_in_reads_the_list_again_soon():
    from fastapi import FastAPI
    from fastapi.responses import RedirectResponse
    from fastapi.testclient import TestClient

    seen = []
    r = ReservedNames(None)
    r.soon = lambda loop=None: seen.append(1)
    app = FastAPI()

    @app.get("/federation/auth/callback")
    def callback(error: str = ""):  # TX.WTF 0.6.0: a redirect on success
        if error:
            return {"error": error}
        return RedirectResponse("/app", status_code=302)

    @app.post("/user/login/oidc")
    def oidc():
        return {"token": "t"}

    install_refresh_hook(app, r)
    c = TestClient(app, follow_redirects=False)
    assert c.get("/federation/auth/callback").status_code == 302
    assert seen == [1]
    c.post("/user/login/oidc")
    assert seen == [1, 1]
