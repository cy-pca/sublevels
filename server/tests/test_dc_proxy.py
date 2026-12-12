"""The DC proxy (D20, P5 §6, sublevels.dc.proxy): how NMDC users see a signed-in account, the
signals routed to and from it, its searches, its caps and switch, and a download end to end, from
an NMDC user asked through the hub to connect in."""

import asyncio
import os
import random
import time

import pytest

from sublevels.dc import tth as T

try:
    T._load()
except T.RhashMissing as e:  # pragma: no cover
    if os.environ.get("SUBLEVELS_REQUIRE_RHASH"):
        raise
    pytest.skip(f"librhash: {e}", allow_module_level=True)

from dc_fake import Uploader, connect_to  # noqa: E402
from nmdc_fakes import World  # noqa: E402

from sublevels.dc import filelist as FL  # noqa: E402
from sublevels.dc import peer as P  # noqa: E402
from sublevels.dc import proxy as X  # noqa: E402
from sublevels.dc import search as S  # noqa: E402
from sublevels.dc import tls  # noqa: E402
from sublevels.dc.serve import serve_empty  # noqa: E402
from sublevels.nmdc import HubConfig  # noqa: E402

JOE = {"id": "txwtf:42", "name": "joe"}
TTH_A = "LWPNACQDBZRYXW3VHJVCJ64QBZNGHOHHHZWCLNQ"


@pytest.fixture(scope="module")
def cert(tmp_path_factory):
    return tls.ensure_cert(str(tmp_path_factory.mktemp("tls")))


def world(cert, **kw):
    """A hub with a proxy manager whose listener isn't bound (the routing tests)."""
    w = World(HubConfig(public_address="203.0.113.5:411", **kw))
    m = X.ProxyManager(w.hub, cert=cert[0], key=cert[1], clock=w.clock)
    m.listener, m.address, m.port = object(), "203.0.113.5:412", 412
    w.hub.dc = m
    return w, m


# -- how NMDC users see it -----------------------------------------------------------------------


def test_an_account_is_listed_active_and_a_guest_gets_nothing(cert):
    w, m = world(cert)
    a, ca = w.login("alice", ip="10.0.0.1")
    ca.take()
    p, why = m.open({"id": "guest:abc", "name": "visitor"})
    assert p is None and "signed-in" in why
    p, why = m.open(JOE)
    assert why == "" and p.nick == "joe"
    out = ca.take()  # (NoHello: the $MyINFO alone)
    info = [x for x in out if x.startswith("$MyINFO $ALL joe ")]
    assert info == ["$MyINFO $ALL joe [sublevels]<sublevels V:0,M:A,H:1/0/0,S:3>$ $Ariadne\x11$$0$|"]
    assert m.open(JOE)[0] is p  # the same proxy
    w.send(a, "$GetINFO joe alice|")
    # the switch off drops it; on again, a new call lists it again
    w.hub.set_setting("dc_proxy", False)
    assert "$Quit joe|" in ca.take()
    assert m.open(JOE) == (None, "this hub's DC proxy is off")
    w.hub.set_setting("dc_proxy", True)
    assert m.open(JOE)[0] is not None and any(x.startswith("$MyINFO $ALL joe ") for x in ca.take())
    w.hub.set_setting("dc_proxy_slots", 5)
    assert any("S:5>" in x for x in ca.take())
    assert w.hub.settings()["dc_proxy"]["proxies"] == 1


def test_an_nmdc_user_with_the_nick_wins(cert):
    w, m = world(cert)
    w.login("joe", ip="10.0.0.9")
    p, why = m.open(JOE)
    assert p is None and "online over NMDC" in why


def test_an_idle_proxy_is_dropped(cert):
    w, m = world(cert)
    _, ca = w.login("alice")
    m.open(JOE)
    ca.take()
    w.clock.advance(60)
    m.touch(JOE)
    w.clock.advance(60)
    m.sweep()
    assert ca.take() == []
    w.clock.advance(X.IDLE + 1)
    m.sweep()
    assert ca.take() == ["$Quit joe|"] and not m.proxies


# -- signals -------------------------------------------------------------------------------------


