"""The media relay (media.py; libcvc's ARIADNE_SHELL_SH18b §8.1-8.2): tickets, the per-account
limits, what the bytes say, the size caps, where it may connect (private addresses, a rebinding
name, redirects into private space), Range, and the guest's refusal.

The integration tests run the relay's routes (the hub's FastAPI app) against a small HTTP server
on loopback. The relay itself refuses loopback, so a test's names resolve to public addresses
(``Resolver``), and the connection to a checked public address is made to the local server instead
(``Connector``): the relay's own check, and the address it connects to, are what is tested. Nothing
leaves the machine."""

import asyncio
import ipaddress
import re
import socket

import pytest

httpx = pytest.importorskip("httpx")
httpcore = pytest.importorskip("httpcore")

from sublevels.api import create_app  # noqa: E402
from sublevels.media import (  # noqa: E402
    MediaRelay, MediaSettings, Refused, Tickets, BadTicket, address_refused, check_networks,
    check_ports, check_types, check_url, for_service, sniff)
from sublevels.service import Service  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 8  # 2056 bytes
JPEG = b"\xff\xd8\xff\xe0" + b"\0" * 1000
GIF = b"GIF89a" + b"\0" * 100
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\0" * 100
MP4 = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2" + bytes(range(256)) * 16  # 4120 bytes
WEBM = b"\x1a\x45\xdf\xa3\x89\x42\x86\x81\x01\x42\x82\x84webm" + b"\0" * 100
HTML = b"<!doctype html><title>not a picture</title>" + b" " * 600

PUBLIC = {"pics.example": ["93.184.215.14"], "cdn.example": ["151.101.1.140"],
          "other.example": ["151.101.65.140"]}
JOE = {"id": "txwtf:1", "account": "1", "name": "joe", "roles": []}
ANA = {"id": "txwtf:2", "account": "2", "name": "ana", "roles": []}
AUTH = {"Authorization": "Bearer tok-joe"}


def run(c):
    return asyncio.run(c)


async def until(cond, timeout=5.0):
    for _ in range(int(timeout / 0.01)):
        if cond():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("timed out waiting")


# -- what a reply is -------------------------------------------------------------------------------

