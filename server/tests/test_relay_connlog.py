"""Relay connections in the connection log (D13, IDENTITY.md §3.8, spec #79): a row opened at the
authenticate hook's admission, closed when the same principal and peer are admitted again or after
the quiet timeout, the account set by the guest link and cleared at sign-out; and the address a
proxy forwarded (the last X-Forwarded-For hop)."""

import asyncio

import pytest

from nmdc_fakes import World
from sublevels.links import IDLE, Links, client_address, parse_peer
from sublevels.nmdc import HubConfig
from sublevels.nmdc.geo import Location

PEER = "ipv4:127.0.0.1:34556"
GUEST = f"guest:ws:{PEER}"
JOE = {"id": "txwtf:1", "account": "1", "name": "joe", "roles": ["admin", "op"]}


class Sessions:
    async def __call__(self, token):
        return dict(JOE) if token == "tok-joe" else None


class Geo:
    enabled = True
    asn = None

    def lookup(self, ip):
        return Location("GB", "England", "London") if ip == "81.2.69.1" else Location("", "", "")

    def status(self):
        return {"enabled": True, "attribution": "test"}


def setup(db=None):
    w = World(HubConfig(location_policy="off"), db=db)
    w.hub.geo = Geo()
    now, wall = [1000.0], [1_800_000_000.0]
    lk = Links(Sessions(), clock=lambda: now[0], wall=lambda: wall[0],
               relay_log=w.hub.log_relay, name_of=lambda pid: w.hub.native_names.get(pid, ""))
    return w, lk, now, wall


def run(c):
    return asyncio.run(c)


def test_parse_peer():
    assert parse_peer("ipv4:127.0.0.1:34556") == ("127.0.0.1", 34556)
    assert parse_peer("ipv6:[::1]:5555") == ("::1", 5555)
    assert parse_peer("81.2.69.1:411") == ("81.2.69.1", 411)


def test_a_guests_row_opens_links_and_closes_quiet():
    w, lk, now, wall = setup()
    lk.admit({"id": GUEST, "roles": []}, "ws", PEER)
    assert [r["protocol"] for r in lk.open_rows()] == ["relay"]
    w.hub.native_names[GUEST] = "visitor42"
    # Signing in: the open row takes the account, and the address the proxy forwarded.
    run(lk.link(lk.begin(GUEST), "tok-joe", "81.2.69.1"))
    row = lk.open_rows()[0]
    assert row["account"] == "joe" and row["address"] == "81.2.69.1"
    lk.unlink(GUEST)  # sign-out clears it
    assert lk.open_rows()[0]["account"] is None
    wall[0] += 300
    now[0] += IDLE + 1
    lk.sweep()
    assert lk.open_rows() == []
    got = w.hub.recent[-1]
    assert (got["protocol"], got["close_reason"], got["nick"], got["account"]) == (
        "relay", "quiet", "visitor42", None)
    assert got["country"] == "GB" and got["closed_at"] - got["opened_at"] == 300


def test_admitted_again_closes_the_old_row_and_ends_its_link():
    w, lk, now, wall = setup()
    lk.admit({"id": GUEST, "roles": []}, "ws", PEER)
    secret = run(lk.link(lk.begin(GUEST), "tok-joe", "81.2.69.1"))["link_secret"]
    lk.admit({"id": GUEST, "roles": []}, "ws", PEER)  # the port came back: a new connection
    assert w.hub.recent[-1]["close_reason"] == "admitted again"
    assert w.hub.recent[-1]["account"] == "joe"  # the old row keeps who it was
    assert run(lk.acting({"id": GUEST, "roles": []}, secret))["roles"] == []
    assert len(lk.open_rows()) == 1 and lk.open_rows()[0]["account"] is None


def test_a_signed_in_connection_has_its_account_from_the_start(database):
    w, lk, now, wall = setup(database)
    lk.admit(dict(JOE), "grpc", "ipv4:81.2.69.1:5000")
    now[0] += IDLE + 1
    lk.sweep()
    w.hub.connlog.flush()
    rows = w.hub.connlog.query_sync(limit=5)
    assert rows[0]["protocol"] == "relay" and rows[0]["account"] == "joe"
    assert rows[0]["address"] == "81.2.69.1" and rows[0]["country"] == "GB"
    people = run(w.hub.people())["people"]
    assert [p["key"] for p in people] == ["account:joe"]


def test_a_guest_that_never_linked_is_no_one_in_people(database):
    w, lk, now, wall = setup(database)
    lk.admit({"id": GUEST, "roles": []}, "ws", PEER)
    now[0] += IDLE + 1
    lk.sweep()
    w.hub.connlog.flush()
    assert w.hub.connlog.query_sync(limit=5)[0]["protocol"] == "relay"  # logged
    assert run(w.hub.people())["people"] == []  # but no one's


def test_the_hook_reports_each_admission():
    from sublevels.identity import Authenticator

    class Cred:
        bearer, transport, peer = "", "ws", PEER

    seen = []
    auth = Authenticator("")
    auth.on_admit = lambda p, t, peer: seen.append((p["id"], t, peer))
    assert run(auth(Cred()))["id"] == GUEST and seen == [(GUEST, "ws", PEER)]


class Request:
    def __init__(self, peer, forwarded=None):
        self.client = type("C", (), {"host": peer})()
        self.headers = {"x-forwarded-for": forwarded} if forwarded else {}


@pytest.mark.parametrize("peer, forwarded, hops, want", [
    ("127.0.0.1", "203.0.113.5", 1, "203.0.113.5"),
    ("127.0.0.1", "6.6.6.6, 203.0.113.5", 1, "203.0.113.5"),  # the client wrote the first
    ("127.0.0.1", "6.6.6.6, 203.0.113.5, 10.0.0.2", 2, "203.0.113.5"),  # two proxies
    ("127.0.0.1", "203.0.113.5", 2, "127.0.0.1"),  # fewer hops than trusted: the peer
    ("198.51.100.7", "6.6.6.6", 1, "198.51.100.7"),  # not from our proxy: ignored
    ("127.0.0.1", None, 1, "127.0.0.1"),
])
def test_client_address_takes_the_proxys_own_hop(peer, forwarded, hops, want):
    assert client_address(Request(peer, forwarded), hops) == want
