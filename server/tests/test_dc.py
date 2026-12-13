"""sublevels.dc, P8's downloader side (spec/nmdc/P8-client.md), against dc_fake.Uploader: the
wire, TLS both ways (a client certificate presented when asked), the handshake and its failures,
requests and refusals, the inbound listener, segmented downloads checked by TTH, and file lists."""

import asyncio
import bz2
import os
import random
import stat
import zlib

import pytest

from sublevels.dc import tth as T

try:
    T._load()
except T.RhashMissing as e:  # pragma: no cover
    if os.environ.get("SUBLEVELS_REQUIRE_RHASH"):
        raise
    pytest.skip(f"librhash: {e}", allow_module_level=True)

from dc_fake import Uploader, connect_to, serve  # noqa: E402

from sublevels.dc import download as D  # noqa: E402
from sublevels.dc import filelist as FL  # noqa: E402
from sublevels.dc import peer as P  # noqa: E402
from sublevels.dc import tls  # noqa: E402
from sublevels.dc import wire as W  # noqa: E402

KIB, MIB = 1024, 1 << 20


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


@pytest.fixture(scope="module")
def cert(tmp_path_factory):
    return tls.ensure_cert(str(tmp_path_factory.mktemp("tls")))


def config(cert, **kw):
    return P.Config(nick=kw.pop("nick", "proxied"), cert=cert[0], key=cert[1],
                    hub_ref="hub.example:411", **kw)


# -- the wire ------------------------------------------------------------------------------------


def test_adc_escaping():
    assert W.adc_escape("a b\\c") == "a\\ b\\\\c"
    for written in ("a\\ b", "a\\sb"):
        assert W.adc_unescape(written) == "a b"
    assert W.adc_unescape("x\\ny\\\\z") == "x\ny\\z"
    assert W.split_params("list /My\\ Dir/ 0 -1 RE1") == ["list", "/My\\ Dir/", "0", "-1", "RE1"]
    snd = W.parse_adcsnd("list /My\\sDir/ 0 42 ZL1")
    assert (snd.type, snd.ident, snd.start, snd.count, snd.zl1) == ("list", "/My Dir/", 0, 42, True)
    assert W.adcget("list", "/My Dir/", 0, -1, ("RE1",)) == b"$ADCGET list /My\\ Dir/ 0 -1 RE1|"
    for bad in ("file x 0", "file x a 1", "file x 0 -1"):
        with pytest.raises(W.ProtocolError):
            W.parse_adcsnd(bad)


def test_direction_table():
    o = W.direction_outcome
    assert o("Download", 5, "Upload", 9) == "download"
    assert o("Upload", 5, "Download", 9) == "upload"
    assert o("Upload", 5, "Upload", 9) is None
    assert o("Download", 9, "Download", 5) == "download"
    assert o("Download", 5, "Download", 9) == "upload"
    assert o("Download", 5, "Download", 5) is None
    assert all(1 <= W.direction_number() <= 32767 for _ in range(200))
    for bad in ("Download", "Download x", "Sideways 3", "Upload 1 2"):
        with pytest.raises(W.ProtocolError):
            W.parse_direction(bad)
    assert W.lock_of(b"EXTENDEDPROTOCOLABC Pk=DCPLUSPLUS0.868Ref=h:411") == b"EXTENDEDPROTOCOLABC"
    assert W.lock_of(b"abc def") == b"abc"
    # what the relay captures showed (#166): the DC++ family's Ref= with no separator, ncdc's comma
    assert W.lock_of(b"EXTENDEDPROTOCOLABC Pk=DCPLUSPLUS2.6.4Ref=hub.example:411") == \
        b"EXTENDEDPROTOCOLABC"
    assert W.lock_of(b"EXTENDEDPROTOCOLxyz Pk=ncdc-1.23.1,Ref=hub.example:411") == \
        b"EXTENDEDPROTOCOLxyz"


def _stream_of(data: bytes) -> W.Stream:
    r = asyncio.StreamReader()
    r.feed_data(data)
    r.feed_eof()

    class _W:
        def get_extra_info(self, _):
            return None

    return W.Stream(r, _W())


