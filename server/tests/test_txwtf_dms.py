"""DM3a (docs/CLIENT_DMS.md): an NMDC user logged in with their TX.WTF password has their private
messages in the TX.WTF conversations between them and other accounts, the hub acting with the
session it holds for the login (nmdc/txwtf_dms.py). A stub TX.WTF answers at the HTTP level
(test_txwtf_accounts' StubTxwtf, with the DM routes added)."""

import asyncio
import json

import httpx

from nmdc_fakes import myinfo
from sublevels.nmdc.txwtf_dms import TxwtfDms
from sublevels.participants import Participant
from test_txwtf_accounts import StubTxwtf, hub, login, settle


class DmStub(StubTxwtf):
    """StubTxwtf, plus conversations: GET/POST /social/dm/conversations, their messages and
    participants, /user/by-username, and an encrypted conversation's messages."""

    def __init__(self):
        super().__init__()
        self.users["mary"] = {"id": 4, "password": "mary-pw-1", "is_admin": False, "groups": [],
                              "2fa": False}
        self.convs: dict[int, dict] = {}  # id -> {members, encrypted, messages: [...]}
        self.blocks: set[tuple[str, str]] = set()  # (blocker, blocked)
        self.next_msg = 1000
        self.fail = False  # TX.WTF away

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

    def write(self, conv, sender, content, at):
        self.next_msg += 1
        conv["messages"].append({"id": self.next_msg, "sender": sender, "content": content, "at": at})
        return self.next_msg

    def conv_json(self, c):
        at = [m["at"] for m in c["messages"]]
        return {"id": c["id"], "is_group": False, "name": None,
                "participant_1_id": self.uid(c["members"][0]),
                "participant_2_id": self.uid(c["members"][1]),
                "last_message_at": max(at) if at else None, "is_encrypted": c["encrypted"]}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.fail:
            raise httpx.ConnectError("away")
        path = request.url.path
        token = request.headers.get("authorization", "")[len("Bearer "):]
        user = self.tokens.get(token)
        parts = path.strip("/").split("/")
        if parts[:2] == ["user", "by-username"] and user:
            self.requests.append(request)
            name = parts[2].casefold()
            if name not in self.users:
                return httpx.Response(404, json={"detail": "User not found"})
            return httpx.Response(200, json={"id": self.uid(name), "username": name})
        if parts[:2] in (["social", "dm"], ["e2ee", "dm"]) and user:
            self.requests.append(request)
            if parts == ["social", "dm", "conversations"]:
                if request.method == "GET":
                    mine = [self.conv_json(c) for c in self.convs.values() if user in c["members"]]
                    return httpx.Response(200, json=mine)
                other = self.name_of(int(request.url.params["other_user_id"]))
                if (other, user) in self.blocks:
                    return httpx.Response(403, json={"detail": "This user doesn't take your "
                                                               "direct messages"})
                return httpx.Response(200, json=self.conv_json(self.conv_between(user, other)))
            c = self.convs[int(parts[3])]
            if parts[4:] == ["participants"]:
                return httpx.Response(200, json=[{"user_id": self.uid(m), "username": m}
                                                 for m in c["members"]])
            if parts[:2] == ["e2ee", "dm"]:
                return httpx.Response(200, json={"messages": [
                    {"id": m["id"], "sender_id": self.uid(m["sender"])}
                    for m in reversed(c["messages"])][:1]})
            if request.method == "GET":
                return httpx.Response(200, json=[
                    {"id": m["id"], "sender_id": self.uid(m["sender"]), "content": m["content"],
                     "created_at": m["at"]} for m in reversed(c["messages"])])
            if c["encrypted"]:
                return httpx.Response(409, json={"detail": "E2EEConversationEncrypted"})
            mid = self.write(c, user, json.loads(request.content)["content"], "2026-12-12T10:00:%02d"
                             % (len(c["messages"]) + 1))
            return httpx.Response(200, json={"id": mid})
        return super().__call__(request)


def bridged(**cfg):
    stub = DmStub()
    w, acc, stub = hub(stub, **cfg)
    w.hub.reserved = acc.names
    w.hub.txwtf_dms = TxwtfDms(w.hub, acc)
    return w, acc, stub, w.hub.txwtf_dms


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
                             "This user doesn't take your direct messages.|"]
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
    asyncio.run(go())
