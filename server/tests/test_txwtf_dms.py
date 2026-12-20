"""DM3a (docs/CLIENT_DMS.md): an NMDC user logged in with their TX.WTF password has their private
messages in the TX.WTF conversations between them and other accounts, the hub acting with the
session it holds for the login (nmdc/txwtf_dms.py). A stub TX.WTF answers at the HTTP level
(test_txwtf_accounts' StubTxwtf, with the DM routes added)."""

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx

from nmdc_fakes import myinfo
from sublevels.nmdc.txwtf_dms import TxwtfDms
from sublevels.participants import Participant
from test_txwtf_accounts import StubTxwtf, hub, login, settle


class DmStub(StubTxwtf):
    """StubTxwtf, plus conversations: GET/POST /social/dm/conversations, their messages and
    participants, /user/by-username, and an encrypted conversation's messages. As TX.WTF 0.7.2:
    a block refuses a new conversation and a post (403, one detail for both), an empty post is a
    422 first (DMCreate's min_length), a token it doesn't know a 401. ``gates`` holds an answer
    (method, path) until its event is set, after the route did its work."""

    def __init__(self):
        super().__init__()
        self.users["mary"] = {"id": 4, "password": "mary-pw-1", "is_admin": False, "groups": [],
                              "2fa": False}
        self.convs: dict[int, dict] = {}  # id -> {members, encrypted, messages: [...]}
        self.blocks: set[tuple[str, str]] = set()  # (blocker, blocked)
        self.next_msg = 1000
        self.fail = False  # TX.WTF away
        self.status = None  # every DM route answers this instead (a 503, a 429)
        self.refuse: dict[str, int] = {}  # path -> the status it answers instead
        self.gates: dict[tuple[str, str], asyncio.Event] = {}
        self.hidden: set[int] = set()  # message ids written but not committed yet: not shown
        self.unlisted: set[int] = set()  # conversations beyond the list's first page
        # TX.WTF 0.7.3's read state in the list (the caller's unread_count and last_read_at);
        # off, the list is 0.7.2's, without them
        self.read_state = False
        self.reads: list[tuple[str, int]] = []  # (user, conversation id) of each POST .../read
        self.ticket_busy: list[int] = []  # each POST /ws/ticket takes one: a 429, Retry-After it
        self.tickets = 0

    def uid(self, name):
        return self.users[name]["id"]

    def name_of(self, uid):
        return next(n for n, u in self.users.items() if u["id"] == uid)

    def conv_between(self, a, b, *, encrypted=False):
        for c in self.convs.values():
            if sorted(c["members"]) == sorted([a, b]):
                return c
        c = {"id": 500 + len(self.convs), "members": [a, b], "encrypted": encrypted, "messages": []}
        self.convs[c["id"]] = c
        return c

    def write(self, conv, sender, content, at, locked=False):
        self.next_msg += 1
        conv["messages"].append({"id": self.next_msg, "sender": sender, "content": content, "at": at,
                                 "locked": locked})
        unread = conv.setdefault("unread", {})
        for m in conv["members"]:
            if m != sender:  # as TX.WTF counts: every other participant's
                unread[m] = unread.get(m, 0) + 1
        return self.next_msg

    def unread(self, conv, user):
        return conv.get("unread", {}).get(user, 0)

    def visible(self, c):
        return [m for m in c["messages"] if m["id"] not in self.hidden]

    def conv_json(self, c, user=None):
        # as TX.WTF sets it: the time of the last message written, whatever its text sorts as
        ms = self.visible(c)
        out = {"id": c["id"], "is_group": False, "name": None,
               "participant_1_id": self.uid(c["members"][0]),
               "participant_2_id": self.uid(c["members"][1]),
               "last_message_at": ms[-1]["at"] if ms else None, "is_encrypted": c["encrypted"]}
        if self.read_state and user is not None:  # the list's, and the caller's own only
            out["unread_count"] = self.unread(c, user)
            out["last_read_at"] = c.get("read_at", {}).get(user)
        return out

    def __call__(self, request: httpx.Request):
        if self.fail:
            raise httpx.ConnectError("away")
        r = self.route(request)
        gate = self.gates.get((request.method, request.url.path))
        if gate is None:
            return r

        async def later():
            await gate.wait()
            return r
        return later()

    def route(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        token = request.headers.get("authorization", "")[len("Bearer "):]
        user = self.tokens.get(token)
        parts = path.strip("/").split("/")
        dm = parts[:2] in (["user", "by-username"], ["social", "dm"], ["e2ee", "dm"])
        if dm and (self.status is not None or path in self.refuse):
            self.requests.append(request)
            return httpx.Response(self.refuse.get(path, self.status), json={"detail": "Slow down"})
        if dm and not user:
            self.requests.append(request)
            return httpx.Response(401, json={"detail": "Not authenticated"})
        if parts == ["ws", "ticket"]:
            self.requests.append(request)
            if not user:
                return httpx.Response(401, json={"detail": "Not authenticated"})
            if self.ticket_busy:
                return httpx.Response(429, headers={"Retry-After": str(self.ticket_busy.pop(0))},
                                      json={"detail": "Too many requests"})
            self.tickets += 1
            return httpx.Response(200, json={"ticket": f"wst_{self.tickets}", "expires_in": 30})
        if parts[:2] == ["user", "by-username"] and user:
            self.requests.append(request)
            name = parts[2].casefold()
            if name not in self.users:
                return httpx.Response(404, json={"detail": "User not found"})
            return httpx.Response(200, json={"id": self.uid(name), "username": name})
        if parts[:2] in (["social", "dm"], ["e2ee", "dm"]) and user:
            self.requests.append(request)
            if parts == ["social", "dm", "conversations"]:
                if request.method == "GET":  # the most recent first (by its last message), empty last
                    mine = [c for c in self.convs.values()
                            if user in c["members"] and c["id"] not in self.unlisted]
                    mine.sort(key=lambda c: -max([m["id"] for m in self.visible(c)], default=0))
                    return httpx.Response(200, json=[self.conv_json(c, user) for c in mine])
                other = self.name_of(int(request.url.params["other_user_id"]))
                had = any(sorted(c["members"]) == sorted([user, other])
                          for c in self.convs.values())
                if (other, user) in self.blocks and not had:
                    return httpx.Response(403, json={"detail": "You can't message this user"})
                return httpx.Response(200, json=self.conv_json(self.conv_between(user, other)))
            c = self.convs[int(parts[3])]
            if parts[4:] == ["read"] and request.method == "POST":
                c.setdefault("unread", {})[user] = 0
                c.setdefault("read_at", {})[user] = "2026-12-13T12:00:00"
                self.reads.append((user, c["id"]))
                return httpx.Response(200, json={"ok": True})
            if parts[4:] == ["participants"]:
                return httpx.Response(200, json=[{"user_id": self.uid(m), "username": m}
                                                 for m in c["members"]])
            if parts[:2] == ["e2ee", "dm"]:
                return httpx.Response(200, json={"messages": [
                    {"id": m["id"], "sender_id": self.uid(m["sender"])}
                    for m in reversed(c["messages"])][:1]})
            if request.method == "GET":
                # as TX.WTF: the newest `limit` by created_at (before `before_id`), returned
                # oldest first. created_at is the database's now(), whole seconds on SQLite and
                # MySQL, so messages in one second tie: ties come out oldest id first here, and a
                # limit=1 read gets the oldest of the newest second.
                before = int(request.url.params.get("before_id", 0) or 0)
                limit = int(request.url.params.get("limit", 50))
                ms = sorted((m for m in self.visible(c) if not before or m["id"] < before),
                            key=lambda m: _at(m["at"]), reverse=True)  # stable: ties by id
                return httpx.Response(200, json=[
                    {"id": m["id"], "sender_id": self.uid(m["sender"]), "content": m["content"],
                     "created_at": m["at"], "is_locked": m.get("locked", False)}
                    for m in reversed(ms[:limit])])
            content = json.loads(request.content)["content"]
            if not content:
                return httpx.Response(422, json={"detail": [{
                    "loc": ["body", "content"], "msg": "String should have at least 1 character",
                    "type": "string_too_short"}]})
            if c["encrypted"]:
                return httpx.Response(409, json={"detail": "E2EEConversationEncrypted"})
            other = next(m for m in c["members"] if m != user)
            if (other, user) in self.blocks:
                return httpx.Response(403, json={"detail": "You can't message this user"})
            mid = self.write(c, user, content, "2026-12-12T10:00:%02d" % (len(c["messages"]) + 1))
            return httpx.Response(200, json={"id": mid})
        return StubTxwtf.__call__(self, request)


def _at(at: str) -> datetime:
    t = datetime.fromisoformat(at)
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


async def looked(dms):
    """The looks under way (a login's first, from ``opened``) done."""
    for _ in range(500):
        if not dms.polling:
            return
        await asyncio.sleep(0)
    raise AssertionError("a look didn't finish")


class Clock:
    """The bridge's clock and sleep: a wait moves the clock at once (and yields), and is kept;
    ``on_sleep`` runs at each."""

    def __init__(self):
        self.t = 1000.0
        self.waits: list[float] = []
        self.on_sleep = None

    def __call__(self) -> float:
        return self.t

    async def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.t += seconds
        if self.on_sleep is not None:
            self.on_sleep()
        await asyncio.sleep(0)


class FakeSocket:
    """An event socket: what's pushed is read; ``drop`` closes it with a code."""

    def __init__(self):
        self.q: asyncio.Queue = asyncio.Queue()
        self.close_code = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def __aiter__(self):
        return self

    async def __anext__(self):
        m = await self.q.get()
        if m is None:
            raise StopAsyncIteration
        return m

    def push(self, m):
        self.q.put_nowait(m if isinstance(m, str) else json.dumps(m))

    def drop(self, code=1006):
        self.close_code = code
        self.q.put_nowait(None)


class Refused(Exception):
    """A handshake TX.WTF refused, as websockets raises it (InvalidStatus: .response)."""

    def __init__(self, status):
        super().__init__(status)
        self.response = SimpleNamespace(status_code=status, headers={})


class FakeConnect:
    """websockets' connect: each call takes the next of ``plan`` (a FakeSocket, or a Refused to
    raise), then sockets that never speak; each call's URL and headers are kept."""

    def __init__(self, *plan):
        self.plan = list(plan)
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, url, **kw):
        self.calls.append((url, kw))
        nxt = self.plan.pop(0) if self.plan else FakeSocket()
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


