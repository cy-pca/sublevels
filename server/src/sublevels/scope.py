"""What each relay principal reads (FU2c part 2, docs/CLIENT_FILES.md): the tree every connection
read before, and only its own account's Files subtree.

The relay sends a connection only the tree under the prefixes ``host.read_scope`` gives its
principal (libcvc ARIADNE.md §9.8.5), plus its own participant subtree. Here every principal reads
what every connection read before, ``sublevels.server``, ``sublevels.hubs``, ``sublevels.hublist``
and the room's ``conf``. A signed-in principal, or a guest connection linked to an account
(links.py), reads its account's ``sublevels.files.<key>`` too, where its DC proxy pushes its latest
search's results (proxy.Proxy, "the pushed results").

The hook needs ``host.authenticate``, so :func:`install` runs only where server.authenticate
installs one; without it the hub writes nothing under ``sublevels.files`` (``Hub.read_scoped``),
and the client polls ``sublevels.files.results`` instead."""

from __future__ import annotations

import hashlib
import logging

from . import NAMESPACE
from .identity import signed_in

log = logging.getLogger("sublevels.scope")

SHARED = (f"{NAMESPACE}.server", f"{NAMESPACE}.hubs", f"{NAMESPACE}.hublist", "conf")
FILES = f"{NAMESPACE}.files"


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


def reads(principal: dict, links=None) -> list[str]:
    """The read_scope hook's answer for PRINCIPAL."""
    acct = account_of(principal, links)
    return list(SHARED) + ([files_path(acct)] if acct else [])


def install(host, hub, links=None) -> None:
    """Declare the read_scope hook on HOST (one with an authenticate hook), ask it again whenever a
    guest connection links or unlinks, and let the hub's DC proxies push results."""
    host.read_scope(lambda principal: reads(principal, links))

    def changed(pid: str) -> None:
        try:
            host.refresh_scope(pid)
        except Exception:  # noqa: BLE001 - its connections keep what they read; logged
            log.exception("scope: refreshing %s's read scope failed", pid)

    if links is not None:
        links.on_change = changed
    hub.read_scoped = True
