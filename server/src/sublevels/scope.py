"""What each relay principal reads (FU2c part 2, docs/CLIENT_FILES.md): the tree every connection
read before, and only its own account's Files subtree.

The relay sends a connection only the tree under the prefixes ``host.read_scope`` gives its
principal (libcvc ARIADNE.md §9.8.5), plus its own participant subtree.

- **A signed-in principal**, or a guest connection linked to an account (links.py), reads
  ``sublevels.server``, ``sublevels.hubs``, ``sublevels.hublist`` and the room's ``conf``, and its
  account's ``sublevels.files.<key>``, where its DC proxy pushes its latest search's results
  (proxy.Proxy, "the pushed results").
- **A guest** reads what an NMDC guest is shown: the server, the hub list and the hub's own
  subtree but for the users' TX.WTF ids (``users.rows_accounts``, and which of them are NMDC
  guests', ``users.rows_nmdc_guests``).
- **A TX.WTF guest** (its principal ``txguest:``, or a guest connection linked to one, DM3c)
  reads those too (C4, calls-c3c4-design.md §3.2's option (a)). It's a TX.WTF identity, which may
  DM and call those ids already, and the user list's Message and Call need them. A plain relay
  guest still reads none (#212).
- **On a hub for registered users only** (``allow_guests`` off), which turns NMDC guests away,
  a guest of either kind reads the hub's name, topic, documents, NMDCS address and user count
  alone: no chat, no user list, no accounts, and no ``conf`` (the room's chat and bridged users).
  A change to ``allow_guests`` asks again for every guest.

The hook needs ``host.authenticate``, so :func:`install` runs only where server.authenticate
installs one; without it the hub writes nothing under ``sublevels.files`` (``Hub.read_scoped``),
and the client polls ``sublevels.files.results`` instead."""

from __future__ import annotations

import hashlib
import logging
from collections import OrderedDict

from . import NAMESPACE
from .identity import TXWTF_GUEST, signed_in

log = logging.getLogger("sublevels.scope")

SHARED = (f"{NAMESPACE}.server", f"{NAMESPACE}.hubs", f"{NAMESPACE}.hublist", "conf")
FILES = f"{NAMESPACE}.files"
# a hub's subtree (Hub.publish) as a guest reads it: always, and where the hub takes guests; the
# rest, users.rows_accounts, is signed-in principals' alone (test_published_tree checks they cover
# every key Hub.publish writes)
HUB_ANYONE = ("name", "topic", "bot", "nmdcs", "room", "documents", "geo_attribution",
              "share_total", "series", "users.count")
HUB_GUESTS = ("users.list", "users.rows", "users.names", "chat")
# beside the rows, signed-in principals' and TX.WTF guests' alone: the rows' TX.WTF ids, and which
# are an NMDC guest's (its TX.WTF guest of one session, DM3b: no app answers a call for it)
HUB_ACCOUNTS = ("users.rows_accounts", "users.rows_nmdc_guests")
GUESTS_KEPT = 4096  # guest principals asked about, kept to ask again


def files_key(pid: str) -> str:
    """The node name of account PID (a signed-in principal id) under ``sublevels.files``: ``u<id>``
    for TX.WTF user ID, else a hash of the principal id (a hub account's name may hold anything)."""
    kind, _, rest = pid.partition(":")
    if kind == "txwtf" and rest.isdigit():
        return "u" + rest
    return "a" + hashlib.sha256(pid.encode()).hexdigest()[:24]


def files_path(pid: str) -> str:
    return f"{FILES}.{files_key(pid)}"


def account_of(principal: dict, links=None) -> str | None:
    """The signed-in principal id whose Files subtree PRINCIPAL reads: its own, or the account a
    guest connection is linked to (links.Links); None for a guest."""
    pid = str((principal or {}).get("id") or "")
    if signed_in(pid):
        return pid
    link = links.links.get(pid) if links is not None and pid else None
    acct = str(link["principal"].get("id") or "") if link is not None else ""
    return acct if signed_in(acct) else None


def txwtf_guest(principal: dict, links=None) -> bool:
    """Whether PRINCIPAL is a TX.WTF guest (``txguest:``), or a guest connection linked to one."""
    pid = str((principal or {}).get("id") or "")
    if pid.startswith(TXWTF_GUEST):
        return True
    link = links.links.get(pid) if links is not None and pid else None
    return link is not None and str(link["principal"].get("id") or "").startswith(TXWTF_GUEST)


def reads(principal: dict, links=None, hub=None) -> list[str]:
    """The read_scope hook's answer for PRINCIPAL (HUB: the hub, for its path and allow_guests)."""
    acct = account_of(principal, links)
    if acct:
        return list(SHARED) + [files_path(acct)]
    guests = hub is None or bool(hub.config.allow_guests)
    path = hub.tree_path if hub is not None else f"{NAMESPACE}.hubs.main"
    accounts = HUB_ACCOUNTS if guests and txwtf_guest(principal, links) else ()
    return [f"{NAMESPACE}.server", f"{NAMESPACE}.hublist"] + \
        [f"{path}.{k}" for k in HUB_ANYONE + (HUB_GUESTS if guests else ()) + accounts] + \
        (["conf"] if guests else [])


def install(host, hub, links=None) -> None:
    """Declare the read_scope hook on HOST (one with an authenticate hook); ask it again whenever a
    guest connection links or unlinks, and for every guest when the hub's allow_guests changes;
    and let the hub write what only some principals read."""
    guests: OrderedDict[str, None] = OrderedDict()  # guest principals asked about

    def scope(principal: dict) -> list[str]:
        pid = str((principal or {}).get("id") or "")
        if pid and not signed_in(pid):
            guests[pid] = None
            guests.move_to_end(pid)
            while len(guests) > GUESTS_KEPT:
                guests.popitem(last=False)
        return reads(principal, links, hub)

    def changed(pid: str) -> None:
        try:
            host.refresh_scope(pid)
        except Exception:  # noqa: BLE001 - its connections keep what they read; logged
            log.exception("scope: refreshing %s's read scope failed", pid)

    def rescope() -> None:
        for pid in list(guests):
            changed(pid)

    host.read_scope(scope)
    if links is not None:
        links.on_change = changed
    hub.on_rescope = rescope
    hub.read_scoped = True
