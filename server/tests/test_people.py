"""Who has been here, and from where (D13; IDENTITY.md 3.8; Joe 2026-11-30): people online or not,
a person's logins by account, client id (one per machine) and address, and geo stats."""

import asyncio

import pytest

from nmdc_fakes import World, myinfo
from sublevels.nmdc import HubConfig
from sublevels.nmdc.geo import Location


class FakeGeo:
    enabled = True

    def __init__(self, table):
        self.table = table

    def lookup(self, ip):
        return self.table.get(ip, Location("", "", ""))

    def status(self):
        return {"enabled": True, "attribution": "test geo"}


class Accounts:
    def is_registered(self, nick):
        return nick in ("dora", "boss")

    def check(self, nick, password):
        return password == "pw"

    def role(self, nick):
        return "admin" if nick == "boss" else "user"

    def is_operator(self, nick):
        return nick == "boss"


PLACES = {"81.2.69.1": Location("GB", "England", "London"),
          "81.2.69.2": Location("GB", "England", "Leeds"),
          "2.16.0.1": Location("DE", "Berlin", "Berlin"),
          "203.0.113.9": Location("US", "Texas", "Austin")}


def world(database):
    w = World(HubConfig(password_requires_tls=False, location_policy="off"), accounts=Accounts(),
              db=database)
    w.hub.geo = FakeGeo(PLACES)
    return w


def account_login(w, nick, ip):
    s, conn = w.connect(ip)
    w.send(s, "$Supports NoHello|", f"$Key {w.key_for(conn)}|", f"$ValidateNick {nick}|",
           "$MyPass pw|", "$Version 1,0091|", myinfo(nick, client="ncdc"))
    assert s.state == "online", conn.messages()
    return s


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def seen(database):
    """A guest under two nicks from one machine, an account from two machines, a pinger, and one
    user still online."""
    w = world(database)
    for nick in ("visitor", "visitor2"):  # one machine (one client hash), two nicks
        s, _ = w.login(nick, ip="2.16.0.1")
        w.hub.disconnect(s)
    for ip in ("81.2.69.1", "81.2.69.2"):  # dora from home and from work
        w.hub.disconnect(account_login(w, "dora", ip))
    p, _ = w.login("pinger", ip="203.0.113.9", supports="NoHello BotINFO", share=0)
    w.hub.disconnect(p, "pinger time limit")
    online, _ = w.login("nowhere", ip="203.0.113.9")
    w.hub.connlog.flush()
    return w, online


def test_people_online_or_not(seen):
    w, online = seen
    got = run(w.hub.people())
    by = {r["key"]: r for r in got["people"]}
    guest = by[f"id:{w.hub.identity_of('2.16.0.1')}"]
    assert guest["logins"] == 2 and guest["client_ids"] == 1 and not guest["online"]
    assert guest["nick"] == "visitor2" and guest["country"] == "DE"  # its last connection's
    dora = by["account:dora"]
    assert dora["logins"] == 2 and dora["client_ids"] == 2 and dora["addresses"] == 2
    assert dora["city"] == "Leeds"
    now = by[f"id:{online.identity}"]
    assert now["online"] and now["nick"] == "nowhere" and now["city"] == "Austin"
    assert not any(r["nick"] == "pinger" for r in got["people"])  # hub-list pingers aren't people
    assert [r["key"] for r in run(w.hub.people("81.2.69"))["people"]] == ["account:dora"]
    assert run(w.hub.people("VISITOR"))["people"][0]["key"] == guest["key"]


def test_a_persons_machines_addresses_and_history(seen):
    w, _ = seen
    dora = run(w.hub.person("account:DORA"))
    assert dora["total"] == 2 and [r["address"] for r in dora["history"]] == ["81.2.69.2",
                                                                             "81.2.69.1"]
    assert {m["value"] for m in dora["machines"]} == {w.hub.identity_of("81.2.69.1"),
                                                      w.hub.identity_of("81.2.69.2")}
    assert {a["value"] for a in dora["addresses"]} == {"81.2.69.1", "81.2.69.2"}
    guest = run(w.hub.person(f"id:{w.hub.identity_of('2.16.0.1')}"))
    assert [n["value"] for n in guest["nicks"]] == ["visitor2", "visitor"] and guest["total"] == 2
    by_ip = run(w.hub.person("ip:203.0.113.9"))
    assert by_ip["total"] == 0 and [r["nick"] for r in by_ip["online"]] == ["nowhere"]
    with pytest.raises(ValueError):
        run(w.hub.person("host:example.org"))
    # A range (P11 §6.4): both of dora's addresses, and the live one outside it isn't.
    net = run(w.hub.person("net:81.2.69.0/24"))
    assert net["total"] == 2 and {a["value"] for a in net["addresses"]} == {"81.2.69.1",
                                                                            "81.2.69.2"}
    assert run(w.hub.person("net:203.0.113.0/24"))["online"][0]["nick"] == "nowhere"
    with pytest.raises(ValueError, match="network"):
        run(w.hub.person("net:not-a-net"))
    # Every history view is in the operator log (P11 §6.6).
    views = [a for a in w.hub.actions if a["action"] == "view_history"]
    assert views[-1]["target"] == "net:203.0.113.0/24" and views[0]["target"] == "account:DORA"


