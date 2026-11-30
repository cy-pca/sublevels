"""Everyone on the relay in the NMDC user list, labelled by client (D18, docs/EVERY_CLIENT.md §1;
P2 §5-6).

The relay keeps a record of every client it serves (libcvc ARISRV_IDENTITY §2.2, under
``arisrv.clients``, which no client is sent): its username, and a log of its connections with
whether each is open. :func:`read` turns the open ones into :class:`Participant` s, and the hub
lists them to NMDC clients as users of its own writing (``Hub.set_participants``), with
``$Hello``/``$MyINFO`` on arrival and ``$Quit`` when they go. libcvc 4.0.11 tells a program
nothing when a relay connection closes, so :class:`Sync` reads the registry every ``EVERY``
seconds.

Each one's label (P2 §5) is, in order:

- what it declared: the app's ``sublevels.hello`` (``sublevels``; nicotina's shell may say
  ``nicotina``), or the registry's ``kind`` where the host sends one (libcvc ID5a);
- ``cyprty`` for a conference client: its participant subtree in the room has a conference
  client's state (``CONFERENCE``), which a plain ``relay:`` document's lacks;
- ``ariadne`` for anything else on the relay.

A label says which client someone uses. It proves nothing, and the hub trusts nothing by it.

**Names** (P2 §3, P3 §5). A client that says hello with its registry client id (``server.whoami``
gives it; the relay sends no client the registry, so another can't name it) is known by its
principal: a signed-in or linked one is shown under its account's username, whatever the relay
calls it. libcvc 4.0.11 has no verdict on ``server.set username`` (transfix/libcvc#1657), so a
client may take an account's name on the relay: :func:`split` keeps such an impostor out of NMDC,
and the hub logs it and closes it when it knows its principal.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

log = logging.getLogger("sublevels.participants")

EVERY = 2.0  # seconds between reads of the relay's registry
ROOT = "arisrv.clients"  # libcvc client_registry::kRoot
LABELS = ("nmdc", "sublevels", "cyprty", "nicotina", "ariadne")
DECLARABLE = frozenset(LABELS) - {"nmdc"}  # nmdc is the hub's own connections'
TRANSPORTS = ("grpc", "ws")  # relay clients; a program's listeners' (nmdc, nmdcs) are the hub's
# A conference client's participant state (cyprty's pose, media and avatar), which a document's
# relay connection (intent and presence only, libcvc 4.0.11) has none of. Not profile: the relay
# writes profile.name for any named participant. Checked against a real cyprty client by D18's
# thistledown test (EVERY_CLIENT §6).
CONFERENCE = frozenset({"pose", "streams", "avatar", "media"})
_NOT_IN_NICK = re.compile(r"[\s$|<>\x00-\x1f\x7f-\x9f]")
_VERSION = re.compile(r"[^\x21-\x7e]")


@dataclass(frozen=True)
class Participant:
    name: str  # as NMDC clients see it (nick-safe): its account's, else its relay username
    pid: str  # its connection's participant id
    label: str
    version: str = ""
    client_id: str = ""  # the relay registry's
    username: str = ""  # the relay's name for it
    account: str = ""  # the TX.WTF account its hello's principal is (signed in or linked)
    principal: str = ""  # its hello's principal id ("" when it said none)


def nick_safe(name: str) -> str:
    return (_NOT_IN_NICK.sub("_", name.strip()) or "someone")[:64]


def declared_label(label: str) -> str:
    """``label`` when a client may declare it, else ""."""
    label = str(label or "").strip().lower()
    return label if label in DECLARABLE else ""


def clean_version(version: str) -> str:
    """A version as a tag's ``V:`` can hold: printable, no spaces, ``,`` ``$`` ``|`` ``<`` ``>``
    left out, at most 32 bytes."""
    v = _VERSION.sub("", str(version or ""))
    return re.sub(r"[,$|<>]", "", v)[:32]


def with_label(description: str, label: str) -> str:
    """``description`` with `` [label]`` at its end, before the tag when it ends with one."""
    head, tag = description, ""
    if description.endswith(">") and "<" in description:
        i = description.rfind("<")
        head, tag = description[:i], description[i:]
    sep = "" if not head or head.endswith(" ") else " "
    return f"{head}{sep}[{label}]{tag}"


class _Reader:
    """The relay's tree, read one node at a time (``Host._children`` when it has it)."""

    def __init__(self, tree):
        self.tree = tree

    def children(self, path: str) -> list[str]:
        kids = getattr(self.tree, "_children", None)
        if kids is not None:
            return list(kids(path) or [])
        node = self.tree.get_tree(path)
        return list(node) if isinstance(node, dict) else []

    def get(self, path: str) -> str:
        return str(self.tree.get(path) or "")


