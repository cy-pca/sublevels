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
- **In.** Every ``POLL`` seconds each such login's conversations are read (``GET
  /social/dm/conversations``); one whose last message moved has its new messages, from anyone
  but the user, sent to the NMDC client as ``$To:`` from the sender's name as the hub lists them
  (an online user's nick, a relay client's name), else their TX.WTF username. The first look,
  at the login (``opened``), takes the conversations as they are: what came while the user was
  away is in the app, and what comes after the login reaches them.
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

The hub's guests and its own accounts (no TX.WTF session) are as before: ``$To:`` between NMDC
users, and room DMs to conference clients (and, with DM2, to app connections that read them). The
token is never logged.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from typing import Any
from urllib.parse import quote

from ..participants import nick_safe
from .codec import escape, unescape
from .hub import nick_key

log = logging.getLogger("sublevels.txwtf_dms")

POLL = 5.0  # seconds between the looks at each login's conversations
KEEP = 4096  # posted message ids kept, and names known
SHOWN = 256  # names a login was shown in a From:, kept per login
TIMEOUT = 5.0


def _json(r) -> Any:
    try:
        return r.json()
    except ValueError:
        return {}


def _detail(r) -> str:
    """A refusal's ``detail`` when it's a sentence (a 422's is a list of fields: none)."""
    d = _json(r)
    detail = d.get("detail") if isinstance(d, dict) else None
    return detail.strip().rstrip(".") if isinstance(detail, str) else ""


