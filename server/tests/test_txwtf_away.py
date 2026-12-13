"""DM3b's third part (docs/CLIENT_DMS.md §2): what came while a TX.WTF login was away. Its first
look PMs each conversation's unread count, from TX.WTF's own ``unread_count`` (0.7.3 on), and
``+dms`` replays the unread messages from before it, the last 5 of each conversation and 50 in all,
marking a conversation read only once all of its unread messages came. On TX.WTF 0.7.2, which has
no such fields, there are no counts and +dms says it needs a newer one (nmdc/txwtf_dms.py)."""

import asyncio

from nmdc_fakes import myinfo
from sublevels.nmdc import txwtf_dms
from test_txwtf_accounts import login, settle
from test_txwtf_dms import bridged, looked, until

BOT = "$To: tfx From: sublevels $<sublevels> "


def away(read_state=True):
    w, acc, stub, dms = bridged()
    stub.read_state = read_state
    return w, acc, stub, dms


async def dms_command(w, dms, s):
    w.send(s, f"$To: sublevels From: {s.nick} $<{s.nick}> +dms|")
    await settle()
    await until(lambda: s.id not in dms.replaying, "the replay")
    await settle()


def test_the_login_is_told_what_came_while_it_was_away():
    async def go():
        w, acc, stub, dms = away()
        mary = stub.conv_between("mary", "tfx")
        stub.write(mary, "tfx", "my last one", "2026-12-13T08:00:00")  # theirs only count
        stub.write(mary, "mary", "got it", "2026-12-13T08:30:00")
        dora = stub.conv_between("dora", "tfx")  # the most recent, listed first
        stub.write(dora, "dora", "are you there?", "2026-12-13T09:00:00")
        stub.write(dora, "dora", "hello?", "2026-12-13T09:01:00")
        t, ct = await login(w, "tfx", "tx-pw-1")
        await looked(dms)
        await settle()
        lines = [x for x in ct.take() if x.startswith(BOT)]
        assert lines == [BOT + "While you were away: dora (2), mary (1). Type +dms to have them "
                         "here (the last 5 of each, 50 in all), or read them in the app.|"]
        assert stub.reads == []  # telling marks nothing read
    asyncio.run(go())


def test_dms_replays_them_and_marks_read_what_came():
    async def go():
        w, acc, stub, dms = away()
        mary = stub.conv_between("mary", "tfx")
        stub.write(mary, "mary", "got it", "2026-12-13T08:30:00")
        dora = stub.conv_between("dora", "tfx")  # the most recent, listed first
        stub.write(dora, "dora", "are you there?", "2026-12-13T09:00:00")
        stub.write(dora, "dora", "hello?", "2026-12-13T09:01:00")
        t, ct = await login(w, "tfx", "tx-pw-1")
        await looked(dms)
        ct.take()
        await dms_command(w, dms, t)
        assert ct.take() == ["$To: tfx From: dora $<dora> are you there?|",
                             "$To: tfx From: dora $<dora> hello?|",
                             "$To: tfx From: mary $<mary> got it|",
                             BOT + "3 unread messages here, marked read.|"]
        assert sorted(stub.reads) == sorted([("tfx", dora["id"]), ("tfx", mary["id"])])
        assert stub.unread(dora, "tfx") == 0 and stub.unread(mary, "tfx") == 0
        await dms_command(w, dms, t)
        assert ct.take() == [BOT + "No unread private messages.|"]
    asyncio.run(go())


def test_messages_in_one_second_all_come_in_order():
    async def go():
        w, acc, stub, dms = away()
        dora = stub.conv_between("dora", "tfx")
        for text in ("one", "two", "three"):  # whole seconds: TX.WTF lists these in no order
            stub.write(dora, "dora", text, "2026-12-13T09:00:00")
        t, ct = await login(w, "tfx", "tx-pw-1")
        await looked(dms)
        ct.take()
        await dms_command(w, dms, t)
        assert ct.take() == ["$To: tfx From: dora $<dora> one|",
                             "$To: tfx From: dora $<dora> two|",
                             "$To: tfx From: dora $<dora> three|",
                             BOT + "3 unread messages here, marked read.|"]
        assert stub.reads == [("tfx", dora["id"])]
    asyncio.run(go())


