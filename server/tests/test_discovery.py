"""The public JSON a client on any origin reads: /.well-known/sublevels (Service.discovery) and
the hub lists (/hublists), with their caching, CORS and per-address rate (api.py)."""

import pytest
from fastapi.testclient import TestClient

from sublevels import __version__, relay_publish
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


CALLS = CallsPlan(on=True, url="wss://hub.example/relay-ws")
# What bin/sublevels gives a relay serving TLS on a public state plane (--relay-tls,
# --state-listen 0.0.0.0:7700), on a site whose TX.WTF is hub.example
TLS = {"SUBLEVELS_RELAY_TLS": "1", "SUBLEVELS_RELAY_STATE_LISTEN": "0.0.0.0:7700",
       "TXWTF_LOCAL_DOMAIN": "Hub.Example"}


def _relay(env, calls=CALLS):
    service = Service()
    from nmdc_fakes import World

    service.hub = World(HubConfig.from_env({"SUBLEVELS_PUBLIC_ADDRESS": "hub.example:411",
                                            **env})).hub
    service.calls = calls
    return TestClient(create_app(service)).get("/.well-known/sublevels").json()["relay"]


def test_relay_publish_parses_auto_off_both_and_sets():
    assert HubConfig().relay_publish == ("auto",)
    assert relay_publish.parse("auto") == ("auto",)
    assert relay_publish.parse("OFF") == ()
    assert relay_publish.parse("both") == ("grpcs", "wss")
    # a set: listed in the order clients try them, whatever order it is given in
    assert relay_publish.parse("wss, grpcs") == ("grpcs", "wss")
    assert relay_publish.parse("ws,grpc") == ("grpc", "ws")
    assert HubConfig.from_env({"SUBLEVELS_RELAY_PUBLISH": "grpcs"}).relay_publish == ("grpcs",)
    for bad in ("https", "grpcs,off", "auto,wss"):
        with pytest.raises(ValueError, match="SUBLEVELS_RELAY_PUBLISH"):
            HubConfig.from_env({"SUBLEVELS_RELAY_PUBLISH": bad})


def test_a_relay_with_tls_on_a_public_port_publishes_grpcs_first():
    """The default for native clients (Joe, 2026-12-25): grpcs:// whenever the relay has TLS on
    a public port, and the browser keeps its wss://."""
    assert _relay(TLS) == {"urls": ["grpcs://hub.example:7700", "wss://hub.example/relay-ws"],
                           "room": "standup"}
    # the site's name, else the public address's host: the name the certificate carries
    no_site = {k: v for k, v in TLS.items() if k != "TXWTF_LOCAL_DOMAIN"}
    assert _relay(no_site)["urls"][0] == "grpcs://hub.example:7700"
    assert _relay({**TLS, "SUBLEVELS_RELAY_STATE_LISTEN": "[::]:7710"})["urls"][0] == \
        "grpcs://hub.example:7710"


def test_no_grpcs_without_tls_or_on_loopback():
    """thistledown before its relay serves TLS: the relay on loopback behind Apache, as wss://."""
    wss_only = {"urls": ["wss://hub.example/relay-ws"], "room": "standup"}
    assert _relay({}) == wss_only
    assert _relay({**TLS, "SUBLEVELS_RELAY_TLS": "0"}) == wss_only
    for loopback in ("127.0.0.1:7700", "localhost:7700", "[::1]:7700"):
        assert _relay({**TLS, "SUBLEVELS_RELAY_STATE_LISTEN": loopback}) == wss_only
    assert _relay({**TLS, "SUBLEVELS_RELAY_STATE_LISTEN": ""}) == wss_only
    cfg = HubConfig.from_env({**TLS, "SUBLEVELS_RELAY_STATE_LISTEN": "127.0.0.1:7700"})
    assert "no grpcs:// for native clients: the relay's state plane is on loopback " \
        "(--state-listen 127.0.0.1:7700)" in relay_publish.report(cfg, CALLS)
    assert "the relay serves no TLS" in relay_publish.report(HubConfig(), CALLS)


