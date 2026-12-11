"""IPv6 clients in the hub's limits, bans, ids and counts (by /64), and ``[::]`` listen addresses
meaning IPv4 and IPv6 (P5 §4, P6 §3). The DC proxy's are in test_dc_ipv6.py."""

import asyncio
import hashlib
import socket

import pytest

from nmdc_client import Client
from nmdc_fakes import World
from sublevels.identity import _loopback as identity_loopback
from sublevels.links import _loopback as links_loopback
from sublevels.nmdc import HubConfig, start_listeners
from sublevels.nmdc.bans import Bans
from sublevels.nmdc.limits import client_group, plain_ip
from sublevels.nmdc import listener as listener_mod
from sublevels.nmdc.listener import any_family, both_family_sockets

from test_nmdc_p6 import login, world

V6 = "2001:db8:1:2::7"
SAME_64 = "2001:db8:1:2:ffff:ffff:ffff:1"
OTHER_64 = "2001:db8:1:3::7"


def _has_ipv6() -> bool:
    try:
        with socket.socket(socket.AF_INET6) as s:
            s.bind(("::1", 0))
        return True
    except OSError:
        return False


needs_ipv6 = pytest.mark.skipif(not _has_ipv6(), reason="no IPv6 loopback on this host")


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 30))


# -- the grouping ------------------------------------------------------------------------------


def test_client_group():
    assert client_group("203.0.113.7") == "203.0.113.7"
    assert client_group(V6) == "2001:db8:1:2::/64"
    assert client_group(SAME_64) == client_group(V6)
    assert client_group(OTHER_64) != client_group(V6)
    assert client_group("2001:DB8:1:2:0:0:0:7") == client_group(V6)
    assert client_group("::ffff:203.0.113.7") == "203.0.113.7"
    assert client_group("fe80::1%eth0") == "fe80::/64"
    assert client_group("not an address") == "not an address"
    assert client_group("") == ""


def test_plain_ip():
    assert plain_ip("::ffff:203.0.113.7") == "203.0.113.7"
    assert plain_ip("::FFFF:10.0.0.1") == "10.0.0.1"
    assert plain_ip(V6) == V6 and plain_ip("203.0.113.7") == "203.0.113.7"
    assert plain_ip("junk") == "junk"


def test_mapped_loopback_is_loopback():
    assert links_loopback("::ffff:127.0.0.1") and links_loopback("::1")
    assert not links_loopback("::ffff:203.0.113.7")
    assert identity_loopback("[::ffff:127.0.0.1]:5000") and identity_loopback("ipv6:[::1]:5000")
    assert not identity_loopback("[2001:db8::1]:5000")


# -- client ids (D9) and clones (P11 §6.5) -----------------------------------------------------


def test_an_ipv6_client_keeps_its_id_within_its_64():
    w = World(HubConfig())
    a, _ = w.connect(V6)
    b, _ = w.connect(SAME_64)
    c, _ = w.connect(OTHER_64)
    assert a.identity == b.identity != c.identity


def test_an_ipv4_clients_id_is_unchanged():
    w = World(HubConfig())
    s, _ = w.connect("203.0.113.7")
    want = hashlib.sha256(f"{w.hub.salt}|203.0.113.7".encode()).hexdigest()[:16]
    assert s.identity == want
    m, _ = w.connect("::ffff:203.0.113.7")  # a dual-stack socket's view of the same client
    assert m.ip == "203.0.113.7" and m.identity == want


def test_clones_group_an_ipv6_64():
    w = World(HubConfig(location_policy="off"))
    w.login("alice", ip=V6)
    w.login("alice2", ip=SAME_64)
    w.login("bob", ip=OTHER_64)
    w.login("carl", ip="203.0.113.7")
    lv = w.hub.live_stats()
    rows = {r["address"]: r for r in lv["addresses"]}
    assert rows["2001:db8:1:2::/64"] == {"address": "2001:db8:1:2::/64", "users": 2,
                                         "nicks": "alice, alice2", "clone": True}
    assert rows["2001:db8:1:3::/64"]["users"] == 1
    assert rows["203.0.113.7"]["users"] == 1
    assert lv["clone_groups"] == 1


# -- bans (P6 §3, §4) --------------------------------------------------------------------------