def test_zl1_inflates_to_exactly_the_count():
    async def go():
        payload = os.urandom(100 * KIB) + bytes(300 * KIB)
        got = bytearray()
        await _stream_of(zlib.compress(payload)).zdata(len(payload), got.extend)
        assert bytes(got) == payload
        for data, count, why in [(zlib.compress(payload), len(payload) - 1, "past"),
                                 (zlib.compress(payload), len(payload) + 1, "inflates to"),
                                 (zlib.compress(payload) + b"$x|", len(payload), "after the end"),
                                 (b"not zlib at all", 10, "ZL1 data")]:
            with pytest.raises(W.ProtocolError, match=why):
                await _stream_of(data).zdata(count, lambda d: None)
        # a bomb is inflated a piece at a time, and stopped at the count
        bomb = zlib.compress(bytes(64 * MIB), 9)
        with pytest.raises(W.ProtocolError, match="past"):
            await _stream_of(bomb).zdata(MIB, lambda d: None)

    run(go())


def test_messages_and_limits():
    async def go():
        s = _stream_of(b"$MyNick x|$Lock y Pk=z|")
        assert await s.message(1) == (b"MyNick", b"x")
        assert await s.message(1) == (b"Lock", b"y Pk=z")
        with pytest.raises(W.ProtocolError, match="closed"):
            await s.message(1)
        for raw, why in [(b"|", "not a command"), (b"hello|", "not a command"),
                         (b"$" + b"x" * (17 * KIB) + b"|", "over")]:
            with pytest.raises(W.ProtocolError, match=why):
                await _stream_of(raw).message(1)
        s = _stream_of(b"")
        for _ in range(W.MALFORMED_PER_MINUTE):
            s.malformed("x")
        with pytest.raises(W.ProtocolError, match="malformed"):
            s.malformed("x")

    run(go())


# -- TLS -----------------------------------------------------------------------------------------


def test_the_certificate_is_made_once(tmp_path):
    c, k = tls.ensure_cert(str(tmp_path))
    assert stat.S_IMODE(os.stat(k).st_mode) == 0o600
    before = open(c).read()
    assert tls.ensure_cert(str(tmp_path)) == (c, k) and open(c).read() == before
    ctx = tls.client_context(c, k)
    assert ctx.minimum_version.name == "TLSv1_2" and not ctx.check_hostname


# -- the connecting side -------------------------------------------------------------------------


def test_handshake_over_tls_with_a_client_certificate(cert):
    async def go():
        up = Uploader(require_client_cert=True)
        data = os.urandom(5000)
        root = up.add(data)
        server, port = await serve(up, cert=cert[0], key=cert[1])
        async with server:
            peer = await P.connect("127.0.0.1", port, True, config(cert), want_download=True,
                                   is_online=lambda n: n == "uploader")
            assert peer.role == "download" and peer.nick == "uploader" and peer.tls
            assert peer.keyprint.startswith("SHA256/") and peer.key_ok
            assert {"ADCGet", "TTHF", "TTHL", "ZLIG"} <= peer.supports
            got = await peer.fetch("file", "TTH/" + root)
            assert got == data
            assert up.their_supports == "MiniSlots XmlBZList ADCGet TTHL TTHF ZLIG"
            await peer.close()

    run(go())


def test_clients_pk_and_supports_forms(cert):
    """ncdc's Pk= (a comma before Ref=), and $Supports with a trailing space and doubled spaces
    (EiskaltDC++, AirDC++): neither matters to the handshake."""
    async def go():
        up = Uploader(pk="ncdc-1.23.1,Ref=127.0.0.1:411",
                      supports="MiniSlots  XmlBZList ADCGet TTHL TTHF ZLIG ")
        r = up.add(b"z" * 10)
        server, port = await serve(up, cert=cert[0], key=cert[1])
        async with server:
            peer = await P.connect("127.0.0.1", port, True, config(cert), want_download=True)
            assert peer.supports == frozenset(
                {"MiniSlots", "XmlBZList", "ADCGet", "TTHL", "TTHF", "ZLIG"})
            assert peer.key_ok and await peer.fetch("file", "TTH/" + r) == b"z" * 10
            await peer.close()

    run(go())