def test_only_the_unread_ones_not_what_was_read_in_the_app():
    async def go():
        w, acc, stub, dms = away()
        dora = stub.conv_between("dora", "tfx")
        stub.write(dora, "dora", "read already", "2026-12-13T08:00:00")
        dora["unread"]["tfx"] = 0  # read in the app
        stub.write(dora, "tfx", "a reply", "2026-12-13T08:10:00")
        stub.write(dora, "dora", "new one", "2026-12-13T09:00:00")
        stub.write(dora, "dora", "new two", "2026-12-13T09:01:00")
        t, ct = await login(w, "tfx", "tx-pw-1")
        await looked(dms)
        ct.take()
        await dms_command(w, dms, t)
        assert ct.take() == ["$To: tfx From: dora $<dora> new one|",
                             "$To: tfx From: dora $<dora> new two|",
                             BOT + "2 unread messages here, marked read.|"]
    asyncio.run(go())


def test_past_5_a_conversation_it_isnt_marked_read():
    async def go():
        w, acc, stub, dms = away()
        dora = stub.conv_between("dora", "tfx")
        for i in range(7):
            stub.write(dora, "dora", f"m{i}", f"2026-12-13T09:0{i}:00")
        t, ct = await login(w, "tfx", "tx-pw-1")
        await looked(dms)
        ct.take()
        await dms_command(w, dms, t)
        assert ct.take() == [f"$To: tfx From: dora $<dora> m{i}|" for i in range(2, 7)] + [
            BOT + "\r\n5 unread messages here.\r\ndora: the last 5 of 7 here, the rest unread "
            "in the app\r\n|"]
        assert stub.reads == [] and stub.unread(dora, "tfx") == 7
    asyncio.run(go())


def test_50_in_all(monkeypatch):
    async def go():
        monkeypatch.setattr(txwtf_dms, "REPLAY_ALL", 3)
        w, acc, stub, dms = away()
        dora = stub.conv_between("dora", "tfx")
        stub.write(dora, "dora", "d1", "2026-12-13T09:00:00")
        stub.write(dora, "dora", "d2", "2026-12-13T09:01:00")
        mary = stub.conv_between("mary", "tfx")
        stub.write(mary, "mary", "a1", "2026-12-13T09:02:00")
        stub.write(mary, "mary", "a2", "2026-12-13T09:03:00")
        t, ct = await login(w, "tfx", "tx-pw-1")
        await looked(dms)
        ct.take()
        await dms_command(w, dms, t)
        got = ct.take()
        assert sum(1 for x in got if x.startswith("$To: tfx From: ") and not x.startswith(BOT)) == 3
        # the most recent conversation came in full; the other stopped at the cap
        assert ("tfx", mary["id"]) in stub.reads and ("tfx", dora["id"]) not in stub.reads
    asyncio.run(go())


def test_what_came_as_it_came_counts_as_sent():
    async def go():
        w, acc, stub, dms = away()
        dora = stub.conv_between("dora", "tfx")
        stub.write(dora, "dora", "before", "2026-12-13T09:00:00")
        t, ct = await login(w, "tfx", "tx-pw-1")
        await looked(dms)
        ct.take()
        stub.write(dora, "dora", "after the login", "2026-12-13T10:00:00")
        assert await dms.look(t) == 1  # handed on as it came: still unread in TX.WTF
        ct.take()
        await dms_command(w, dms, t)
        assert ct.take() == ["$To: tfx From: dora $<dora> before|",
                             BOT + "1 unread message here, marked read.|"]
        assert stub.reads == [("tfx", dora["id"])]
    asyncio.run(go())