def _seq(name: str) -> int:
    return int(name[1:]) if name[1:].isdigit() else -1


def read(tree, room: str | None, declared: dict[str, tuple[str, str]],
         claims: dict[str, dict] | None = None) -> list[Participant]:
    """The relay's clients with a connection open, newest connection each, as participants.
    ``declared``: casefolded name -> (label, version), from a ``sublevels.hello`` without a client
    id; ``claims``: client id -> {label, version, account, principal}, from one with."""
    claims = claims or {}
    r = _Reader(tree)
    out: dict[str, Participant] = {}
    for cid in r.children(ROOT):
        base = f"{ROOT}.{cid}"
        if r.get(f"{base}.active") != "1":
            continue
        name = r.get(f"{base}.username")
        if not name:
            continue
        for n in sorted(r.children(f"{base}.connections"), key=_seq, reverse=True):
            c = f"{base}.connections.{n}"
            if r.get(f"{c}.active") != "1" or r.get(f"{c}.engine") == "1":
                continue
            pid = r.get(f"{c}.pid")
            if not pid or r.get(f"{c}.transport") not in TRANSPORTS:
                continue
            claim = claims.get(cid) or {}
            label, version = (claim["label"], claim["version"]) if claim else \
                declared.get(name.casefold(), ("", ""))
            if not label:
                label = declared_label(r.get(f"{base}.kind"))
                version = r.get(f"{c}.version")
            if not label and room and CONFERENCE & set(
                    r.children(f"conf.rooms.{room}.participants.{pid}")):
                label = "cyprty"
            account = str(claim.get("account") or "")
            shown = nick_safe(account or name)
            out[shown.casefold()] = Participant(shown, pid, label or "ariadne",
                                                clean_version(version), cid, name, account,
                                                str(claim.get("principal") or ""))
            break
    return list(out.values())


def split(got: list[Participant], owned) -> tuple[list[Participant], list[Participant]]:
    """``got`` as (listed, impostors): an impostor holds, on the relay, a name ``owned(name)``
    says is an account's, without being that account (P2 §3)."""
    from .reserved import fold
    listed, impostors = [], []
    for p in got:
        if owned(p.username) and fold(p.username) != fold(p.account):
            impostors.append(p)
        else:
            listed.append(p)
    return listed, impostors


class Sync:
    """Reads the relay's registry every ``every`` seconds into ``hub.set_participants``."""

    def __init__(self, hub, tree, room: str | None, call_later, every: float = EVERY):
        self.hub = hub
        self.tree = tree
        self.room = room
        self.call_later = call_later
        self.every = every
        self.failed = False

    def step(self) -> None:
        try:
            got = read(self.tree, self.room, self.hub.declared, self.hub.claims)
        except Exception as e:  # noqa: BLE001 - the registry is the relay's; keep the last list
            if not self.failed:
                log.warning("participants: reading the relay's registry failed: %s", e)
            self.failed = True
            return
        self.failed = False
        listed, impostors = split(got, self.hub.name_owned)
        self.hub.set_participants(listed)
        if impostors:
            self.hub.refuse_impostors(impostors, getattr(self.tree, "disconnect", None))

    def start(self) -> None:
        def tick():
            self.step()
            self.call_later(self.every, tick)
        self.call_later(self.every, tick)