def note(uid, cid):
    """TX.WTF's notification of a new DM, as /ws/events sends it (TxEvent.to_dict())."""
    return {"event_id": "e1", "event_type": "stream.message", "category": "user",
            "channel": f"notifications.user.{uid}", "user_id": uid, "target_user_ids": [uid],
            "data": {"notification_id": 1, "notification_type": "direct_message",
                     "message": "New message", "related_id": cid, "related_type": "conversation"}}


async def until(cond, what="it"):
    for _ in range(2000):
        if cond():
            return
        await asyncio.sleep(0)
    raise AssertionError(f"{what} didn't happen")


def bridged(connect=None, stub=None, **cfg):
    """A hub on the stub (a DmStub, by default) with the bridge, its clock and sleep a Clock
    (``dms.fake_clock``); event sockets through ``connect`` (a FakeConnect), none by default."""
    stub = stub or DmStub()
    w, acc, stub = hub(stub, **cfg)
    w.hub.reserved = acc.names
    clock = Clock()
    w.hub.txwtf_dms = TxwtfDms(w.hub, acc, clock=clock, sleep=clock.sleep, connect=connect)
    w.hub.txwtf_dms.fake_clock = clock
    return w, acc, stub, w.hub.txwtf_dms


def test_a_dm_comes_over_the_event_socket_with_no_poll():
    async def go():
        sock = FakeSocket()
        conn = FakeConnect(sock)
        w, acc, stub, dms = bridged(connect=conn)  # start() isn't called: no tick, no poll
        conv = stub.conv_between("dora", "tfx")
        t, ct = await login(w, "tfx", "tx-pw-1")
        await until(lambda: t.id in dms.live, "the socket up")
        await looked(dms)
        ct.take()
        ((url, kw),) = conn.calls
        assert url == (f"ws://127.0.0.1:8086/ws/events?channels=notifications.user."
                       f"{stub.uid('tfx')},events.user.{stub.uid('tfx')}&ticket=wst_1")
        assert kw["additional_headers"] == {"X-Forwarded-For": "10.0.0.7"} and kw["proxy"] is None
        stub.write(conv, "dora", "over the socket", "2026-12-13T09:00:00")
        sock.push(note(stub.uid("tfx"), conv["id"]))
        await settle()
        await looked(dms)
        assert ct.take() == ["$To: tfx From: dora $<dora> over the socket|"]
        # the login's address on everything it asked: its ticket, its looks
        mine = [r for r in stub.requests if r.url.path.startswith(("/ws/", "/social/dm"))]
        assert mine and all(r.headers.get("x-forwarded-for") == "10.0.0.7" for r in mine)
        assert "authorization" not in {k.lower() for k in kw["additional_headers"]}
    asyncio.run(go())


