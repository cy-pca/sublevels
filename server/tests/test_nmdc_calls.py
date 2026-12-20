"""C4's NMDC side (CALLS.md §9's 3; nmdc/txwtf_dms.py's "Calls"): NMDC has no media, so an
NMDC user is told of a TX.WTF call and never takes it there. A login's ring is a bot PM saying who
calls and where to answer, and its end one more when no device of theirs answered; an NMDC guest's
call is declined at once with its own session. The events come over the login's event socket as
/ws/events sends them (test_txwtf_dms' FakeSocket), from a stub TX.WTF at the HTTP level."""

import asyncio
import logging
import re

import httpx

from sublevels.nmdc.txwtf_dms import CALLS
from test_txwtf_accounts import login, settle
from test_txwtf_dms import FakeConnect, FakeSocket, bridged, looked, note, until
from test_txwtf_guests import GuestStub, guest, guests


class CallStub(GuestStub):
    """GuestStub, plus ``POST /calls/{id}/decline`` as TX.WTF 0.7.4 answers it: the call's view
    (``decline_status`` instead, when set), each one kept as (username, call id, request)."""

    def __init__(self):
        super().__init__()
        self.declines: list[tuple[str, str, httpx.Request]] = []
        self.decline_status = None

    def route(self, request: httpx.Request) -> httpx.Response:
        m = re.fullmatch(r"/calls/([^/]+)/decline", request.url.path)
        if m and request.method == "POST":
            self.requests.append(request)
            user = self.tokens.get(request.headers.get("authorization", "")[len("Bearer "):])
            if not user:
                return httpx.Response(401, json={"detail": "Not authenticated"})
            self.declines.append((user, m.group(1), request))
            if self.decline_status is not None:
                return httpx.Response(self.decline_status,
                                      json={"detail": "This call has ended (CallEnded)"})
            return httpx.Response(200, json={"id": m.group(1), "state": "ended"})
        return super().route(request)


def event(kind, uid, data):
    """A call's event as /ws/events sends it: TxEvent.to_dict(), on the member's own
    ``events.user.<id>`` (txwtf core/events.py's emit_call_event)."""
    return {"event_id": f"ev-{kind}", "event_type": kind, "category": "call",
            "channel": f"events.user.{uid}", "user_id": uid, "target_user_ids": [uid],
            "data": data, "metadata": {}}


def ringing(uid, call, caller, conv, *, video=False, name=None, username=None):
    """``call.ringing`` for member ``uid`` from TX.WTF user id ``caller``. The brief has
    ``username`` from TX.WTF 0.7.5 on, and 0.7.4's has none (None here)."""
    frm = {"id": caller, "name": name, "guest": False}
    if username is not None:
        frm["username"] = username
    return event("call.ringing", uid, {
        "call": call, "conversation": conv, "from": frm, "video": video, "group": False,
        "members": [{**frm, "state": "accepted"}, {"id": uid, "name": None, "guest": False,
                                                   "state": "ringing"}],
        "expires_in": 45, "blocked_present": False})


def elsewhere(uid, call, state):
    return event("call.answered_elsewhere", uid, {"call": call, "state": state, "session": "s2"})


def ended(uid, call, reason="missed"):
    return event("call.ended", uid, {"call": call, "reason": reason})


def bot(nick, line):
    return f"$To: {nick} From: sublevels $<sublevels> {line}|"


async def said(conn, n=1):
    """The next ``n`` messages to ``conn``, once they have come."""
    await until(lambda: len(conn.messages()) - conn.seen >= n, f"{n} message(s)")
    await settle()
    return conn.take()


async def up(connect=None, **cfg):
    """tfx logged in with its event socket up (a FakeSocket), its first look done."""
    sock = FakeSocket()
    w, acc, stub, dms = bridged(connect=FakeConnect(sock), stub=CallStub(), **cfg)
    t, ct = await login(w, "tfx", "tx-pw-1")
    await until(lambda: t.id in dms.live, "the socket up")
    await looked(dms)
    ct.take()
    return w, acc, stub, dms, sock, t, ct


