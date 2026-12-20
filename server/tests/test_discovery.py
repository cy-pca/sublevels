"""The public JSON a client on any origin reads: /.well-known/sublevels (Service.discovery) and
the hub lists (/hublists), with their caching, CORS and per-address rate (api.py)."""

import pytest
from fastapi.testclient import TestClient

from sublevels import __version__
from sublevels.api import PUBLIC_RATE, create_app
from sublevels.hublist.public import PublicLists
from sublevels.nmdc.config import HubConfig
from sublevels.service import Service
from sublevels.txwtf_calls import CallsPlan


def _service(**config):
    from nmdc_fakes import World

    service = Service()
    service.hub = World(HubConfig(**config)).hub
    return service


def test_no_hub_is_only_the_version():
    body = TestClient(create_app(Service())).get("/.well-known/sublevels").json()
    assert body == {"sublevels": __version__, "hub": None, "relay": None, "txwtf": None}


def test_a_plain_hub_has_no_relay_and_no_txwtf():
    service = _service(name="plain", public_address="hub.example:411")
    body = TestClient(create_app(service)).get("/.well-known/sublevels").json()
    assert body["hub"] == {"name": "plain", "nmdc": "dchub://hub.example:411", "nmdcs": None,
                           "keyprint": None}
    assert body["relay"] is None and body["txwtf"] is None


def test_the_hub_its_relay_and_its_txwtf():
    service = _service(name="thistle", public_address="hub.example:411", room="thistle",
                       nmdcs_address="nmdcs://hub.example:411",
                       relay_public=("grpcs://hub.example:7700", "wss://hub.example/relay-ws"))
    service.hub.set_keyprint("SHA256/" + "A" * 52)
    service.txwtf = {"mode": "embedded", "url": "http://127.0.0.1:8086"}
    service.hub.txwtf_host = "hub.example"
    body = TestClient(create_app(service)).get("/.well-known/sublevels").json()
    assert body["sublevels"] == __version__
    assert body["hub"]["nmdcs"] == "nmdcs://hub.example:411/?kp=SHA256/" + "A" * 52
    assert body["hub"]["keyprint"] == "SHA256/" + "A" * 52
    assert body["relay"] == {"urls": ["grpcs://hub.example:7700", "wss://hub.example/relay-ws"],
                             "room": "thistle"}
    # the embedded TX.WTF's loopback listener is never given out: its public host is
    assert body["txwtf"] == "https://hub.example"


def test_the_calls_relay_url_when_none_is_configured():
    service = _service(public_address="hub.example:411")
    service.calls = CallsPlan(on=True, url="wss://hub.example/relay-ws")
    body = TestClient(create_app(service)).get("/.well-known/sublevels").json()
    assert body["relay"]["urls"] == ["wss://hub.example/relay-ws"]
    service.calls = CallsPlan(on=False, url="wss://hub.example/relay-ws")
    assert TestClient(create_app(service)).get("/.well-known/sublevels").json()["relay"] is None


def test_an_external_txwtf_by_its_url_but_never_a_loopback_one():
    service = _service()
    service.txwtf = {"mode": "external", "url": "https://social.example/"}
    assert TestClient(create_app(service)).get("/.well-known/sublevels").json()["txwtf"] == \
        "https://social.example"
    service.txwtf = {"mode": "external", "url": "http://127.0.0.1:8086"}
    assert TestClient(create_app(service)).get("/.well-known/sublevels").json()["txwtf"] is None


def test_relay_public_from_the_environment():
    env = {"SUBLEVELS_RELAY_PUBLIC": "grpcs://h:7700, wss://h/relay-ws"}
    assert HubConfig.from_env(env).relay_public == ("grpcs://h:7700", "wss://h/relay-ws")
    with pytest.raises(ValueError, match="not a grpc"):
        HubConfig.from_env({"SUBLEVELS_RELAY_PUBLIC": "https://h/relay-ws"})


def _lists_service():
    service = _service()
    lists = {"te-home": b"""<?xml version="1.0"?><Hublist><Hubs>
      <Hub Address="dchub://a.example:411" Name="Alpha" Users="12"/>
      <Hub Address="dchub://b.example:411" Name="Beta" Users="3"/></Hubs></Hublist>"""}
    asked = []

    def fetch(url):
        asked.append(url)
        return lists["te-home"]

    service.public_lists = PublicLists(lambda: {"te-home": "https://lists.example/te.xml.bz2"},
                                       fetch_fn=fetch)
    return service, asked


def test_hublists_are_public_cached_and_cors():
    service, asked = _lists_service()
    client = TestClient(create_app(service))
    for path in ("/hublists", "/hublists/te-home.json", "/.well-known/sublevels"):
        r = client.get(path)
        assert r.status_code == 200, path
        assert r.headers["cache-control"] == "public, max-age=300"
        assert r.headers["access-control-allow-origin"] == "*"
    body = client.get("/hublists/te-home.json", params={"q": "alp"}).json()
    assert [h["name"] for h in body["hubs"]] == ["Alpha"]
    assert asked == ["https://lists.example/te.xml.bz2"]  # fetched once, then cached


def test_a_list_by_name_only():
    service, asked = _lists_service()
    client = TestClient(create_app(service))
    assert client.get("/hublists/nope.json").status_code == 404
    # a URL in the name or the filter is just text: nothing else is fetched
    assert client.get("/hublists/https%3A%2F%2Fevil.example.json").status_code == 404
    r = client.get("/hublists/te-home.json", params={"q": "https://evil.example/" + "x" * 500})
    assert r.status_code == 200 and r.json()["hubs"] == []
    assert asked == ["https://lists.example/te.xml.bz2"]


def test_public_routes_are_rate_limited_per_address():
    service, _ = _lists_service()
    client = TestClient(create_app(service))
    for _ in range(PUBLIC_RATE[0]):
        assert client.get("/.well-known/sublevels").status_code == 200
    r = client.get("/hublists")
    assert r.status_code == 429 and r.headers["retry-after"] == "60"
    # behind the site's proxy, by the address it forwarded, not the proxy's own
    other = TestClient(create_app(service), client=("127.0.0.1", 50000))
    assert other.get("/hublists", headers={"X-Forwarded-For": "203.0.113.9"}).status_code == 200