def test_handshake_failures(cert):
    async def attempt(up, **kw):
        server, port = await serve(up, cert=cert[0], key=cert[1])
        async with server:
            return await P.connect("127.0.0.1", port, True, config(cert), want_download=True, **kw)

    async def go():
        with pytest.raises(P.TooOld):
            await attempt(Uploader(supports="MiniSlots XmlBZList ADCGet TTHL "))
        with pytest.raises(P.PeerError, match="nobody downloads"):
            await _both_upload(cert)
        with pytest.raises(P.PeerError, match="isn't online"):
            await attempt(Uploader(), is_online=lambda n: False)
        with pytest.raises(P.PeerError, match="own nick"):
            await attempt(Uploader(nick="proxied"))
        peer = await attempt(Uploader(bad_key=True))  # a wrong $Key is logged and counted
        assert not peer.key_ok and peer.stream.stats.counts["bad_key"] == 1
        await peer.close()
        # p2p_tls require: a plain request is refused before connecting; no downgrade
        with pytest.raises(P.PeerError, match="require"):
            await P.connect("127.0.0.1", 1, False, config(cert), want_download=True)
        with pytest.raises(P.PeerError, match="connecting"):
            await P.connect("127.0.0.1", 1, True, config(cert), want_download=True, timeout=5)

    run(go())


async def _both_upload(cert):
    up = Uploader()
    server, port = await serve(up, cert=cert[0], key=cert[1])
    async with server:
        return await P.connect("127.0.0.1", port, True, config(cert), want_download=False)


def test_the_tie_break(cert):
    async def go():
        for ours, want in ((200, "download"), (50, "upload")):
            up = Uploader(direction="Download", number=100)
            server, port = await serve(up, cert=cert[0], key=cert[1])
            async with server:
                peer = await P.connect("127.0.0.1", port, True, config(cert), want_download=True,
                                       number=ours)
                assert peer.role == want
                await peer.close()

    run(go())


def test_refusals(cert):
    async def go():
        for pos, want in (("", None), ("3", 3)):
            up = Uploader(maxed_out=pos)
            r = up.add(b"x" * 100)
            server, port = await serve(up, cert=cert[0], key=cert[1])
            async with server:
                peer = await P.connect("127.0.0.1", port, True, config(cert), want_download=True)
                with pytest.raises(P.MaxedOut) as e:
                    await peer.fetch("file", "TTH/" + r)
                assert e.value.position == want and peer.stream.closed
        up = Uploader()
        r = up.add(b"y" * 100)
        server, port = await serve(up, cert=cert[0], key=cert[1])
        async with server:
            peer = await P.connect("127.0.0.1", port, True, config(cert), want_download=True)
            with pytest.raises(P.NotAvailable):  # this item only: the connection goes on
                await peer.fetch("file", "TTH/" + "A" * 39)
            assert await peer.fetch("file", "TTH/" + r) == b"y" * 100
            up.error = "Something else"
            with pytest.raises(P.Refused):
                await peer.fetch("file", "TTH/" + r)
            assert peer.stream.closed
        assert P.not_available("FILE NOT AVAILABLE") and P.not_available("x no more exists")

    run(go())


def test_zl1_answers_and_mismatched_ones(cert):
    async def go():
        up = Uploader(filelist=b"<FileListing/>" * 1000)
        server, port = await serve(up, cert=cert[0], key=cert[1])
        async with server:
            peer = await P.connect("127.0.0.1", port, True, config(cert), want_download=True)
            assert await peer.fetch("list", "/", zl1=True) == up.filelist
            assert up.requests[-1] == "list / 0 -1 ZL1"
            up.compress = False  # the uploader may ignore ZL1
            assert await peer.fetch("list", "/", zl1=True) == up.filelist
            up.compress, up.trailing = True, b"junk"
            with pytest.raises(P.PeerError, match="after the end"):
                await peer.fetch("list", "/", zl1=True)

    run(go())