def test_the_types_are_told_from_the_bytes():
    assert [sniff(b) for b in (PNG, JPEG, GIF, WEBP, MP4, WEBM)] == \
        ["png", "jpeg", "gif", "webp", "mp4", "webm"]
    # Not passed: a page, an SVG (it can hold script), a truncated header, nothing.
    for b in (HTML, b"<svg xmlns='http://www.w3.org/2000/svg'/>", b"\x89PNG", b"", b"RIFF"):
        assert sniff(b) is None
    # ISO media that is a picture (AVIF, HEIF) or QuickTime is not MP4, and Matroska not WebM.
    assert sniff(b"\x00\x00\x00\x1cftypavif\x00\x00\x00\x00avifmif1miaf" + b"\0" * 8) is None
    assert sniff(b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic" + b"\0" * 8) is None
    assert sniff(b"\x00\x00\x00\x14ftypqt  \x00\x00\x02\x00qt  " + b"\0" * 8) is None
    assert sniff(b"\x1a\x45\xdf\xa3\x8d\x42\x86\x81\x01\x42\x82\x88matroska") is None
    # An MP4 brand among the compatible ones is enough; a WebM DocType after other elements too.
    assert sniff(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\0" * 8) == "mp4"
    assert sniff(b"\x00\x00\x00\x14ftypXYZW\x00\x00\x00\x00avc1" + b"\0" * 8) == "mp4"
    assert sniff(b"\x1a\x45\xdf\xa3\x8c\x42\xf7\x81\x01\x42\x86\x81\x01\x42\x82\x84webm") == "webm"


# -- where it may go -------------------------------------------------------------------------------

def test_a_link_is_http_or_https_on_80_or_443_with_no_credential():
    s = MediaSettings()
    t = check_url("https://Pics.Example/a/b.png?x=1#frag", s)
    assert (t.scheme, t.host, t.port, t.target) == ("https", "pics.example", 443, "/a/b.png?x=1")
    assert check_url("http://pics.example", s).target == "/"
    assert check_url("http://bücher.example/ä b".replace(" ", "%20"), s).host == \
        "xn--bcher-kva.example"
    assert check_url("http://pics.example/ä", s).target == "/%C3%A4"
    assert check_url("http://[2606:4700::1111]/x", s).host == "2606:4700::1111"
    for url, status, why in (
            ("ftp://pics.example/x", 400, "only http and https"),
            ("file:///etc/passwd", 400, "only http and https"),
            ("http://user:pw@pics.example/", 400, "credential"),
            ("http://pics.example@10.0.0.1/", 400, "credential"),
            ("http://pics.example:8080/", 403, "port 80 or 443 only"),
            ("https://pics.example:22/", 403, "port"),
            ("http://pics.example/a b", 400, "space"),
            ("http:///nohost", 400, "no host"),
            ("http://pics.example/" + "a" * 2100, 400, "longer"),
            ("", 400, "no link")):
        with pytest.raises(Refused, match=why) as e:
            check_url(url, s)
        assert e.value.status == status, url
    with pytest.raises(Refused):
        check_url(None, s)
    # The operator's ports.
    assert check_url("http://pics.example:8080/", MediaSettings(ports=(8080,))).port == 8080


@pytest.mark.parametrize("address", [
    "127.0.0.1", "127.8.9.10", "::1", "10.0.0.5", "172.16.3.4", "192.168.1.1", "169.254.169.254",
    "100.64.0.1", "0.0.0.0", "224.0.0.251", "255.255.255.255", "192.0.2.1", "198.18.0.1",
    "fc00::1", "fd12:3456::1", "fe80::1", "fe80::1%eth0", "ff02::1", "::", "::ffff:127.0.0.1",
    "::ffff:93.184.215.14", "64:ff9b::a00:1", "2002:7f00:1::", "2001:0:4136:e378::1",
    "2001:db8::1"])
def test_private_loopback_link_local_and_embedded_addresses_are_refused(address):
    assert address_refused(address) is not None


def test_global_addresses_pass_unless_the_hubs_own_or_denied():
    for a in ("93.184.215.14", "151.101.1.140", "2606:4700::1111", "1.1.1.1"):
        assert address_refused(a) is None
    own = {ipaddress.ip_address("38.57.161.74")}
    assert address_refused("38.57.161.74", own) == "the hub's own address"
    assert address_refused("151.101.1.140", deny=["151.101.0.0/16"]) == \
        "an address the operator refuses"
    assert address_refused("nonsense") is not None


def test_the_settings_are_checked():
    assert check_types("PNG, mp4,png") == ("png", "mp4")
    assert check_ports("443") == (443,) and check_ports([80, "443"]) == (80, 443)
    assert check_networks("203.0.114.7, 2001:4860::/32") == ("203.0.114.7/32", "2001:4860::/32")
    for f, v in ((check_types, "svg"), (check_ports, "0"), (check_ports, "http"),
                 (check_networks, "10.0.0.0/33")):
        with pytest.raises(ValueError):
            f(v)


# -- tickets ---------------------------------------------------------------------------------------

def test_a_ticket_is_one_url_for_one_account_until_it_expires():
    t = Tickets(b"k" * 32)
    ticket = t.issue("txwtf:1", "https://pics.example/a.png", 1600)
    assert t.open(ticket, 1000) == ("txwtf:1", "https://pics.example/a.png", 1600)
    with pytest.raises(BadTicket, match="expired"):
        t.open(ticket, 1600)
    body, mac = ticket.split(".")
    forged = Tickets(b"k" * 32).issue("txwtf:2", "https://pics.example/a.png", 1600).split(".")[0]
    for bad in (f"{forged}.{mac}", f"{body}x.{mac}", f"{body}.{mac[:-2]}AA", body, "", "a.b.c"):
        with pytest.raises(BadTicket):
            t.open(bad, 1000)
    with pytest.raises(BadTicket, match="restart"):  # another process's key
        Tickets(b"j" * 32).open(ticket, 1000)
    assert "/" not in ticket and "?" not in ticket  # one path segment


# -- the integration rig ---------------------------------------------------------------------------

class Resolver:
    """The relay's name lookups: a table, each value a list of addresses or a function giving
    one; every call recorded."""

    def __init__(self, table):
        self.table = dict(table)
        self.calls = []

    async def __call__(self, host, port):
        self.calls.append(host)
        try:
            ipaddress.ip_address(host)
            return [host]
        except ValueError:
            pass
        got = self.table.get(host)
        if got is None:
            raise socket.gaierror(socket.EAI_NONAME, "no such name")
        return list(got() if callable(got) else got)


class Connector(httpcore.AnyIOBackend):
    """Where the relay's connections go: a checked public address and port, recorded, is the
    local test server; any other address is refused (nothing reaches the network)."""

    def __init__(self):
        self.ports = {}
        self.calls = []

    async def connect_tcp(self, host, port, timeout=None, local_address=None,
                          socket_options=None):
        self.calls.append((host, port))
        local = self.ports.get((host, port))
        if local is None:
            raise httpcore.ConnectError(f"test: nothing at {host}:{port}")
        return await super().connect_tcp("127.0.0.1", local, timeout=timeout)


class Upstream:
    """Other sites: an HTTP/1.1 server on loopback, routed by Host and path. A handler takes the
    request's headers and returns (status, headers, body), body bytes or an async iterator of
    chunks (sent chunked)."""

    def __init__(self, ssl=None):
        self.routes = {}
        self.seen = []  # (host, path, headers)
        self.ssl = ssl
        self.open = 0

    async def start(self):
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0, ssl=self.ssl)
        self.port = self.server.sockets[0].getsockname()[1]

    async def close(self):
        self.server.close()

    def route(self, host, path, handler):
        self.routes[(host, path)] = handler

    async def _serve(self, reader, writer):
        self.open += 1
        try:
            while True:
                line = await reader.readline()
                if not line:
                    return
                _, target, _ = line.decode("latin-1").split(" ", 2)
                headers = {}
                while True:
                    h = await reader.readline()
                    if h in (b"\r\n", b"\n", b""):
                        break
                    k, _, v = h.decode("latin-1").partition(":")
                    headers[k.strip().lower()] = v.strip()
                host = headers.get("host", "").split(":")[0]
                path = target.split("?")[0]
                self.seen.append((host, path, headers))
                handler = self.routes.get((host, path))
                status, hdrs, body = await handler(headers) if handler else (404, [], b"none")
                head = f"HTTP/1.1 {status} X\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs)
                if isinstance(body, bytes):
                    if not any(k.lower() == "content-length" for k, _ in hdrs):
                        head += f"Content-Length: {len(body)}\r\n"
                    writer.write((head + "\r\n").encode("latin-1") + body)
                    await writer.drain()
                else:
                    writer.write((head + "Transfer-Encoding: chunked\r\n\r\n").encode("latin-1"))
                    await writer.drain()
                    async for chunk in body:
                        writer.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                        await writer.drain()
                    writer.write(b"0\r\n\r\n")
                    await writer.drain()
        except (ConnectionError, OSError, asyncio.CancelledError):
            pass
        finally:
            self.open -= 1
            writer.close()


def static(body, ctype="application/octet-stream", extra=()):
    """A file, with Range, an ETag and Last-Modified, and headers the relay must not pass."""
    async def handler(req):
        hdrs = [("Content-Type", ctype), ("ETag", '"v1"'),
                ("Last-Modified", "Wed, 09 Dec 2026 10:00:00 GMT"), ("Set-Cookie", "track=1"),
                ("Access-Control-Allow-Origin", "*"), ("X-Upstream", "private"), *extra]
        rng = req.get("range")
        if rng:
            a, b = re.fullmatch(r"bytes=(\d*)-(\d*)", rng).groups()
            if a == "":
                start, end = max(0, len(body) - int(b)), len(body) - 1
            else:
                start, end = int(a), min(int(b), len(body) - 1) if b else len(body) - 1
            if start >= len(body):
                return 416, hdrs + [("Content-Range", f"bytes */{len(body)}")], b""
            return 206, hdrs + [("Content-Range", f"bytes {start}-{end}/{len(body)}")], \
                body[start:end + 1]
        return 200, hdrs, body
    return handler


def redirect(location, status=302):
    async def handler(req):
        return status, [("Location", location)], b""
    return handler


def chunked(*chunks, gate=None):
    """A reply of unknown length, sent in ``chunks``; with ``gate`` (an Event), the headers go at
    once and the body only once it is set."""
    async def handler(req):
        async def body():
            if gate is not None:
                await gate.wait()
            for c in chunks:
                yield c
        return 200, [("Content-Type", "image/png")], body()
    return handler


class Sessions:
    """TX.WTF as the relay asks it."""

    def __init__(self):
        self.valid = {"tok-joe": JOE, "tok-ana": ANA}
        self.asked = 0

    async def __call__(self, token):
        self.asked += 1
        p = self.valid.get(token)
        return dict(p) if p else None


class Rig:
    """The relay on the hub's app, an httpx client for the page, other sites on loopback."""

    def __init__(self, **settings):
        self.settings = MediaSettings(**settings)
        self.now = [1_000_000.0]

    async def __aenter__(self):
        self.up = Upstream()
        await self.up.start()
        self.resolver = Resolver(PUBLIC)
        self.connector = Connector()
        for ips in PUBLIC.values():
            for ip in ips:
                self.connector.ports[(ip, 80)] = self.up.port
        self.sessions = Sessions()
        self.relay = MediaRelay(lambda: self.settings, self.sessions, resolve=self.resolver,
                                connector=self.connector, clock=lambda: self.now[0])
        self.service = Service()
        self.service.media = self.relay
        self.app = create_app(self.service)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                        base_url="http://hub.test")
        return self

    async def __aexit__(self, *exc):
        await self.client.aclose()
        await self.relay.aclose()
        await self.up.close()

    def set(self, **kw):
        self.settings = MediaSettings(**{**self.settings.__dict__, **kw})

    async def ticket(self, url, token="tok-joe"):
        return await self.client.post("/media/ticket", json={"url": url},
                                      headers={"Authorization": f"Bearer {token}"})

    async def src(self, url, token="tok-joe"):
        r = await self.ticket(url, token)
        assert r.status_code == 200, r.text
        return r.json()["src"]

    def active(self, account="txwtf:1"):
        a = self.relay.accounts.get(account)
        return a.active if a else 0