class TxwtfDms:
    """The bridge for ``hub`` (nmdc.Hub) over ``accounts`` (txwtf_accounts.TxwtfAccounts: its
    base URL, transport and host)."""

    def __init__(self, hub, accounts, *, poll: float = POLL, clock=time.monotonic):
        self.hub = hub
        self.accounts = accounts
        self.poll = poll
        self.clock = clock
        self.posted: OrderedDict[str, None] = OrderedDict()  # message ids the hub posted
        self.names: OrderedDict[str, str] = OrderedDict()  # TX.WTF user id -> username
        self.seen: dict[str, dict[str, str]] = {}  # session key -> conversation id -> last message at
        self.said: dict[str, set[str]] = {}  # session key -> what the bot said once (per target)
        # session key -> nick key of a name shown in a From: -> the TX.WTF user id behind it
        self.shown: dict[str, OrderedDict[str, str]] = {}
        self.inflight: dict[str, int] = {}  # conversation id -> the hub's posts into it under way
        self.failing: dict[int, int] = {}  # session id -> the status its looks last got, not a 200
        self.locks: dict[str, asyncio.Lock] = {}  # session key -> its posts, in order
        self.polling: set[int] = set()  # sessions (by id) with a look under way
        self.timer = None
        self.tasks: set[asyncio.Task] = set()

    # -- who -------------------------------------------------------------------------------------

    @staticmethod
    def grant(s):
        """``s``'s TX.WTF session (a Grant), or None."""
        g = getattr(s, "grant", None)
        return g if g is not None and getattr(g, "token", "") and getattr(g, "user_id", "") else None

    def _current(self, s) -> bool:
        """Whether ``s`` is still the hub's session for its nick (it hasn't left)."""
        return self.hub.users.get(getattr(s, "key", None)) is s

    def account_of(self, k: str, s=None) -> str:
        """The TX.WTF user id behind nick key ``k``: for ``s``, the one a From: it was shown by
        that name came from, first; else as the hub knows it, an NMDC login's, a relay client's
        (its row's account), a DC proxy's; "" for none."""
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

    def name_for(self, uid: str) -> str:
        """The name a TX.WTF user's message comes from on NMDC: the nick the hub lists them by
        (an NMDC login's, a relay client's), else their TX.WTF username."""
        for u in self.hub.users.values():
            g = self.grant(u)
            if g is not None and g.user_id == uid:
                return u.nick
        for p in self.hub.participants.values():
            if (p.account or self.hub.relay_account(p)) == uid:
                return p.name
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
            status, got, uid = await self._post(g, self.account_of(k, s), target, unescape(body))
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
        check = getattr(self.accounts, "still_valid", None)
        valid = await check(g) if check is not None else None
        if valid:  # the session holds: TX.WTF refused this one
            self.hub.bot_pm(s, f"Message to {target} not sent: {why or self._refused()}.")
        elif valid is False and self._current(s) and hasattr(self.accounts, "end"):
            self.hub.bot_pm(s, f"Message to {target} not sent: your session{self._on()} ended.")
            self.accounts.end(s)  # its line, and the login closes
        else:
            self.hub.bot_pm(s, f"Message to {target} not sent: your session{self._on()} ended. "
                               "Reconnect to sign in again.")

    async def _post(self, g, uid: str, target: str, content: str) -> tuple[int, str, str]:
        """(status, why, the user id) of posting ``content`` to user ``uid`` (or ``target`` by
        username), as ``g``'s user. 200 once TX.WTF took it."""
        base = self.accounts.base
        h = {"Authorization": f"Bearer {g.token}"}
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
        """Look at the logins' conversations every ``poll`` seconds."""
        def tick():
            self.timer = self.hub.call_later(self.poll, tick)
            for s in list(self.hub.users.values()):
                if s.online:
                    self._begin(s)
        self.timer = self.hub.call_later(self.poll, tick)

    def opened(self, s) -> None:
        """``s`` is online with its TX.WTF session: its first look now, which takes its
        conversations as they are. At the next tick instead, up to ``poll`` seconds later, it would
        take a message that came after the login as one that was already there."""
        self._begin(s)

    def _begin(self, s) -> None:
        if self.grant(s) is not None and s.id not in self.polling:
            self.polling.add(s.id)
            if not self._spawn(self._look(s)):
                self.polling.discard(s.id)  # no loop to run it: not under way

    def closed(self, s) -> None:
        """``s`` left: nothing of its is kept."""
        for d in (self.seen, self.said, self.shown, self.locks):
            d.pop(s.key, None)
        self.failing.pop(s.id, None)

    async def _look(self, s) -> None:
        try:
            await self.look(s)
        finally:
            self.polling.discard(s.id)

    async def look(self, s) -> int:
        """One look at ``s``'s conversations: their new messages to its NMDC client. How many.
        A conversation counts as read only once its messages are in hand: one that couldn't be
        read (a 429, a 5xx, no answer, the hub's own post into it under way) is read again at
        the next look."""
        g = self.grant(s)
        if g is None or not self._current(s):
            return 0  # it left: closed() dropped its state, which this mustn't make again
        base = self.accounts.base
        h = {"Authorization": f"Bearer {g.token}"}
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
                    self.seen[s.key] = {str(conv["id"]): str(conv.get("last_message_at") or "")
                                        for conv in convs}
                    log.info("txwtf dms: %s's conversations taken as they are (%d)", s.nick,
                             len(convs))  # a line for each login: app.sh waits for it
                    return 0
                for conv in convs:
                    cid = str(conv["id"])
                    lm = str(conv.get("last_message_at") or "")
                    was = seen.get(cid)
                    if not lm or was == lm:
                        continue
                    n = await self._news(c, h, s, g, conv, cid, was or "")
                    if not self._current(s):
                        break
                    if n is not None:
                        seen[cid] = lm
                        sent += n
        except Exception as e:  # noqa: BLE001 - TX.WTF away: the next look
            log.info("txwtf dms: a look failed: %s", type(e).__name__)
        return sent

    async def _news(self, c, h, s, g, conv: dict, cid: str, since: str) -> int | None:
        """Conversation ``cid``'s messages after ``since``, from anyone but ``s``'s user, as
        ``$To:``; an encrypted one's announced. None when they couldn't be read, or while the
        hub's own post into it is under way (a message read may be that post, its id not kept
        yet): the next look reads them again. Nothing is sent until all of them are in hand."""
        base = self.accounts.base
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
                return 1
            return 0
        r = await c.get(f"{base}/social/dm/conversations/{cid}/messages", headers=h,
                        params={"limit": "20"})
        self._answer(s, f"conversation {cid}", r.status_code)
        if r.status_code != 200 or cid in self.inflight:
            return None
        new = []
        for m in reversed(_json(r) if isinstance(_json(r), list) else []):
            mid, sid = str(m.get("id") or ""), str(m.get("sender_id") or "")
            if str(m.get("created_at") or "") <= since or sid == g.user_id or mid in self.posted:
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
        return len(new)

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

    def _spawn(self, coro) -> bool:
        try:
            t = asyncio.get_running_loop().create_task(coro)
        except RuntimeError:
            coro.close()
            return False
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)
        return True