def test_a_ring_is_a_bot_pm_of_where_to_answer_and_its_end_one_more():
    async def go():
        w, acc, stub, dms, sock, t, ct = await up()
        conv = stub.conv_between("mary", "tfx")
        tfx, mary = stub.uid("tfx"), stub.uid("mary")
        # TX.WTF 0.7.4's brief has no username: mary isn't on the hub, so the conversation's
        # participants name her
        sock.push(ringing(tfx, "c-1", mary, conv["id"], video=True))
        assert await said(ct) == [bot("tfx", "mary is calling you (video). Answer in the sublevels "
                                             f"app or on tx.example: https://tx.example/app/"
                                             f"messages/{conv['id']}")]
        assert any(r.url.path == f"/social/dm/conversations/{conv['id']}/participants"
                   for r in stub.requests)
        assert stub.declines == []  # never declined: the account may answer elsewhere
        sock.push(ringing(tfx, "c-1", mary, conv["id"], video=True))  # rung once, said once
        # nobody answered: its end is said, once
        sock.push(ended(tfx, "c-1", "missed"))
        assert await said(ct) == [bot("tfx", "The call from mary ended.")]
        sock.push(ended(tfx, "c-1", "missed"))
        await settle()
        assert ct.take() == []
        # a reply to the name she was shown goes to her conversation
        w.send(t, "$To: mary From: tfx $<tfx> call you back later|")
        await until(lambda: conv["messages"], "the reply")
        assert [m["content"] for m in conv["messages"]] == ["call you back later"]
        assert stub.declines == []
    asyncio.run(go())


def test_answered_on_another_device_its_end_says_nothing():
    async def go():
        w, acc, stub, dms, sock, t, ct = await up()
        tfx, mary = stub.uid("tfx"), stub.uid("mary")
        before = len(stub.requests)
        # TX.WTF 0.7.5's brief names her: nothing asked; a call with no video says none
        sock.push(ringing(tfx, "c-2", mary, 777, username="mary"))
        assert await said(ct) == [bot("tfx", "mary is calling you. Answer in the sublevels app or "
                                             "on tx.example: https://tx.example/app/messages/777")]
        assert stub.requests[before:] == []
        sock.push(elsewhere(tfx, "c-2", "accepted"))  # in the app
        sock.push(ended(tfx, "c-2", "hangup"))
        await settle()
        assert ct.take() == [] and stub.declines == []
    asyncio.run(go())


def test_declined_on_another_device_says_it_ended_once():
    async def go():
        w, acc, stub, dms, sock, t, ct = await up()
        tfx, mary = stub.uid("tfx"), stub.uid("mary")
        sock.push(ringing(tfx, "c-3", mary, 778, username="mary", video=True))
        await said(ct)
        sock.push(elsewhere(tfx, "c-3", "declined"))
        assert await said(ct) == [bot("tfx", "The call from mary ended.")]
        sock.push(ended(tfx, "c-3", "declined"))
        await settle()
        assert ct.take() == []
    asyncio.run(go())


def test_a_caller_on_the_hub_is_named_by_their_nick_and_one_named_nowhere_is_someone():
    async def go():
        w, acc, stub, dms, sock, t, ct = await up()
        tfx = stub.uid("tfx")
        d, cd = await login(w, "dora", "dora-pw-1", ip="10.0.0.8")
        await looked(dms)
        ct.take()
        sock.push(ringing(tfx, "c-4", stub.uid("dora"), 779, username="dora-on-txwtf"))
        assert (await said(ct))[0].startswith(bot("tfx", "dora is calling you.")[:-1])
        # no username, the conversation unreadable: the brief's display name, else "Someone"
        stub.refuse["/social/dm/conversations/780/participants"] = 503
        sock.push(ringing(tfx, "c-5", 41, 780, name="Mary Q"))
        assert (await said(ct))[0].startswith(bot("tfx", "Mary Q is calling you.")[:-1])
        stub.refuse["/social/dm/conversations/781/participants"] = 503
        sock.push(ringing(tfx, "c-6", 42, 781))
        assert (await said(ct))[0].startswith(bot("tfx", "Someone is calling you.")[:-1])
    asyncio.run(go())