# -- the accepting side --------------------------------------------------------------------------


def test_the_listener(cert):
    async def go():
        expected = P.Expected()
        matched = []

        async def on_match(inb):
            peer = await P.handshake(inb.stream, config(cert), side="accepting",
                                     want_download=True, peer_nick=inb.expect.nick)
            matched.append((inb.tls, peer.nick, await peer.fetch("file", "files.xml.bz2")))
            await peer.close()

        lst = P.Listener(config(cert), expected, on_match)
        port = await lst.start("127.0.0.1", 0)
        try:
            # TLS, told by its first byte, with the connecting side's certificate
            up = Uploader(nick="eve", filelist=b"<FileListing/>")
            assert expected.add("eve", owner="proxy-1", address="127.0.0.1")
            assert not expected.add("eve", owner="proxy-2")  # one pending request per nick
            await connect_to(up, port, tls=True, cert=cert[0], key=cert[1])
            await _until(lambda: matched)
            assert matched[0] == (True, "eve", bz2.compress(b"<FileListing/>"))
            assert expected.pending("eve") is None  # used up
            # nobody expected: closed, nothing sent
            r, w = await asyncio.open_connection("127.0.0.1", port)
            w.write(b"$MyNick mallory|$Lock EXTENDEDPROTOCOLABC Pk=x|")
            assert await _silent_close(r)
            # plain under p2p_tls require
            expected.add("carol", owner="proxy-1")
            r, w = await asyncio.open_connection("127.0.0.1", port)
            w.write(b"$MyNick carol|$Lock EXTENDEDPROTOCOLABC Pk=x|")
            assert await r.read() == b"$Error Secure connection required!|"
            # not P8 at all
            r, w = await asyncio.open_connection("127.0.0.1", port)
            w.write(b"GET / HTTP/1.0\r\n\r\n")
            assert await _silent_close(r)
            # another address than the hub has for that nick
            expected.add("dave", owner="proxy-1", address="192.0.2.1")
            r, w = await asyncio.open_connection("127.0.0.1", port)
            w.write(b"$MyNick dave|")
            assert await _silent_close(r)
            assert lst.stats.counts["inbound_address_mismatch"] == 1
            assert lst.stats.counts["inbound_refused:unexpected"] == 1
        finally:
            await lst.close()

    run(go())


def test_expected_connections_last_60_s():
    now = [0.0]
    e = P.Expected(clock=lambda: now[0])
    e.add("a", owner=1)
    now[0] = 59
    e.add("a", owner=1)  # restarts its time
    now[0] = 100
    assert e.pending("a") is not None
    now[0] = 120
    assert e.pending("a") is None and e.add("a", owner=2)


async def _silent_close(r) -> bool:
    """Closed with nothing sent: EOF, or a reset (unread input makes the close a RST)."""
    try:
        return await r.read() == b""
    except ConnectionResetError:
        return True


async def _until(cond, timeout=10.0):
    for _ in range(int(timeout / 0.02)):
        if cond():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("timed out")


# -- downloads -----------------------------------------------------------------------------------


class Src:
    def __init__(self, nick, port, cert):
        self.nick, self.port, self.cert = nick, port, cert

    async def open(self):
        return await P.connect("127.0.0.1", self.port, True, config(self.cert),
                               want_download=True)


async def _sources(cert, ups):
    servers, srcs = [], []
    for up in ups:
        server, port = await serve(up, cert=cert[0], key=cert[1])
        servers.append(server)
        srcs.append(Src(up.nick, port, cert))
    return servers, srcs