# -- tickets and the guest -------------------------------------------------------------------------

def test_a_signed_in_user_gets_a_ticket_and_the_picture_from_the_hubs_origin():
    async def go():
        async with Rig() as rig:
            rig.up.route("pics.example", "/cat.png", static(PNG, "text/html"))
            r = await rig.ticket("http://pics.example/cat.png")
            assert r.status_code == 200
            body = r.json()
            assert body["src"].startswith("/media/fetch/")
            assert body["expires"] == int(rig.now[0]) + 600
            r = await rig.client.get(body["src"], headers={"Cookie": "session=page",
                                                           "Authorization": "Bearer tok-joe"})
            assert r.status_code == 200 and r.content == PNG
            h = r.headers
            assert h["content-type"] == "image/png"  # the bytes', not upstream's text/html
            assert h["x-content-type-options"] == "nosniff"
            assert h["content-security-policy"] == "sandbox; default-src 'none'"
            assert h["cache-control"] == "private, max-age=3600"
            assert h["etag"] == '"v1"' and h["last-modified"].startswith("Wed, 09 Dec 2026")
            assert h["content-length"] == str(len(PNG))
            for k in ("set-cookie", "access-control-allow-origin", "x-upstream"):
                assert k not in h
            # What upstream saw: the relay's own User-Agent, no cookie, no credential.
            _, _, sent = rig.up.seen[-1]
            assert sent["user-agent"].startswith("sublevels-media-relay/")
            assert sent["accept-encoding"] == "identity"
            assert "cookie" not in sent and "authorization" not in sent
            assert rig.active() == 0 and rig.relay.counts["bytes"] == len(PNG)
    run(go())


def test_a_guest_gets_401_and_its_body_is_not_read():
    async def go():
        async with Rig() as rig:
            r = await rig.client.post("/media/ticket", json={"url": "http://pics.example/x"})
            assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
            assert "sign in" in r.json()["detail"].lower()
            r = await rig.client.post("/media/ticket", json={"url": "http://pics.example/x"},
                                      headers={"Authorization": "Basic Zm9vOmJhcg=="})
            assert r.status_code == 401
            assert rig.sessions.asked == 0
            r = await rig.ticket("http://pics.example/x", token="tok-nobody")
            assert r.status_code == 401 and "sign in again" in r.json()["detail"]
    run(go())


def test_refused_tokens_are_limited_per_address():
    async def go():
        async with Rig() as rig:
            for _ in range(10):
                assert (await rig.ticket("http://pics.example/x", "tok-bad")).status_code == 401
            asked = rig.sessions.asked
            r = await rig.ticket("http://pics.example/x", "tok-bad")
            assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
            r = await rig.ticket("http://pics.example/x", "tok-joe")
            assert r.status_code == 429  # the address, whatever the token
            assert rig.sessions.asked == asked  # TX.WTF isn't asked meanwhile
    run(go())


def test_a_ticket_request_must_be_a_small_json_body():
    async def go():
        async with Rig() as rig:
            r = await rig.client.post("/media/ticket", content=b"not json", headers=AUTH)
            assert r.status_code == 400
            r = await rig.client.post("/media/ticket", json=["http://pics.example/x"],
                                      headers=AUTH)
            assert r.status_code == 400
            r = await rig.client.post("/media/ticket", json={"url": "x" * 9000}, headers=AUTH)
            assert r.status_code == 413
            r = await rig.client.post("/media/ticket", json={"url": 5}, headers=AUTH)
            assert r.status_code == 400
    run(go())