def test_an_ip_ban_on_ipv6_covers_its_64():
    w = world(roles={"boss": "admin"})
    b, cb = login(w, "boss")
    w.send(b, f"<boss> !ban ip:{V6} 1h abuse|")
    s, c = w.connect(SAME_64)  # another address in the /64: the same host
    assert c.closed and "banned" in c.messages()[0]
    s, c = w.connect(OTHER_64)
    assert not c.closed


def test_an_ip_ban_on_ipv4_is_that_address_alone():
    w = world(roles={"boss": "admin"})
    b, cb = login(w, "boss")
    w.send(b, "<boss> !ban ip:203.0.113.7 1h abuse|")
    s, c = w.connect("203.0.113.8")
    assert not c.closed
    s, c = w.connect("::ffff:203.0.113.7")  # the same client on a dual-stack socket
    assert c.closed


def test_an_ip_ban_closes_online_users_in_the_64():
    w = world(roles={"boss": "admin"})
    a, ca = login(w, "alice", ip=SAME_64)
    b, cb = login(w, "boss")
    w.send(b, f"<boss> !ban ip:{V6} 1h abuse|")
    assert ca.closed


def test_a_nick_bans_addresses_cover_their_64():
    w = world(roles={"op": "op"})
    a, ca = login(w, "alice", ip=V6)
    o, co = login(w, "op")
    w.send(o, "<op> !ban alice 1h spamming|")
    assert ca.closed
    s, c = w.connect(SAME_64)
    assert c.closed and "banned" in c.messages()[0]


def test_bans_match_by_64():
    bans = Bans(wall=lambda: 1_800_000_000.0)
    bans.add("ip", V6, None, "v6", "test")
    bans.add("ip", "203.0.113.7", None, "v4", "test")
    bans.add("net", "198.51.100.0/24", None, "net", "test")
    bans.add("id", "abc", None, "id", "test", addresses=["2001:db8:9:9::1"])
    assert bans.at_connect(SAME_64, "x").reason == "v6"
    assert bans.at_connect(OTHER_64, "x") is None
    assert bans.at_connect("203.0.113.7", "x").reason == "v4"
    assert bans.at_connect("203.0.113.70", "x") is None
    assert bans.at_connect("::ffff:198.51.100.4", "x").reason == "net"
    assert bans.at_connect("2001:db8:9:9:1234::5", "x").reason == "id"


def test_a_net_128_ban_is_one_ipv6_address():
    w = world(roles={"boss": "admin"})
    b, cb = login(w, "boss")
    w.send(b, f"<boss> !ban net:{V6}/128 1h one address|")
    s, c = w.connect(V6)
    assert c.closed and "banned" in c.messages()[0]
    s, c = w.connect(SAME_64)
    assert not c.closed


def test_bans_on_the_old_per_address_id_still_hold():
    """Bans made when an IPv6 client's id was the hash of its whole address (before the /64)."""
    w = world(roles={"boss": "admin"})
    old = hashlib.sha256(f"{w.hub.salt}|{V6}".encode()).hexdigest()[:16]
    assert w.hub.identity_of(V6) != old and w.hub.legacy_identity_of(V6) == old
    assert w.hub.legacy_identity_of("203.0.113.7") == ""  # IPv4 ids never changed
    w.hub.bans.add("id", old, None, "old id", "test")
    s, c = w.connect(V6)
    assert c.closed and "old id" in c.messages()[0]
    s, c = w.connect(SAME_64)  # another address: another old id, so not this ban
    assert not c.closed
    w.hub.bans.remove(1)
    w.hub.bans.add("nick", "mallory", None, "old nick ban", "test", client_id=old)
    s, c = w.connect(V6)
    assert c.closed and "old nick ban" in c.messages()[0]


def test_a_ban_on_the_old_id_closes_the_online_user():
    w = world(roles={"boss": "admin"})
    a, ca = login(w, "alice", ip=V6)
    b, cb = login(w, "boss")
    old = hashlib.sha256(f"{w.hub.salt}|{V6}".encode()).hexdigest()[:16]
    w.send(b, f"<boss> !ban id:{old} 1h|")
    assert ca.closed


def test_repeated_attempts_from_one_64_are_silenced():
    w = world(roles={"boss": "admin"})
    b, cb = login(w, "boss")
    w.send(b, f"<boss> !ban ip:{V6} 1h|")
    seen = []
    for i in range(5):  # a new address each time, in the one /64
        s, c = w.connect(f"2001:db8:1:2::{i + 100:x}")
        seen.append(c.messages())
    assert all(m for m in seen[:3]) and seen[3] == [] and seen[4] == []


