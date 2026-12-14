"""A guest connection linked to the account its user signed in to (links.py; the spec writer's
conditions of 2026-11-30): the nonce, the one role check, unlinking, the HTTP route, and a guest's
settings kept per client id (guest_settings.py)."""

import asyncio

import pytest

from sublevels.links import IDLE, NONCE_TTL, RECHECK, LinkError, Links

GUEST = "guest:grpc:127.0.0.1:40001"
JOE = {"id": "txwtf:1", "account": "1", "name": "joe", "roles": ["admin", "op"]}
ANA = {"id": "txwtf:2", "account": "2", "name": "ana", "roles": []}
# A TX.WTF guest (DM3c): the app's own guest, signed in by its device key
GUESTY = {"id": "txguest:9", "account": "9", "name": "guest-0123456789ab", "roles": [],
          "guest": True}


class Sessions:
    """TX.WTF, as the hub asks it: token -> principal, or None once signed out."""

    def __init__(self):
        self.valid = {"tok-joe": JOE, "tok-ana": ANA, "tok-guest": GUESTY}
        self.asked = 0

    async def __call__(self, token):
        self.asked += 1
        p = self.valid.get(token)
        return dict(p) if p else None


def links(**kw):
    now = [1000.0]
    log = []
    s = Sessions()
    lk = Links(s, clock=lambda: now[0], oplog=lambda *a: log.append(a), **kw)
    return lk, now, s, log


def run(c):
    return asyncio.run(c)


def test_a_nonce_links_once_and_only_within_a_minute():
    lk, now, _, log = links()
    n = lk.begin(GUEST)
    assert len(n) >= 32  # 192 bits, url-safe
    got = run(lk.link(n, "tok-joe", "203.0.113.5"))
    assert got["name"] == "joe" and len(got["link_secret"]) >= 32
    with pytest.raises(LinkError, match="used"):
        run(lk.link(n, "tok-joe", "203.0.113.5"))  # reuse
    assert run(lk.acting({"id": GUEST}, got["link_secret"]))["roles"] == ["admin", "op"]
    assert log[-1][:3] == ("link", "joe", GUEST)  # an admin's link is in the operator log
    n2 = lk.begin("guest:ws:127.0.0.1:40002")
    now[0] += NONCE_TTL + 1
    lk.touch("guest:ws:127.0.0.1:40002")
    with pytest.raises(LinkError, match="expired"):
        run(lk.link(n2, "tok-ana", "203.0.113.6"))
    with pytest.raises(LinkError, match="not a guest"):
        lk.begin("txwtf:1")


def test_refused_when_the_connection_went_or_the_session_is_unknown():
    lk, now, _, log = links()
    n = lk.begin(GUEST)
    lk.seen[GUEST] = now[0] - IDLE - 1  # no call from it for longer than IDLE: gone
    with pytest.raises(LinkError, match="gone"):
        run(lk.link(n, "tok-joe", "203.0.113.5"))
    n = lk.begin(GUEST)
    with pytest.raises(LinkError, match="unknown here"):
        run(lk.link(n, "tok-nobody", "203.0.113.5"))
    assert GUEST not in lk.links
    n = lk.begin(GUEST)
    run(lk.link(n, "tok-ana", "203.0.113.5"))
    assert not [e for e in log if e[0] == "link"]  # a user's link isn't in the operator log


def test_rate_limited_per_address_and_per_account():
    lk, now, _, _ = links()
    for i in range(10):
        with pytest.raises(LinkError, match="unknown"):
            run(lk.link(f"bad{i}", "tok-joe", "203.0.113.9"))
    with pytest.raises(LinkError, match="this address"):
        run(lk.link(lk.begin(GUEST), "tok-joe", "203.0.113.9"))
    for i in range(10):
        pid = f"guest:ws:10.0.0.{i}:1"
        run(lk.link(lk.begin(pid), "tok-ana", f"198.51.100.{i}"))
    with pytest.raises(LinkError, match="this account"):
        run(lk.link(lk.begin("guest:ws:10.0.1.1:1"), "tok-ana", "198.51.100.99"))