def test_a_ticket_expires_after_ten_minutes_and_a_forged_one_is_gone():
    async def go():
        async with Rig() as rig:
            rig.up.route("pics.example", "/cat.png", static(PNG))
            src = await rig.src("http://pics.example/cat.png")
            rig.now[0] += 599
            assert (await rig.client.get(src)).status_code == 200
            rig.now[0] += 1
            r = await rig.client.get(src)
            assert r.status_code == 410 and "expired" in r.json()["detail"]
            assert r.headers["x-content-type-options"] == "nosniff"
            ticket = src.rsplit("/", 1)[1]
            body, mac = ticket.split(".")
            assert (await rig.client.get(f"/media/fetch/{body[:-1]}A.{mac}")).status_code == 410
            # Another process (a restart) didn't sign it.
            rig.relay.tickets = Tickets()
            assert (await rig.client.get(src)).status_code == 410
            # The operator's ticket life.
            rig.set(ticket_seconds=30)
            assert (await rig.ticket("http://pics.example/cat.png")).json()["expires"] == \
                int(rig.now[0]) + 30
    run(go())


def test_the_relay_off_or_no_tx_wtf_is_404():
    async def go():
        async with Rig() as rig:
            rig.up.route("pics.example", "/cat.png", static(PNG))
            src = await rig.src("http://pics.example/cat.png")
            rig.set(on=False)
            assert (await rig.ticket("http://pics.example/cat.png")).status_code == 404
            assert (await rig.client.get(src)).status_code == 404
            rig.set(on=True)

            async def no_txwtf(token):
                raise LookupError("this hub has no website to sign in with")
            rig.relay.check_session = no_txwtf
            r = await rig.ticket("http://pics.example/cat.png")
            assert r.status_code == 404 and "no website" in r.json()["detail"]
        c = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(Service())),
                              base_url="http://hub.test")
        assert (await c.post("/media/ticket", json={"url": "x"}, headers=AUTH)).status_code == 404
        await c.aclose()
    run(go())


# -- the per-account limits ------------------------------------------------------------------------

def test_ten_tickets_a_minute_per_account():
    async def go():
        async with Rig() as rig:
            for i in range(9):
                assert (await rig.ticket(f"http://pics.example/{i}.png")).status_code == 200
            # A refused link counts too: probing the relay costs tickets.
            assert (await rig.ticket("http://10.0.0.1/x")).status_code == 403
            r = await rig.ticket("http://pics.example/late.png")
            assert r.status_code == 429 and 1 <= int(r.headers["retry-after"]) <= 60
            assert (await rig.ticket("http://pics.example/x", "tok-ana")).status_code == 200
            rig.now[0] += 61
            assert (await rig.ticket("http://pics.example/late.png")).status_code == 200
            rig.set(tickets_per_minute=1)
            assert (await rig.ticket("http://pics.example/a.png")).status_code == 429
    run(go())


def test_two_fetches_at_once_per_account():
    async def go():
        async with Rig() as rig:
            gate = asyncio.Event()
            rig.up.route("pics.example", "/slow.png", chunked(PNG, gate=gate))
            srcs = [await rig.src("http://pics.example/slow.png") for _ in range(3)]
            first = [asyncio.create_task(rig.client.get(s)) for s in srcs[:2]]
            await until(lambda: rig.active() == 2)
            r = await rig.client.get(srcs[2])
            assert r.status_code == 429 and r.headers["retry-after"] == "1"
            other = await rig.src("http://pics.example/slow.png", "tok-ana")
            ana = asyncio.create_task(rig.client.get(other))  # another account's own two
            await until(lambda: rig.active("txwtf:2") == 1)
            gate.set()
            for t in first + [ana]:
                r = await t
                assert r.status_code == 200 and r.content == PNG
            assert rig.active() == 0 and rig.active("txwtf:2") == 0
            assert (await rig.client.get(srcs[2])).status_code == 200
    run(go())


def test_a_gibibyte_an_hour_per_account():
    async def go():
        async with Rig(bytes_per_hour=len(PNG)) as rig:
            rig.up.route("pics.example", "/cat.png", static(PNG))
            src = await rig.src("http://pics.example/cat.png")
            assert (await rig.client.get(src)).content == PNG  # exactly the hour's bytes
            r = await rig.client.get(src)
            assert r.status_code == 429 and 3500 <= int(r.headers["retry-after"]) <= 3600
            rig.now[0] += 3601
            src = await rig.src("http://pics.example/cat.png")
            assert (await rig.client.get(src)).status_code == 200
            assert rig.active() == 0
    run(go())


def test_a_site_that_drops_its_connection_part_way_ends_the_transfer_with_an_error():
    pytest.importorskip("uvicorn")

    async def go():
        async with Rig() as rig:
            async def dropped(req):
                async def body():
                    yield PNG
                    yield b"\0" * 1000
                    raise ConnectionResetError("the site went")
                return 200, [("Content-Type", "image/png")], body()
            rig.up.route("pics.example", "/dropped.png", dropped)
            async with served(rig.app) as page:
                src = (await page.post("/media/ticket", json={
                    "url": "http://pics.example/dropped.png"}, headers=AUTH)).json()["src"]
                with pytest.raises(httpx.HTTPError):
                    await page.get(src)
                await until(lambda: rig.relay.counts["cut"] == 1 and rig.active() == 0)
    run(go())


def test_over_the_hours_bytes_part_way_the_transfer_is_cut_off():
    pytest.importorskip("uvicorn")

    async def go():
        async with Rig(bytes_per_hour=len(PNG) + 100) as rig:
            rig.up.route("pics.example", "/cat.png", static(PNG))
            async with served(rig.app) as page:
                srcs = [(await page.post("/media/ticket", json={
                    "url": "http://pics.example/cat.png"}, headers=AUTH)).json()["src"]
                    for _ in range(2)]
                assert (await page.get(srcs[0])).content == PNG
                with pytest.raises(httpx.HTTPError):
                    await page.get(srcs[1])
                await until(lambda: rig.relay.counts["cut"] == 1 and rig.active() == 0)
    run(go())


