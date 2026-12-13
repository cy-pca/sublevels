"""NMDC private messages as TX.WTF conversations, for NMDC users logged in with their TX.WTF
password (DM3a, docs/CLIENT_DMS.md; CALLS.md §4, C-D5: one set of DMs, TX.WTF's conversations the
store). The hub already holds each such login's session (txwtf_accounts.Grant, memory only), and
it acts with it here as that user, through TX.WTF's own HTTP API:

- **Out.** A ``$To:`` from such a login to someone with a TX.WTF account goes into the TX.WTF
  conversation between them (``POST /social/dm/conversations?other_user_id=``, then ``POST
  .../messages``). That someone is an NMDC user who logged in the same way, a relay client whose
  own calls act as an account (its row's ``account``), a DC proxy, or an account not on the hub
  (a TX.WTF username, looked up with ``GET /user/by-username/``). An NMDC recipient online gets
  the ``$To:`` too, once TX.WTF has taken it, so its blocks and DM settings hold on NMDC as well:
  a refusal is the bot's line instead. TX.WTF away (no answer, or a 5xx), it goes to an online
  recipient as before DM3, unkept. An app user reads it in the app's Messages (DM1), which reads
  TX.WTF.
- **In.** Every ``POLL`` seconds each such login's conversations are read (``GET
  /social/dm/conversations``); one whose last message moved has its new messages, from anyone
  but the user, sent to the NMDC client as ``$To:`` from the sender's name as the hub lists them
  (an online user's nick, a relay client's name), else their TX.WTF username. The first look
  takes the conversations as they are: what came while the user was away is in the app.
- **Not twice.** The ids of the messages the hub posted are kept (``posted``): the recipient's
  own poll skips them, since it had them as ``$To:`` already.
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

from .codec import escape, unescape

log = logging.getLogger("sublevels.txwtf_dms")

POLL = 5.0  # seconds between the looks at each login's conversations
KEEP = 4096  # posted message ids kept, and names known
TIMEOUT = 5.0


def _json(r) -> Any:
    try:
        return r.json()
    except ValueError:
        return {}


def _detail(r) -> str:
    d = _json(r)
    return str(d.get("detail") or "") if isinstance(d, dict) else ""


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
        self.locks: dict[str, asyncio.Lock] = {}  # session key -> its posts, in order
        self.polling: set[str] = set()
        self.timer = None
        self.tasks: set[asyncio.Task] = set()

    # -- who -------------------------------------------------------------------------------------

    @staticmethod
    def grant(s):
        """``s``'s TX.WTF session (a Grant), or None."""
        g = getattr(s, "grant", None)
        return g if g is not None and getattr(g, "token", "") and getattr(g, "user_id", "") else None

    def account_of(self, k: str) -> str:
        """The TX.WTF user id behind nick key ``k``, as the hub knows it: an NMDC login's, a relay
        client's (its row's account), a DC proxy's; "" for none."""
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
        from ..participants import nick_safe
        return nick_safe(self.names.get(uid) or f"user{uid}")

    def bridges(self, s, k: str, target: str) -> bool:
        """Whether ``s``'s ``$To: target`` (nick key ``k``) goes through TX.WTF: ``s`` is a TX.WTF
        login and the target has an account that isn't ``s``'s, or is a TX.WTF username no one on
        the hub has."""
        g = self.grant(s)
        if g is None:
            return False
        uid = self.account_of(k)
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
        lock = self.locks.setdefault(s.key, asyncio.Lock())
        async with lock:
            g = self.grant(s)
            if g is None:
                return
            uid = self.account_of(k)
            status, got = await self._post(g, uid, target, unescape(body))
            u = self.hub.users.get(k)
            p = None if u is not None else self.hub.participants.get(k)
            if status == 200:
                self.hub.counters.add("pm_txwtf")
                if u is not None:
                    self.hub.send(u, text)
                elif p is None:
                    self._once(s, f"kept:{k}", f"{target} isn't on the hub: your message is in your "
                                               f"conversation{self._on()}.")
                return
            if status in (401, 403):
                self.hub.counters.drop("pm_txwtf_refused")
                why = got or "they don't take your messages"
                self.hub.bot_pm(s, f"Message to {target} not sent: {why}.")
                return
            if status == 404:
                self.hub.counters.drop("pm_offline")
                self.hub.bot_pm(s, f"{target} is not online.")
                return
            if status == 409:  # end-to-end encrypted there: never bridged
                self._once(s, f"e2ee:{k}", f"Your conversation with {target}{self._on()} is "
                                           "end-to-end encrypted, so messages from here aren't kept "
                                           "in it. Read and write it in the app.")
            else:  # TX.WTF away: as before DM3
                log.info("txwtf dms: a message wasn't kept (%s)", status or "no answer")
            if u is not None:
                self.hub.send(u, text)
            elif p is not None:
                self.hub._pm_participant(s, p, body)
            else:
                self.hub.bot_pm(s, f"{target} is not online.")

    async def _post(self, g, uid: str, target: str, content: str) -> tuple[int, str]:
        """(status, why) of posting ``content`` to user ``uid`` (or ``target`` by username), as
        ``g``'s user. 200 once TX.WTF took it."""
        base = self.accounts.base
        h = {"Authorization": f"Bearer {g.token}"}
        try:
            async with self._client() as c:
                if not uid:
                    r = await c.get(f"{base}/user/by-username/{quote(target, safe='')}", headers=h)
                    if r.status_code != 200:
                        return (404 if r.status_code == 404 else r.status_code), _detail(r)
                    uid = str(_json(r).get("id") or "")
                    if not uid or uid == g.user_id:
                        return 404, ""
                r = await c.post(f"{base}/social/dm/conversations", headers=h,
                                 params={"other_user_id": uid})
                if r.status_code != 200:
                    return r.status_code, _detail(r)
                conv = _json(r)
                if conv.get("is_encrypted"):
                    return 409, ""
                r = await c.post(f"{base}/social/dm/conversations/{conv.get('id')}/messages",
                                 headers=h, json={"content": content})
                if r.status_code != 200:
                    return r.status_code, _detail(r)
                self._keep(self.posted, str(_json(r).get("id") or ""), None)
                return 200, ""
        except Exception as e:  # noqa: BLE001 - TX.WTF away: the caller falls back
            log.info("txwtf dms: TX.WTF didn't answer: %s", type(e).__name__)
            return 0, ""

    # -- in ----------------------------------------------------------------------------------------

    def start(self) -> None:
        """Look at the logins' conversations every ``poll`` seconds."""
        def tick():
            self.timer = self.hub.call_later(self.poll, tick)
            for s in list(self.hub.users.values()):
                if self.grant(s) is not None and s.key not in self.polling and s.online:
                    self.polling.add(s.key)
                    self._spawn(self._look(s))
        self.timer = self.hub.call_later(self.poll, tick)

    def closed(self, s) -> None:
        """``s`` left: nothing of its is kept."""
        for d in (self.seen, self.said, self.locks):
            d.pop(s.key, None)

    async def _look(self, s) -> None:
        try:
            await self.look(s)
        finally:
            self.polling.discard(s.key)

    async def look(self, s) -> int:
        """One look at ``s``'s conversations: their new messages to its NMDC client. How many."""
        g = self.grant(s)
        if g is None:
            return 0
        base = self.accounts.base
        h = {"Authorization": f"Bearer {g.token}"}
        first = s.key not in self.seen
        seen = self.seen.setdefault(s.key, {})
        sent = 0
        try:
            async with self._client() as c:
                r = await c.get(f"{base}/social/dm/conversations", headers=h,
                                params={"limit": "50", "offset": "0"})
                if r.status_code != 200:
                    return 0
                for conv in _json(r) if isinstance(_json(r), list) else []:
                    cid = str(conv.get("id") or "")
                    lm = str(conv.get("last_message_at") or "")
                    if not cid or conv.get("is_group"):
                        continue
                    was = seen.get(cid)
                    seen[cid] = lm
                    if first or not lm or was == lm:
                        continue
                    sent += await self._news(c, h, s, g, conv, cid, was or "")
        except Exception as e:  # noqa: BLE001 - TX.WTF away: the next look
            log.info("txwtf dms: a look failed: %s", type(e).__name__)
        return sent

    async def _news(self, c, h, s, g, conv: dict, cid: str, since: str) -> int:
        """Conversation ``cid``'s messages after ``since``, from anyone but ``s``'s user, as
        ``$To:``; an encrypted one's announced."""
        base = self.accounts.base
        if conv.get("is_encrypted"):
            r = await c.get(f"{base}/e2ee/dm/conversations/{cid}/messages", headers=h,
                            params={"limit": "1"})
            msgs = (_json(r) or {}).get("messages") or [] if r.status_code == 200 else []
            if msgs and str(msgs[0].get("sender_id")) != g.user_id \
                    and str(msgs[0].get("id")) not in self.posted:
                who = await self._who(c, h, cid, str(msgs[0].get("sender_id")))
                self.hub.bot_pm(s, f"{who} wrote to you, end-to-end encrypted: read it in the app.")
                return 1
            return 0
        r = await c.get(f"{base}/social/dm/conversations/{cid}/messages", headers=h,
                        params={"limit": "20"})
        if r.status_code != 200:
            return 0
        n = 0
        for m in reversed(_json(r) if isinstance(_json(r), list) else []):
            mid, sid = str(m.get("id") or ""), str(m.get("sender_id") or "")
            if str(m.get("created_at") or "") <= since or sid == g.user_id or mid in self.posted:
                continue
            if m.get("is_locked"):
                continue  # a paid message, unlocked in the app only
            who = await self._who(c, h, cid, sid)
            text = str(m.get("content") or "")
            self.hub.send(s, f"$To: {s.nick} From: {who} $<{who}> {escape(text)}|")
            self.hub.counters.add("pm_from_txwtf")
            n += 1
        return n

    async def _who(self, c, h, cid: str, uid: str) -> str:
        if uid not in self.names:
            r = await c.get(f"{self.accounts.base}/social/dm/conversations/{cid}/participants",
                            headers=h)
            for p in _json(r) if r.status_code == 200 and isinstance(_json(r), list) else []:
                if p.get("user_id") is not None and p.get("username"):
                    self._keep(self.names, str(p["user_id"]), str(p["username"]))
        return self.name_for(uid)

    # -- helpers -----------------------------------------------------------------------------------

    def _on(self) -> str:
        host = getattr(self.accounts, "host", "")
        return f" on {host}" if host else ""

    def _once(self, s, key: str, line: str) -> None:
        said = self.said.setdefault(s.key, set())
        if key not in said:
            said.add(key)
            self.hub.bot_pm(s, line)

    @staticmethod
    def _keep(d: OrderedDict, k: str, v) -> None:
        if not k:
            return
        d[k] = v
        d.move_to_end(k)
        while len(d) > KEEP:
            d.popitem(last=False)

    def _client(self):
        import httpx
        return httpx.AsyncClient(timeout=TIMEOUT, transport=self.accounts.transport)

    def _spawn(self, coro) -> None:
        try:
            t = asyncio.get_running_loop().create_task(coro)
        except RuntimeError:
            coro.close()
            return
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)
