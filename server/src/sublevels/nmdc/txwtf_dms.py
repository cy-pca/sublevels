"""NMDC private messages as TX.WTF conversations, for NMDC users logged in with their TX.WTF
password (DM3a, docs/CLIENT_DMS.md; CALLS.md §4, C-D5: one set of DMs, TX.WTF's conversations the
store). The hub already holds each such login's session (txwtf_accounts.Grant, memory only), and
it acts with it here as that user, through TX.WTF's own HTTP API:

- **Out.** A ``$To:`` from such a login to someone with a TX.WTF account goes into the TX.WTF
  conversation between them (``POST /social/dm/conversations?other_user_id=``, then ``POST
  .../messages``). That someone is an NMDC user who logged in the same way, a relay client whose
  own calls act as an account (its row's ``account``), a DC proxy, or an account not on the hub
  (a TX.WTF username, looked up with ``GET /user/by-username/``, whether or not the hub's list of
  usernames has it yet: Hub._to asks for any name it would say "not online" to). An NMDC
  recipient online gets the ``$To:`` too, once TX.WTF has taken it, so its blocks and DM settings
  hold on NMDC as well: any 4xx is a refusal, the bot's line instead, and nothing is delivered (a
  403 is a block or the recipient's DM settings, a 422 an empty message). A 401 is the sender's
  session, not a refusal: asked again (``GET /user/``), an ended one closes the login as the
  accounts' re-check would.
  TX.WTF away (no answer, or a 5xx), it goes to an online recipient as before DM3, unkept. An app
  user reads it in the app's Messages (DM1), which reads TX.WTF.
- **In.** A look reads the login's conversations (``GET /social/dm/conversations``); one whose
  ``last_message_at`` moved has its new messages, from anyone but the user, sent to the NMDC
  client as ``$To:`` from the sender's name as the hub lists them (an online user's nick, a
  relay client's name), else their TX.WTF username. New is by id, never by time: TX.WTF's DM ids
  increase (one table for every conversation), so each conversation keeps the highest id handed
  on or seen (``marks``), and ``last_message_at`` only says that something changed (its text
  isn't ordered: a time with no fraction, or with "+00:00", sorts before one with). Messages
  are read and sent by id too: TX.WTF gives a page of the newest by ``created_at``, the oldest
  first, and its ``created_at`` is the database's now(), whole seconds on SQLite and MySQL, so
  messages in one second come in no order (``_pages``). The first look, at the login
  (``opened``), takes the conversations as they are: its ``floor`` is the newest DM id then (the
  highest in a page of the most recent plain conversation, which TX.WTF lists first), and every
  conversation, one it didn't list (beyond the first 50) included, starts from it. What came
  while the user was away is in the app, and what comes after the login reaches them.
- **When to look (DM3b).** Each login holds an event socket (``/ws/events``, its channels
  ``notifications.user.<id>`` and, for calls, ``events.user.<id>``, a single-use ``POST
  /ws/ticket`` per connect), where TX.WTF
  notifies every new DM to its recipient. A DM's notification is a look now, and again after
  ``RETRY`` when its conversation hadn't moved: TX.WTF sends the notification before it commits
  the message. A login has one such pass at a time: notifications during one make one more pass
  after it, so a burst of DMs is a couple of looks, not one each on the recipient's budget. A
  look reads a conversation's new messages ``PAGE`` at a time, back to the last it read (at most
  ``PAGES`` pages). A login whose socket is up is also looked at every ``FALLBACK`` seconds, and
  once after each connect, for what came while it was down; one without (no ``websockets``
  here, or the socket down) every ``POLL`` seconds, as before. Connects are ``STAGGER`` apart,
  since TX.WTF limits handshakes per address, and a refused one (a 429: its ``Retry-After``, else
  doubling to ``BACKOFF_MAX``) waits, as does one closed within ``UP_MIN`` seconds of opening (a
  flapping socket). A close for the session's end (4001) stops the socket: the accounts'
  re-check closes the login.
- **What came while away (DM3b), for logins only.** The first look PMs each conversation's
  unread count, from TX.WTF's own ``unread_count`` (with ``last_read_at``, 0.7.3 on), and ``+dms``
  replays the unread messages from before it as ``$To:``: the last ``REPLAY_PER`` of each
  conversation, ``REPLAY_ALL`` in all, under the PM rate, locked and encrypted ones only
  counted. A conversation is marked read only when every unread message in it came here (then,
  or as it came). A TX.WTF without those fields (0.7.2): no counts, and ``+dms`` says it needs a
  newer one. A guest's session starts empty.
- **Whose address.** Every call for a login (its DM calls, its ticket, its socket's handshake)
  carries the login's own address in ``X-Forwarded-For``, as its login did: TX.WTF trusts it
  from loopback and private addresses and charges each login's requests to its own address, not
  all of them to the hub's (CLIENT_DMS's known limit, #208).
- **A reply goes to whoever wrote.** Each name a ``From:`` showed is kept per login (``shown``)
  with the TX.WTF user behind it, and a ``$To:`` to that name goes to that user first. A
  username that isn't a nick as it is (``nick_safe``) is shown changed, and someone else on the
  hub may hold the changed name: they get nothing.
- **Not twice.** The ids of the messages the hub posted are kept (``posted``): the recipient's
  own poll skips them, since it had them as ``$To:`` already. While a post into a conversation
  is under way (``inflight``) its id isn't known, so a look that reads that conversation then
  leaves it for the next.
- **End-to-end encrypted conversations** are never bridged (NMDC is plaintext, Joe 2026-12-11:
  refuse to encrypt one with an NMDC member, TX.WTF's side, DM3's E2EE guard). A post into one is
  refused (409): an online NMDC recipient still gets the ``$To:``, unkept, and the bot says so,
  once a conversation; a message that comes in one is only announced, "read it in the app".
- **Group conversations** aren't bridged (DM4: chatroom bots).
- **Calls (C4, CALLS.md §9's 3).** NMDC has no media, so no call is taken on NMDC. The
  event socket holds the user's own ``events.user.<id>`` too, where TX.WTF rings each member of a
  call. A login's ``call.ringing`` is a bot PM saying who calls and where to answer: the sublevels
  app, or the conversation on the site's web app. It never declines, since the account may answer
  on another device. ``call.answered_elsewhere`` (a decline on another device) or ``call.ended``
  then says "The call from <name> ended" when no device of theirs answered, and nothing when one
  did (an ``answered_elsewhere`` that accepted). An NMDC guest's TX.WTF guest is that NMDC
  session's alone, so no app can answer for it: the hub declines at once (``POST
  /calls/{id}/decline`` with the guest's session), so the caller isn't left ringing, and PMs that
  calls need the app. The caller is named as a DM's sender is (``name_for``), and a ``$To:`` to
  that name reaches them. A ring that came while the socket was down isn't seen.

The hub's guests and its own accounts (no TX.WTF session) are as before: ``$To:`` between NMDC
users, and room DMs to conference clients (and, with DM2, to app connections that read them). The
token is never logged.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import OrderedDict
from typing import Any
from urllib.parse import quote

from ..participants import nick_safe
from .codec import escape, unescape
from .hub import nick_key

log = logging.getLogger("sublevels.txwtf_dms")

POLL = 5.0  # seconds between the looks at each login's conversations, with no event socket up
FALLBACK = 60.0  # ... and with one up
RETRY = (0.5, 2.0)  # a DM's notification looked at again, after these, while it hadn't moved
STAGGER = 0.5  # seconds between two logins' socket connects
BACKOFF_MAX = 60.0  # the longest wait before a socket connects again
UP_MIN = 10.0  # seconds a socket stays open to count as having been up (else it backs off)
PAGE, PAGES = 50, 4  # a conversation's new messages read 50 at a time, at most 200 a look
REPLAY_PER, REPLAY_ALL = 5, 50  # +dms: the last 5 unread of each conversation, 50 in all
AWAY_LIST = 10  # conversations named in the login's "while you were away"
READ_WAIT = 10.0  # +dms: a read refused with a 429 is tried once more, after at most this
KEEP = 4096  # posted message ids kept, and names known
SHOWN = 256  # names a login was shown in a From:, kept per login
CALLS = 16  # calls a login was rung for, kept per login (what its bot said of each)
CALL_EVENTS = ("call.ringing", "call.answered_elsewhere", "call.ended")  # those the bot says
TIMEOUT = 5.0


def _json(r) -> Any:
    try:
        return r.json()
    except ValueError:
        return {}


def _ws_connect():
    """websockets' client connect, or None when this Python has no websockets."""
    try:
        from websockets.asyncio.client import connect
    except ImportError:
        return None
    return connect