def test_a_notification_before_its_commit_is_looked_at_again():
    async def go():
        sock = FakeSocket()
        w, acc, stub, dms = bridged(connect=FakeConnect(sock))
        conv = stub.conv_between("dora", "tfx")
        t, ct = await login(w, "tfx", "tx-pw-1")
        await until(lambda: t.id in dms.live, "the socket up")
        await looked(dms)
        ct.take()
        # TX.WTF notifies before it commits: the first look finds nothing new
        mid = stub.write(conv, "dora", "committed late", "2026-12-13T09:05:00")
        stub.hidden.add(mid)
        dms.fake_clock.on_sleep = stub.hidden.clear
        sock.push(note(stub.uid("tfx"), conv["id"]))
        await until(lambda: dms.fake_clock.waits, "the retry's wait")
        await settle()
        assert dms.fake_clock.waits[0] == 0.5
        assert ct.take() == ["$To: tfx From: dora $<dora> committed late|"]
    asyncio.run(go())


def test_after_a_drop_the_socket_comes_back_and_a_look_catches_up():
    async def go():
        first, second = FakeSocket(), FakeSocket()
        conn = FakeConnect(first, second)
        w, acc, stub, dms = bridged(connect=conn)
        conv = stub.conv_between("dora", "tfx")
        t, ct = await login(w, "tfx", "tx-pw-1")
        await until(lambda: t.id in dms.live, "the socket up")
        await looked(dms)
        ct.take()
        # a message while it's down, with no notification heard
        stub.write(conv, "dora", "while it was down", "2026-12-13T09:10:00")
        first.drop()
        await until(lambda: len(conn.calls) == 2 and t.id in dms.live, "the socket up again")
        await looked(dms)
        await settle()
        assert ct.take() == ["$To: tfx From: dora $<dora> while it was down|"]
        assert dms.fake_clock.waits == [1.0]
        assert conn.calls[1][0].endswith("&ticket=wst_2")  # a fresh ticket: each is single use
    asyncio.run(go())