def test_signals_to_a_proxy(cert, monkeypatch):
    w, m = world(cert)
    p, _ = m.open(JOE)
    a, ca = w.login("alice", ip="198.51.100.7", flag="\x11")  # TLS
    b, cb = w.login("bob", ip="198.51.100.8", mode="P")  # no TLS
    ca.take(), cb.take()
    got = []
    monkeypatch.setattr(m, "ctm", lambda s, px, ip, port, secure: got.append(
        (s.nick, px.nick, ip, port, secure)))
    # $ConnectToMe to the proxy: the address the hub sees, never the one given
    w.send(a, "$ConnectToMe joe 6.6.6.6:3000S|")
    w.send(a, "$ConnectToMe joe 6.6.6.6:3001NS|")  # NAT traversal: ignored (P8 §2.6)
    assert got == [("alice", "joe", "198.51.100.7", 3000, True)]
    # $RevConnectToMe: the hub answers for the proxy, with S when the user has TLS
    a2, ca2 = w.login("carol", ip="198.51.100.9", mode="P", flag="\x11")
    ca2.take(), cb.take()
    w.send(a2, "$RevConnectToMe carol joe|")
    assert ca2.take() == ["$ConnectToMe carol 203.0.113.5:412S|"]
    assert m.expected.pending("carol").owner is p
    w.send(b, "$RevConnectToMe bob joe|")  # no TLS, and p2p_tls is require
    assert cb.take() == [] and m.expected.pending("bob") is None


def test_outbound_addresses():
    ok = X.outbound_ok
    assert ok("198.51.100.7") is False  # documentation range: not global
    assert ok("8.8.8.8") and ok("2001:4860:4860::8888")
    for bad in ("10.0.0.1", "127.0.0.1", "192.168.1.1", "169.254.169.254", "::1", "fe80::1",
                "224.0.0.1", "100.100.100.200", "not an ip"):
        assert not ok(bad), bad
    assert ok("127.0.0.1", allow_private=True) and not ok("169.254.169.254", allow_private=True)


def test_searches_and_their_results(cert):
    w, m = world(cert)
    p, _ = m.open(JOE)
    a, ca = w.login("alice", ip="10.0.0.1")
    b, cb = w.login("bob", ip="10.0.0.2", mode="P")
    ca.take(), cb.take()
    sid = p.search("pink  floyd|$", size=1 << 20)
    # active, from the proxy's own address (P5 §6.3), to passive users too
    assert ca.take() == ["$Search 203.0.113.5:412 T?F?1048576?1?pink$floyd|"]
    assert cb.take() == ["$Search 203.0.113.5:412 T?F?1048576?1?pink$floyd|"]
    w.send(a, f"$SR alice Music\\Pink Floyd\\01.flac\x05123 2/3\x05TTH:{TTH_A} (1.2.3.4:411)\x05joe|")
    w.send(a, "$SR alice Music\\Pink Floyd 2/3\x05TTH:" + "A" * 39 + " (1.2.3.4:411)\x05joe|")
    w.send(a, "$SR alice no-tth.txt\x051 2/3\x05SomeHub (1.2.3.4:411)\x05joe|")  # dropped
    w.send(a, f"$SR alice other.flac\x051 2/3\x05TTH:{TTH_A} (1.2.3.4:411)\x05joe|")  # unasked
    rs = p.results_since(0)
    assert [(r.path, r.size, r.tth, r.free, r.total) for r in rs] == [
        ("Music/Pink Floyd/01.flac", 123, TTH_A, 2, 3), ("Music/Pink Floyd", None, "", 2, 3)]
    assert p.results_since(sid) == []
    w.clock.advance(31)  # past the hub's window after the search
    w.send(a, f"$SR alice late.flac\x051 2/3\x05TTH:{TTH_A} (1.2.3.4:411)\x05joe|")
    assert len(p.results_since(0)) == 2
    w.clock.advance(10)
    p.search(tth=TTH_A)
    assert ca.take()[-1] == f"$Search 203.0.113.5:412 F?T?0?9?TTH:{TTH_A}|"
    with pytest.raises(ValueError):
        p.search("")
    w.clock.advance(10)
    p.search("a")
    with pytest.raises(ValueError, match="often"):
        p.search("b")