# -- what it passes, and how much ------------------------------------------------------------------

def test_only_pictures_and_videos_by_their_bytes():
    async def go():
        async with Rig() as rig:
            for path, body, ctype in (("/page.png", HTML, "image/png"),
                                      ("/x.svg", b"<svg onload='alert(1)'/>" * 30,
                                       "image/svg+xml"),
                                      ("/a.webm", WEBM, "video/webm"),
                                      ("/a.mp4", MP4, "application/octet-stream"),
                                      ("/a.gif", GIF, "image/gif"),
                                      ("/a.webp", WEBP, "image/webp"),
                                      ("/a.jpg", JPEG, "image/jpeg")):
                rig.up.route("pics.example", path, static(body, ctype))
            for path, want in (("/page.png", 415), ("/x.svg", 415), ("/a.webm", "video/webm"),
                               ("/a.mp4", "video/mp4"), ("/a.gif", "image/gif"),
                               ("/a.webp", "image/webp"), ("/a.jpg", "image/jpeg")):
                r = await rig.client.get(await rig.src(f"http://pics.example{path}"))
                if want == 415:
                    assert r.status_code == 415, path
                else:
                    assert r.status_code == 200 and r.headers["content-type"] == want, path
            rig.set(types=("png",))
            r = await rig.client.get(await rig.src("http://pics.example/a.jpg"))
            assert r.status_code == 415 and "PNG" in r.json()["detail"]
            assert rig.active() == 0
    run(go())


def test_a_picture_stops_at_16_mib_and_a_video_at_256_mib():
    async def go():
        async with Rig(image_max=3000, video_max=2000) as rig:
            rig.up.route("pics.example", "/cat.png", static(PNG))  # 2056
            rig.up.route("pics.example", "/clip.mp4", static(MP4))  # 4120
            rig.up.route("pics.example", "/big.png", static(PNG + b"\0" * 2000))
            assert (await rig.client.get(await rig.src("http://pics.example/cat.png"))) \
                .status_code == 200
            r = await rig.client.get(await rig.src("http://pics.example/clip.mp4"))
            assert r.status_code == 413 and "a video" in r.json()["detail"]
            r = await rig.client.get(await rig.src("http://pics.example/big.png"))
            assert r.status_code == 413 and "a picture" in r.json()["detail"]
            # A range of a file over the cap is refused too: the file is what is capped.
            r = await rig.client.get(await rig.src("http://pics.example/clip.mp4"),
                                     headers={"Range": "bytes=0-99"})
            assert r.status_code == 413
            assert rig.active() == 0
            assert MediaSettings().image_max == 16 << 20 and MediaSettings().video_max == 256 << 20
    run(go())


class served:
    """The hub's app under uvicorn on loopback, as Apache reaches it, and a page's client to it:
    a transfer that ends part way is an error there, as in a browser."""

    def __init__(self, app):
        self.app = app

    async def __aenter__(self):
        import uvicorn

        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=0,
                                                    log_level="critical", lifespan="off"))
        self.task = asyncio.create_task(self.server.serve())
        await until(lambda: self.server.started)
        port = self.server.servers[0].sockets[0].getsockname()[1]
        self.page = httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}")
        return self.page

    async def __aexit__(self, *exc):
        await self.page.aclose()
        self.server.should_exit = True
        await self.task


def test_a_reply_of_unknown_length_over_the_cap_is_cut_off_with_an_error():
    pytest.importorskip("uvicorn")

    async def go():
        async with Rig(image_max=1500) as rig:
            rig.up.route("pics.example", "/endless.png", chunked(PNG[:600], b"\0" * 600,
                                                                 b"\0" * 600, b"\0" * 600))
            async with served(rig.app) as page:
                r = await page.post("/media/ticket", json={
                    "url": "http://pics.example/endless.png"}, headers=AUTH)
                with pytest.raises(httpx.HTTPError):  # the transfer ends with an error
                    await page.get(r.json()["src"])
                await until(lambda: rig.relay.counts["cut"] == 1 and rig.active() == 0)
    run(go())


def test_the_page_going_stops_the_fetch_and_frees_its_slot():
    pytest.importorskip("uvicorn")

    async def go():
        async with Rig() as rig:
            sent = [0]

            async def endless(req):  # a video that never ends
                async def body():
                    yield MP4
                    while True:
                        sent[0] += 65536
                        yield b"\0" * 65536
                return 200, [("Content-Type", "video/mp4")], body()
            rig.up.route("pics.example", "/live.mp4", endless)
            async with served(rig.app) as page:
                src = (await page.post("/media/ticket", json={
                    "url": "http://pics.example/live.mp4"}, headers=AUTH)).json()["src"]
                async with page.stream("GET", src) as r:
                    assert r.status_code == 200 and r.headers["content-type"] == "video/mp4"
                    async for _ in r.aiter_raw():
                        break  # the page reads a little, then goes
                    assert rig.active() == 1
                await until(lambda: rig.active() == 0)  # its slot is free again
                await until(lambda: rig.up.open == 0)  # and the site's connection is closed
                stopped = sent[0]
                await asyncio.sleep(0.2)
                assert sent[0] == stopped < 64 << 20  # nothing more is read from the site
    run(go())


def test_a_site_that_stalls_gives_the_slot_back_when_its_read_times_out():
    async def go():
        async with Rig() as rig:
            rig.relay.read_s = 0.3
            gate = asyncio.Event()  # never set: the site sends its headers, then nothing
            rig.up.route("pics.example", "/stuck.png", chunked(PNG, gate=gate))
            src = await rig.src("http://pics.example/stuck.png")
            r = await rig.client.get(src)
            assert r.status_code == 504 and rig.active() == 0
    run(go())


# -- where it connects -----------------------------------------------------------------------------

