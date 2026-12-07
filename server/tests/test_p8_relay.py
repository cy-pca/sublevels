"""The logging relay for client-to-client captures (tools/p8_relay.py): the hub points a
$ConnectToMe at it, the receiver connects to the relay, the relay connects on to the requester
over TLS on both sides, and the whole connection is logged with file data by length only."""

import asyncio
import os
import random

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
from p8_relay import Relay, install  # noqa: E402

from sublevels.dc import peer as P  # noqa: E402
from sublevels.dc import tls  # noqa: E402


def test_a_download_through_the_relay(tmp_path):
    async def go():
        cert = tls.ensure_cert(str(tmp_path / "tls"))
        relay = Relay(str(tmp_path / "p8"), *cert)
        await relay.start()
        w = World()
        install(w.hub, relay)
        x, cx = w.login("downloader", ip="127.0.0.1")
        y, cy = w.login("uploader", ip="127.0.0.1")
        cx.take(), cy.take()

        # the downloader listens (the accepting side) and fetches once the uploader is in
        cfg = P.Config(nick="downloader", cert=cert[0], key=cert[1])
        expected = P.Expected()
        got = asyncio.get_running_loop().create_future()

        async def matched(inb):
            peer = await P.handshake(inb.stream, cfg, side="accepting", want_download=True,
                                     peer_nick=inb.expect.nick)
            got.set_result(await peer.fetch("file", "TTH/" + root, zl1=False))
            await peer.close()

        lst = P.Listener(cfg, expected, matched, check_address=False)
        port = await lst.start("127.0.0.1", 0)
        data = random.Random(5).randbytes(200 * 1024)
        up = Uploader(nick="uploader", require_client_cert=True)
        root = up.add(data)
        expected.add("uploader", owner="me")
        try:
            # the downloader's request; the hub rewrites it to the relay's address
            w.send(x, f"$ConnectToMe uploader 127.0.0.1:{port}S|")
            ctm = cy.take()
            assert ctm == [f"$ConnectToMe uploader 127.0.0.1:{relay.port}S|"]
            await connect_to(up, relay.port, tls=True, cert=cert[0], key=cert[1])
            assert await asyncio.wait_for(got, 30) == data
            for _ in range(250):  # both sides have closed: the log is complete
                logs = list((tmp_path / "p8").glob("p8-relay-*.log"))
                if logs and "# ended:" in logs[0].read_text():
                    break
                await asyncio.sleep(0.02)
        finally:
            await lst.close()
            await relay.close()
        logs = list((tmp_path / "p8").glob("p8-relay-*.log"))
        assert len(logs) == 1 and relay.relayed == 1
        text = logs[0].read_text()
        assert "# C's TLS: TLSv1." in text and "# A's TLS: TLSv1." in text
        assert "C b'$MyNick uploader|'" in text and "A b'$MyNick downloader|'" in text
        assert "C b'$Supports MiniSlots XmlBZList ADCGet TTHL TTHF ZLIG |'" in text
        assert f"A b'$ADCGET file TTH/{root} 0 -1|'" in text
        assert f"C [data: {len(data)} bytes]" in text and "# ended:" in text
        assert data[:32].hex() not in text

    asyncio.run(asyncio.wait_for(go(), 60))


def test_the_hook_passes_nat_traversal_on():
    w = World()

    class R:
        def expect(self, *a):
            raise AssertionError("not for N or R")

    install(w.hub, R())
    x, cx = w.login("a", ip="10.0.0.1")
    y, cy = w.login("b", ip="10.0.0.2")
    cy.take()
    w.send(x, "$ConnectToMe b 10.0.0.1:3000NS|")
    assert cy.take() == ["$ConnectToMe b 10.0.0.1:3000NS|"]


def test_asking_for_a_client_certificate(tmp_path):
    """ask_cert: a client that presents its certificate fails verification there (logged as
    presented); one that presents none goes through (logged as none)."""
    async def go():
        cert = tls.ensure_cert(str(tmp_path / "tls"))
        other = tls.ensure_cert(str(tmp_path / "other"))  # a client's own, unverifiable
        relay = Relay(str(tmp_path / "p8"), *cert, ask_cert=True)
        await relay.start()
        try:
            for nick, with_cert in (("withcert", True), ("nocert", False)):
                relay.expect(nick, "127.0.0.1", 1, False)  # nothing listens: the end is moot
                up = Uploader(nick=nick)
                try:
                    await asyncio.wait_for(connect_to(
                        up, relay.port, tls=True, cert=other[0] if with_cert else None,
                        key=other[1] if with_cert else None), 10)
                except (OSError, asyncio.TimeoutError, EOFError):
                    pass
            for _ in range(100):
                text = "".join(f.read_text() for f in (tmp_path / "p8").glob("*.log"))
                if "presented a certificate" in text and "none presented" in text:
                    break
                await asyncio.sleep(0.05)
        finally:
            await relay.close()
        assert "# client certificate: presented a certificate when asked" in text
        assert "# client certificate: none presented when asked" in text

    asyncio.run(asyncio.wait_for(go(), 60))