def test_a_refused_connect_waits_its_retry_after_then_backs_off():
    async def go():
        conn = FakeConnect(Refused(429), Refused(503), FakeSocket())
        w, acc, stub, dms = bridged(connect=conn)
        stub.ticket_busy = [3]  # the first ticket: a 429 with Retry-After: 3
        t, ct = await login(w, "tfx", "tx-pw-1")
        await until(lambda: t.id in dms.live, "the socket up")
        # 3 s (its Retry-After), then 2 and 4 (a 429 with none, a 503), doubling from 1
        assert dms.fake_clock.waits == [3.0, 2.0, 4.0]
        assert len(conn.calls) == 3
    asyncio.run(go())


def test_a_burst_of_notifications_is_a_couple_of_looks_and_every_message_arrives():
    async def go():
        sock = FakeSocket()
        w, acc, stub, dms = bridged(connect=FakeConnect(sock))
        conv = stub.conv_between("dora", "tfx")
        t, ct = await login(w, "tfx", "tx-pw-1")
        await until(lambda: t.id in dms.live, "the socket up")
        await looked(dms)
        ct.take()
        lists = lambda: sum(1 for r in stub.requests  # noqa: E731
                            if r.url.path == "/social/dm/conversations" and r.method == "GET")
        before = lists()
        # 70 DMs in one conversation, and a notification for each: more than a page (50)
        for i in range(70):
            stub.write(conv, "dora", f"m{i}", "2026-12-13T10:%02d:%02d" % (i // 60, i % 60))
            sock.push(note(stub.uid("tfx"), conv["id"]))
        await until(lambda: not dms.waking, "the passes done")
        await looked(dms)
        await settle()
        assert ct.take() == [f"$To: tfx From: dora $<dora> m{i}|" for i in range(70)]
        assert lists() - before <= 2
    asyncio.run(go())


def test_a_socket_closed_at_once_backs_off_as_a_refusal():
    async def go():
        flaps = []
        for _ in range(8):
            f = FakeSocket()
            f.drop()  # TX.WTF accepts it, then closes it at once
            flaps.append(f)
        conn = FakeConnect(*flaps)
        w, acc, stub, dms = bridged(connect=conn)
        t, ct = await login(w, "tfx", "tx-pw-1")
        await until(lambda: len(conn.calls) == 9, "the ninth connect")
        assert dms.fake_clock.waits[:8] == [1.0, 2.0, 4.0, 8.0, 16.0, 32.0, 60.0, 60.0]
    asyncio.run(go())


def test_a_conversation_the_first_look_didnt_list_keeps_its_older_messages_back():
    async def go():
        w, acc, stub, dms = bridged()
        # one beyond the list's first 50 at the first look, with a message from before it
        later = stub.conv_between("mary", "tfx")
        stub.write(later, "mary", "from before", "2026-12-13T08:30:00")
        stub.unlisted.add(later["id"])
        listed = stub.conv_between("dora", "tfx")
        stub.write(listed, "dora", "listed", "2026-12-13T09:00:00")
        t, ct = await login(w, "tfx", "tx-pw-1")
        await looked(dms)
        assert dms.floor[t.key] == listed["messages"][-1]["id"]  # the newest DM id then
        ct.take()
        stub.unlisted.clear()
        stub.write(later, "mary", "from now", "2026-12-13T09:30:00")
        assert await dms.look(t) == 1
        assert ct.take() == ["$To: tfx From: mary $<mary> from now|"]
    asyncio.run(go())


def test_the_floor_is_the_newest_id_when_the_last_messages_share_a_second():
    async def go():
        w, acc, stub, dms = bridged()
        # created_at is whole seconds on SQLite and MySQL: TX.WTF's limit=1 gets either of these
        conv = stub.conv_between("dora", "tfx")
        stub.write(conv, "dora", "one", "2026-12-13T09:00:00")
        stub.write(conv, "dora", "two", "2026-12-13T09:00:00")
        t, ct = await login(w, "tfx", "tx-pw-1")
        await looked(dms)
        assert dms.floor[t.key] == conv["messages"][-1]["id"]
        ct.take()
        stub.write(conv, "dora", "three", "2026-12-13T09:05:00")
        assert await dms.look(t) == 1  # "two" came before the login: in the app, not here
        assert ct.take() == ["$To: tfx From: dora $<dora> three|"]
    asyncio.run(go())


def test_new_is_by_id_whatever_the_times_text_sorts_as():
    async def go():
        w, acc, stub, dms = bridged()
        conv = stub.conv_between("dora", "tfx")
        stub.write(conv, "dora", "first", "2026-12-13T10:00:00")
        t, ct = await login(w, "tfx", "tx-pw-1")
        await looked(dms)
        ct.take()
        # the same second as the last message's time, written as it was
        stub.write(conv, "tfx", "mine", "2026-12-13T10:00:01")
        stub.write(conv, "dora", "same second", "2026-12-13T10:00:01")
        assert await dms.look(t) == 1
        assert ct.take() == ["$To: tfx From: dora $<dora> same second|"]
        # after one with a fraction, one without, and one with an offset: each sorts before it
        stub.write(conv, "dora", "with a fraction", "2026-12-13T10:00:02.500000")
        assert await dms.look(t) == 1
        stub.write(conv, "dora", "no fraction", "2026-12-13T10:00:02")
        assert await dms.look(t) == 1
        stub.write(conv, "dora", "an offset", "2026-12-13T10:00:02+00:00")
        assert await dms.look(t) == 1
        assert ct.take() == ["$To: tfx From: dora $<dora> with a fraction|",
                             "$To: tfx From: dora $<dora> no fraction|",
                             "$To: tfx From: dora $<dora> an offset|"]
        assert await dms.look(t) == 0
    asyncio.run(go())


def test_with_the_socket_up_the_tick_looks_once_a_minute_and_a_4001_stops_it():
    async def go():
        sock = FakeSocket()
        conn = FakeConnect(sock)
        w, acc, stub, dms = bridged(connect=conn)
        t, ct = await login(w, "tfx", "tx-pw-1")
        await until(lambda: t.id in dms.live, "the socket up")
        await looked(dms)
        assert not dms.due(t)  # it was just looked at (its connect's catch-up)
        dms.fake_clock.t += 61
        assert dms.due(t)
        sock.drop(4001)  # its session revoked: no reconnect, and the tick polls again
        await until(lambda: t.id not in dms.sockets, "the socket stopped")
        assert len(conn.calls) == 1 and dms.due(t)
        # a login with no socket (none here) is due at every tick
        w2, acc2, stub2, dms2 = bridged()
        t2, ct2 = await login(w2, "tfx", "tx-pw-1")
        await looked(dms2)
        assert dms2.connect is None and not dms2.sockets and dms2.due(t2)
        w2.hub.close(t2, "bye")
        # leaving closes the socket
        sock3 = FakeSocket()
        w3, acc3, stub3, dms3 = bridged(connect=FakeConnect(sock3))
        t3, ct3 = await login(w3, "tfx", "tx-pw-1")
        await until(lambda: t3.id in dms3.live, "the socket up")
        task = dms3.sockets[t3.id]
        w3.hub.close(t3, "bye")
        await until(lambda: task.done(), "the socket closed")
        assert not dms3.sockets and t3.id not in dms3.live
    asyncio.run(go())


def test_a_pm_between_two_logins_is_their_conversation_and_reaches_the_other_once():
    async def go():
        w, acc, stub, dms = bridged()
        t, ct = await login(w, "tfx", "tx-pw-1")
        d, cd = await login(w, "dora", "dora-pw-1", ip="10.0.0.8")
        await dms.look(t)  # the first looks take things as they are
        await dms.look(d)
        ct.take(), cd.take()
        w.send(t, "$To: dora From: tfx $<tfx> hello &#36;5|")
        await settle()
        (conv,) = stub.convs.values()
        assert [(m["sender"], m["content"]) for m in conv["messages"]] == [("tfx", "hello $5")]
        assert cd.take() == ["$To: dora From: tfx $<tfx> hello &#36;5|"]  # once TX.WTF took it
        assert await dms.look(d) == 0  # dora's own look skips what the hub posted
        # dora answers in the app: TX.WTF has it, and tfx's look brings it as a $To:
        stub.write(conv, "dora", "hi | there", "2026-12-12T11:00:00")
        assert await dms.look(t) == 1
        assert ct.take() == ["$To: tfx From: dora $<dora> hi &#124; there|"]
        assert await dms.look(t) == 0
    asyncio.run(go())


def test_the_first_look_is_at_the_login_so_what_comes_after_it_arrives(caplog):
    async def go():
        caplog.set_level("INFO", logger="sublevels.txwtf_dms")
        w, acc, stub, dms = bridged()
        conv = stub.conv_between("dora", "tfx")
        stub.write(conv, "dora", "while you were away", "2026-12-12T09:00:00")
        t, ct = await login(w, "tfx", "tx-pw-1")  # its first look, now: taken as it is
        await looked(dms)
        assert t.key in dms.seen
        assert "txwtf dms: tfx's conversations taken as they are (1)" in caplog.text
        ct.take()
        # before any tick: it isn't taken as already there
        stub.write(conv, "dora", "just after", "2026-12-12T09:00:05")
        assert await dms.look(t) == 1
        assert ct.take() == ["$To: tfx From: dora $<dora> just after|"]
    asyncio.run(go())


def test_a_conversation_that_couldnt_be_read_is_read_again(caplog):
    async def go():
        caplog.set_level("INFO", logger="sublevels.txwtf_dms")
        w, acc, stub, dms = bridged()
        conv = stub.conv_between("dora", "tfx")
        t, ct = await login(w, "tfx", "tx-pw-1")
        await looked(dms)
        ct.take()
        # its last message moved, but its messages get a 429 (TX.WTF's budget is per address)
        stub.refuse[f"/social/dm/conversations/{conv['id']}/messages"] = 429
        stub.write(conv, "dora", "are you there", "2026-12-12T16:00:00")
        assert await dms.look(t) == 0 and ct.take() == []
        assert f"txwtf dms: tfx's look at conversation {conv['id']} got 429" in caplog.text
        stub.refuse.clear()
        assert await dms.look(t) == 1  # not taken as read: it comes now
        assert ct.take() == ["$To: tfx From: dora $<dora> are you there|"]
        assert await dms.look(t) == 0
    asyncio.run(go())


def test_a_first_look_that_fails_leaves_the_next_one_first():
    async def go():
        w, acc, stub, dms = bridged()
        conv = stub.conv_between("dora", "tfx")
        stub.write(conv, "dora", "long ago", "2026-12-12T08:00:00")
        stub.refuse["/social/dm/conversations"] = 503
        t, ct = await login(w, "tfx", "tx-pw-1")  # its first look gets a 503
        await looked(dms)
        assert await dms.look(t) == 0  # and so does the next
        assert t.key not in dms.seen  # neither took anything as it is
        stub.refuse.clear()
        ct.take()
        assert await dms.look(t) == 0 and ct.take() == []  # this one takes them as they are
        stub.write(conv, "dora", "now", "2026-12-12T16:30:00")
        assert await dms.look(t) == 1
        assert ct.take() == ["$To: tfx From: dora $<dora> now|"]
    asyncio.run(go())


def test_a_block_on_txwtf_holds_on_nmdc():
    async def go():
        w, acc, stub, dms = bridged()
        stub.blocks.add(("dora", "tfx"))
        t, ct = await login(w, "tfx", "tx-pw-1")
        d, cd = await login(w, "dora", "dora-pw-1", ip="10.0.0.8")
        ct.take(), cd.take()
        w.send(t, "$To: dora From: tfx $<tfx> let me in|")
        await settle()
        assert cd.take() == []
        assert ct.take() == ["$To: tfx From: sublevels $<sublevels> Message to dora not sent: "
                             "You can't message this user.|"]
    asyncio.run(go())


def test_a_block_holds_in_a_conversation_they_already_have_and_an_empty_pm_is_refused_too():
    async def go():
        w, acc, stub, dms = bridged()
        stub.conv_between("tfx", "dora")
        stub.blocks.add(("dora", "tfx"))
        t, ct = await login(w, "tfx", "tx-pw-1")
        d, cd = await login(w, "dora", "dora-pw-1", ip="10.0.0.8")
        ct.take(), cd.take()
        w.send(t, "$To: dora From: tfx $<tfx> still me|")
        await settle()
        assert cd.take() == []
        assert ct.take() == ["$To: tfx From: sublevels $<sublevels> Message to dora not sent: "
                             "You can't message this user.|"]
        # an empty one is a 422 before the block is looked at: refused all the same, not delivered
        w.send(t, "$To: dora From: tfx $<tfx> |")
        await settle()
        assert cd.take() == []
        assert ct.take() == ["$To: tfx From: sublevels $<sublevels> Message to dora not sent: "
                             "tx.example refused it.|"]
        # any other 4xx too (a 429); only a 5xx is the site away, delivered as before DM3, unkept
        stub.blocks.clear()
        stub.status = 429
        w.send(t, "$To: dora From: tfx $<tfx> too fast|")
        await settle()
        assert cd.take() == []
        assert ct.take() == ["$To: tfx From: sublevels $<sublevels> Message to dora not sent: "
                             "Slow down.|"]
        stub.status = 503
        w.send(t, "$To: dora From: tfx $<tfx> it's down|")
        await settle()
        assert cd.take() == ["$To: dora From: tfx $<tfx> it's down|"]
        assert ct.take() == []
    asyncio.run(go())


def test_a_401_is_the_senders_session_not_a_refusal():
    async def go():
        w, acc, stub, dms = bridged()
        t, ct = await login(w, "tfx", "tx-pw-1")
        d, cd = await login(w, "dora", "dora-pw-1", ip="10.0.0.8")
        ct.take(), cd.take()
        # the session holds (GET /user/ says so): this route refused this one
        token = t.grant.token
        user = stub.tokens.pop(token)
        real_route = stub.route
        stub.route = lambda r: (real_route(r) if r.url.path != "/user/" else
                                httpx.Response(200, json=stub.user_json(user)))
        w.send(t, "$To: dora From: tfx $<tfx> one|")
        await settle()
        assert cd.take() == []
        assert ct.take() == ["$To: tfx From: sublevels $<sublevels> Message to dora not sent: "
                             "Not authenticated.|"]
        assert t.state != "closed"
        # the session ended: it says so, and the login closes as the accounts' re-check would
        stub.route = real_route
        w.send(t, "$To: dora From: tfx $<tfx> two|")
        await settle()
        assert not any(x.startswith("$To:") for x in cd.take())  # only tfx's $Quit
        got = ct.take()
        assert got[0] == ("$To: tfx From: sublevels $<sublevels> Message to dora not sent: your "
                          "session on tx.example ended.|")
        assert any("Your session on tx.example ended. Reconnect to sign in again." in x for x in got)
        assert t.state == "closed" and t.key not in dms.seen
        assert not any("they don't take" in x for x in got)
    asyncio.run(go())


def test_an_account_not_on_the_hub_gets_it_in_their_conversation():
    async def go():
        w, acc, stub, dms = bridged()
        acc.host = "tx.example"
        t, ct = await login(w, "tfx", "tx-pw-1")
        ct.take()
        w.send(t, "$To: mary From: tfx $<tfx> when you're back|")
        w.send(t, "$To: mary From: tfx $<tfx> and again|")
        await settle()
        (conv,) = stub.convs.values()
        assert conv["members"] == ["tfx", "mary"]
        assert [m["content"] for m in conv["messages"]] == ["when you're back", "and again"]
        # said once, not for every message
        assert ct.take() == ["$To: tfx From: sublevels $<sublevels> mary isn't on the hub: your "
                             "message is in your conversation on tx.example.|"]
        w.send(t, "$To: nobody From: tfx $<tfx> hi|")  # no such account, no such user
        await settle()
        assert ct.take() == ["$To: tfx From: sublevels $<sublevels> nobody is not online.|"]
    asyncio.run(go())


def test_a_reply_goes_to_whoever_wrote_not_to_a_guest_with_the_shown_name():
    async def go():
        w, acc, stub, dms = bridged()
        stub.users["a b"] = {"id": 6, "password": "ab-pw-1", "is_admin": False, "groups": [],
                             "2fa": False}  # TX.WTF 0.7.2 doesn't check a username's characters
        t, ct = await login(w, "tfx", "tx-pw-1")
        g, cg = await login(w, "a_b", None, ip="10.0.0.9")  # a guest: "a_b" isn't reserved
        w.send(g, "$Version 1,0091|", myinfo("a_b"))
        await dms.look(t)
        ct.take(), cg.take()
        w.send(t, "$To: a_b From: tfx $<tfx> hi guest|")  # nothing shown yet: the guest's
        await settle()
        assert cg.take() == ["$To: a_b From: tfx $<tfx> hi guest|"] and stub.convs == {}
        # "a b" writes in the app, and tfx is shown it from a_b: the nick it can be
        conv = stub.conv_between("a b", "tfx")
        stub.write(conv, "a b", "it's me", "2026-12-12T14:00:00")
        assert await dms.look(t) == 1
        assert ct.take() == ["$To: tfx From: a_b $<a_b> it's me|"]
        # the answer goes to "a b", whom it came from; the guest gets nothing
        w.send(t, "$To: a_b From: tfx $<tfx> back to you|")
        await settle()
        assert [m["content"] for m in conv["messages"]] == ["it's me", "back to you"]
        assert cg.take() == []
        assert ct.take() == ["$To: tfx From: sublevels $<sublevels> a_b here isn't the a_b who "
                             "wrote to you: your message is in your conversation with them on "
                             "tx.example.|"]
        # the site away: still not the guest's
        stub.fail = True
        w.send(t, "$To: a_b From: tfx $<tfx> and again|")
        await settle()
        assert cg.take() == []
        assert ct.take() == ["$To: tfx From: sublevels $<sublevels> Message to a_b not sent: "
                             "tx.example didn't answer.|"]
        assert dms.bridges(t, "a_b", "a_b") and dms.account_of("a_b", t) == "6"
        assert dms.account_of("a_b") == ""  # for anyone else, the guest's name as before
    asyncio.run(go())


def test_a_look_while_the_hubs_post_is_under_way_leaves_it_for_the_next():
    async def go():
        w, acc, stub, dms = bridged()
        conv = stub.conv_between("tfx", "dora")
        t, ct = await login(w, "tfx", "tx-pw-1")
        d, cd = await login(w, "dora", "dora-pw-1", ip="10.0.0.8")
        await dms.look(t)
        await dms.look(d)
        ct.take(), cd.take()
        gate = asyncio.Event()  # TX.WTF has the message; its answer, with the id, isn't back
        stub.gates[("POST", f"/social/dm/conversations/{conv['id']}/messages")] = gate
        w.send(t, "$To: dora From: tfx $<tfx> in flight|")
        await settle()
        assert [m["content"] for m in conv["messages"]] == ["in flight"]
        assert await dms.look(d) == 0 and cd.take() == []
        gate.set()
        await settle()
        assert cd.take() == ["$To: dora From: tfx $<tfx> in flight|"]  # once
        assert await dms.look(d) == 0 and cd.take() == []
        assert dms.inflight == {}
    asyncio.run(go())


def test_an_account_the_reserved_list_doesnt_hold_yet_is_asked_of_txwtf():
    async def go():
        w, acc, stub, dms = bridged()
        stub.users["newbie"] = {"id": 7, "password": "nb-pw-1", "is_admin": False, "groups": [],
                                "2fa": False}  # made after the hub read the list (it's read 2 s on)
        assert not w.hub.reserved.holds("newbie")
        t, ct = await login(w, "tfx", "tx-pw-1")
        g, cg = await login(w, "visitor", None, ip="10.0.0.9")
        w.send(g, "$Version 1,0091|", myinfo("visitor"))
        await looked(dms)
        ct.take(), cg.take()
        w.send(t, "$To: newbie From: tfx $<tfx> welcome|")
        await settle()
        (conv,) = stub.convs.values()
        assert conv["members"] == ["tfx", "newbie"]
        assert [m["content"] for m in conv["messages"]] == ["welcome"]
        assert ct.take() == ["$To: tfx From: sublevels $<sublevels> newbie isn't on the hub: your "
                             "message is in your conversation on tx.example.|"]
        w.send(g, "$To: newbie From: visitor $<visitor> hi|")  # a guest has no TX.WTF session
        await settle()
        assert cg.take() == ["$To: visitor From: sublevels $<sublevels> newbie is not online.|"]
        assert len(stub.convs) == 1
    asyncio.run(go())


def test_an_encrypted_conversation_is_never_bridged():
    async def go():
        w, acc, stub, dms = bridged()
        conv = stub.conv_between("tfx", "dora", encrypted=True)
        t, ct = await login(w, "tfx", "tx-pw-1")
        d, cd = await login(w, "dora", "dora-pw-1", ip="10.0.0.8")
        await dms.look(t)
        ct.take(), cd.take()
        w.send(t, "$To: dora From: tfx $<tfx> plain on NMDC|")
        await settle()
        assert conv["messages"] == []  # nothing plaintext in it
        assert cd.take() == ["$To: dora From: tfx $<tfx> plain on NMDC|"]  # NMDC is NMDC's
        assert "end-to-end encrypted" in ct.take()[0]
        # a message in it from the app: announced, its text never on NMDC
        stub.write(conv, "dora", "sealed text", "2026-12-12T12:00:00")
        assert await dms.look(t) == 1
        (line,) = ct.take()
        assert "dora wrote to you, end-to-end encrypted: read it in the app" in line
        assert "sealed text" not in line
    asyncio.run(go())


def test_to_an_app_user_with_an_account_it_goes_to_txwtf_not_a_room_dm():
    async def go():
        w, acc, stub, dms = bridged()
        w.hub.set_participants([Participant("mary_app", "proxy:mary", "sublevels", proxy=True,
                                            account="4")])
        t, ct = await login(w, "tfx", "tx-pw-1")
        ct.take()
        w.send(t, "$To: mary_app From: tfx $<tfx> to your app|")
        await settle()
        (conv,) = stub.convs.values()
        assert conv["members"] == ["tfx", "mary"] and conv["messages"][0]["content"] == "to your app"
        assert ct.take() == []  # no bot line: the app reads it
        # her answer comes from the name the hub lists her by
        stub.write(conv, "mary", "got it", "2026-12-12T13:00:00")
        await dms.look(t)
        assert await dms.look(t) == 0
        stub.write(conv, "mary", "and this", "2026-12-12T13:00:05")
        assert await dms.look(t) == 1
        assert ct.take()[-1] == "$To: tfx From: mary_app $<mary_app> and this|"
    asyncio.run(go())


def test_without_txwtf_a_pm_goes_as_before_and_guests_are_untouched():
    async def go():
        w, acc, stub, dms = bridged()
        t, ct = await login(w, "tfx", "tx-pw-1")
        d, cd = await login(w, "dora", "dora-pw-1", ip="10.0.0.8")
        g, cg = await login(w, "visitor", None, ip="10.0.0.9")
        w.send(g, "$Version 1,0091|", myinfo("visitor"))
        ct.take(), cd.take(), cg.take()
        stub.fail = True  # TX.WTF away: delivered, unkept
        w.send(t, "$To: dora From: tfx $<tfx> still here|")
        await settle()
        assert cd.take() == ["$To: dora From: tfx $<tfx> still here|"]
        stub.fail = False
        w.send(g, "$To: dora From: visitor $<visitor> a guest's|")  # no TX.WTF session: as before
        await settle()
        assert cd.take() == ["$To: dora From: visitor $<visitor> a guest's|"]
        assert stub.convs == {}
        w.send(t, "$To: visitor From: tfx $<tfx> to a guest|")  # no TX.WTF identity: as before
        assert cg.take() == ["$To: visitor From: tfx $<tfx> to a guest|"]
        assert stub.convs == {}
    asyncio.run(go())


def test_a_login_that_leaves_takes_nothing_with_it_and_its_token_is_never_logged(caplog):
    async def go():
        w, acc, stub, dms = bridged()
        t, ct = await login(w, "tfx", "tx-pw-1")
        token = t.grant.token
        await dms.look(t)
        assert t.key in dms.seen
        w.hub.close(t, "bye")
        assert t.key not in dms.seen
        assert token not in caplog.text
        # a look under way when it left makes nothing of its again
        u, cu = await login(w, "dora", "dora-pw-1", ip="10.0.0.8")
        await dms.look(u)
        gate = asyncio.Event()
        stub.gates[("GET", "/social/dm/conversations")] = gate
        stub.write(stub.conv_between("tfx", "dora"), "tfx", "late", "2026-12-12T15:00:00")
        look = asyncio.get_running_loop().create_task(dms.look(u))
        await settle()
        w.hub.close(u, "bye")
        gate.set()
        assert await look == 0
        assert u.key not in dms.seen and u.key not in dms.shown and u.key not in dms.said
    asyncio.run(go())