def test_private_loopback_and_link_local_links_are_refused_at_the_ticket():
    async def go():
        async with Rig(tickets_per_minute=100) as rig:
            rig.resolver.table.update({"intranet.example": ["10.1.2.3"],
                                       "mixed.example": ["93.184.215.14", "192.168.0.7"],
                                       "localhost": ["127.0.0.1", "::1"],
                                       "v6local.example": ["fd00::7"]})
            for url in ("http://127.0.0.1/x", "http://10.0.0.5/", "http://[::1]/",
                        "http://169.254.169.254/latest/meta-data/", "http://[::ffff:127.0.0.1]/",
                        "http://localhost/", "http://intranet.example/a.png",
                        "http://mixed.example/a.png", "http://v6local.example/",
                        "http://100.64.1.1/", "http://[fe80::1]/"):
                r = await rig.ticket(url)
                assert r.status_code == 403, url
            assert rig.connector.calls == []  # none was connected to
            r = await rig.ticket("http://nowhere.example/a.png")
            assert r.status_code == 502 and "resolve" in r.json()["detail"]
            # The operator's networks, and the hub's own addresses.
            rig.set(deny=("93.184.0.0/16",))
            assert (await rig.ticket("http://pics.example/a.png")).status_code == 403
            rig.set(deny=())
            rig.relay.own_names = lambda: ["pics.example"]
            rig.relay._own = (-1e18, frozenset())
            r = await rig.ticket("http://pics.example/a.png")
            assert r.status_code == 403 and "own" in r.json()["detail"]
    run(go())


def test_a_rebinding_name_gains_nothing():
    async def go():
        async with Rig() as rig:
            rig.up.route("rebind.example", "/a.png", static(PNG))
            answers = iter([["93.184.215.14"], ["127.0.0.1"], ["93.184.215.14"]])
            rig.resolver.table["rebind.example"] = lambda: next(answers)
            src = await rig.src("http://rebind.example/a.png")  # public when the ticket is made
            r = await rig.client.get(src)  # loopback when it is fetched: refused, not connected
            assert r.status_code == 403 and "loopback" in r.json()["detail"]
            assert rig.connector.calls == []
            # Public again: one lookup for the connection, and the connection goes to the very
            # address that lookup gave and the relay checked.
            before = rig.resolver.calls.count("rebind.example")
            r = await rig.client.get(src)
            assert r.status_code == 200 and r.content == PNG
            assert rig.resolver.calls.count("rebind.example") == before + 1
            assert rig.connector.calls == [("93.184.215.14", 80)]
            assert rig.relay.connected[-1] == ("rebind.example", "93.184.215.14", 80)
            assert rig.active() == 0
    run(go())


def test_redirects_are_followed_three_times_each_checked():
    async def go():
        async with Rig() as rig:
            rig.resolver.table["intranet.example"] = ["10.1.2.3"]
            rig.up.route("pics.example", "/cat.png", static(PNG))
            rig.up.route("pics.example", "/r1", redirect("/r2", 301))
            rig.up.route("pics.example", "/r2", redirect("http://cdn.example/r3", 307))
            rig.up.route("cdn.example", "/r3", redirect("http://pics.example/cat.png", 308))
            rig.up.route("pics.example", "/r0", redirect("/r1"))
            rig.up.route("pics.example", "/to-private", redirect("http://10.0.0.1/x.png"))
            rig.up.route("pics.example", "/to-intranet", redirect("http://intranet.example/x"))
            rig.up.route("pics.example", "/to-metadata",
                         redirect("http://169.254.169.254/latest/meta-data/"))
            rig.up.route("pics.example", "/to-port", redirect("http://other.example:22/"))
            rig.up.route("pics.example", "/to-file", redirect("file:///etc/passwd"))
            rig.up.route("pics.example", "/nowhere", redirect(""))
            r = await rig.client.get(await rig.src("http://pics.example/r1"))  # three
            assert r.status_code == 200 and r.content == PNG
            r = await rig.client.get(await rig.src("http://pics.example/r0"))  # four
            assert r.status_code == 502 and "more than 3 redirects" in r.json()["detail"]
            for path, status in (("/to-private", 403), ("/to-intranet", 403),
                                 ("/to-metadata", 403), ("/to-port", 403), ("/to-file", 400),
                                 ("/nowhere", 502)):
                r = await rig.client.get(await rig.src(f"http://pics.example{path}"))
                assert r.status_code == status, path
            hosts = {a for a, _ in rig.connector.calls}
            assert hosts <= {"93.184.215.14", "151.101.1.140"}  # never a private address
            rig.set(redirects=0)
            assert (await rig.client.get(await rig.src("http://pics.example/r2"))) \
                .status_code == 502
            assert rig.active() == 0
    run(go())


def test_the_hubs_own_fetch_is_checked_as_a_tickets_and_whole_to_its_cap():
    """MediaRelay.fetch_whole, as the hub copies its logo (txwtf_site): no account or ticket, the
    relay on or off; the link, its addresses and its redirects checked as a ticket's are; what
    the first bytes say; the whole reply, at most the cap."""
    from sublevels.media import MediaError

    async def go():
        async with Rig(on=False) as rig:  # the page's relay off: the hub's own fetch still goes
            rig.up.route("pics.example", "/logo.png", static(PNG, "text/html"))  # 2056 bytes
            rig.up.route("pics.example", "/r", redirect("http://cdn.example/logo.png"))
            rig.up.route("cdn.example", "/logo.png", static(PNG))
            rig.up.route("pics.example", "/page", static(HTML, "image/png"))
            rig.up.route("pics.example", "/endless.png", chunked(PNG[:600], b"\0" * 600,
                                                                 b"\0" * 600))
            rig.up.route("pics.example", "/gone.png", lambda req: _answer(404))
            rig.up.route("pics.example", "/to-private", redirect("http://10.0.0.1/x.png"))
            # the type is the bytes', not the server's Content-Type
            assert await rig.relay.fetch_whole("http://pics.example/logo.png", 4096) == \
                ("png", PNG)
            assert await rig.relay.fetch_whole("http://pics.example/r", 4096) == ("png", PNG)
            for url, cap, status in (("http://pics.example/logo.png", 2000, 413),  # its length
                                     ("http://pics.example/endless.png", 1500, 413),  # chunked
                                     ("http://pics.example/page", 4096, 415),
                                     ("http://pics.example/gone.png", 4096, 502)):
                with pytest.raises(MediaError) as e:
                    await rig.relay.fetch_whole(url, cap)
                assert e.value.status == status, url
            assert (await rig.relay.fetch_whole("http://pics.example/endless.png", 1800))[0] == \
                "png"
            # a caller's kinds: none of these
            with pytest.raises(MediaError) as e:
                await rig.relay.fetch_whole("http://pics.example/logo.png", 4096, lambda b: None)
            assert e.value.status == 415
            for url in ("http://127.0.0.1/x.png", "http://pics.example/to-private",
                        "http://pics.example:8080/logo.png", "file:///etc/passwd"):
                with pytest.raises(Refused):
                    await rig.relay.fetch_whole(url, 4096)
            assert {a for a, _ in rig.connector.calls} <= {"93.184.215.14", "151.101.1.140"}
            assert not rig.relay.accounts and rig.relay.counts["fetches"] == 0  # no account's
            assert all("authorization" not in h and "cookie" not in h for _, _, h in rig.up.seen)
    run(go())