def test_geo_now_and_over_time(seen):
    w, _ = seen
    g = run(w.hub.geo_stats(days=7))
    assert g["online"]["countries"] == [{"country": "US", "users": 1}]
    assert g["online"]["cities"] == [{"country": "US", "region": "Texas", "city": "Austin",
                                      "users": 1}]
    h = g["history"]
    assert h["logins"] == 4 and h["people"] == 2  # the guest and dora; the pinger isn't counted
    countries = {r["country"]: (r["logins"], r["people"], r["client_ids"]) for r in h["countries"]}
    assert countries == {"GB": (2, 1, 2), "DE": (2, 1, 1)}  # dora: two machines; the guest: one
    assert h["client_ids"] == 3
    assert {(r["country"], r["city"]) for r in h["cities"]} == {("GB", "London"), ("GB", "Leeds"),
                                                               ("DE", "Berlin")}
    assert run(w.hub.geo_stats(days=0))["history"]["logins"] == 0


def test_the_registered_accounts_table(database):
    from sublevels.nmdc.accounts import Accounts as Registered, hash_password

    acc = Registered()
    acc.put("Dora", hash_password("pw"), "user")
    acc.put("Boss", hash_password("pw"), "admin")
    w = World(HubConfig(password_requires_tls=False, location_policy="off"), accounts=acc,
              db=database)
    w.hub.geo = FakeGeo(PLACES)
    w.hub.disconnect(account_login(w, "dora", "81.2.69.1"))
    w.hub.disconnect(account_login(w, "dora", "81.2.69.2"))
    account_login(w, "boss", "2.16.0.1")
    w.hub.connlog.flush()
    by = {r["nick"]: r for r in run(w.hub.accounts_table())["accounts"]}
    assert by["Dora"]["logins"] == 2 and by["Dora"]["client_ids"] == 2 and not by["Dora"]["online"]
    assert by["Dora"]["address"] == "81.2.69.2" and by["Dora"]["country"] == "GB"
    assert by["Boss"]["online"] and by["Boss"]["role"] == "admin" and by["Boss"]["logins"] == 0
    assert by["Boss"]["country"] == "DE"  # online now, not yet in the log


def test_the_admin_api(seen):
    from fastapi.testclient import TestClient

    from sublevels.api import create_app
    from sublevels.service import Service

    w, _ = seen
    service = Service()
    service.hub = w.hub
    service.admin_token = "t0ken"
    c = TestClient(create_app(service))
    auth = {"Authorization": "Bearer t0ken"}
    assert c.get("/admin/people").status_code == 401
    assert any(r["key"] == "account:dora" for r in c.get("/admin/people", headers=auth).json()["people"])
    assert c.get("/admin/people/account:dora", headers=auth).json()["total"] == 2
    assert c.get("/admin/people/host:x", headers=auth).status_code == 422
    assert c.get("/admin/geo?days=7", headers=auth).json()["history"]["people"] == 2


def test_without_a_database_the_live_users_only():
    w = World(HubConfig(location_policy="off"))
    w.hub.geo = FakeGeo(PLACES)
    s, _ = w.login("solo", ip="81.2.69.1")
    got = run(w.hub.people())
    assert got["kept"] is False and [r["nick"] for r in got["people"]] == ["solo"]
    assert "history" not in run(w.hub.geo_stats()) and run(w.hub.person("nick:solo"))["online"]


def test_ops_may_read_people_over_room_call(server, harness):
    from pycvc.ariadne.testing import CallError

    op = harness.client({"id": "o", "name": "Olive", "roles": ["op"]})
    assert op.call("sublevels.people", "", 10)["ok"]
    assert op.call("sublevels.geo", 1)["ok"]
    assert op.call("sublevels.person", "host:x")["ok"] is False
    user = harness.client({"id": "u", "name": "Ulla", "roles": []})
    with pytest.raises(CallError) as e:
        user.call("sublevels.people")
    assert e.value.code == "forbidden"
