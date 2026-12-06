"""P11 §6.2 and §6.3: the named series over the console's windows, users online by country from the
connection log, and the log's logins by day and hour, session lengths, client mix and refusals."""

import asyncio
import time

import pytest

from nmdc_fakes import World, myinfo
from sublevels.nmdc import HubConfig
from sublevels.nmdc.analytics import NAMED
from sublevels.nmdc.geo import Location
from sublevels.nmdc.logstats import percentile, summarise

T0 = 1_800_000_000.0  # on a 10 s, minute and hour boundary; 2027-01-15T08:00:00Z


class FakeGeo:
    enabled = True
    asn = None

    def __init__(self, table):
        self.table = table

    def lookup(self, ip):
        return self.table.get(ip, Location("", "", ""))

    def status(self):
        return {"enabled": True, "attribution": "test geo"}


PLACES = {"81.2.69.1": Location("GB", "England", "London"),
          "81.2.69.2": Location("GB", "England", "Leeds"),
          "2.16.0.1": Location("DE", "Berlin", "Berlin")}


def row(on, off, cc="GB", client="ncdc", version="1.24", refusal=None, pinger=False):
    return {"opened_at": on - 1 if on else off - 1, "online_at": on, "closed_at": off,
            "country": cc, "client": client, "version": version, "refusal": refusal,
            "pinger": pinger}


def test_summarise_a_window():
    since, until = T0, T0 + 3600
    rows = [row(T0 + 10, T0 + 70),                       # a minute, in the first steps
            row(T0 + 100, T0 + 700, client="eiskaltdc++", version="2.4"),
            row(T0 - 600, T0 + 1900, cc="DE"),           # began before the window
            row(T0 + 3000, None, cc="DE"),               # still online
            row(None, T0 + 50, refusal="banned"),
            row(None, T0 + 60, refusal="banned"),
            row(None, T0 + 80, refusal="location"),
            row(T0 + 20, T0 + 40, pinger=True)]          # hub-list pingers aren't counted
    got = summarise(rows, since, until, 600.0)
    assert got["step"] == 600.0 and len(got["times"]) == 6 and got["times"][0] == T0
    assert got["countries"] == {"DE": [1, 1, 1, 1, 0, 1], "GB": [2, 1, 0, 0, 0, 0]}
    assert got["logins"] == 3  # the DE one that began before the window isn't the window's
    assert got["logins_per_day"] == [{"day": "2027-01-15", "logins": 3}]
    assert got["logins_per_hour"][8]["logins"] == 3 and sum(
        r["logins"] for r in got["logins_per_hour"]) == 3
    assert got["sessions"] == {"count": 3, "median": 600.0, "p90": 2500.0}
    assert got["clients"][0] == {"client": "ncdc", "version": "1.24", "logins": 2,
                                 "share": round(2 / 3, 4)}
    assert got["refusals"] == [{"reason": "banned", "count": 2}, {"reason": "location", "count": 1}]
    # Past the top countries, the rest are summed as "other".
    top1 = summarise(rows, since, until, 600.0, top=1)["countries"]
    assert set(top1) == {"DE", "other"} and top1["other"] == [2, 1, 0, 0, 0, 0]
    assert percentile([], 0.5) == 0.0 and percentile([1.0, 2.0, 3.0, 4.0], 0.9) == 4.0


def test_a_long_window_has_at_most_two_thousand_steps():
    got = summarise([row(T0 + 10, T0 + 20)], T0, T0 + 365 * 86400, 3600.0)
    assert len(got["times"]) <= 2000 and got["step"] > 3600.0


def world(monkeypatch, db=None, **kw):
    wall = [T0]
    monkeypatch.setattr(time, "time", lambda: wall[0])
    w = World(HubConfig(location_policy="off", **kw), db=db)
    w.hub.geo = FakeGeo(PLACES)
    w.wall = wall
    w.hub.analytics.clock = lambda: wall[0]
    return w


def step(w, seconds=10):
    w.wall[0] += seconds
    w.clock.advance(seconds)
    return w.hub.analytics.tick()


def test_the_named_counters(monkeypatch):
    w = world(monkeypatch)
    w.hub.analytics.tick()
    a, _ = w.login("alice", ip="81.2.69.1")
    b, _ = w.login("bob", ip="2.16.0.1", mode="P")
    c, _ = w.login("carl", ip="81.2.69.2")
    w.hub.disconnect(c)
    w.send(a, "<alice> hello|", "$MCTo: bob $alice hi|", "$Search 81.2.69.1:412 F?F?0?1?x|")
    w.send(b, "$Search Hub:bob F?F?0?1?y|")
    for i in range(6):  # past the burst: flood control blocks the rest
        w.send(b, f"<bob> line {i}|")
    w.hub.ops.ban("boss", "admin", "ip:203.0.113.5", "1h", "spam")
    w.connect("203.0.113.5")
    v = step(w)
    assert v["sessions.active"] == 2 and v["users.peak"] == 3 and v["logouts"] == 1
    assert v["proto.mcto"] == 1 and v["proto.myinfo"] == 3
    assert v["search.active"] == 1 and v["search.passive"] == 1
    assert v["refusals{reason=rate_limit}"] >= 1 and v["refusals{reason=ban}"] == 1
    assert v["sessions.active{country=GB}"] == 1 and v["sessions.active{country=DE}"] == 1
    assert v["proto.in"] > 10 and v["proto.out"] > v["proto.in"]
    assert v["myinfo.out"] >= 3  # each newcomer's to the others, and the others' to it
    assert step(w)["users.peak"] == 3  # the peak stays


