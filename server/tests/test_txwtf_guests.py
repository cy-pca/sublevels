"""DM3b (docs/CLIENT_DMS.md §2): the hub's NMDC guests as TX.WTF guests of their own, one per NMDC
session, signed in by the hub's service account (nmdc/txwtf_guests.py), their private messages
with TX.WTF accounts the bridge's (nmdc/txwtf_dms.py). A stub TX.WTF answers at the HTTP level
(test_txwtf_dms' DmStub, with POST /guest/login/hub)."""

import asyncio
import itertools
import json
import logging
import time
from datetime import datetime, timezone

import httpx

from nmdc_fakes import myinfo
from sublevels.nmdc.txwtf_dms import TxwtfDms
from sublevels.nmdc.txwtf_guests import HubGuests, guests_max, safe_for_password
from test_txwtf_accounts import hub, login, settle
from test_txwtf_dms import Clock, DmStub, looked, until


class GuestStub(DmStub):
    """DmStub, plus POST /guest/login/hub as TX.WTF 0.7.2 answers it: for a caller holding
    GuestLoginAsHub only, the guest keyed by the client id (made on first use), a session as
    POST /user/login returns one. A guest gets a 403 on every /e2ee route (GUEST_ROUTES)."""

    def __init__(self):
        super().__init__()
        self.users["hubsvc"] = {"id": 50, "password": "svc-pw-1", "is_admin": False,
                                "groups": [], "2fa": False, "hub": True}
        self.guest_keys: dict[str, str] = {}  # client id -> the guest's username
        self.next_guest = 100

    def route(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/guest/login/hub":
            self.requests.append(request)
            caller = self.tokens.get(request.headers.get("authorization", "")[len("Bearer "):])
            if not caller:
                return httpx.Response(401, json={"detail": "Not authenticated"})
            if not self.users[caller].get("hub"):
                return httpx.Response(403, json={"detail": "Permission denied"})
            cid = json.loads(request.content)["client_id"]
            name = self.guest_keys.get(cid)
            if name is None:
                self.next_guest += 1
                name = f"guest-{self.next_guest:x}"
                self.users[name] = {"id": self.next_guest, "password": None, "is_admin": False,
                                    "groups": [], "2fa": False}
                self.guest_keys[cid] = name
            self.made += 1
            t = f"gtok{self.made}"
            self.tokens[t] = name
            expires = datetime.fromtimestamp(time.time() + 3600, timezone.utc).isoformat()
            return httpx.Response(200, json={"user": {"id": self.users[name]["id"],
                                                      "username": name},
                                             "token": t, "expires": expires, "session_uuid": "g"})
        caller = self.tokens.get(request.headers.get("authorization", "")[len("Bearer "):])
        if request.url.path.startswith("/e2ee/") and caller in self.guest_keys.values():
            self.requests.append(request)
            return httpx.Response(403, json={
                "detail": "Guests can't use this; sign in to an account (GuestNotAllowed)"})
        return super().route(request)

    def hub_logins(self):
        return [r for r in self.requests if r.url.path == "/guest/login/hub"]


def guests(password="svc-pw-1", max_guests=200, connect=None, stub=None, **cfg):
    """A hub on the stub (a GuestStub, by default) with the bridge and the service account
    (``hubsvc``); its client ids' random parts count up (0000…, 0000…1, …). Event sockets through
    ``connect`` (a FakeConnect), none by default."""
    stub = stub or GuestStub()
    w, acc, stub = hub(stub, **cfg)
    w.hub.reserved = acc.names
    clock = Clock()
    w.hub.txwtf_dms = TxwtfDms(w.hub, acc, clock=clock, sleep=clock.sleep, connect=connect)
    n = itertools.count()
    w.hub.txwtf_guests = HubGuests(w.hub, acc, "hubsvc", password, max_guests=max_guests,
                                   rand=lambda k: f"{next(n):0{2 * k}x}")
    return w, acc, stub, w.hub.txwtf_dms, w.hub.txwtf_guests


async def guest(w, nick, ip="10.0.0.9"):
    """An NMDC guest online (no password), and its TX.WTF guest session once signed in."""
    g, cg = await login(w, nick, None, ip=ip)
    w.send(g, "$Version 1,0091|", myinfo(nick))
    if w.hub.txwtf_guests is not None:  # signed in, or not signing in (refused, or past the cap)
        await until(lambda: g.txwtf_guest is not None or g.id not in w.hub.txwtf_guests.held,
                    "the guest's sign-in")
    await looked(w.hub.txwtf_dms)
    return g, cg


def test_a_guests_pm_to_an_account_is_their_conversation_and_the_answer_comes_back():
    async def go():
        w, acc, stub, dms, gs = guests()
        t, ct = await login(w, "tfx", "tx-pw-1")
        z, cz = await guest(w, "zed")
        assert z.txwtf_guest.username == "guest-65" and z.grant is None  # a guest, not a login
        ((req,),) = [stub.hub_logins()]
        assert json.loads(req.content)["client_id"] == f"{z.identity}.{0:016x}"
        assert req.headers["x-forwarded-for"] == "10.0.0.9"
        assert len(stub.seen("/user/login")) == 2  # tfx's, and the service account's once
        await looked(dms)
        ct.take(), cz.take()
        w.send(z, "$To: tfx From: zed $<zed> hi from a guest|")
        await settle()
        (conv,) = stub.convs.values()
        assert conv["members"] == ["guest-65", "tfx"]
        assert [m["content"] for m in conv["messages"]] == ["hi from a guest"]
        assert ct.take() == ["$To: tfx From: zed $<zed> hi from a guest|"]  # once TX.WTF took it
        # tfx answers in the app: it reaches zed's DC client, from tfx's nick
        stub.write(conv, "tfx", "hello guest", "2026-12-13T11:00:00")
        assert await dms.look(z) == 1
        assert cz.take() == ["$To: zed From: tfx $<tfx> hello guest|"]
        # and tfx's look shows zed by the nick the hub lists, not guest-65
        stub.write(conv, "guest-65", "from the guest's identity", "2026-12-13T11:00:05")
        assert await dms.look(t) == 1
        assert ct.take() == ["$To: tfx From: zed $<zed> from the guest's identity|"]
    asyncio.run(go())


def test_its_row_carries_the_guests_account_while_the_session_holds():
    async def go():
        class Tree:
            def __init__(self):
                self.values = {}

            def set_tree(self, key, value):
                self.values[key] = value

        w, acc, stub, dms, gs = guests()
        w.hub.tree = tree = Tree()
        w.hub.read_scoped = True  # the relay scopes reads: the accounts are written
        z, cz = await guest(w, "zed")
        w.hub.publish()
        users = tree.values[w.hub.tree_path]["users"]
        at = {r["nick"]: str(i) for i, r in enumerate(users["rows"])}
        # beside the rows (signed-in readers'), not in its row
        assert users["rows_accounts"][at["zed"]] == str(stub.uid("guest-65"))
        assert all("account" not in r for r in users["rows"])
    asyncio.run(go())


def test_each_nmdc_session_is_a_guest_of_its_own():
    async def go():
        w, acc, stub, dms, gs = guests()
        t, ct = await login(w, "tfx", "tx-pw-1")
        z, cz = await guest(w, "zed")
        w.send(z, "$To: tfx From: zed $<zed> first visit|")
        await settle()
        first_token = z.txwtf_guest.token
        w.hub.close(z, "bye")
        await settle()
        assert first_token not in stub.tokens  # logged out with the NMDC session
        # the same nick from the same address later: a new guest, who sees none of it
        z2, cz2 = await guest(w, "zed")
        assert z2.txwtf_guest.username == "guest-66"
        assert z2.identity == z.identity  # the address's client id is the same
        assert [json.loads(r.content)["client_id"] for r in stub.hub_logins()] == \
            [f"{z.identity}.{0:016x}", f"{z.identity}.{1:016x}"]
        assert dms.floor[z2.key] == 0 and dms.seen[z2.key] == {}
    asyncio.run(go())


def test_a_refusal_is_a_bot_line_and_two_guests_stay_nmdc():
    async def go():
        w, acc, stub, dms, gs = guests()
        t, ct = await login(w, "tfx", "tx-pw-1")
        z, cz = await guest(w, "zed")
        y, cy = await guest(w, "yan", ip="10.0.0.10")
        ct.take(), cz.take(), cy.take()
        stub.blocks.add(("tfx", "guest-65"))  # or tfx's dms.guests: one refusal for both
        w.send(z, "$To: tfx From: zed $<zed> let me in|")
        await settle()
        assert ct.take() == []
        assert cz.take() == ["$To: zed From: sublevels $<sublevels> Message to tfx not sent: "
                             "You can't message this user.|"]
        # between two guests: NMDC's, no conversation
        w.send(z, "$To: yan From: zed $<zed> just us|")
        await settle()
        assert cy.take() == ["$To: yan From: zed $<zed> just us|"]
        assert stub.convs == {}
    asyncio.run(go())


def test_an_account_writing_to_a_guest_is_their_conversation():
    async def go():
        w, acc, stub, dms, gs = guests()
        t, ct = await login(w, "tfx", "tx-pw-1")
        z, cz = await guest(w, "zed")
        ct.take(), cz.take()
        w.send(t, "$To: zed From: tfx $<tfx> welcome|")
        await settle()
        (conv,) = stub.convs.values()
        assert sorted(conv["members"]) == ["guest-65", "tfx"]
        assert cz.take() == ["$To: zed From: tfx $<tfx> welcome|"]
    asyncio.run(go())


def test_an_encrypted_conversation_is_named_once_and_not_read_again():
    async def go():
        w, acc, stub, dms, gs = guests()
        t, ct = await login(w, "tfx", "tx-pw-1")
        z, cz = await guest(w, "zed")
        w.send(t, "$To: zed From: tfx $<tfx> welcome|")
        await settle()
        (conv,) = stub.convs.values()
        cz.take()
        conv["encrypted"] = True  # tfx turned it on in the app
        e2ee = lambda: [r for r in stub.requests if r.url.path.startswith("/e2ee/")]  # noqa: E731
        stub.write(conv, "tfx", "<ciphertext>", "2026-12-14T09:00:00")
        assert await dms.look(z) == 1
        assert cz.take() == ["$To: zed From: sublevels $<sublevels> tfx's messages to you on "
                             "tx.example are end-to-end encrypted, which a guest can't read.|"]
        stub.write(conv, "tfx", "<ciphertext>", "2026-12-14T09:01:00")
        assert await dms.look(z) == 0 and cz.take() == []  # said once
        lists = len(stub.requests)
        assert await dms.look(z) == 0 and len(stub.requests) == lists + 1  # the list alone
        assert e2ee() == []  # a guest's look never asks /e2ee, which TX.WTF refuses it
    asyncio.run(go())


def test_a_401_signs_the_guest_in_again_with_the_same_client_id():
    async def go():
        w, acc, stub, dms, gs = guests()
        t, ct = await login(w, "tfx", "tx-pw-1")
        z, cz = await guest(w, "zed")
        old = z.txwtf_guest
        stub.tokens.pop(old.token)  # its guest session revoked
        cz.take()
        w.send(z, "$To: tfx From: zed $<zed> are you there|")
        await settle()
        await until(lambda: z.txwtf_guest is not old, "the new guest session")
        assert cz.take() == ["$To: zed From: sublevels $<sublevels> Message to tfx not sent: "
                             "try again in a moment.|"]
        assert z.txwtf_guest.username == old.username  # the same guest: the same client id
        assert z.state != "closed"  # a guest isn't closed for it, as a login would be
    asyncio.run(go())


def test_without_a_working_service_account_guests_are_as_before(caplog):
    async def go():
        caplog.set_level("INFO")
        w, acc, stub, dms, gs = guests(password="wrong-svc-pw")
        t, ct = await login(w, "tfx", "tx-pw-1")
        z, cz = await guest(w, "zed")
        assert z.txwtf_guest is None and gs.warned
        ct.take(), cz.take()
        w.send(z, "$To: tfx From: zed $<zed> plain NMDC|")
        await settle()
        assert ct.take() == ["$To: tfx From: zed $<zed> plain NMDC|"]
        assert stub.convs == {}
        assert "wrong-svc-pw" not in caplog.text and "svc-pw-1" not in caplog.text
        assert caplog.text.count("couldn't log in") == 1  # said once
    asyncio.run(go())


def test_no_token_or_password_is_logged(caplog):
    async def go():
        caplog.set_level(logging.DEBUG)
        w, acc, stub, dms, gs = guests()
        t, ct = await login(w, "tfx", "tx-pw-1")
        z, cz = await guest(w, "zed")
        w.send(z, "$To: tfx From: zed $<zed> hi|")
        await settle()
        token = z.txwtf_guest.token
        w.hub.close(z, "bye")
        await settle()
        assert token not in caplog.text and "svc-pw-1" not in caplog.text
        assert token not in repr(z.txwtf_guest or "") and "gtok" not in repr(gs)
    asyncio.run(go())


def test_the_password_goes_over_https_or_to_loopback_only(caplog):
    assert safe_for_password("https://tx.example") and safe_for_password("http://127.0.0.1:8086")
    assert safe_for_password("http://localhost:8086") and safe_for_password("http://[::1]:8086")
    assert not safe_for_password("http://tx.example") and not safe_for_password("http://10.0.0.5")
    assert not safe_for_password("ftp://tx.example")

    async def go():
        caplog.set_level("INFO")
        w, acc, stub, dms, gs = guests()
        acc.base = "http://tx.example"  # a TX.WTF elsewhere, in the clear
        z, cz = await guest(w, "zed")
        assert z.txwtf_guest is None
        assert not [r for r in stub.seen("/user/login")
                    if json.loads(r.content).get("username") == "hubsvc"]  # never sent
        assert "needs https:// for a TX.WTF not on this host" in caplog.text
        assert "svc-pw-1" not in caplog.text
    asyncio.run(go())


def test_past_the_cap_a_guest_stays_nmdcs_and_a_freed_slot_goes_to_the_next(caplog):
    async def go():
        caplog.set_level("INFO")
        w, acc, stub, dms, gs = guests(max_guests=1)
        z, cz = await guest(w, "zed")
        y, cy = await guest(w, "yan", ip="10.0.0.10")
        k, ck = await guest(w, "kim", ip="10.0.0.11")
        assert z.txwtf_guest is not None and y.txwtf_guest is None and k.txwtf_guest is None
        assert caplog.text.count("the cap (SUBLEVELS_TXWTF_GUESTS_MAX)") == 1  # said once
        w.hub.close(z, "bye")
        await settle()
        # the freed slot: the next guest who logs in, not one already online
        n, cn = await guest(w, "nia", ip="10.0.0.12")
        assert n.txwtf_guest is not None and y.txwtf_guest is None
        # reached again: said again
        o, co = await guest(w, "oto", ip="10.0.0.13")
        assert o.txwtf_guest is None
        assert caplog.text.count("the cap (SUBLEVELS_TXWTF_GUESTS_MAX)") == 2
    asyncio.run(go())


def test_the_caps_setting():
    assert guests_max({}) == 200 and guests_max({"SUBLEVELS_TXWTF_GUESTS_MAX": "5"}) == 5
    assert guests_max({"SUBLEVELS_TXWTF_GUESTS_MAX": "lots"}) == 200
    assert guests_max({"SUBLEVELS_TXWTF_GUESTS_MAX": "-3"}) == 0