def test_relay_public_wins_for_its_scheme():
    """Behind a proxy that changes the port, the operator names the URL; the calls' wss://
    still comes with it."""
    env = {**TLS, "SUBLEVELS_RELAY_PUBLIC": "grpcs://relay.hub.example:443"}
    assert _relay(env)["urls"] == ["grpcs://relay.hub.example:443", "wss://hub.example/relay-ws"]
    env = {"SUBLEVELS_RELAY_PUBLIC": "wss://hub.example/ws2"}
    assert _relay(env)["urls"] == ["wss://hub.example/ws2"]


def test_auto_lists_plain_urls_only_on_a_private_hub():
    """A public hub never advertises a relay that carries sign-ins and tokens in the clear just
    because nothing better was configured; a development hub may."""
    plain = {"SUBLEVELS_RELAY_PUBLIC": "grpc://10.0.0.5:7700, ws://10.0.0.5:7702"}
    assert _relay(plain, None) is None  # public (hub.example): none is TLS
    assert _relay({**TLS, **plain})["urls"] == ["grpcs://hub.example:7700",
                                                "wss://hub.example/relay-ws"]
    cfg = HubConfig.from_env({"SUBLEVELS_PUBLIC_ADDRESS": "hub.example:411", **plain})
    assert relay_publish.report(cfg, None).endswith(
        "; left out, in the clear on a public hub: grpc://10.0.0.5:7700, ws://10.0.0.5:7702 (name "
        "grpc or ws in SUBLEVELS_RELAY_PUBLISH to list them)")
    # the calls' URL in the clear likewise
    assert _relay({}, CallsPlan(on=True, url="ws://hub.example:7702")) is None
    # a hub at a loopback, private or link-local address
    for address in ("127.0.0.1:411", "localhost", "192.168.1.5:411", "10.1.2.3", "[fe80::1]:411"):
        assert _relay({**plain, "SUBLEVELS_PUBLIC_ADDRESS": address}, None)["urls"] == \
            ["grpc://10.0.0.5:7700", "ws://10.0.0.5:7702"], address
    assert _relay({**plain, "SUBLEVELS_PUBLIC_ADDRESS": "203.0.113.7:411"}, None) is None
    assert not relay_publish.private_hub(HubConfig())  # no address: public
    # ... or named in the set, on any hub
    assert _relay({**plain, "SUBLEVELS_RELAY_PUBLISH": "ws"}, None)["urls"] == ["ws://10.0.0.5:7702"]


def test_relay_publish_picks_the_transports():
    assert _relay({**TLS, "SUBLEVELS_RELAY_PUBLISH": "grpcs"})["urls"] == \
        ["grpcs://hub.example:7700"]
    assert _relay({**TLS, "SUBLEVELS_RELAY_PUBLISH": "wss"})["urls"] == \
        ["wss://hub.example/relay-ws"]
    assert _relay({**TLS, "SUBLEVELS_RELAY_PUBLISH": "both"})["urls"] == \
        ["grpcs://hub.example:7700", "wss://hub.example/relay-ws"]
    assert _relay({**TLS, "SUBLEVELS_RELAY_PUBLISH": "off"}) is None
    # a plain URL only when named
    env = {**TLS, "SUBLEVELS_RELAY_PUBLIC": "ws://10.0.0.5:7702"}
    assert _relay({**env, "SUBLEVELS_RELAY_PUBLISH": "both"})["urls"] == \
        ["grpcs://hub.example:7700", "wss://hub.example/relay-ws"]
    assert _relay({**env, "SUBLEVELS_RELAY_PUBLISH": "grpcs,wss,ws"})["urls"] == \
        ["grpcs://hub.example:7700", "wss://hub.example/relay-ws", "ws://10.0.0.5:7702"]