def test_history_over_windows_with_the_log(monkeypatch, database):
    w = world(monkeypatch, db=database)
    a = w.hub.analytics
    a.tick()
    s, _ = w.login("alice", ip="81.2.69.1")
    w.login("bob", ip="2.16.0.1")
    for _ in range(6):
        step(w, 10)
    w.hub.disconnect(s)
    r, conn = w.connect("81.2.69.2")
    w.send(r, "$Supports |", f"$Key {w.key_for(conn)}|", "$ValidateNick sublevels|")  # reserved
    for _ in range(6):
        step(w, 10)
    w.hub.connlog.flush()
    w.hub.db.flush_sync()
    h = asyncio.run(w.hub.history("1h"))
    assert h["window"] == "1h" and h["resolution"] == "10s" and h["kept"]
    assert set(NAMED) <= set(h["series"])
    assert h["series"]["proto.chat"]["kind"] == "rate"
    logins = h["series"]["logins{result=ok}"]["points"]
    assert max(v for _, v in logins) == pytest.approx(0.2)  # 2 in 10 s
    assert max(v for _, v in h["series"]["sessions.active"]["points"]) == 2
    gb = h["series"]["sessions.active{country=GB}"]["points"]
    assert max(v for _, v in gb) == 1
    assert h["series"]["sessions.active{country=DE}"]["points"][-1][1] == 1
    log = h["log"]
    assert log["logins"] == 2 and log["sessions"]["count"] == 1
    assert log["sessions"]["median"] == pytest.approx(60.0)
    assert log["refusals"] == [{"reason": "nick_reserved", "count": 1}]
    assert log["clients"][0]["client"] == "test" and log["clients"][0]["share"] == 1.0
    # A day is read at 1 min: the minutes closed so far.
    d = asyncio.run(w.hub.history("1d"))
    assert d["resolution"] == "1m" and d["series"]["sessions.active"]["points"]
    assert asyncio.run(w.hub.history("all"))["since"] <= T0
    with pytest.raises(ValueError, match="window"):
        asyncio.run(w.hub.history("1y"))


def test_without_a_database_the_rings_answer(monkeypatch):
    w = world(monkeypatch)
    w.hub.analytics.tick()
    w.login("alice", ip="81.2.69.1")
    step(w)
    h = asyncio.run(w.hub.history("1w"))
    assert h["resolution"] == "1m" and h["kept"] is False
    assert asyncio.run(w.hub.history("1h"))["log"]["logins"] == 1


def test_the_console_view_and_the_routes(monkeypatch):
    from fastapi.testclient import TestClient

    from sublevels.api import create_app
    from sublevels.nmdc.console import series_tree
    from sublevels.service import Service

    w = world(monkeypatch)
    w.hub.analytics.tick()
    s, _ = w.login("alice", ip="81.2.69.1")
    w.send(s, myinfo("alice", share=5))
    step(w)
    t = asyncio.run(series_tree(w.hub, "1h"))
    assert t["window"] == "1h" and t["series"]["sessions"]["active"] == "0,1"  # before, and after
    assert t["series"]["proto"]["in"] and t["series"]["bytes"]["out"]
    assert t["series"]["connections"]["live"]["proto"] == {"nmdc": "0,1", "nmdcs": "0,0",
                                                           "native": "0,0"}
    assert t["series"]["logins"]["result"]["ok"] and t["series"]["refusals"]["reason"]["ban"]
    assert set(t["series"]["users"]) == {"peak"}  # by country: country_rank and countries
    assert t["country_names"] == "1: GB" and t["country_rank"]["0"].endswith("1")
    assert t["countries"][0] == {"country": "GB", "peak": "1", "mean": "0.0", "last": "1"}  # 10 s of an hour
    assert t["log"]["logins"] == "1" and t["log"]["busiest_hour"] == "8"
    assert t["log"]["clients"][0]["share"] == "100.0%"
    service = Service()
    service.hub = w.hub
    service.admin_token = "t0ken"
    c = TestClient(create_app(service))
    auth = {"Authorization": "Bearer t0ken"}
    assert c.get("/admin/series").status_code == 401
    assert c.get("/admin/series?window=1h", headers=auth).json()["log"]["logins"] == 1
    assert c.get("/admin/console/series?window=1d", headers=auth).json()["resolution"] == "1m"
    assert c.get("/admin/series?window=1y", headers=auth).status_code == 422


def test_ops_may_read_the_series_over_room_call(server, harness):
    from pycvc.ariadne.testing import CallError

    op = harness.client({"id": "o", "name": "Olive", "roles": ["op"]})
    assert op.call("sublevels.console_series", "1h")["ok"]
    assert op.call("sublevels.series", "1y")["ok"] is False
    user = harness.client({"id": "u", "name": "Ulla", "roles": []})
    with pytest.raises(CallError) as e:
        user.call("sublevels.series")
    assert e.value.code == "forbidden"