def test_a_read_refused_is_tried_again_and_said_when_it_stays_refused():
    async def go():
        w, acc, stub, dms = away()
        dora = stub.conv_between("dora", "tfx")
        stub.write(dora, "dora", "hello?", "2026-12-13T09:00:00")
        t, ct = await login(w, "tfx", "tx-pw-1")
        await looked(dms)
        ct.take()
        read = f"/social/dm/conversations/{dora['id']}/read"
        # a 429 (the write budget per address), gone by the time it's tried again
        stub.refuse[read] = 429
        dms.fake_clock.on_sleep = stub.refuse.clear
        await dms_command(w, dms, t)
        assert ct.take() == ["$To: tfx From: dora $<dora> hello?|",
                             BOT + "1 unread message here, marked read.|"]
        assert stub.reads == [("tfx", dora["id"])] and dms.fake_clock.waits == [1.0]
        # one that stays refused isn't said to be read
        stub.write(dora, "dora", "still there?", "2026-12-13T09:10:00")
        dms.floor[t.key] = dora["messages"][-1]["id"]  # as if from before the login
        dms.fake_clock.on_sleep = None
        stub.refuse[read] = 429
        await dms_command(w, dms, t)
        assert ct.take() == ["$To: tfx From: dora $<dora> still there?|",
                             BOT + "\r\n1 unread message here.\r\ndora: not marked read just now, "
                             "still unread in the app\r\n|"]
        assert stub.reads == [("tfx", dora["id"])] and stub.unread(dora, "tfx") == 1
    asyncio.run(go())


def test_a_locked_one_is_skipped_and_its_conversation_stays_unread():
    async def go():
        w, acc, stub, dms = away()
        dora = stub.conv_between("dora", "tfx")
        stub.write(dora, "dora", "free", "2026-12-13T09:00:00")
        stub.write(dora, "dora", "paid", "2026-12-13T09:01:00", locked=True)
        t, ct = await login(w, "tfx", "tx-pw-1")
        await looked(dms)
        ct.take()
        await dms_command(w, dms, t)
        got = ct.take()
        assert got[0] == "$To: tfx From: dora $<dora> free|"
        assert not any("paid" in x for x in got) and stub.reads == []
    asyncio.run(go())


def test_on_txwtf_0_7_2_no_counts_and_dms_says_why():
    async def go():
        w, acc, stub, dms = away(read_state=False)
        dora = stub.conv_between("dora", "tfx")
        stub.write(dora, "dora", "hello?", "2026-12-13T09:00:00")
        t, ct = await login(w, "tfx", "tx-pw-1")
        await looked(dms)
        await settle()
        assert not any("While you were away" in x for x in ct.take())
        await dms_command(w, dms, t)
        assert ct.take() == [BOT + "+dms needs a newer TX.WTF on tx.example.|"]
    asyncio.run(go())


def test_dms_is_for_logins_and_in_their_help_only():
    async def go():
        w, acc, stub, dms = away()
        t, ct = await login(w, "tfx", "tx-pw-1")
        g, cg = await login(w, "visitor", None, ip="10.0.0.9")
        w.send(g, "$Version 1,0091|", myinfo("visitor"))
        await looked(dms)
        ct.take(), cg.take()
        w.send(g, "$To: sublevels From: visitor $<visitor> +dms|")
        await settle()
        assert cg.take() == ["$To: visitor From: sublevels $<sublevels> +dms is for TX.WTF "
                             "accounts: log in with your TX.WTF password to have your unread "
                             "private messages here.|"]
        w.send(g, "$To: sublevels From: visitor $<visitor> +help|")
        w.send(t, "$To: sublevels From: tfx $<tfx> +help|")
        await settle()
        assert "+dms" not in "".join(cg.take())
        assert "+dms  your unread private messages from TX.WTF, here: the last 5 of each " \
               "conversation, 50 in all" in "".join(ct.take())
    asyncio.run(go())


def test_dms_before_the_first_look_says_to_try_again():
    async def go():
        w, acc, stub, dms = away()
        dora = stub.conv_between("dora", "tfx")
        stub.write(dora, "dora", "hello?", "2026-12-13T09:00:00")
        t, ct = await login(w, "tfx", "tx-pw-1")
        await looked(dms)
        ct.take()
        dms.floor.pop(t.key)  # as if its first look hadn't been read yet
        await dms_command(w, dms, t)
        assert ct.take() == [BOT + "Your private messages from TX.WTF aren't read yet: try +dms "
                             "again in a moment.|"]
        assert stub.reads == []
    asyncio.run(go())


def test_dms_is_under_the_pm_rate():
    async def go():
        w, acc, stub, dms = away()
        t, ct = await login(w, "tfx", "tx-pw-1")
        await looked(dms)
        ct.take()

        class Shut:
            def allow(self, now):
                return False
        t.pm_rate = Shut()
        w.send(t, "$To: sublevels From: tfx $<tfx> +dms|")
        await settle()
        assert ct.take() == [BOT + "Message not sent: you are sending too fast.|"]
    asyncio.run(go())