def test_a_reused_principal_inherits_no_link():
    """The spec writer's review: behind the proxy a guest's principal is 127.0.0.1:<port>, and a
    port comes back. A new connection on it gets no link: not without the link's secret, not
    once the relay admits it again, and not after a quiet gap."""
    lk, now, _, _ = links()
    secret = run(lk.link(lk.begin(GUEST), "tok-joe", "203.0.113.5"))["link_secret"]
    assert run(lk.acting({"id": GUEST}, secret))["name"] == "joe"
    assert run(lk.acting({"id": GUEST, "roles": []})) == {"id": GUEST, "roles": []}  # no secret
    assert run(lk.acting({"id": GUEST, "roles": []}, "x" * len(secret)))["roles"] == []  # wrong
    lk.forget(GUEST)  # the authenticate hook admitted GUEST again
    assert run(lk.acting({"id": GUEST, "roles": []}, secret))["roles"] == []
    secret = run(lk.link(lk.begin(GUEST), "tok-joe", "203.0.113.5"))["link_secret"]
    now[0] += IDLE + 1  # quiet, then a call on the same principal: a new connection, perhaps
    assert run(lk.acting({"id": GUEST, "roles": []}, secret))["roles"] == []
    assert GUEST not in lk.links


def test_unlinked_on_sign_out_session_end_and_disconnect():
    lk, now, sessions, log = links()
    run(lk.link(lk.begin(GUEST), "tok-joe", "203.0.113.5"))
    assert lk.unlink(GUEST) and run(lk.acting({"id": GUEST, "roles": []}))["roles"] == []
    assert log[-1][0] == "unlink"
    # The session ends at TX.WTF: the next check after RECHECK unlinks, failing closed.
    secret = run(lk.link(lk.begin(GUEST), "tok-joe", "203.0.113.5"))["link_secret"]
    asked = sessions.asked
    now[0] += RECHECK / 2
    assert run(lk.acting({"id": GUEST}, secret))["name"] == "joe" and sessions.asked == asked
    del sessions.valid["tok-joe"]
    now[0] += RECHECK / 2 + 1
    assert run(lk.acting({"id": GUEST, "roles": []}, secret)) == {"id": GUEST, "roles": []}
    assert GUEST not in lk.links
    # The connection goes quiet: the sweep unlinks it.
    sessions.valid["tok-joe"] = JOE
    run(lk.link(lk.begin(GUEST), "tok-joe", "203.0.113.5"))
    now[0] += IDLE + 1
    lk.sweep()
    assert GUEST not in lk.links


def test_over_room_call_a_guest_is_refused_then_linked_then_signed_out(server, harness):
    from pycvc.ariadne.testing import CallError

    from sublevels.rpc import CONSOLE, LINK, OPERATOR, PEOPLE, WHOAMI

    service = server.service
    old = service.links
    service.links = Links(Sessions())
    try:
        guest = harness.connect("", transport="ws")
        for name in (*OPERATOR, *CONSOLE, *PEOPLE):  # every staff and admin function
            with pytest.raises(CallError) as e:
                guest.call(name)
            assert e.value.code == "forbidden", name
        nonce = guest.call(LINK[0])["nonce"]
        got = run(service.links.link(nonce, "tok-joe", "203.0.113.5"))  # /sublevels/link's work
        key = {"__link": got["link_secret"]}
        me = guest.call(WHOAMI, key)
        assert me["name"] == "joe" and me["roles"] == ["admin", "op"] and me["linked"]
        assert guest.call(WHOAMI, **key)["linked"]  # a lone dict argument arrives as kwargs
        assert guest.call("sublevels.bans", "", key)["ok"]  # an admin's function, as joe
        with pytest.raises(CallError) as e:  # the same connection's call without the secret
            guest.call("sublevels.bans", "")
        assert e.value.code == "forbidden"
        # The principal admitted again (a reused port behind the proxy): no link, even with the key.
        service.links.forget(guest.call(WHOAMI)["id"])
        with pytest.raises(CallError) as e:
            guest.call("sublevels.bans", "", key)
        assert e.value.code == "forbidden"
        got = run(service.links.link(guest.call(LINK[0])["nonce"], "tok-joe", "203.0.113.5"))
        key = {"__link": got["link_secret"]}
        assert guest.call(LINK[1]) == {"ok": True, "unlinked": True}  # sign-out
        with pytest.raises(CallError) as e:
            guest.call("sublevels.bans", "", key)
        assert e.value.code == "forbidden"
        assert guest.call(WHOAMI)["guest"] is True
    finally:
        service.links = old