def test_a_segmented_download_drops_a_bad_source(cert, tmp_path):
    async def go():
        data = random.Random(1).randbytes(5 * MIB + 12345)
        ups = [Uploader(nick=f"u{i}", block=128 * KIB) for i in range(3)]
        for up in ups:
            root = up.add(data)
        ups[0].corrupt = {7}  # u0 gives the tree, then a bad first block
        servers, srcs = await _sources(cert, ups)
        try:
            out = await D.download(T.from_base32(root), len(data), str(tmp_path / "f"), srcs)
        finally:
            for s in servers:
                s.close()
        assert out.complete and out.tree and out.bytes == len(data)
        assert (tmp_path / "f").read_bytes() == data
        assert ups[0].requests[0] == f"tthl TTH/{root} 0 -1"
        first = [r for r in ups[0].requests if r.startswith("file")][0]
        assert first == f"file TTH/{root} 0 {MIB}"  # 1 MiB first, in whole blocks
        for up in ups:
            for r in up.requests:
                _, _, start, count = r.split(" ")[:4]
                if r.startswith("file"):
                    assert int(start) % (128 * KIB) == 0
                    assert int(count) % (128 * KIB) == 0 or int(start) + int(count) == len(data)
        assert out.failed == {"u0": "bad_data"}  # dropped for this file; the others finished it
        assert len([r for r in ups[0].requests if r.startswith("file")]) == 1

    run(go())


def test_a_download_takes_up_what_the_last_attempt_left(cert, tmp_path):
    # FU2b: the partial file and its tree are kept between attempts; the next one hashes what is
    # on disk and fetches only the rest, with no tree asked for again
    async def go():
        data = random.Random(2).randbytes(5 * MIB + 777)
        path = str(tmp_path / "f.part")
        bad = Uploader(nick="u0", block=128 * KIB)
        root = bad.add(data)
        bad.corrupt = {3 * MIB + 5}  # the attempt is cut at 3 MiB: what came before is kept
        servers, srcs = await _sources(cert, [bad])
        live = D.Live()
        out = await D.download(T.from_base32(root), len(data), path, srcs, live=live)
        servers[0].close()
        assert not out.complete and out.failed == {"u0": "bad_data"}
        assert live.done == 3 * MIB and live.active == set()
        assert os.path.exists(path + ".tthl")
        good = Uploader(nick="u1", block=128 * KIB)
        good.add(data)
        servers, srcs = await _sources(cert, [good])
        live = D.Live()
        out = await D.download(T.from_base32(root), len(data), path, srcs, live=live)
        servers[0].close()
        assert out.complete and out.bytes == len(data) - 3 * MIB
        assert live.resumed == 3 * MIB and live.done == len(data)
        assert open(path, "rb").read() == data
        assert not any(r.startswith("tthl") for r in good.requests)  # the kept tree
        assert all(int(r.split(" ")[2]) >= 3 * MIB for r in good.requests)
        # whole on disk already: nobody is asked
        live = D.Live()
        out = await D.download(T.from_base32(root), len(data), path, [], live=live)
        assert out.complete and out.bytes == 0 and live.resumed == len(data)
        # a local file of another size is started again; a tree of another file isn't taken
        with open(path, "wb") as f:
            f.write(b"x" * 1000)
        other = Uploader(nick="u2", block=128 * KIB)
        other.add(data)
        servers, srcs = await _sources(cert, [other])
        out = await D.download(T.from_base32(root), len(data), path, srcs)
        assert out.complete and out.bytes == len(data) and open(path, "rb").read() == data
        assert other.requests[0].startswith("tthl")
        with open(path + ".tthl", "wb") as f:  # another file's tree: asked for again
            f.write(os.urandom(T.DIGEST * 41))
        asked = len(other.requests)
        out = await D.download(T.from_base32(root), len(data), path, srcs)
        servers[0].close()
        assert out.complete and out.bytes == 0  # then all found on disk
        assert [r.split(" ")[0] for r in other.requests[asked:]] == ["tthl"]

    run(go())


