"""The DC proxy on IPv6 (P5 §4, §6.4): the ``[::]`` listener takes both families, the address
given to a user is of the user's family, and active-search results reach an IPv6 searcher by UDP
over IPv6."""

import asyncio
import errno
import os
import socket
import time

import pytest

from sublevels.dc import tth as T

try:
    T._load()
except T.RhashMissing as e:  # pragma: no cover
    if os.environ.get("SUBLEVELS_REQUIRE_RHASH"):
        raise
    pytest.skip(f"librhash: {e}", allow_module_level=True)

from nmdc_fakes import World  # noqa: E402

from sublevels.dc import peer as P  # noqa: E402
from sublevels.dc import proxy as X  # noqa: E402
from sublevels.dc import tls  # noqa: E402
from sublevels.nmdc import HubConfig  # noqa: E402

from test_dc_files import _index  # noqa: E402
from test_ipv6 import needs_ipv6  # noqa: E402

JOE = {"id": "txwtf:42", "name": "joe"}
TTH_A = "LWPNACQDBZRYXW3VHJVCJ64QBZNGHOHHHZWCLNQ"


@pytest.fixture(scope="module")
def cert(tmp_path_factory):
    return tls.ensure_cert(str(tmp_path_factory.mktemp("tls")))


def world(cert, **kw):
    """A hub with a proxy manager whose listener isn't bound, with an address of each family."""
    w = World(HubConfig(public_address="203.0.113.5:411", **kw))
    m = X.ProxyManager(w.hub, cert=cert[0], key=cert[1], clock=w.clock)
    m.listener, m.port = object(), 412
    m.address, m.address6 = "203.0.113.5:412", "[2001:db8::5]:412"
    w.hub.dc = m
    return w, m


def test_a_user_on_ipv6_is_given_the_ipv6_address(cert):
    w, m = world(cert)
    m.open(JOE)
    a, ca = w.login("alice", ip="2001:db8:1:2::7", mode="P", flag="\x11")
    b, cb = w.login("bob", ip="198.51.100.9", mode="P", flag="\x11")
    ca.take(), cb.take()
    w.send(a, "$RevConnectToMe alice joe|")
    assert ca.take() == ["$ConnectToMe alice [2001:db8::5]:412S|"]
    w.send(b, "$RevConnectToMe bob joe|")
    assert cb.take() == ["$ConnectToMe bob 203.0.113.5:412S|"]
    m.address6 = ""  # no IPv6 address: everyone gets the one there is
    assert m.address_for("2001:db8:1:2::7") == "203.0.113.5:412"


def test_active_results_go_by_the_searchers_family(cert):
    w, m = world(cert)
    p, _ = m.open(JOE)
    p.index = _index()
    sent4, sent6 = [], []

    class Udp:
        def __init__(self, to):
            self.to = to

        def sendto(self, data, addr):
            self.to.append(addr)

    m._udp, m._udp6 = Udp(sent4), Udp(sent6)
    b, cb = w.login("bob", ip="2001:db8:1:2::7")
    c, cc = w.login("carl", ip="10.0.0.2")
    w.send(b, "$Search [2001:db8:1:2::7]:4000 F?F?0?8?floyd|")
    w.send(c, "$Search 10.0.0.2:4000 F?F?0?8?floyd|")
    assert sent6 == [("2001:db8:1:2::7", 4000)] and sent4 == [("10.0.0.2", 4000)]
    m._udp6 = None  # without an IPv6 socket, nothing is sent to an IPv6 searcher
    w.send(b, "$Search [2001:db8:1:2::7]:4000 F?F?0?8?floyd|")
    assert sent6 == [("2001:db8:1:2::7", 4000)]


def test_a_udp_result_from_a_mapped_address(cert):
    w, m = world(cert)
    p, _ = m.open(JOE)
    w.login("bob", ip="10.0.0.2", mode="P")
    sid = p.search("floyd")
    sr = f"$SR bob Music\\Floyd\\a.flac\x0510 0/1\x05TTH:{TTH_A} (203.0.113.5:411)|".encode()
    assert m.udp_sr(sr, ("::ffff:10.0.0.2", 4000, 0, 0)) == 1
    assert len(p.results_of(sid)) == 1


def test_outbound_refuses_a_mapped_metadata_address():
    assert not X.outbound_ok("::ffff:169.254.169.254", allow_private=True)
    assert X.outbound_ok("::ffff:127.0.0.1", allow_private=True)


def test_a_proxys_search_gives_each_user_its_familys_address(cert):
    w, m = world(cert)
    p, _ = m.open(JOE)
    b, cb = w.login("bob", ip="2001:db8:1:2::7")
    c, cc = w.login("carl", ip="10.0.0.2")
    cb.take(), cc.take()
    p.search("floyd")
    assert [x for x in cb.take() if x.startswith("$Search")] == \
        ["$Search [2001:db8::5]:412 F?F?0?1?floyd|"]
    assert [x for x in cc.take() if x.startswith("$Search")] == \
        ["$Search 203.0.113.5:412 F?F?0?1?floyd|"]


