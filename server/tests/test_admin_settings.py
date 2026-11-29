"""The admin console's API (C1): settings read and changed, redirect, the connection log paged."""

import pytest
from fastapi.testclient import TestClient

from nmdc_fakes import World
from sublevels.api import create_app
from sublevels.nmdc import HubConfig
from sublevels.service import Service

AUTH = {"Authorization": "Bearer t0ken"}


def client(w):
    service = Service()
    service.hub = w.hub
    service.admin_token = "t0ken"
    return TestClient(create_app(service))


def test_settings_read_and_change():
    w = World(HubConfig(name="Hub", topic="t"))
    c = client(w)
    assert c.get("/admin/settings").status_code == 401
    s = c.get("/admin/settings", headers=AUTH).json()
    assert s["role"] == "admin" and s["name"] == "Hub" and s["topic"] == "t"
    assert s["policy"]["mode"] == "off" and "topic" in s["settable"]
    r = c.put("/admin/settings", json={"key": "topic", "value": "new topic", "by": "joe"},
              headers=AUTH)
    assert r.status_code == 200 and r.json()["topic"] == "new topic" and w.hub.topic == "new topic"
    assert c.put("/admin/settings", json={"key": "allow_guests", "value": "false"},
                 headers=AUTH).json()["allow_guests"] is False
    assert w.hub.config.allow_guests is False
    assert c.put("/admin/settings", json={"key": "max_users", "value": "1"},
                 headers=AUTH).status_code == 422
    e = w.hub.actions[-1]
    assert e["action"] == "set" and e["target"] == "allow_guests"


def test_an_unsound_policy_is_refused_and_nothing_changes():
    w = World(HubConfig())
    c = client(w)
    r = c.put("/admin/settings", json={"key": "location_policy", "value": "deny"}, headers=AUTH)
    assert r.status_code == 422 and w.hub.policy.mode == "off"
    r = c.put("/admin/settings", json={"key": "location_countries", "value": "GB, de"},
              headers=AUTH)
    assert r.status_code == 200 and r.json()["policy"]["countries"] == ["DE", "GB"]
    assert r.json()["policy"]["mode"] == "off"  # kept, and shown, while the policy is off
    assert w.hub.config.location_countries == ("GB", "de")


def test_redirect_and_paging(tmp_path):
    pytest.importorskip("sqlalchemy")
    from sublevels.nmdc.connlog import ConnLog

    w = World()
    w.hub.connlog = ConnLog(f"sqlite:///{tmp_path / 'c.sqlite3'}")
    for i in range(5):
        s, _ = w.login(f"user{i}", ip=f"10.0.0.{i + 1}")
        w.hub.disconnect(s)
    a, ca = w.login("alice")
    w.hub.connlog.flush()
    w.hub.connlog = ConnLog(w.hub.connlog.url)
    c = client(w)
    page1 = c.get("/admin/connections?limit=2", headers=AUTH).json()["stored"]
    page2 = c.get("/admin/connections?limit=2&offset=2", headers=AUTH).json()["stored"]
    assert [r["nick"] for r in page1] == ["user4", "user3"]
    assert [r["nick"] for r in page2] == ["user2", "user1"]
    r = c.post("/admin/redirect", json={"nick": "alice", "address": "nmdcs://other.example:4111",
                                        "reason": "moving"}, headers=AUTH)
    assert r.status_code == 200 and ca.closed
    assert "$ForceMove nmdcs://other.example:4111|" in ca.messages()
    assert c.post("/admin/redirect", json={"nick": "nobody", "address": "x.example"},
                  headers=AUTH).status_code == 422
    w.hub.connlog.flush()