async def _answer(status, body=b""):
    return status, [], body


def test_a_site_that_fails_is_502_and_a_slow_one_504():
    async def go():
        async with Rig() as rig:
            rig.up.route("pics.example", "/gone.png", static(b"", extra=()))

            async def missing(req):
                return 404, [], b"no"
            rig.up.route("pics.example", "/missing.png", missing)
            r = await rig.client.get(await rig.src("http://pics.example/missing.png"))
            assert r.status_code == 502 and "404" in r.json()["detail"]
            del rig.connector.ports[("151.101.65.140", 80)]
            r = await rig.client.get(await rig.src("http://other.example/x.png"))
            assert r.status_code == 502
            assert rig.active() == 0
    run(go())


# -- Range -----------------------------------------------------------------------------------------

def test_range_passes_through_so_a_video_can_seek():
    async def go():
        async with Rig() as rig:
            rig.up.route("pics.example", "/clip.mp4", static(MP4, "video/quicktime"))
            src = await rig.src("http://pics.example/clip.mp4")
            r = await rig.client.get(src, headers={"Range": "bytes=0-"})
            assert r.status_code == 206 and r.content == MP4
            assert r.headers["content-range"] == f"bytes 0-{len(MP4) - 1}/{len(MP4)}"
            assert r.headers["content-type"] == "video/mp4"
            # A seek on a fresh ticket: the type comes from the file's first bytes (one probe).
            rig.now[0] += 1  # (the same account, link and second make the same ticket)
            src = await rig.src("http://pics.example/clip.mp4")
            n = len(rig.up.seen)
            r = await rig.client.get(src, headers={"Range": "bytes=1000-1999"})
            assert r.status_code == 206 and r.content == MP4[1000:2000]
            assert r.headers["content-range"] == f"bytes 1000-1999/{len(MP4)}"
            assert r.headers["content-length"] == "1000"
            assert r.headers["content-type"] == "video/mp4"
            ranges = [h.get("range") for _, _, h in rig.up.seen[n:]]
            assert sorted(ranges) == ["bytes=0-511", "bytes=1000-1999"]
            # The next seek on that ticket needs no probe.
            n = len(rig.up.seen)
            r = await rig.client.get(src, headers={"Range": "bytes=-120",
                                                   "If-Range": '"v1"'})
            assert r.status_code == 206 and r.content == MP4[-120:]
            assert [h.get("range") for _, _, h in rig.up.seen[n:]] == ["bytes=-120"]
            assert rig.up.seen[-1][2].get("if-range") == '"v1"'
            # Past the end: 416 as upstream said it.
            r = await rig.client.get(src, headers={"Range": f"bytes={len(MP4) + 10}-"})
            assert r.status_code == 416 and r.headers["content-range"] == f"bytes */{len(MP4)}"
            # More than one range, or nonsense, isn't passed: the whole file.
            n = len(rig.up.seen)
            r = await rig.client.get(src, headers={"Range": "bytes=0-1,5-6"})
            assert r.status_code == 200 and r.content == MP4
            assert "range" not in rig.up.seen[n][2]
            # A seek into something that isn't a video is refused as a whole one is.
            rig.up.route("pics.example", "/page.mp4", static(HTML * 3, "video/mp4"))
            r = await rig.client.get(await rig.src("http://pics.example/page.mp4"),
                                     headers={"Range": "bytes=700-"})
            assert r.status_code == 415
            assert rig.active() == 0
    run(go())


# -- TLS -------------------------------------------------------------------------------------------

def _certificate(tmp_path, name):
    """A self-signed certificate for ``name``: (cert file, key file)."""
    import datetime

    x509 = pytest.importorskip("cryptography.x509")
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    c, k = tmp_path / f"{name}.pem", tmp_path / f"{name}.key"
    c.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    k.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                    serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption()))
    return str(c), str(k)


def test_https_connects_to_the_checked_address_and_verifies_the_name(tmp_path):
    import ssl

    cert, key = _certificate(tmp_path, "secure.example")
    wrong_cert, wrong_key = _certificate(tmp_path, "impostor.example")

    async def go():
        async with Rig() as rig:
            servers = {}
            for name, (c, k) in {"secure.example": (cert, key),
                                 "wrong.example": (wrong_cert, wrong_key)}.items():
                ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
                ctx.load_cert_chain(c, k)
                up = Upstream(ssl=ctx)
                await up.start()
                up.route(name, "/cat.png", static(PNG))
                servers[name] = up
            rig.resolver.table.update({"secure.example": ["93.184.215.20"],
                                       "wrong.example": ["93.184.215.21"]})
            rig.connector.ports[("93.184.215.20", 443)] = servers["secure.example"].port
            rig.connector.ports[("93.184.215.21", 443)] = servers["wrong.example"].port
            trust = ssl.create_default_context(cafile=cert)
            trust.load_verify_locations(cafile=wrong_cert)
            rig.relay.ssl_context = trust
            r = await rig.client.get(await rig.src("https://secure.example/cat.png"))
            assert r.status_code == 200 and r.content == PNG
            assert ("93.184.215.20", 443) in rig.connector.calls
            # A certificate for another name is refused, though it is trusted.
            r = await rig.client.get(await rig.src("https://wrong.example/cat.png"))
            assert r.status_code == 502
            for up in servers.values():
                await up.close()
    run(go())


