"""P11 §6.1, §6.5 and §6.6: the live snapshots (totals, the share distribution, modes, by country,
region, city and ASN, and addresses with their clone groups), the ASN database, and who may read
which."""

import asyncio

import pytest

import mmdb_writer
from nmdc_fakes import World
from sublevels.nmdc import HubConfig
from sublevels.nmdc.geo import GeoDB, Location, asn_of

GiB = 1 << 30


class FakeGeo:
    enabled = True

    def __init__(self, table, asn=False):
        self.table = table
        self.asn = object() if asn else None  # an ASN database is installed

    def lookup(self, ip):
        return self.table.get(ip, Location("", "", ""))

    def status(self):
        return {"enabled": True, "attribution": "test geo"}


PLACES = {"81.2.69.1": Location("GB", "England", "London", asn=5089, asn_org="Virgin Media"),
          "81.2.69.2": Location("GB", "England", "Leeds", asn=2856, asn_org="BT"),
          "2.16.0.1": Location("DE", "Berlin", "Berlin", asn=20940, asn_org="Akamai")}


def online(asn=True, db=None):
    w = World(HubConfig(location_policy="off", name="Live Hub", max_users=50), db=db)
    w.hub.geo = FakeGeo(PLACES, asn=asn)
    w.login("alice", ip="81.2.69.1", share=5 * GiB)
    w.login("alice2", ip="81.2.69.1", share=0, mode="P")  # a clone of alice's address
    w.login("bob", ip="81.2.69.2", share=GiB)
    w.login("carl", ip="2.16.0.1", share=2 * GiB, mode="5")
    return w


def test_totals_and_the_share_distribution():
    lv = online().hub.live_stats(private=False)
    t = lv["totals"]
    assert (t["users"], t["max_users"], t["name"], t["share"]) == (4, 50, "Live Hub", 8 * GiB)
    assert t["average_share"] == 2 * GiB and t["bots"] == 1 and t["uptime"] >= 0
    s = lv["share"]
    assert (s["max"], s["max_nick"], s["min"], s["zero"]) == (5 * GiB, "alice", 0, 1)
    assert s["median"] == round(1.5 * GiB) and s["mean"] == 2 * GiB
    assert lv["countries"] == [{"key": "GB", "users": 3, "share": 6 * GiB},
                               {"key": "DE", "users": 1, "share": 2 * GiB}]
    assert lv["country_count"] == 2
    # Everyone's view (§6.6): nothing else, no addresses.
    assert set(lv) == {"totals", "share", "countries", "country_count"}


def test_the_operators_view_modes_places_asns_and_clones():
    lv = online().hub.live_stats()
    assert lv["modes"] == {"active": 2, "passive": 1, "socks5": 1, "unknown": 0, "relay": 0}
    assert lv["cities"][0] == {"key": "London, England, GB", "users": 2, "share": 5 * GiB}
    assert lv["regions"][0]["key"] == "GB England" and lv["regions"][0]["users"] == 3
    assert lv["asns"][0] == {"key": "AS5089 Virgin Media", "users": 2, "share": 5 * GiB}
    assert lv["addresses"][0] == {"address": "81.2.69.1", "users": 2, "nicks": "alice, alice2",
                                  "clone": True}
    assert lv["clone_groups"] == 1 and not lv["addresses"][1]["clone"]


def test_without_the_asn_database_no_asn_rows():
    w = online(asn=False)
    assert "asns" not in w.hub.live_stats()
    assert "asns" not in asyncio.run(w.hub.geo_stats())["online"]


def test_asn_history_from_the_connection_log(database):
    w = online(db=database)
    for s in list(w.hub.users.values()):
        w.hub.disconnect(s)
    w.hub.connlog.flush()
    g = asyncio.run(w.hub.geo_stats(days=1))
    by = {r["asn"]: (r["asn_org"], r["logins"], r["client_ids"]) for r in g["history"]["asns"]}
    assert by == {5089: ("Virgin Media", 2, 1), 2856: ("BT", 1, 1), 20940: ("Akamai", 1, 1)}
    assert asyncio.run(w.hub.geo_stats(days=1))["online"]["asns"] == []


def test_asn_lookup_is_local_and_merges_into_the_location(tmp_path):
    pytest.importorskip("maxminddb")
    city, asn = str(tmp_path / "City.mmdb"), str(tmp_path / "ASN.mmdb")
    mmdb_writer.write(city, {"81.2.69.0/24": mmdb_writer.city("GB", "London", "England")})
    mmdb_writer.write(asn, {"81.2.69.0/24": {"autonomous_system_number": 5089,
                                             "autonomous_system_organization": "Virgin Media"}})
    db = GeoDB(city, clock=lambda: 0.0, asn_path=asn)
    assert db.lookup("81.2.69.7") == Location("GB", "England", "London", 5089, "Virgin Media")
    assert db.lookup("8.8.8.8").asn == 0 and db.status()["asn"]["loaded"]
    only_asn = GeoDB("", clock=lambda: 0.0, asn_path=asn)
    assert only_asn.lookup("81.2.69.7") == Location("", "", "", 5089, "Virgin Media")
    assert GeoDB(city, clock=lambda: 0.0).lookup("81.2.69.7").asn == 0  # no ASN db: none
    assert asn_of(None, "81.2.69.7") == (0, "") and asn_of({}, "10.0.0.1") == (0, "")


def test_public_and_admin_routes():
    from fastapi.testclient import TestClient

    from sublevels.api import create_app
    from sublevels.service import Service

    service = Service()
    service.hub = online().hub
    service.admin_token = "t0ken"
    c = TestClient(create_app(service))
    pub = c.get("/stats/live").json()
    assert pub["totals"]["users"] == 4 and "addresses" not in pub and "modes" not in pub
    # txwtf's GET /stats/public names, where they mean the same: live and countries' shares.
    assert pub["live"] == {"connections": 4, "users_online": 4,
                           "connections_by_proto": {"nmdc": 4, "nmdcs": 0, "native": 0}}
    now = pub["countries"]["now"]
    assert now["total"] == 4 and now["at"] == pub["generated_at"]
    assert now["countries"] == [
        {"country": "GB", "users": 3, "share": 0.75, "share_bytes": 6 * GiB},
        {"country": "DE", "users": 1, "share": 0.25, "share_bytes": 2 * GiB}]
    assert now["other"] == {"users": 0, "share": 0.0}
    assert set(pub) == {"totals", "share", "countries", "country_count", "generated_at", "live"}
    assert c.get("/admin/stats/live").status_code == 401
    got = c.get("/admin/stats/live", headers={"Authorization": "Bearer t0ken"}).json()
    assert got["clone_groups"] == 1 and got["addresses"][0]["address"] == "81.2.69.1"


def test_an_unknown_country_is_other_on_the_public_page():
    w = online()
    w.login("dan", ip="10.9.9.9")  # GeoLite2 can't place it
    now = w.hub.public_live()["countries"]["now"]
    assert [r["country"] for r in now["countries"]] == ["GB", "DE"]
    assert now["other"] == {"users": 1, "share": 0.2} and now["total"] == 5


def test_the_console_tree_has_it_as_text():
    from sublevels.nmdc.console import live_tree

    t = live_tree(online().hub)
    assert t["totals"]["share"] == "8.0 GB" and t["share"]["max_nick"] == "alice"
    assert t["asn"] == "on" and t["asns"][0]["key"] == "AS5089 Virgin Media"
    assert t["addresses"][0]["clone"] == "clone" and t["modes"]["socks5"] == "1"
    assert "asns" not in live_tree(online(asn=False).hub)
