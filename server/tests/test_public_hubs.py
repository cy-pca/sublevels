"""The client's Public hubs (LAYOUT §9, hublist/public.py): the hub fetches only the lists it is
configured with, caches them, and serves their hubs by the list's name, as text rows."""

import asyncio

import pytest

from sublevels.hublist.listxml import render
from sublevels.hublist.public import PublicLists, parse_sources

TE = "https://lists.example/hublist.xml"


def xml(*hubs):
    entries = [{"address": a, "name": n, "description": d, "users": u, "share": 5 << 30,
                "min_share": 1 << 30, "min_slots": 2, "max_hubs": 10, "max_users": 500,
                "country": "GB", "kp": kp} for a, n, d, u, kp in hubs]
    return render(entries, lambda a: 99.5, name="t", url="u", now=0)


class Fetch:
    def __init__(self, body):
        self.body, self.urls = body, []

    def __call__(self, url):
        self.urls.append(url)
        return self.body


def run(c):
    return asyncio.run(c)


def test_sources_are_names_and_http_urls():
    assert parse_sources(["te=" + TE, " own = http://x.example/l.xml.bz2 "]) == {
        "te": TE, "own": "http://x.example/l.xml.bz2"}
    for bad in ("te", "=http://x", "a b=http://x", "te=ftp://x/l", "te=file:///etc/passwd",
                "te=http://"):
        with pytest.raises(ValueError):
            parse_sources([bad])


def test_only_configured_lists_are_fetched_and_they_are_cached():
    now = [1000.0]
    fetch = Fetch(xml(("dchub://a.example:411", "Alpha", "first", 40, ""),
                      ("nmdcs://b.example:4111", "Beta", "second", 90, "SHA256/K"),
                      ("dchub://here.example:411", "Us", "this hub", 5, "")))
    pl = PublicLists(lambda: {"te": TE}, fetch_fn=fetch, clock=lambda: now[0],
                     here=lambda: {"dchub://here.example:411"})
    got = run(pl.hubs("te"))
    assert [r["name"] for r in got["hubs"]] == ["Beta", "Alpha", "Us"]  # most users first
    beta = got["hubs"][0]
    assert beta["tls"] == "TLS" and beta["link"] == "nmdcs://b.example:4111?kp=SHA256/K"
    assert beta["shared"] == "5.0 GiB" and beta["minshare"] == "1.0 GiB" and beta["users"] == "90"
    assert beta["reliability"] == "99.5%" and beta["country"] == "GB"
    assert got["hubs"][2]["here"] == "this hub" and got["hubs"][0]["here"] == ""
    assert all(isinstance(v, str) for r in got["hubs"] for v in r.values())
    assert [r["name"] for r in run(pl.hubs("te", "ALPHA"))["hubs"]] == ["Alpha"]
    assert fetch.urls == [TE]  # cached
    now[0] += 901
    run(pl.hubs("te"))
    assert fetch.urls == [TE, TE]
    # A list that isn't configured is refused, and nothing is fetched (no URL from a client).
    with pytest.raises(KeyError):
        run(pl.hubs("http://169.254.169.254/latest"))
    with pytest.raises(KeyError):
        run(pl.hubs("other"))
    assert fetch.urls == [TE, TE]
    assert [s["name"] for s in pl.listing()] == ["te"] and pl.listing()[0]["count"] == "3"


def test_a_failed_fetch_keeps_what_it_had():
    from sublevels.hublist.mirror import MirrorError

    now = [1000.0]
    calls = [xml(("dchub://a.example:411", "Alpha", "", 1, ""))]

    def fetch(url):
        if calls:
            return calls.pop()
        raise MirrorError(f"{url}: unreachable")

    pl = PublicLists(lambda: {"te": TE}, fetch_fn=fetch, clock=lambda: now[0])
    assert run(pl.hubs("te"))["count"] == "1"
    now[0] += 901
    got = run(pl.hubs("te"))
    assert got["state"] == "error" and "unreachable" in got["error"] and got["count"] == "1"


def test_this_servers_own_list():
    pl = PublicLists(lambda: {}, own=("sublevels", lambda: [
        {"address": "dchub://x.example:411", "name": "X", "users": 3, "reliability": 100.0}]))
    got = run(pl.hubs("sublevels"))
    assert got["hubs"][0]["name"] == "X" and got["hubs"][0]["reliability"] == "100.0%"
    assert [s["name"] for s in pl.listing()] == ["sublevels"]


def test_the_routes_and_the_setting():
    from fastapi.testclient import TestClient

    from nmdc_fakes import World
    from sublevels.api import create_app
    from sublevels.nmdc import HubConfig
    from sublevels.service import Service

    service = Service()
    w = World(HubConfig(public_lists=("te=" + TE,)))
    service.hub = w.hub
    fetch = Fetch(xml(("dchub://a.example:411", "Alpha", "", 1, "")))
    service.public_lists = PublicLists(lambda: parse_sources(w.hub.config.public_lists),
                                       fetch_fn=fetch)
    c = TestClient(create_app(service))
    assert c.get("/hublists").json()["sources"][0]["name"] == "te"
    assert c.get("/hublists/te.json").json()["hubs"][0]["name"] == "Alpha"
    assert c.get("/hublists/nope.json").status_code == 404 and fetch.urls == [TE]
    with pytest.raises(ValueError):
        w.hub.set_setting("public_lists", "evil=file:///etc/passwd")
    w.hub.set_setting("public_lists", "te2=https://other.example/l.xml", by="joe")
    assert c.get("/hublists").json()["sources"][0]["name"] == "te2"


def test_over_room_call(server, harness):
    service = server.service
    old = service.public_lists
    service.public_lists = PublicLists(lambda: {"te": TE}, fetch_fn=Fetch(
        xml(("dchub://a.example:411", "Alpha", "", 1, ""))))
    try:
        guest = harness.connect("", transport="ws")
        assert guest.call("sublevels.public_lists")["sources"][0]["name"] == "te"
        assert guest.call("sublevels.public_hubs", "te")["hubs"][0]["name"] == "Alpha"
        refused = guest.call("sublevels.public_hubs", "http://127.0.0.1:8411/admin/console")
        assert refused["ok"] is False and "no list" in refused["error"]
    finally:
        service.public_lists = old