# -- the hub's settings and wiring -----------------------------------------------------------------

def test_the_limits_are_hub_settings_an_admin_changes():
    from fastapi.testclient import TestClient

    from nmdc_fakes import World
    from sublevels.nmdc import HubConfig

    w = World(HubConfig())
    s = w.hub.settings()["media_relay"]
    assert s == {"on": True, "ticket_seconds": 600, "tickets_per_minute": 10, "concurrent": 2,
                 "bytes_per_hour": 1 << 30, "image_max": 16 << 20, "video_max": 256 << 20,
                 "types": ["png", "jpeg", "gif", "webp", "mp4", "webm"], "ports": [80, 443],
                 "redirects": 3, "deny": []}
    service = Service()
    service.hub = w.hub
    service.admin_token = "t0ken"
    c = TestClient(create_app(service))
    auth = {"Authorization": "Bearer t0ken"}
    for key, value, want in (("media_relay", "off", False),
                             ("media_relay_tickets", "20", 20),
                             ("media_relay_concurrent", 3, 3),
                             ("media_relay_hourly_bytes", str(2 << 30), 2 << 30),
                             ("media_relay_image_max", "1048576", 1 << 20),
                             ("media_relay_video_max", "1048576", 1 << 20),
                             ("media_relay_ticket_seconds", "300", 300),
                             ("media_relay_redirects", "0", 0),
                             ("media_relay_types", "png,webm", ("png", "webm")),
                             ("media_relay_ports", "443", (443,)),
                             ("media_relay_deny", "198.51.0.0/16", ("198.51.0.0/16",))):
        r = c.put("/admin/settings", json={"key": key, "value": value, "by": "joe"}, headers=auth)
        assert r.status_code == 200, (key, r.text)
        assert getattr(w.hub.config, key) == want
    assert c.get("/admin/settings", headers=auth).json()["media_relay"]["ports"] == [443]
    for key, value in (("media_relay_concurrent", "0"), ("media_relay_tickets", "-1"),
                       ("media_relay_types", "svg"), ("media_relay_ports", "99999"),
                       ("media_relay_deny", "nope"), ("media_relay_image_max", "lots")):
        r = c.put("/admin/settings", json={"key": key, "value": value}, headers=auth)
        assert r.status_code == 422, key
    assert "media_relay_types" in c.get("/admin/settings", headers=auth).json()["settable"]


def test_the_settings_from_the_environment():
    from sublevels.nmdc import HubConfig

    c = HubConfig.from_env({"SUBLEVELS_MEDIA_RELAY": "off", "SUBLEVELS_MEDIA_RELAY_TICKETS": "5",
                            "SUBLEVELS_MEDIA_RELAY_CONCURRENT": "1",
                            "SUBLEVELS_MEDIA_RELAY_HOURLY_BYTES": "1000000",
                            "SUBLEVELS_MEDIA_RELAY_IMAGE_MAX": "2000000",
                            "SUBLEVELS_MEDIA_RELAY_VIDEO_MAX": "3000000",
                            "SUBLEVELS_MEDIA_RELAY_TICKET_SECONDS": "120",
                            "SUBLEVELS_MEDIA_RELAY_REDIRECTS": "1",
                            "SUBLEVELS_MEDIA_RELAY_TYPES": "png,jpeg",
                            "SUBLEVELS_MEDIA_RELAY_PORTS": "443",
                            "SUBLEVELS_MEDIA_RELAY_DENY": "203.0.114.0/24"})
    s = MediaSettings.of(c)
    assert (s.on, s.tickets_per_minute, s.concurrent, s.bytes_per_hour, s.image_max,
            s.video_max, s.ticket_seconds, s.redirects, s.types, s.ports, s.deny) == \
        (False, 5, 1, 1000000, 2000000, 3000000, 120, 1, ("png", "jpeg"), (443,),
         ("203.0.114.0/24",))
    assert MediaSettings.of(HubConfig()) == MediaSettings()
    for var, value in (("SUBLEVELS_MEDIA_RELAY_TICKETS", "0"),
                       ("SUBLEVELS_MEDIA_RELAY_TYPES", "bmp"),
                       ("SUBLEVELS_MEDIA_RELAY_PORTS", "x")):
        with pytest.raises(ValueError):
            HubConfig.from_env({var: value})


def test_the_hubs_relay_uses_its_settings_and_tx_wtf():
    from nmdc_fakes import World
    from sublevels.nmdc import HubConfig

    class Identity:
        txwtf_url = "http://127.0.0.1:8086"

        async def session(self, token, who):
            return dict(JOE) if token == "tok-joe" else None

    async def go():
        w = World(HubConfig(public_address="hub.example:411"))
        service = Service()
        service.hub = w.hub
        service.media = for_service(service)
        assert "hub.example" in service.media.own_names()
        c = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(service)),
                              base_url="http://hub.test")
        try:
            r = await c.post("/media/ticket", json={"url": "http://10.0.0.1/"}, headers=AUTH)
            assert r.status_code == 404 and "no website" in r.json()["detail"]  # no identity yet
            service.identity = Identity()
            r = await c.post("/media/ticket", json={"url": "http://10.0.0.1/"}, headers=AUTH)
            assert r.status_code == 403
            r = await c.post("/media/ticket", json={"url": "http://x/"},
                             headers={"Authorization": "Bearer tok-other"})
            assert r.status_code == 401
            w.hub.set_setting("media_relay", False, "joe")
            r = await c.post("/media/ticket", json={"url": "http://10.0.0.1/"}, headers=AUTH)
            assert r.status_code == 404 and "off" in r.json()["detail"]
            assert service.admin_stats()["media"]["on"] is False
        finally:
            await c.aclose()
            await service.media.aclose()
    run(go())