def test_results_by_udp(cert):
    """$SR to the proxy port (P5 §6.3): to each proxy whose recent search it answers, from an
    online user at its hub address, at most sr_per_target per responder and search."""
    w, m = world(cert)
    p, _ = m.open(JOE)
    q, _ = m.open({"id": "txwtf:7", "account": "7", "name": "olive"})
    w.login("bob", ip="10.0.0.2", mode="P")
    s1 = p.search("floyd")
    s2 = q.search("floyd")
    sr = f"$SR bob Music\\Floyd\\a.flac\x0510 0/1\x05TTH:{TTH_A} (203.0.113.5:411)|".encode()
    assert m.udp_sr(sr, ("10.0.0.2", 4000)) == 2  # both proxies searched for it
    assert [r.nick for r in p.results_of(s1)] == ["bob"] and len(q.results_of(s2)) == 1
    assert m.udp_sr(sr, ("10.0.0.9", 4000)) == 0  # not bob's address
    assert m.udp_sr(sr.replace(b"bob", b"nobody"), ("10.0.0.2", 4000)) == 0  # not online
    assert m.udp_sr(sr.replace(b"Floyd", b"Other"), ("10.0.0.2", 4000)) == 0  # unasked
    for _ in range(12):
        m.udp_sr(sr, ("10.0.0.2", 4000))
    assert len(p.results_of(s1)) == w.hub.limits.sr_per_target
    w.clock.advance(31)
    assert m.udp_sr(sr, ("10.0.0.2", 4000)) == 0  # past 30 s
    assert m.udp_sr(b"garbage|$SR x|", ("10.0.0.2", 4000)) == 0


def test_search_queries_and_results():
    assert S.terms_of("F?F?0?1?Pink$Floyd") == (["pink", "floyd"], "")
    assert S.terms_of(f"F?T?0?9?TTH:{TTH_A}") == ([], TTH_A)
    assert S.query("a b", type_="video") == "F?F?0?7?a$b"
    assert S.query("x", size=5, max_size=True) == "T?T?5?1?x"
    with pytest.raises(ValueError):
        S.query(tth="short")
    r = S.parse_sr(f"bob live (1)\\b.txt\x0510 0/5\x05TTH:{TTH_A} (1.2.3.4:411)")
    assert r.path == "live (1)/b.txt" and r.hub == "1.2.3.4:411" and not r.is_dir
    for bad in ("bob", "bob a\x05x 1/1\x05TTH:" + TTH_A + " (h)", "bob a 1/1 (h)",
                f"bob a\x051 x/1\x05TTH:{TTH_A} (h)"):
        assert S.parse_sr(bad) is None, bad


# -- the empty share (until F2) ------------------------------------------------------------------


def test_a_peer_downloading_from_a_proxy_gets_an_empty_list(cert):
    async def go():
        cfg = P.Config(nick="joe", cert=cert[0], key=cert[1], p2p_tls="require")

        async def handle(r, w):
            st = P.Stream(r, w)
            peer = await P.handshake(st, cfg, side="accepting", want_download=False,
                                     peer_nick="eve")
            await serve_empty(peer, "CIDCIDCID")

        # the accepting side reads $MyNick itself here (the Listener's part)
        async def accept(r, w):
            await r.readuntil(b"|")
            await handle(r, w)

        server = await asyncio.start_server(accept, "127.0.0.1", 0,
                                            ssl=tls.server_context(*cert))
        port = server.sockets[0].getsockname()[1]
        try:
            them = P.Config(nick="eve", cert=cert[0], key=cert[1])
            peer = await P.connect("127.0.0.1", port, True, them, want_download=True)
            lst = FL.parse(await peer.fetch("file", "files.xml.bz2"))
            assert lst.entries == 0 and lst.generator.startswith("sublevels ")
            with pytest.raises(P.NotAvailable):
                await peer.fetch("file", "TTH/" + TTH_A)
            assert b"<FileListing" in await peer.fetch("list", "/", zl1=True)
            await peer.close()
        finally:
            server.close()

    asyncio.run(asyncio.wait_for(go(), 60))


# -- end to end ----------------------------------------------------------------------------------