def test_only_its_own_channels_call_events_and_a_dms_notification_still_a_look():
    async def go():
        w, acc, stub, dms, sock, t, ct = await up()
        tfx, mary = stub.uid("tfx"), stub.uid("mary")
        other = ringing(tfx, "c-7", mary, 782, username="mary")
        other["channel"] = f"events.user.{stub.uid('dora')}"
        sock.push(other)
        sock.push(ringing(tfx, "c-8", tfx, 783, username="tfx"))  # their own, from elsewhere
        sock.push(ended(tfx, "c-9"))  # rung while the socket was down: never said
        sock.push("not json")
        await settle()
        assert ct.take() == []
        assert dms.calls.get(t.key, {}).keys() == set()
        # the DM notifications come as before
        conv = stub.conv_between("dora", "tfx")
        stub.write(conv, "dora", "still here", "2026-12-13T09:00:00")
        sock.push(note(tfx, conv["id"]))
        assert await said(ct) == ["$To: tfx From: dora $<dora> still here|"]
    asyncio.run(go())


def test_with_no_host_the_ring_says_the_app_and_a_login_keeps_its_last_calls_only():
    async def go():
        w, acc, stub, dms, sock, t, ct = await up()
        acc.host = ""
        tfx, mary = stub.uid("tfx"), stub.uid("mary")
        sock.push(ringing(tfx, "c-10", mary, 784, username="mary"))
        assert await said(ct) == [bot("tfx", "mary is calling you. Answer in the sublevels app.")]
        for i in range(CALLS + 4):
            sock.push(ringing(tfx, f"k-{i}", mary, 784, username="mary"))
        await said(ct, CALLS + 4)
        assert len(dms.calls[t.key]) == CALLS
        # leaving keeps nothing
        w.hub.close(t, "bye")
        assert t.key not in dms.calls
    asyncio.run(go())


def test_an_nmdc_guests_call_is_declined_at_once_with_its_session(caplog):
    async def go():
        sock = FakeSocket()
        conn = FakeConnect(FakeSocket(), sock)  # tfx's socket, then zed's
        w, acc, stub, dms, gs = guests(connect=conn, stub=CallStub())
        t, ct = await login(w, "tfx", "tx-pw-1")
        await until(lambda: t.id in dms.live, "tfx's socket up")
        with caplog.at_level(logging.DEBUG):
            z, cz = await guest(w, "zed")
            await until(lambda: z.id in dms.live, "the guest's socket up")
            await looked(dms)
            cz.take()
            zid = int(z.txwtf_guest.user_id)
            url = conn.calls[-1][0]
            assert f"channels=notifications.user.{zid},events.user.{zid}&" in url
            # tfx calls zed from TX.WTF's own DMs (the app offers no Call on an NMDC guest's row)
            sock.push(ringing(zid, "c-20", stub.uid("tfx"), 790, video=True, username="tfx"))
            assert await said(cz) == [bot("zed", "tfx tried to call you. Calls need the app; sign "
                                                 "in there to take them.")]
            ((who, call, req),) = stub.declines
            assert (who, call) == (z.txwtf_guest.username, "c-20")
            assert req.headers["authorization"] == f"Bearer {z.txwtf_guest.token}"
            assert req.headers["x-forwarded-for"] == "10.0.0.9"
            # its decline's answered_elsewhere, and the call's end: nothing more
            sock.push(elsewhere(zid, "c-20", "declined"))
            sock.push(ended(zid, "c-20", "declined"))
            await settle()
            assert cz.take() == []
            # a decline TX.WTF refuses (the call ended first) is still said, and logged
            stub.decline_status = 409
            sock.push(ringing(zid, "c-21", stub.uid("tfx"), 790, username="tfx"))
            assert await said(cz) == [bot("zed", "tfx tried to call you. Calls need the app; sign "
                                                 "in there to take them.")]
            assert len(stub.declines) == 2
        assert "zed's call wasn't declined: 409" in caplog.text
        assert z.txwtf_guest.token not in caplog.text and "gtok" not in caplog.text
        assert all("tx-pw-1" not in m and "gtok" not in m for m in ct.messages() + cz.messages())
    asyncio.run(go())