def test_a_txwtf_guests_link_leaves_its_rows_account_alone():
    """DM3c: a connection linked to a TX.WTF guest stays a guest's row (keyed by its client id),
    not an account's: the people log keys a row with an account as that account's person. An
    account's link still stamps it."""
    lk, now, s, log = links()
    lk.admit({"id": GUEST, "name": "guest"}, "grpc", "127.0.0.1:40001")
    run(lk.link(lk.begin(GUEST), "tok-guest", "203.0.113.5"))
    (row,) = lk.open_rows()
    assert row["account"] is None
    run(lk.link(lk.begin(GUEST), "tok-joe", "203.0.113.5"))
    (row,) = lk.open_rows()
    assert row["account"] == "joe"


def test_linked_to_its_txwtf_guest_a_guest_stays_a_guest_under_its_own_name(server, harness):
    """DM3c: an app guest linked to a TX.WTF guest of its own: its DMs are that guest's (whoami's
    account), and everything else stays a guest's: the name it chose, no roles, no files, no
    staff function."""
    from pycvc.ariadne.testing import CallError

    from sublevels.rpc import CONSOLE, LINK, NICK, OPERATOR, PEOPLE, WHOAMI

    service = server.service
    old = service.links
    service.links = Links(Sessions())
    try:
        g = harness.connect("", transport="ws")
        assert g.call(NICK, "zed")["ok"]
        got = run(service.links.link(g.call(LINK[0])["nonce"], "tok-guest", "203.0.113.5"))
        key = {"__link": got["link_secret"]}
        me = g.call(WHOAMI, key)
        assert me["linked"] and me["guest"] is True and me["roles"] == []
        assert me["name"] == "zed" and me["account"] == "9"  # its own name, not guest-0123...
        assert me["files"]["search"] is False
        for name in (*OPERATOR, *CONSOLE, *PEOPLE):
            with pytest.raises(CallError) as e:
                g.call(name, key)
            assert e.value.code == "forbidden", name
        # a new name while linked: the guest's rules, kept as its connection's
        assert g.call(NICK, "zed2", key) == {"ok": True, "name": "zed2"}
        assert g.call(WHOAMI, key)["name"] == "zed2" and g.call(WHOAMI)["name"] == "zed2"
    finally:
        service.links = old


def test_the_http_route():
    from fastapi.testclient import TestClient

    from sublevels.api import create_app
    from sublevels.service import Service

    service = Service()
    service.links = Links(Sessions())
    c = TestClient(create_app(service))
    nonce = service.links.begin(GUEST)
    assert c.post("/sublevels/link", json={"nonce": nonce}).status_code == 403  # no session
    nonce = service.links.begin(GUEST)
    r = c.post("/sublevels/link", json={"nonce": nonce}, headers={"Authorization": "Bearer tok-joe"})
    body = r.json()
    assert r.status_code == 200 and body["name"] == "joe" and len(body["link_secret"]) >= 32
    # The bearer is read from the Authorization header only: a cookie links nothing.
    c.cookies.set("token", "tok-joe")
    assert c.post("/sublevels/link", json={"nonce": service.links.begin(GUEST)}).status_code == 403
    r = c.post("/sublevels/link", json={"nonce": nonce}, headers={"Authorization": "Bearer tok-joe"})
    assert r.status_code == 403 and "used" in r.json()["detail"]


def test_guest_settings_per_client_id(database):
    from sublevels.guest_settings import GuestSettings

    gs = GuestSettings(database)
    cid = "a1b2c3d4e5f6a7b8"
    assert run(gs.get(cid)) == {}
    gs.put(cid, {"nick": "visitor42", "prefs": {"theme": "dark"}})
    gs.put(cid, {"description": "hi", "prefs": {"chat_lines": "200"}})
    database.flush_sync()
    again = GuestSettings(database)
    assert run(again.get(cid)) == {"nick": "visitor42", "description": "hi",
                                   "prefs": {"theme": "dark", "chat_lines": "200"}}
    # Favorite hubs (STATE favorites.hubs): name, address, description, and never a password.
    favs = gs.put(cid, {"favorites": [{"name": "Alpha", "address": "dchub://a.example:411",
                                       "description": "first", "password": "hunter2"}]})
    assert favs["favorites"] == [{"name": "Alpha", "address": "dchub://a.example:411",
                                  "description": "first"}] and favs["nick"] == "visitor42"
    with pytest.raises(ValueError):
        gs.put(cid, {"favorites": [{"name": "no address"}]})
    for bad in ({"nick": "x" * 40}, {"prefs": {"a b": "c"}}, {"prefs": "no"}):
        with pytest.raises(ValueError):
            gs.put(cid, bad)
    with pytest.raises(ValueError):
        run(gs.get("../etc"))