def _retry_after(r) -> float:
    """A 429's ``Retry-After`` in seconds (at most BACKOFF_MAX), or 0 for none."""
    try:
        return min(max(float(r.headers.get("retry-after", "")), 0.0), BACKOFF_MAX)
    except (ValueError, AttributeError, TypeError):
        return 0.0


def _int(v) -> int:
    """A DM id as a number, 0 for none."""
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _detail(r) -> str:
    """A refusal's ``detail`` when it's a sentence (a 422's is a list of fields: none)."""
    d = _json(r)
    detail = d.get("detail") if isinstance(d, dict) else None
    return detail.strip().rstrip(".") if isinstance(detail, str) else ""


class TxwtfDms:
    """The bridge for ``hub`` (nmdc.Hub) over ``accounts`` (txwtf_accounts.TxwtfAccounts: its
    base URL, transport and host)."""

    def __init__(self, hub, accounts, *, poll: float = POLL, clock=time.monotonic,
                 sleep=asyncio.sleep, connect: Any = "websockets"):
        self.hub = hub
        self.accounts = accounts
        self.poll = poll
        self.clock = clock
        self.sleep = sleep
        # the event sockets' connect (websockets', by default), or None: no sockets, every look a
        # poll's
        self.connect = _ws_connect() if connect == "websockets" else connect
        self.sockets: dict[int, asyncio.Task] = {}  # session id -> its event socket's task
        self.live: set[int] = set()  # sessions (by id) whose socket is up
        self.looked_at: dict[int, float] = {}  # session id -> when its last look began
        self.look_locks: dict[int, asyncio.Lock] = {}  # session id -> one look at a time
        self.next_connect = 0.0  # when the next socket may connect (STAGGER)
        # session id -> the conversations notified since its wake-up pass began: one at a time
        self.waking: dict[int, set[str]] = {}
        # session key -> the newest DM id when its first look ran: older is what came while away
        self.floor: dict[str, int] = {}
        self.replaying: set[int] = set()  # sessions (by id) whose +dms is under way
        # session key -> conversation id -> the highest DM id handed on or seen in it
        self.marks: dict[str, dict[str, int]] = {}
        self.posted: OrderedDict[str, None] = OrderedDict()  # message ids the hub posted
        self.names: OrderedDict[str, str] = OrderedDict()  # TX.WTF user id -> username
        self.seen: dict[str, dict[str, str]] = {}  # session key -> conversation id -> last message at
        self.said: dict[str, set[str]] = {}  # session key -> what the bot said once (per target)
        # session key -> nick key of a name shown in a From: -> the TX.WTF user id behind it
        self.shown: dict[str, OrderedDict[str, str]] = {}
        self.inflight: dict[str, int] = {}  # conversation id -> the hub's posts into it under way
        # session key -> call id -> a call it was rung for (C4): its caller's name, whether a
        # device of theirs answered, whether the bot is done with it, and its ring said (an Event)
        self.calls: dict[str, OrderedDict[str, dict]] = {}
        self.failing: dict[int, int] = {}  # session id -> the status its looks last got, not a 200
        self.locks: dict[str, asyncio.Lock] = {}  # session key -> its posts, in order
        self.polling: set[int] = set()  # sessions (by id) with a look under way
        self.timer = None
        self.tasks: set[asyncio.Task] = set()

    # -- who -------------------------------------------------------------------------------------

    @staticmethod
    def grant(s):
        """``s``'s TX.WTF session: a login's (a Grant), else an NMDC guest's TX.WTF guest's
        (txwtf_guests.GuestGrant, DM3b); None for none."""
        g = getattr(s, "grant", None) or getattr(s, "txwtf_guest", None)
        return g if g is not None and getattr(g, "token", "") and getattr(g, "user_id", "") else None

    @staticmethod
    def is_guest(s) -> bool:
        """Whether ``s``'s TX.WTF session is an NMDC guest's (txwtf_guests), not a login's."""
        return getattr(s, "grant", None) is None and getattr(s, "txwtf_guest", None) is not None

    @staticmethod
    def _headers(s, g) -> dict:
        """``g``'s session header for a call of login ``s``'s, with its own address in
        ``X-Forwarded-For`` (the module's "Whose address")."""
        h = {"Authorization": f"Bearer {g.token}"}
        ip = getattr(s, "ip", "")
        if ip:
            h["X-Forwarded-For"] = ip
        return h

    def _current(self, s) -> bool:
        """Whether ``s`` is still the hub's session for its nick (it hasn't left)."""
        return self.hub.users.get(getattr(s, "key", None)) is s

    def account_of(self, k: str, s=None) -> str:
        """The TX.WTF user id behind nick key ``k``: for ``s``, the one a From: it was shown by
        that name came from, first; else as the hub knows it, an NMDC login's, an NMDC guest's
        TX.WTF guest's (DM3b), a relay client's (its row's account), a DC proxy's; "" for
        none."""
        if s is not None:
            uid = self.shown.get(s.key, {}).get(k)
            if uid:
                return uid
        u = self.hub.users.get(k)
        if u is not None:
            g = self.grant(u)
            return g.user_id if g is not None else ""
        p = self.hub.participants.get(k)
        if p is not None:
            return p.account or self.hub.relay_account(p)
        return ""

    def name_for(self, uid: str, fallback: str | None = None) -> str:
        """The name a TX.WTF user's message comes from on NMDC: the nick the hub lists them by
        (an NMDC login's, an NMDC guest's, a relay client's), else their TX.WTF username; with
        no username known, ``fallback`` when one is given."""
        for u in self.hub.users.values():
            g = self.grant(u)
            if g is not None and g.user_id == uid:
                return u.nick
        for p in self.hub.participants.values():
            if (p.account or self.hub.relay_account(p)) == uid:
                return p.name
        if fallback is not None and uid not in self.names:
            return fallback
        return nick_safe(self.names.get(uid) or f"user{uid}")

    def _on_hub(self, k: str, uid: str):
        """(the NMDC user, the relay participant) at nick key ``k`` who is TX.WTF user ``uid``;
        neither when someone else holds that name now."""
        u = self.hub.users.get(k)
        if u is not None:
            g = self.grant(u)
            return (u, None) if g is not None and g.user_id == uid else (None, None)
        p = self.hub.participants.get(k)
        if p is not None and uid and (p.account or self.hub.relay_account(p)) == uid:
            return None, p
        return None, None

    def bridges(self, s, k: str, target: str) -> bool:
        """Whether ``s``'s ``$To: target`` (nick key ``k``) goes through TX.WTF: ``s`` is a TX.WTF
        login and the target has an account that isn't ``s``'s (a name a From: showed it counts
        first), or is a TX.WTF username no one on the hub has."""
        g = self.grant(s)
        if g is None:
            return False
        uid = self.account_of(k, s)
        u = self.hub.users.get(k)
        if uid and self.is_guest(s) and u is not None and self.is_guest(u):
            return False  # two NMDC guests: neither has an app to read it in, NMDC's (DM3b)
        if uid:
            return uid != g.user_id
        if k in self.hub.users or k in self.hub.participants:
            return False  # a guest, a hub account: no TX.WTF identity yet (DM3b)
        reserved = getattr(self.hub, "reserved", None)
        return bool(reserved is not None and reserved.holds(target))

    # -- out ---------------------------------------------------------------------------------------

    def send(self, s, k: str, target: str, body: str, text: str) -> None:
        """``s``'s private message to ``target`` (nick key ``k``; ``body`` escaped as NMDC sends
        it, ``text`` the whole ``$To:``), posted in order, off the hub's loop."""
        self._spawn(self._send(s, k, target, body, text))

    async def _send(self, s, k: str, target: str, body: str, text: str) -> None:
        # a session that left keeps nothing here (closed): its last post still goes, unlocked
        lock = self.locks.setdefault(s.key, asyncio.Lock()) if self._current(s) else asyncio.Lock()
        async with lock:
            g = self.grant(s)
            if g is None:
                return
            status, got, uid = await self._post(s, g, self.account_of(k, s), target,
                                                unescape(body))
            u, p = self._on_hub(k, uid)  # the recipient here, only if it's that account
            if status == 200:
                self.hub.counters.add("pm_txwtf")
                if u is not None:
                    self.hub.send(u, text)
                elif p is not None:
                    pass  # an app user: it reads the conversation in Messages (DM1)
                elif k in self.hub.users or k in self.hub.participants:
                    self._once(s, f"kept:{k}", f"{target} here isn't the {target} who wrote to you: "
                                               f"your message is in your conversation with them"
                                               f"{self._on()}.")
                else:
                    self._once(s, f"kept:{k}", f"{target} isn't on the hub: your message is in your "
                                               f"conversation{self._on()}.")
                return
            if status == 401:  # the sender's session, not the recipient's choice
                await self._unauthorized(s, g, target, got)
                return
            if status == 404:
                self.hub.counters.drop("pm_offline")
                self.hub.bot_pm(s, f"{target} is not online.")
                return
            if status == 409:  # end-to-end encrypted there: never bridged
                self._once(s, f"e2ee:{k}", f"Your conversation with {target}{self._on()} is "
                                           "end-to-end encrypted, so messages from here aren't kept "
                                           "in it. Read and write it in the app.")
            elif status == 0 or status >= 500:  # TX.WTF away: as before DM3
                log.info("txwtf dms: a message wasn't kept (%s)", status or "no answer")
            else:  # any other 4xx is a refusal (a block, their DM settings, an empty message)
                self.hub.counters.drop("pm_txwtf_refused")
                self.hub.bot_pm(s, f"Message to {target} not sent: {got or self._refused()}.")
                return
            if u is not None:
                self.hub.send(u, text)
            elif p is not None:
                self.hub._pm_participant(s, p, body)
            elif k in self.hub.users or k in self.hub.participants:  # someone else has the name
                self.hub.bot_pm(s, f"Message to {target} not sent: {self._site()} didn't answer.")
            else:
                self.hub.bot_pm(s, f"{target} is not online.")

    async def _unauthorized(self, s, g, target: str, why: str) -> None:
        """A 401 for ``s``'s post: its session, asked again as the accounts' re-check asks
        (``GET /user/``). One that ended closes the login the same way (txwtf_accounts.end)."""
        self.hub.counters.drop("pm_txwtf_session")
        guests = getattr(self.hub, "txwtf_guests", None)
        if self.is_guest(s) and guests is not None:  # a guest's session: signed in again (DM3b)
            self.hub.bot_pm(s, f"Message to {target} not sent: try again in a moment.")
            guests.renew(s)
            return
        check = getattr(self.accounts, "still_valid", None)
        valid = await check(g, getattr(s, "ip", "")) if check is not None else None
        if valid:  # the session holds: TX.WTF refused this one
            self.hub.bot_pm(s, f"Message to {target} not sent: {why or self._refused()}.")
        elif valid is False and self._current(s) and hasattr(self.accounts, "end"):
            self.hub.bot_pm(s, f"Message to {target} not sent: your session{self._on()} ended.")
            self.accounts.end(s)  # its line, and the login closes
        else:
            self.hub.bot_pm(s, f"Message to {target} not sent: your session{self._on()} ended. "
                               "Reconnect to sign in again.")

    async def _post(self, s, g, uid: str, target: str, content: str) -> tuple[int, str, str]:
        """(status, why, the user id) of posting ``content`` to user ``uid`` (or ``target`` by
        username), as login ``s``'s user (``g``). 200 once TX.WTF took it."""
        base = self.accounts.base
        h = self._headers(s, g)
        try:
            async with self._client() as c:
                if not uid:
                    r = await c.get(f"{base}/user/by-username/{quote(target, safe='')}", headers=h)
                    if r.status_code != 200:
                        return r.status_code, _detail(r), ""
                    uid = str(_json(r).get("id") or "")
                    if not uid or uid == g.user_id:
                        return 404, "", ""
                r = await c.post(f"{base}/social/dm/conversations", headers=h,
                                 params={"other_user_id": uid})
                if r.status_code != 200:
                    return r.status_code, _detail(r), uid
                conv = _json(r)
                if conv.get("is_encrypted"):
                    return 409, "", uid
                cid = str(conv.get("id") or "")
                self.inflight[cid] = self.inflight.get(cid, 0) + 1
                try:
                    r = await c.post(f"{base}/social/dm/conversations/{cid}/messages",
                                     headers=h, json={"content": content})
                    if r.status_code != 200:
                        return r.status_code, _detail(r), uid
                    self._keep(self.posted, str(_json(r).get("id") or ""), None)
                finally:
                    n = self.inflight.pop(cid, 1) - 1
                    if n > 0:
                        self.inflight[cid] = n
                return 200, "", uid
        except Exception as e:  # noqa: BLE001 - TX.WTF away: the caller falls back
            log.info("txwtf dms: TX.WTF didn't answer: %s", type(e).__name__)
            return 0, "", uid

    # -- in ----------------------------------------------------------------------------------------

    def start(self) -> None:
        """Look at the logins' conversations: every ``poll`` seconds without an event socket up,
        every ``FALLBACK`` with one (the module's "When to look")."""
        def tick():
            self.timer = self.hub.call_later(self.poll, tick)
            for s in list(self.hub.users.values()):
                if s.online and self.due(s):
                    self._begin(s)
        self.timer = self.hub.call_later(self.poll, tick)

    def due(self, s) -> bool:
        """Whether the tick looks at ``s`` now: always without its socket up, else once
        ``FALLBACK`` seconds have passed since its last look."""
        if s.id not in self.live:
            return True
        return self.clock() - self.looked_at.get(s.id, 0.0) >= FALLBACK

    def opened(self, s) -> None:
        """``s`` is online with its TX.WTF session: its first look now, which takes its
        conversations as they are (at the next tick instead, up to ``poll`` seconds later, it
        would take a message that came after the login as one that was already there), and its
        event socket."""
        self._begin(s)
        if self.connect is not None and self.grant(s) is not None and s.id not in self.sockets:
            t = self._spawn(self._listen(s))
            if t is not None:
                self.sockets[s.id] = t

    def _begin(self, s) -> None:
        if self.grant(s) is not None and s.id not in self.polling:
            self.polling.add(s.id)
            self.looked_at[s.id] = self.clock()
            if not self._spawn(self._look(s)):
                self.polling.discard(s.id)  # no loop to run it: not under way

    def closed(self, s) -> None:
        """``s`` left: nothing of its is kept, and its socket closes."""
        for d in (self.seen, self.said, self.shown, self.locks, self.floor, self.marks, self.calls):
            d.pop(s.key, None)
        for d in (self.failing, self.looked_at, self.look_locks, self.waking):
            d.pop(s.id, None)
        self.replaying.discard(s.id)
        self.live.discard(s.id)
        t = self.sockets.pop(s.id, None)
        if t is not None:
            t.cancel()

    async def _look(self, s) -> None:
        try:
            async with self.look_locks.setdefault(s.id, asyncio.Lock()):
                await self.look(s)
        finally:
            self.polling.discard(s.id)

    # -- the event socket (DM3b) ---------------------------------------------------------------

    async def _listen(self, s) -> None:
        """``s``'s event socket, for as long as it's the hub's session with a TX.WTF session: up
        again after a drop or a refusal (the module's "When to look")."""
        backoff = 1.0
        try:
            while self._current(s) and self.grant(s) is not None:
                await self._turn()
                g = self.grant(s)
                if g is None or not self._current(s):
                    break
                wait, ended = await self._connect_once(s, g)
                if ended:
                    break
                if wait is None:  # it was up, then dropped: soon, and from the start again
                    wait, backoff = 1.0, 1.0
                else:
                    wait = wait or backoff
                    backoff = min(backoff * 2, BACKOFF_MAX)
                await self.sleep(wait)
        finally:
            self.live.discard(s.id)
            if self.sockets.get(s.id) is asyncio.current_task():
                self.sockets.pop(s.id, None)

    async def _connect_once(self, s, g) -> tuple[float | None, bool]:
        """One connect of ``s``'s socket, read until it closes: (None, False) after it was up
        ``UP_MIN`` seconds or more; (a wait, False) when refused, or closed sooner (a 429's
        Retry-After, else 0: the backoff's); (_, True) when its session ended (a 401, a 4001
        close), when the socket stops for good."""
        base = self.accounts.base
        h = self._headers(s, g)
        try:
            async with self._client() as c:
                r = await c.post(f"{base}/ws/ticket", headers=h)
            self._answer(s, "its event ticket", r.status_code)
            if r.status_code == 401:
                return 0.0, True
            if r.status_code != 200:
                return (_retry_after(r) if r.status_code == 429 else 0.0), False
            ticket = str(_json(r).get("ticket") or "")
            uid = quote(g.user_id, safe="")
            url = (base.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
                   + f"/ws/events?channels=notifications.user.{uid},events.user.{uid}"
                   + f"&ticket={quote(ticket, safe='')}")
            xff = {k: v for k, v in h.items() if k == "X-Forwarded-For"}
            async with self.connect(url, additional_headers=xff, open_timeout=TIMEOUT,
                                    proxy=None) as ws:
                if not self._current(s):
                    return 0.0, True
                opened = self.clock()
                self.live.add(s.id)
                log.info("txwtf dms: %s's event socket is up", s.nick)  # app.sh waits for it
                self._begin(s)  # what came before it was up, or while it was down
                async for raw in ws:
                    self._event(s, g, raw)
                ended = getattr(ws, "close_code", None) == 4001  # its session revoked or expired
            # up for a while: again soon, the backoff from the start; closed at once (a flapping
            # socket): the backoff's wait, as a refusal's
            return (None if self.clock() - opened >= UP_MIN else 0.0), ended
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - TX.WTF away, or the handshake refused: again
            resp = getattr(e, "response", None)
            status = getattr(resp, "status_code", 0) or 0
            self._answer(s, "its event socket", status or 0)
            if status == 429:
                return _retry_after(resp), False
            if not status:
                log.info("txwtf dms: %s's event socket: %s", s.nick, type(e).__name__)
            return 0.0, False
        finally:
            self.live.discard(s.id)

    async def _turn(self) -> None:
        """Wait for this socket's turn to connect, ``STAGGER`` after the last one's: a hub that
        starts with many logins mustn't spend TX.WTF's per-address handshake budget at once."""
        now = self.clock()
        at = max(now, self.next_connect)
        self.next_connect = at + STAGGER
        if at > now:
            await self.sleep(at - now)

    def _event(self, s, g, raw) -> None:
        """A message on ``s``'s socket: a new DM's notification is a look at its conversation; a
        call's event, its bot PMs (``_call_event``)."""
        try:
            m = json.loads(raw)
        except (TypeError, ValueError):
            return
        d = m.get("data") if isinstance(m, dict) else None
        if isinstance(d, dict) and m.get("event_type") in CALL_EVENTS:
            if m.get("channel") in (None, f"events.user.{g.user_id}"):
                self._call_event(s, g, m["event_type"], d)
            return
        if not isinstance(d, dict) or d.get("notification_type") != "direct_message":
            return
        if m.get("channel") not in (None, f"notifications.user.{g.user_id}"):
            return
        cid = str(d.get("related_id") or "")
        pending = self.waking.get(s.id)
        if pending is not None:  # a pass is pending or under way: it makes one more for these
            pending.add(cid)
            return
        self.waking[s.id] = {cid}
        if not self._spawn(self._woke(s)):
            self.waking.pop(s.id, None)

    async def _woke(self, s) -> None:
        """New DMs for ``s``: one pass at a time over the conversations notified, however many
        notifications came (a burst of DMs mustn't be a burst of looks on the recipient's
        budget), and one more pass for those that came during it."""
        try:
            while self.waking.get(s.id):
                cids, self.waking[s.id] = self.waking[s.id], set()
                await self._wake_pass(s, cids)
        finally:
            self.waking.pop(s.id, None)

    async def _wake_pass(self, s, cids: set[str]) -> None:
        """A look now, and again after each of ``RETRY`` while one of ``cids`` hadn't moved (the
        notification comes before the commit)."""
        for delay in (0.0,) + RETRY:
            if delay:
                await self.sleep(delay)
            if not self._current(s) or self.grant(s) is None:
                return
            before = {cid: self.seen.get(s.key, {}).get(cid) for cid in cids}
            async with self.look_locks.setdefault(s.id, asyncio.Lock()):
                self.looked_at[s.id] = self.clock()
                await self.look(s)
            seen = self.seen.get(s.key, {})
            if all(not cid or (seen.get(cid) is not None and seen.get(cid) != before[cid])
                   for cid in cids):
                return

    async def look(self, s) -> int:
        """One look at ``s``'s conversations: their new messages to its NMDC client. How many.
        A conversation counts as read only once its messages are in hand: one that couldn't be
        read (a 429, a 5xx, no answer, the hub's own post into it under way) is read again at
        the next look."""
        g = self.grant(s)
        if g is None or not self._current(s):
            return 0  # it left: closed() dropped its state, which this mustn't make again
        base = self.accounts.base
        h = self._headers(s, g)
        sent = 0
        try:
            async with self._client() as c:
                r = await c.get(f"{base}/social/dm/conversations", headers=h,
                                params={"limit": "50", "offset": "0"})
                self._answer(s, "its conversations", r.status_code)
                if r.status_code != 200 or not self._current(s):
                    return 0
                convs = [conv for conv in (_json(r) if isinstance(_json(r), list) else [])
                         if conv.get("id") and not conv.get("is_group")]
                seen = self.seen.get(s.key)
                if seen is None:  # the first look: the conversations as they are
                    floor = await self._newest(c, h, s, convs)
                    if floor is None or not self._current(s):
                        return 0  # not read: the next look is the first again
                    self.seen[s.key] = {str(conv["id"]): str(conv.get("last_message_at") or "")
                                        for conv in convs}
                    self.floor[s.key], self.marks[s.key] = floor, {}
                    log.info("txwtf dms: %s's conversations taken as they are (%d)", s.nick,
                             len(convs))  # a line for each login: app.sh waits for it
                    if not self.is_guest(s):  # a guest's start each session: nothing came
                        await self._away(c, h, s, g, convs)
                    return 0
                marks = self.marks.setdefault(s.key, {})
                for conv in convs:
                    cid = str(conv["id"])
                    lm = str(conv.get("last_message_at") or "")
                    if not lm or seen.get(cid) == lm:
                        continue
                    mark = marks.get(cid, self.floor.get(s.key, 0))
                    got = await self._news(c, h, s, g, conv, cid, mark)
                    if not self._current(s):
                        break
                    if got is not None:
                        n, top = got
                        seen[cid], marks[cid] = lm, max(mark, top)
                        sent += n
        except Exception as e:  # noqa: BLE001 - TX.WTF away: the next look
            log.info("txwtf dms: a look failed: %s", type(e).__name__)
        return sent

    async def _newest(self, c, h, s, convs: list) -> int | None:
        """The newest DM id among ``convs`` (as TX.WTF lists them, the most recent first): the
        highest id in a page of the first plain one's newest messages, 0 for none; None when it
        couldn't be read. A page, not one: TX.WTF picks a page by ``created_at``, which is the
        database's now() (whole seconds on SQLite and MySQL), so messages in one second tie and
        ``limit=1`` may get an older one of them."""
        first = next((cv for cv in convs
                      if not cv.get("is_encrypted") and cv.get("last_message_at")), None)
        if first is None:
            return 0
        r = await c.get(f"{self.accounts.base}/social/dm/conversations/{first['id']}/messages",
                        headers=h, params={"limit": str(PAGE)})
        self._answer(s, f"conversation {first['id']}", r.status_code)
        if r.status_code != 200:
            return None
        page = _json(r) if isinstance(_json(r), list) else []
        return max((_int(m.get("id")) for m in page), default=0)

    async def _news(self, c, h, s, g, conv: dict, cid: str,
                    mark: int) -> tuple[int, int] | None:
        """Conversation ``cid``'s messages above DM id ``mark``, from anyone but ``s``'s user, as
        ``$To:``; an encrypted one's announced. (How many, the highest id seen), or None when they
        couldn't be read, or while the hub's own post into it is under way (a message read may be
        that post, its id not kept yet): the next look reads them again. Nothing is sent until all
        of them are in hand."""
        base = self.accounts.base
        if conv.get("is_encrypted") and self.is_guest(s):
            # TX.WTF refuses its guests every /e2ee route (GUEST_ROUTES), so a guest's look can't
            # read who wrote: it names the other one, once a conversation, and the conversation
            # counts as read (not read again at every look)
            who, _ = await self._peer(c, h, s, g, conv)
            if not self._current(s):
                return None
            key = f"e2ee-in:{cid}"
            first = key not in self.said.get(s.key, set())
            self._once(s, key, f"{who}'s messages to you{self._on()} are end-to-end encrypted, "
                               "which a guest can't read.")
            return (1 if first else 0), mark
        if conv.get("is_encrypted"):
            r = await c.get(f"{base}/e2ee/dm/conversations/{cid}/messages", headers=h,
                            params={"limit": "1"})
            self._answer(s, f"conversation {cid}", r.status_code)
            if r.status_code != 200:
                return None
            msgs = (_json(r) or {}).get("messages") or []
            if msgs and str(msgs[0].get("sender_id")) != g.user_id \
                    and str(msgs[0].get("id")) not in self.posted:
                sid = str(msgs[0].get("sender_id"))
                who = await self._who(c, h, cid, sid)
                if not self._current(s):
                    return None
                self._show(s, who, sid)
                self.hub.bot_pm(s, f"{who} wrote to you, end-to-end encrypted: read it in the app.")
                return 1, mark
            return 0, mark
        msgs = await self._pages(c, h, s, cid, mark)
        if msgs is None or cid in self.inflight:
            return None
        new = []
        top = max((_int(m.get("id")) for m in msgs), default=0)
        for m in msgs:
            mid, sid = str(m.get("id") or ""), str(m.get("sender_id") or "")
            if _int(mid) <= mark or sid == g.user_id or mid in self.posted:
                continue
            if m.get("is_locked"):
                continue  # a paid message, unlocked in the app only
            new.append((await self._who(c, h, cid, sid), sid, str(m.get("content") or "")))
        if not self._current(s):
            return None
        for who, sid, text in new:
            self._show(s, who, sid)
            self.hub.send(s, f"$To: {s.nick} From: {who} $<{who}> {escape(text)}|")
            self.hub.counters.add("pm_from_txwtf")
        return len(new), top

    async def _pages(self, c, h, s, cid: str, mark: int, pages: int = PAGES) -> list | None:
        """Conversation ``cid``'s newest messages, ``PAGE`` at a time back to DM id ``mark`` (at
        most ``pages`` pages), the oldest first by id; None when they couldn't be read. TX.WTF
        gives a page of the newest by ``created_at``, the oldest of them first, and ties within a
        second come in no order, so the hub goes by id, which increases: each page goes back
        from the lowest id it has, and nothing is taken twice."""
        got: dict[int, dict] = {}
        params = {"limit": str(PAGE)}
        for _ in range(pages):
            r = await c.get(f"{self.accounts.base}/social/dm/conversations/{cid}/messages",
                            headers=h, params=params)
            self._answer(s, f"conversation {cid}", r.status_code)
            if r.status_code != 200:
                return None
            page = [m for m in (_json(r) if isinstance(_json(r), list) else [])
                    if _int(m.get("id")) > 0]
            for m in page:
                got.setdefault(_int(m["id"]), m)
            low = min((_int(m["id"]) for m in page), default=0)
            if len(page) < PAGE or low <= mark:
                break
            params = {"limit": str(PAGE), "before_id": str(low)}
        return [got[k] for k in sorted(got)]

    def _answer(self, s, what: str, status: int) -> None:
        """A look's answer from TX.WTF: one that isn't a 200 is logged when it changes for ``s``
        (the looks keep going, and the log says why nothing came)."""
        if status == 200:
            self.failing.pop(s.id, None)
        elif self.failing.get(s.id) != status:
            self.failing[s.id] = status
            log.info("txwtf dms: %s's look at %s got %d", s.nick, what, status)

    def _show(self, s, who: str, uid: str) -> None:
        """``s`` was shown ``who`` for TX.WTF user ``uid``: a ``$To: who`` from it goes to them."""
        if uid and self._current(s):
            self._keep(self.shown.setdefault(s.key, OrderedDict()), nick_key(who), uid,
                       limit=SHOWN)

    # -- calls (C4) --------------------------------------------------------------------------------

    def _call_event(self, s, g, kind: str, d: dict) -> None:
        """A call's event on ``s``'s socket (the module's "Calls"): a ring is a bot PM, an NMDC
        guest's call declined first; its end (declined on another device, or ended) one more,
        when no device of theirs answered."""
        cid = str(d.get("call") or "")
        if not cid or not self._current(s):
            return
        mine = self.calls.setdefault(s.key, OrderedDict())
        call = mine.get(cid)
        if kind == "call.ringing":
            frm = d.get("from") if isinstance(d.get("from"), dict) else {}
            if call is not None or str(frm.get("id") or "") == g.user_id:
                return  # rung for it already, or their own call
            # a guest's call is done once declined: its own decline's answered_elsewhere, and
            # the end, say nothing more
            call = {"who": "", "answered": False, "done": self.is_guest(s),
                    "rung": asyncio.Event()}
            self._keep(mine, cid, call, limit=CALLS)
            if not self._spawn(self._ring(s, g, cid, d, call)):
                call["rung"].set()
            return
        if call is None or call["done"]:
            return  # not rung for it here (the socket was down then), or said already
        if kind == "call.answered_elsewhere" and d.get("state") == "accepted":
            call["answered"] = True  # in the app or on the site: the call is there
            return
        call["done"] = True
        if not call["answered"]:
            self._spawn(self._call_over(s, call))

    async def _ring(self, s, g, cid: str, d: dict, call: dict) -> None:
        """A ring's bot PM, once the caller is named. An NMDC guest's call is declined first, at
        once: no app can answer for it."""
        try:
            guest = self.is_guest(s)
            if guest:
                await self._decline(s, g, cid)
            call["who"] = who = await self._caller(s, g, d)
            if not self._current(s):
                return
            if guest:
                self.hub.bot_pm(s, f"{who} tried to call you. Calls need the app; sign in there to "
                                   "take them.")
            else:
                self.hub.bot_pm(s, self._ring_line(who, d))
        finally:
            call["rung"].set()

    async def _call_over(self, s, call: dict) -> None:
        """The end of a call no device of ``s``'s user answered, said after its ring."""
        await call["rung"].wait()
        if self._current(s) and call["who"]:
            self.hub.bot_pm(s, f"The call from {call['who']} ended.")

    def _ring_line(self, who: str, d: dict) -> str:
        """A login's ring: who calls, and where to answer it, the app or the conversation in the
        site's web app (TX.WTF's pages are at ``/app``: SERVER_SETUP's "What you end up
        with")."""
        kind = " (video)" if d.get("video") else ""
        host = getattr(self.accounts, "host", "")
        conv = str(d.get("conversation") or "")
        where = f" or on {host}" if host else ""
        link = f": https://{host}/app/messages/{quote(conv, safe='')}" if host and conv else "."
        return f"{who} is calling you{kind}. Answer in the sublevels app{where}{link}"

    async def _caller(self, s, g, d: dict) -> str:
        """Who calls, named as a DM's sender is (``name_for``: the nick the hub lists them by,
        else their username, from the brief from TX.WTF 0.7.5 on, else from the conversation's
        participants) and shown, so a ``$To:`` to the name reaches them; else the brief's
        display name; else "Someone"."""
        frm = d.get("from") if isinstance(d.get("from"), dict) else {}
        uid = str(frm.get("id") or "")
        if not uid:
            return "Someone"
        if frm.get("username"):
            self._keep(self.names, uid, str(frm["username"]))
        who = self.name_for(uid, fallback="")
        conv = str(d.get("conversation") or "")
        if not who and conv:
            try:
                async with self._client() as c:
                    await self._who(c, self._headers(s, g), conv, uid)
            except Exception as e:  # noqa: BLE001 - TX.WTF away: the brief's name
                log.info("txwtf dms: a caller's name wasn't read: %s", type(e).__name__)
            who = self.name_for(uid, fallback="")
        if who:
            self._show(s, who, uid)
            return who
        return str(frm.get("name") or "").strip() or "Someone"

    async def _decline(self, s, g, cid: str) -> None:
        """NMDC guest ``s``'s call declined with its own session (``POST /calls/{id}/decline``),
        so the caller hears it at once and isn't left ringing."""
        try:
            async with self._client() as c:
                r = await c.post(f"{self.accounts.base}/calls/{quote(cid, safe='')}/decline",
                                 headers=self._headers(s, g))
            if r.status_code != 200:
                log.info("txwtf dms: %s's call wasn't declined: %d", s.nick, r.status_code)
        except Exception as e:  # noqa: BLE001 - TX.WTF away: it rings until its time is up
            log.info("txwtf dms: %s's call wasn't declined: %s", s.nick, type(e).__name__)

    # -- what came while away, and +dms (DM3b) -----------------------------------------------------

    async def _peer(self, c, h, s, g, conv: dict) -> tuple[str, str]:
        """(the name, the TX.WTF user id) of the other one in 1:1 ``conv``, as ``s`` is shown
        them (a reply to the name goes to them)."""
        uid = next((str(conv.get(k)) for k in ("participant_1_id", "participant_2_id")
                    if conv.get(k) is not None and str(conv.get(k)) != g.user_id), "")
        who = await self._who(c, h, str(conv["id"]), uid) if uid else "someone"
        self._show(s, who, uid)
        return who, uid

    async def _away(self, c, h, s, g, convs: list) -> None:
        """What came while ``s``'s user was away (a login's, at its first look): one bot PM of
        each conversation's unread count, from TX.WTF's own ``unread_count``. A TX.WTF without
        it (0.7.2) says nothing: a guess would count what they read in the app."""
        unread = [cv for cv in convs if _int(cv.get("unread_count")) > 0]
        if not unread:
            return
        parts = []
        for cv in unread[:AWAY_LIST]:
            who, _ = await self._peer(c, h, s, g, cv)
            n = _int(cv.get("unread_count"))
            parts.append(f"{who} ({n}{', end-to-end encrypted' if cv.get('is_encrypted') else ''})")
        more = len(unread) - AWAY_LIST
        if not self._current(s):
            return
        self.hub.bot_pm(s, "While you were away: " + ", ".join(parts)
                        + (f", and {more} more conversations" if more > 0 else "")
                        + f". Type +dms to have them here (the last {REPLAY_PER} of each, "
                          f"{REPLAY_ALL} in all), or read them in the app.")

    def dms_command(self, s) -> list[str]:
        """+dms, for a TX.WTF login: its unread private messages, as ``$To:`` from whoever wrote
        them, the last ``REPLAY_PER`` of each conversation and ``REPLAY_ALL`` in all, under the
        hub's PM rate (``_replay``). The bot's lines now, if any."""
        if getattr(s, "grant", None) is None or self.grant(s) is None:
            return ["+dms is for TX.WTF accounts: log in with your TX.WTF password to have your "
                    "unread private messages here."]
        if not s.pm_rate.allow(self.hub.clock()):
            self.hub.counters.drop("pm_rate")
            return ["Message not sent: you are sending too fast."]
        if s.id in self.replaying:
            return ["Your unread messages are on their way."]
        self.replaying.add(s.id)
        if self._spawn(self._replay(s)) is None:
            self.replaying.discard(s.id)
        return []

    async def _replay(self, s) -> None:
        """+dms's replay. TX.WTF's ``unread_count`` says how many of a conversation's newest
        messages from others are unread. Those from before the first look (DM id at or below
        ``floor``) are replayed; later ones were handed on as they came (``marks``), or will
        be at the next look. A conversation is marked read (``POST .../read``) only when every
        unread message in it was sent here, now or then; locked and encrypted ones never are."""
        try:
            g = self.grant(s)
            if g is None or not self._current(s):
                return
            base, h = self.accounts.base, self._headers(s, g)
            async with self._client() as c:
                r = await c.get(f"{base}/social/dm/conversations", headers=h,
                                params={"limit": "50", "offset": "0"})
                if r.status_code != 200:
                    self.hub.bot_pm(s, "Your unread messages couldn't be read just now: try again "
                                       "in a moment.")
                    return
                convs = [cv for cv in (_json(r) if isinstance(_json(r), list) else [])
                         if cv.get("id") and not cv.get("is_group")]
                if convs and not any("unread_count" in cv for cv in convs):
                    self.hub.bot_pm(s, f"+dms needs a newer TX.WTF on {self._site()}.")
                    return
                unread = [cv for cv in convs if _int(cv.get("unread_count")) > 0]
                if not unread:
                    self.hub.bot_pm(s, "No unread private messages.")
                    return
                if s.key not in self.floor:  # no first look yet: what's from before is unknown
                    self.hub.bot_pm(s, "Your private messages from TX.WTF aren't read yet: try "
                                       "+dms again in a moment.")
                    return
                floor = self.floor[s.key]
                marks = self.marks.get(s.key, {})
                budget, out, notes, done = REPLAY_ALL, [], [], []
                for cv in unread:
                    cid, n = str(cv["id"]), _int(cv.get("unread_count"))
                    who, _ = await self._peer(c, h, s, g, cv)
                    if cv.get("is_encrypted"):
                        notes.append(f"{who}: {n}, end-to-end encrypted: read them in the app")
                        continue
                    if budget <= 0:
                        notes.append(f"{who}: {n}, in the app ({REPLAY_ALL} came here already)")
                        continue
                    msgs = await self._pages(c, h, s, cid, 0, pages=1)
                    if msgs is None:
                        notes.append(f"{who}: {n}, which couldn't be read just now")
                        continue
                    # by id, the oldest first: the newest n from others are the unread ones
                    others = [m for m in msgs if str(m.get("sender_id") or "") != g.user_id]
                    theirs = others[len(others) - min(n, len(others)):]
                    mark = marks.get(cid, floor)
                    handed = [m for m in theirs if floor < _int(m.get("id")) <= mark]
                    older = [m for m in theirs if _int(m.get("id")) <= floor]
                    k = min(REPLAY_PER, budget, len(older))
                    take = [m for m in older[len(older) - k:] if not m.get("is_locked")]
                    for m in take:  # the oldest first
                        sid = str(m.get("sender_id") or "")
                        out.append((self.name_for(sid), sid, str(m.get("content") or "")))
                    budget -= len(take)
                    if len(theirs) == n and len(handed) + len(take) == n:
                        done.append((cid, who))  # all of it came here: read
                    else:
                        notes.append(f"{who}: the last {len(take)} of {n} here, the rest unread "
                                     "in the app")
                if not self._current(s):
                    return
                for who, sid, text in out:
                    self._show(s, who, sid)
                    self.hub.send(s, f"$To: {s.nick} From: {who} $<{who}> {escape(text)}|")
                    self.hub.counters.add("pm_from_txwtf")
                unmarked = [who for cid, who in done if not await self._read(c, h, s, cid)]
                if not self._current(s):
                    return
                notes += [f"{who}: not marked read just now, still unread in the app"
                          for who in unmarked]
                lines = [f"{len(out)} unread message{'s' if len(out) != 1 else ''} here"
                         + (", marked read" if done and not notes else "") + "."] + notes
                self.hub.bot_pm_lines(s, lines)
        except Exception as e:  # noqa: BLE001 - TX.WTF away: say so
            log.info("txwtf dms: a +dms failed: %s", type(e).__name__)
            if self._current(s):
                self.hub.bot_pm(s, "Your unread messages couldn't be read just now: try again in "
                                   "a moment.")
        finally:
            self.replaying.discard(s.id)

    async def _read(self, c, h, s, cid: str) -> bool:
        """+dms's ``POST .../read`` of conversation ``cid``, all of whose unread messages came
        here. A 429 (TX.WTF's write budget, per address) is tried once more after its
        ``Retry-After``, at most ``READ_WAIT``. True when TX.WTF took it."""
        url = f"{self.accounts.base}/social/dm/conversations/{cid}/read"
        r = await c.post(url, headers=h)
        if r.status_code == 429 and self._current(s):
            await self.sleep(min(_retry_after(r) or 1.0, READ_WAIT))
            if self._current(s):
                r = await c.post(url, headers=h)
        self._answer(s, f"conversation {cid}'s read", r.status_code)
        return r.status_code == 200

    async def _who(self, c, h, cid: str, uid: str) -> str:
        if uid not in self.names:
            r = await c.get(f"{self.accounts.base}/social/dm/conversations/{cid}/participants",
                            headers=h)
            for p in _json(r) if r.status_code == 200 and isinstance(_json(r), list) else []:
                if p.get("user_id") is not None and p.get("username"):
                    self._keep(self.names, str(p["user_id"]), str(p["username"]))
        return self.name_for(uid)

    # -- helpers -----------------------------------------------------------------------------------

    # The lines name the site by its host, never as "TX.WTF" (txwtf_accounts; Joe, 2026-12-12).

    def _on(self) -> str:
        host = getattr(self.accounts, "host", "")
        return f" on {host}" if host else ""

    def _site(self) -> str:
        return getattr(self.accounts, "host", "") or "the site"

    def _refused(self) -> str:
        host = getattr(self.accounts, "host", "")
        return f"{host} refused it" if host else "it was refused"

    def _once(self, s, key: str, line: str) -> None:
        if not self._current(s):
            return
        said = self.said.setdefault(s.key, set())
        if key not in said:
            said.add(key)
            self.hub.bot_pm(s, line)

    @staticmethod
    def _keep(d: OrderedDict, k: str, v, limit: int = KEEP) -> None:
        if not k:
            return
        d[k] = v
        d.move_to_end(k)
        while len(d) > limit:
            d.popitem(last=False)

    def _client(self):
        import httpx
        return httpx.AsyncClient(timeout=TIMEOUT, transport=self.accounts.transport)

    def _spawn(self, coro):
        """``coro`` as a task on the running loop (kept until it's done), or None with no loop."""
        try:
            t = asyncio.get_running_loop().create_task(coro)
        except RuntimeError:
            coro.close()
            return None
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)
        return t