def test_whole_file_downloads(cert, tmp_path):
    async def go():
        small = os.urandom(10 * KIB)  # 64 KiB or less: no tree asked for
        up = Uploader()
        r = up.add(small)
        servers, srcs = await _sources(cert, [up])
        out = await D.download(T.from_base32(r), len(small), str(tmp_path / "s"), srcs)
        servers[0].close()
        assert out.complete and not out.tree and (tmp_path / "s").read_bytes() == small
        assert up.requests == [f"file TTH/{r} 0 {len(small)}"]

        big = os.urandom(300 * KIB)  # a tree is asked for; nobody has one: whole, from one
        ups = [Uploader(nick="a", tthl=False), Uploader(nick="b", supports="ADCGet TTHF ")]
        for u in ups:
            r = u.add(big)
        servers, srcs = await _sources(cert, ups)
        out = await D.download(T.from_base32(r), len(big), str(tmp_path / "b"), srcs)
        assert out.complete and not out.tree and (tmp_path / "b").read_bytes() == big
        assert [q for q in ups[0].requests if q.startswith("file")] == [f"file TTH/{r} 0 {len(big)}"]

        # a whole file that doesn't match its TTH is thrown away, and the next source tried
        ups[0].corrupt = {5}
        out = await D.download(T.from_base32(r), len(big), str(tmp_path / "c"), srcs)
        assert out.complete and out.failed == {"a": "bad_data"}
        assert (tmp_path / "c").read_bytes() == big
        ups[1].corrupt = {5}
        out = await D.download(T.from_base32(r), len(big), str(tmp_path / "d"), srcs)
        assert not out.complete and out.failed == {"a": "bad_data", "b": "bad_data"}
        for s in servers:
            s.close()

    run(go())


def test_a_bad_tree_and_refusals_are_reported(cert, tmp_path):
    async def go():
        data = os.urandom(200 * KIB)
        root = T.tth(data)
        liar = Uploader(nick="liar")
        liar.files[T.base32(root)] = os.urandom(200 * KIB)  # its tree won't combine to the root
        busy = Uploader(nick="busy", maxed_out="2")
        busy.files[T.base32(root)] = data
        good = Uploader(nick="good")
        good.files[T.base32(root)] = data
        servers, srcs = await _sources(cert, [liar, busy, good])
        out = await D.download(root, len(data), str(tmp_path / "f"), srcs)
        for s in servers:
            s.close()
        assert out.complete and (tmp_path / "f").read_bytes() == data
        assert out.failed == {"liar": "bad_tree", "busy": "maxedout"}
        b = D.Backoff()
        assert [b.fail() for _ in range(6)] == [60, 120, 240, 480, 600, 600]
        b.ok()
        assert b.fail() == 60

    run(go())


# -- file lists ----------------------------------------------------------------------------------

LIST = """﻿<?xml version="1.0" encoding="utf-8" standalone="yes"?>
<FileListing Version="1" CID="X" Base="/" Generator="Test 1.0" BaseDate="1">
\t<Directory Name="Music" Date="5">
\t\t<Directory Name="Album">
\t\t\t<File Name="01 Intro.flac" Size="23170049" TTH="{tth}" TS="1"/>
\t\t\t<File Name="01 INTRO.flac" Size="1" TTH="{tth}"/>
\t\t\t<File Name="no-tth.mp3" Size="5"/>
\t\t\t<File Name="short.mp3" Size="5" TTH="ABC"/>
\t\t\t<Thing><File Name="inside-unknown" Size="1" TTH="{tth}"/></Thing>
\t\t</Directory>
\t\t<Directory Name="Later" Incomplete="1"/>
\t</Directory>
</FileListing>
"""