def test_a_download_through_the_proxy(cert, tmp_path):
    """An NMDC user with TLS is asked, through the hub, to connect to the proxy listener; it does
    (a stand-in client), and the file arrives checked by TTH, counted as proxy bytes."""

    async def go():
        cap = tmp_path / "capture"
        w = World(HubConfig(public_address="127.0.0.1:411", dc_proxy_listen="127.0.0.1:0",
                            dc_proxy_allow_private=True, capture_dir=str(cap)))
        m = X.ProxyManager(w.hub, cert=cert[0], key=cert[1], clock=time.monotonic)
        await m.start()
        w.hub.dc = m
        try:
            data = random.Random(3).randbytes(700 * 1024)
            up = Uploader(nick="src", block=64 * 1024, require_client_cert=True)
            root = up.add(data)
            s, conn = w.login("src", ip="127.0.0.1", mode="P", flag="\x11")
            conn.take()
            p, why = m.open(JOE)
            assert why == ""
            answered = []
            clients = []  # the loop holds tasks weakly: kept here, or a GC can destroy one

            async def client():  # src's client: answer each $ConnectToMe by connecting
                while True:
                    for msg in conn.take():
                        if msg.startswith("$ConnectToMe src "):
                            answered.append(msg)
                            assert msg == f"$ConnectToMe src 127.0.0.1:{m.port}S|"
                            clients.append(asyncio.get_running_loop().create_task(connect_to(
                                up, m.port, tls=True, cert=cert[0], key=cert[1])))
                    await asyncio.sleep(0.02)

            ct = asyncio.get_running_loop().create_task(client())
            out = await p.download(T.from_base32(root), len(data), str(tmp_path / "f"), ["src"])
            ct.cancel()
            assert out.complete and out.tree, out
            assert (tmp_path / "f").read_bytes() == data
            assert w.hub.counters.totals["bytes_relay.proxy"] == len(data)
            assert w.hub.counters.totals["proxy_transfers"] == 1
            assert answered and m.expected.pending("src") is None
            assert out.peers["src"]["tls"] and "TTHL" in out.peers["src"]["supports"]
            # the P8 capture (§9.1): every message both ways, file data as its length only
            text = "".join(f.read_text() for f in sorted(cap.glob("p8-*.log")))
            assert "# TLSv1." in text and "handshake done with src: this side downloads" in text
            assert "< b'$MyNick src|'" in text and "> b'$MyNick joe|'" in text
            assert "> b'$ADCGET tthl TTH/" in text and "[data: " in text
            assert data[:64].hex() not in text and "closed" in text
            # a source without TLS can't be used under p2p_tls require
            w.login("plain", ip="127.0.0.1")
            out = await p.download(T.from_base32(root), len(data), str(tmp_path / "g"), ["plain"])
            assert not out.complete and out.failed == {"plain": "connect"}
        finally:
            await m.close()

    asyncio.run(asyncio.wait_for(go(), 120))


def test_downloads_into_storage_need_txwtf_and_a_txwtf_account(cert):
    from sublevels.dc.storage import StorageError

    w, m = world(cert)
    p, _ = m.open({"id": "txwtf:42", "account": "42", "name": "joe"})
    assert p.user_id == 42
    with pytest.raises(StorageError, match="this hub has no storage"):
        asyncio.run(p.fetch(TTH_A, 1, "f", ["alice"]))
    m.store = object()
    q, _ = m.open({"id": "account:olive", "name": "olive"})
    assert q.user_id is None
    with pytest.raises(StorageError, match="only accounts with storage on this hub"):
        asyncio.run(q.fetch(TTH_A, 1, "f", ["alice"]))


def test_the_udp_endpoint_on_the_listener_port(cert):
    async def go():
        import socket as so
        w = World(HubConfig(public_address="127.0.0.1:411", dc_proxy_listen="127.0.0.1:0",
                            dc_proxy_allow_private=True))
        m = X.ProxyManager(w.hub, cert=cert[0], key=cert[1], clock=time.monotonic)
        await m.start()
        w.hub.dc = m
        try:
            w.login("bob", ip="127.0.0.1", mode="P")
            p, _ = m.open(JOE)
            sid = p.search("floyd")
            u = so.socket(so.AF_INET, so.SOCK_DGRAM)
            u.sendto(f"$SR bob Floyd\\a.flac\x0510 0/1\x05TTH:{TTH_A} (127.0.0.1:411)|".encode(),
                     ("127.0.0.1", m.port))  # the TCP listener's port number
            u.close()
            for _ in range(100):
                if p.results_of(sid):
                    break
                await asyncio.sleep(0.02)
            assert [r.path for r in p.results_of(sid)] == ["Floyd/a.flac"]
        finally:
            await m.close()

    asyncio.run(asyncio.wait_for(go(), 30))