def test_a_transport_asked_for_with_no_url_stops_the_hub():
    cfg = HubConfig.from_env({"SUBLEVELS_RELAY_PUBLISH": "both"})
    with pytest.raises(ValueError, match=r"grpcs:// \(the relay serves no TLS"):
        relay_publish.report(cfg, CALLS)
    cfg = HubConfig.from_env({**TLS, "SUBLEVELS_RELAY_PUBLISH": "wss"})
    with pytest.raises(ValueError, match=r"wss:// \(calls are off \(--no-calls\)"):
        relay_publish.report(cfg, CallsPlan(on=False, why="--no-calls"))
    # auto is never refused: it lists what there is, and says what's missing
    assert relay_publish.report(HubConfig(), None) == (
        "discovery: no relay URL, so clients take the hub for a plain NMDC hub; no grpcs:// for "
        "native clients: the relay serves no TLS (sublevels serve --relay-tls)")
    assert relay_publish.report(HubConfig.from_env({**TLS, "SUBLEVELS_RELAY_PUBLISH": "both"}),
                                CALLS) == \
        "discovery: the relay at grpcs://hub.example:7700, wss://hub.example/relay-ws"
    assert relay_publish.report(HubConfig(relay_publish=()), CALLS) == \
        "discovery: no relay (SUBLEVELS_RELAY_PUBLISH=off)"


STAND_IN = """#!/bin/bash
for e in SUBLEVELS_RELAY_STATE_LISTEN SUBLEVELS_RELAY_TLS; do echo "$e=${!e-}"; done
echo "args: $*"
"""


def _launch(tmp_path, *args, **env):
    """bin/sublevels serve ARGS with a stand-in arisrvx: (what it gave the program, the relay's
    flags), or (None, stderr) when bin/sublevels refused."""
    import os
    import subprocess

    shim = tmp_path / "bin"
    shim.mkdir(exist_ok=True)
    (shim / "arisrvx").write_text(STAND_IN)
    (shim / "arisrvx").chmod(0o755)
    sublevels = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin",
                             "sublevels")
    e = {"HOME": str(tmp_path), "PATH": f"{shim}{os.pathsep}/usr/bin{os.pathsep}/bin",
         "SUBLEVELS_CALLS": "off", **env}
    r = subprocess.run(["bash", sublevels, "serve", *args], capture_output=True, text=True,
                       env=e, timeout=60)
    if r.returncode:
        return None, r.stderr
    lines = r.stdout.splitlines()
    got = dict(line.split("=", 1) for line in lines if line.startswith("SUBLEVELS_"))
    return got, next(line for line in lines if line.startswith("args: "))[6:].split()


def test_bin_sublevels_tells_the_program_the_relays_tls_and_state_plane(tmp_path):
    got, argv = _launch(tmp_path, "--state-listen", "0.0.0.0:7700", "--relay-tls",
                        "--tls-cert", "/tls/fullchain.pem", "--tls-key", "/tls/privkey.pem")
    assert got == {"SUBLEVELS_RELAY_STATE_LISTEN": "0.0.0.0:7700", "SUBLEVELS_RELAY_TLS": "1"}
    assert argv[argv.index("--tls-cert") + 1] == "/tls/fullchain.pem"
    # the environment file's certificate, NMDCS's, serves for the relay too
    got, argv = _launch(tmp_path, "--relay-tls", SUBLEVELS_TLS_CERT="/tls/f.pem",
                        SUBLEVELS_TLS_KEY="/tls/k.pem")
    assert got["SUBLEVELS_RELAY_STATE_LISTEN"] == "0.0.0.0:7700"  # bin/sublevels' default
    assert (argv[argv.index("--tls-cert") + 1], argv[argv.index("--tls-key") + 1]) == \
        ("/tls/f.pem", "/tls/k.pem")
    got, why = _launch(tmp_path, "--relay-tls")
    assert got is None and "--relay-tls needs --tls-cert and --tls-key" in why
    got, argv = _launch(tmp_path, "--state-listen", "127.0.0.1:7700")
    assert got == {"SUBLEVELS_RELAY_STATE_LISTEN": "127.0.0.1:7700", "SUBLEVELS_RELAY_TLS": ""}
    assert "--tls-cert" not in argv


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