def test_public_addresses(cert, monkeypatch):
    w, m = world(cert, dc_proxy_address="203.0.113.5:412, [2001:db8::5]:412")
    assert m._public_addresses({4, 6}) == ("203.0.113.5:412", "[2001:db8::5]:412")
    w, m = world(cert, dc_proxy_address="203.0.113.5, 2001:db8::5")  # bare: the listener's port
    assert m._public_addresses({4, 6}) == ("203.0.113.5:412", "[2001:db8::5]:412")
    w, m = world(cert, dc_proxy_address="[2001:db8::5]:412")
    assert m._public_addresses({6}) == ("", "[2001:db8::5]:412")
    w = World(HubConfig(public_address="hub.example.org:411"))
    m = X.ProxyManager(w.hub, cert=cert[0], key=cert[1], clock=w.clock)
    m.port = 412

    def resolve(host, port, family=0, *a, **kw):
        ip = {socket.AF_INET: "203.0.113.5", socket.AF_INET6: "2001:db8::5"}[family]
        return [(family, socket.SOCK_STREAM, 6, "", (ip, 0))]

    monkeypatch.setattr(X.socket, "getaddrinfo", resolve)
    assert m._public_addresses({4}) == ("203.0.113.5:412", "")  # an IPv4 listener: no AAAA
    assert m._public_addresses({4, 6}) == ("203.0.113.5:412", "[2001:db8::5]:412")
    w = World(HubConfig(public_address="[2001:db8::7]:411"))
    m = X.ProxyManager(w.hub, cert=cert[0], key=cert[1], clock=w.clock)
    m.port = 412
    assert m._public_addresses({4, 6}) == ("", "[2001:db8::7]:412")


@needs_ipv6
def test_the_listener_on_both_families():
    async def go():
        listener = P.Listener(P.Config(nick=""), P.Expected(), lambda inb: None)
        port = await listener.start("::", 0)
        try:
            assert listener.families == {4, 6}
            for host in ("127.0.0.1", "::1"):
                reader, writer = await asyncio.open_connection(host, port)
                writer.write(b"x")  # not P8: closed (a reset: the byte is unread), counted
                await writer.drain()
                try:
                    assert await reader.read() == b""
                except ConnectionResetError:
                    pass
                writer.close()
            assert listener.stats.counts.get("inbound_refused:not_p8") == 2
            assert listener.handshaking == {}
        finally:
            await listener.close()
        v4 = P.Listener(P.Config(nick=""), P.Expected(), lambda inb: None)
        await v4.start("127.0.0.1", 0)
        v6 = P.Listener(P.Config(nick=""), P.Expected(), lambda inb: None)
        await v6.start("::1", 0)
        try:
            assert v4.families == {4} and v6.families == {6}
        finally:
            await v4.close()
            await v6.close()

    asyncio.run(asyncio.wait_for(go(), 30))


def test_the_listener_without_ipv6_falls_back_to_ipv4(monkeypatch):
    real = P.socket.create_server

    def no_v6(address, *, family=socket.AF_INET, **kw):
        if family == socket.AF_INET6:
            raise OSError(errno.EAFNOSUPPORT, "Address family not supported by protocol")
        return real(address, family=family, **kw)

    monkeypatch.setattr(P.socket, "create_server", no_v6)

    async def go():
        for host in ("::", "0::0"):
            listener = P.Listener(P.Config(nick=""), P.Expected(), lambda inb: None)
            await listener.start(host, 0)
            try:
                assert listener.families == {4}
            finally:
                await listener.close()

    asyncio.run(asyncio.wait_for(go(), 30))


@needs_ipv6
def test_zero_spelled_out_is_the_wildcard_too():
    async def go():
        listener = P.Listener(P.Config(nick=""), P.Expected(), lambda inb: None)
        await listener.start("0::0", 0)
        try:
            assert listener.families == {4, 6}
        finally:
            await listener.close()

    asyncio.run(asyncio.wait_for(go(), 30))


@needs_ipv6
def test_the_per_address_cap_covers_a_64():
    async def go():
        listener = P.Listener(P.Config(nick=""), P.Expected(), lambda inb: None, per_address=2)
        port = await listener.start("::1", 0)
        held = []
        try:
            for _ in range(3):  # three handshakes from ::1, whose /64 is one address
                held.append(await asyncio.open_connection("::1", port))
            for _ in range(100):
                if listener.stats.counts.get("inbound_refused:per_address"):
                    break
                await asyncio.sleep(0.02)
            assert listener.stats.counts.get("inbound_refused:per_address") == 1
            assert listener.handshaking == {"::/64": 2}
        finally:
            for _, writer in held:
                writer.close()
            await listener.close()

    asyncio.run(asyncio.wait_for(go(), 30))


@needs_ipv6
def test_udp_results_over_ipv6_on_the_listener_port(cert):
    async def go():
        w = World(HubConfig(public_address="[::1]:411", dc_proxy_listen="[::]:0",
                            dc_proxy_allow_private=True))
        m = X.ProxyManager(w.hub, cert=cert[0], key=cert[1], clock=time.monotonic)
        await m.start()
        w.hub.dc = m
        try:
            assert m.address6 == f"[::1]:{m.port}" and m._udp is not None
            assert m._udp6 is not None
            w.login("bob", ip="::1", mode="P")
            w.login("carl", ip="127.0.0.1", mode="P")
            p, _ = m.open(JOE)
            sid = p.search("floyd")
            for family, host, nick in ((socket.AF_INET6, "::1", "bob"),
                                       (socket.AF_INET, "127.0.0.1", "carl")):
                u = socket.socket(family, socket.SOCK_DGRAM)
                u.sendto(f"$SR {nick} Floyd\\{nick}.flac\x0510 0/1\x05TTH:{TTH_A} "
                         "([::1]:411)|".encode(), (host, m.port))
                u.close()
            for _ in range(100):
                if len(p.results_of(sid)) == 2:
                    break
                await asyncio.sleep(0.02)
            assert sorted(r.nick for r in p.results_of(sid)) == ["bob", "carl"]
        finally:
            await m.close()

    asyncio.run(asyncio.wait_for(go(), 30))