# -- the hub list's registrations (P9 §1) ------------------------------------------------------


def test_registrations_are_limited_per_source_64(monkeypatch):
    pytest.importorskip("sqlalchemy")
    from sublevels.hublist.register import RegistrationServer
    from sublevels.hublist.store import Store

    class Clock:
        t = 1_800_000_000.0

        def __call__(self):
            return self.t

    reg = RegistrationServer(Store(None, clock=Clock()), clock=Clock())
    allowed = [reg._allow(reg.by_source, client_group(f"2001:db8:5:6::{i + 1:x}"))
               for i in range(6)]
    assert allowed == [True] * 4 + [False] * 2  # 4 an hour, from the whole /64
    assert reg._allow(reg.by_source, client_group("2001:db8:5:7::1"))


@needs_ipv6
def test_the_registrar_on_both_families():
    pytest.importorskip("sqlalchemy")
    from sublevels.hublist.register import RegistrationServer
    from sublevels.hublist.store import Store

    async def go():
        reg = RegistrationServer(Store(None))
        port = await reg.start("::", 0)  # port 0: one free port, the same for both families
        try:
            socks = [s for srv in reg.servers for s in srv.sockets]
            assert {s.family for s in socks} == {socket.AF_INET, socket.AF_INET6}
            assert {s.getsockname()[1] for s in socks} == {port}
            for host in ("127.0.0.1", "::1"):
                reader, writer = await asyncio.open_connection(host, port)
                assert (await reader.readuntil(b"|")).startswith(b"$Lock ")
                writer.close()
        finally:
            await reg.close()

    run(go())


# -- [::] on the loop's own NMDC listeners (P5 §4) ---------------------------------------------


def test_any_family():
    assert any_family("::") is None and any_family("0::0") is None
    assert any_family("0:0:0:0:0:0:0:0") is None
    assert any_family("0.0.0.0") == "0.0.0.0" and any_family("::1") == "::1"


@needs_ipv6
def test_both_family_sockets_share_one_port():
    socks = both_family_sockets(0)
    try:
        assert [s.family for s in socks] == [socket.AF_INET6, socket.AF_INET]
        assert len({s.getsockname()[1] for s in socks}) == 1
    finally:
        for s in socks:
            s.close()


def test_both_family_sockets_without_ipv6(monkeypatch):
    real = socket.socket

    def no_v6(family=socket.AF_INET, *a, **kw):
        if family == socket.AF_INET6:
            raise OSError(97, "Address family not supported by protocol")
        return real(family, *a, **kw)

    monkeypatch.setattr(listener_mod.socket, "socket", no_v6)
    socks = both_family_sockets(0)
    try:
        assert [s.family for s in socks] == [socket.AF_INET]
    finally:
        for s in socks:
            s.close()


@needs_ipv6
def test_the_asyncio_listener_on_both_families():
    async def go():
        from sublevels.nmdc import Hub

        hub = Hub(HubConfig(nmdc_listen="[::]:0", nmdcs_listen="off", transport="asyncio"))
        listeners = await start_listeners(hub)
        try:
            socks = [s for _, server in listeners.servers for s in server.sockets]
            assert {s.family for s in socks} == {socket.AF_INET, socket.AF_INET6}
            ports = {s.getsockname()[1] for s in socks}
            assert len(ports) == 1  # one port for both, port 0 included
            port = ports.pop()
            a, b = Client("alice"), Client("bob")
            await a.connect("127.0.0.1", port)
            await b.connect("::1", port)
            for c in (a, b):
                await c.login()
            ips = sorted(s.ip for s in hub.sessions.values())
            assert ips == ["127.0.0.1", "::1"]
            a.send("<alice> hello|")
            assert await b.read_until(lambda m: m.startswith("<alice>")) == "<alice> hello|"
            for c in (a, b):
                await c.close()
        finally:
            await listeners.close(hub)

    run(go())


@needs_ipv6
def test_the_default_stays_ipv4():
    async def go():
        from sublevels.nmdc import Hub

        hub = Hub(HubConfig(nmdc_listen="0.0.0.0:0", nmdcs_listen="off", transport="asyncio"))
        listeners = await start_listeners(hub)
        try:
            families = {s.family for _, server in listeners.servers for s in server.sockets}
            assert families == {socket.AF_INET}
        finally:
            await listeners.close(hub)

    run(go())