def test_reading_a_file_list():
    tth = "A" * 39
    xml = LIST.format(tth=tth).encode()
    lst = FL.parse(bz2.compress(xml))
    assert lst.generator == "Test 1.0" and lst.base == "/"
    assert list(p for p, _ in lst.files()) == ["Music/Album/01 Intro.flac"]
    music = lst.root.dirs[0]
    assert [d.name for d in music.dirs] == ["Album", "Later"] and music.dirs[1].incomplete
    assert lst.entries == 4
    # multistream bzip2, in pieces
    blob = bz2.compress(xml[:100]) + bz2.compress(xml[100:])
    assert FL.parse([blob[i:i + 50] for i in range(0, len(blob), 50)]).entries == 4
    assert FL.parse(xml, compressed=False).entries == 4
    for bad, why in [(xml.replace(b'"Album"', b'".."'), "'..'"),
                     (b"<!DOCTYPE x [<!ENTITY a 'b'>]><FileListing/>", "DTD"),
                     (b"<FileListing><Directory", "not XML")]:
        with pytest.raises(FL.ListError, match=why):
            FL.parse(bad, compressed=False)
    with pytest.raises(FL.ListError, match="bytes of XML"):
        FL.parse(bz2.compress(xml), max_xml=100)
    with pytest.raises(FL.ListError, match="entries"):
        FL.parse(bz2.compress(xml), max_entries=2)
    with pytest.raises(FL.ListError, match="bzip2"):
        FL.parse(b"not bzip2")
    with pytest.raises(FL.ListError, match="ends early"):
        FL.parse(bz2.compress(xml)[:-10])


class _MemPeer:
    """An in-memory source for the #202 review's case: sends PAYLOAD, optionally stopping at a
    block until GATE is set."""

    tls, keyprint, key_ok, supports = False, "", True, {"TTHL"}

    class config:
        zl1_files = False

    def __init__(self, leaves, payload, block, gate=None, at=0, reached=None):
        self.leaves, self.payload, self.block = leaves, payload, block
        self.gate, self.at, self.reached = gate, at, reached

    def has(self, x):
        return x == "TTHL"

    async def fetch(self, kind, ident, max_bytes=0):
        return b"".join(self.leaves)

    async def get(self, kind, ident, start, length, sink, zl1=False):
        off = start
        while off < start + length:
            if self.gate is not None and off == self.at * self.block:
                self.reached.set()
                await self.gate.wait()
            n = min(16 * KIB, start + length - off)
            await sink(self.payload[off:off + n])
            off += n
            await asyncio.sleep(0)

    async def close(self):
        pass


class _MemSrc:
    def __init__(self, nick, peer):
        self.nick, self.peer = nick, peer

    async def open(self):
        return self.peer


def test_a_paused_attempt_leaves_no_writer_behind(tmp_path):
    # #202 review, B1: a cancelled (paused) segmented attempt's source workers are cancelled with
    # it, so a stale one can't write into the resumed attempt's file (or whatever file reuses its
    # descriptor) after that attempt verified its blocks
    async def go():
        block = 64 * KIB
        data = random.Random(7).randbytes(8 * block)
        leaves = []
        for j in range(8):
            t = T.Tree(block)
            t.update(data[j * block:(j + 1) * block])
            leaves.append(t.done())
        root = T.combine(leaves)
        path = str(tmp_path / "42-X.part")
        reached, g1, g2 = asyncio.Event(), asyncio.Event(), asyncio.Event()
        evil = _MemPeer(leaves, bytes(len(data)), block, g1, 0, reached)  # zeros, then stalls
        a1 = asyncio.ensure_future(D.download(root, len(data), path, [_MemSrc("evil", evil)]))
        await asyncio.wait_for(reached.wait(), 10)
        before = {t for t in asyncio.all_tasks() if t is not asyncio.current_task()}
        a1.cancel()  # what Queue.pause() does to the attempt under way
        with pytest.raises(asyncio.CancelledError):
            await a1
        assert [t for t in before if t is not a1 and not t.done()] == []  # no worker left
        reached2 = asyncio.Event()
        honest = _MemPeer(leaves, data, block, g2, 7, reached2)
        a2 = asyncio.ensure_future(D.download(root, len(data), path, [_MemSrc("honest", honest)]))
        await asyncio.wait_for(reached2.wait(), 10)  # blocks 0-6 verified
        g1.set()  # the paused attempt's source would send now: nobody is there to take it
        for _ in range(200):
            await asyncio.sleep(0)
        g2.set()
        out = await a2
        assert out.complete and open(path, "rb").read() == data
        # and a closed file refuses a stray write outright
        f = D._File(str(tmp_path / "g"), 10)
        f.close()
        with pytest.raises(D.FileClosed):
            f.write(0, b"x")

    run(go())
