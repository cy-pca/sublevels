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

**Calls** (docs/CALLS.md §9 C4). A call link is a second relay connection from the same device,
admitted by a TX.WTF call token (``call:<call>/<sub>``, in the room ``call-<id>``), and the
registry marks it: its connection's ``call`` is the call's id once it has joined that room. It
is never a participant: it neither lists, renames nor replaces a row, gives none its pid, and
counts for no account (:func:`connections`). Before its join, a call link reads nothing and
sends nothing (the relay holds it), and the registry has no ``call`` on it yet.

**Names** (P2 §3, P3 §5). Each is listed under its relay username. libcvc 4.0.11 tells a program
neither which registry entry a caller is (``ctx.client`` is later) nor who holds an entry, so the
hub can't tie a principal to an entry: a linked connection keeps its relay name here (the hub's
own surfaces keyed by the caller, its chat lines, use the account's), and a hello can't name an
entry it isn't sure is the caller's. libcvc 4.0.11 has no verdict on ``server.set username``
either (transfix/libcvc#1657), so a client may take an account's name on the relay: :func:`split`
keeps it out of NMDC, and the hub logs it.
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
    # A signed-in account's DC proxy (D20, P5 §6.1): listed active (M:A) with its slots and share,
    # and the TLS bit when the proxy listener has TLS. Not from the registry: the hub's own.
    proxy: bool = False
    slots: int = 0
    share: int = 0
    tls: bool = False
    # Its TX.WTF user id where the hub itself knows it (a DC proxy's, from its principal). A relay
    # client's comes from Hub.relay_account (DM1), never a field here.
    account: str = ""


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


def read(tree, room: str | None, declared: dict[str, tuple[str, str]]) -> list[Participant]:
    """The relay's clients with a connection open, newest connection each, as participants.
    ``declared``: casefolded name -> (label, version), from ``sublevels.hello``."""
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
            if not pid or r.get(f"{c}.transport") not in TRANSPORTS or is_call(r, c):
                continue
            label, version = declared.get(name.casefold(), ("", ""))
            if not label:
                label = declared_label(r.get(f"{base}.kind"))
                version = r.get(f"{c}.version")
            if not label and room and CONFERENCE & set(
                    r.children(f"conf.rooms.{room}.participants.{pid}")):
                label = "cyprty"
            shown = nick_safe(name)
            out[shown.casefold()] = Participant(shown, pid, label or "ariadne",
                                                clean_version(version), cid, name)
            break
    return list(out.values())


def is_call(r: _Reader, c: str) -> bool:
    """Whether the registry's connection at C is a call link (it names its call)."""
    return r.get(f"{c}.call") != ""


def connections(tree, cid: str) -> tuple[list[str], bool]:
    """Client id ``cid``'s open relay connections, by pid, as :func:`read` counts them (no call
    link), and whether its device proved its key (the record's ``verified``). The hub's
    ``account`` on a relay row needs exactly one, verified (Hub.note_client)."""
    r = _Reader(tree)
    base = f"{ROOT}.{cid}"
    if not cid or r.get(f"{base}.active") != "1":
        return [], False
    pids = []
    for n in r.children(f"{base}.connections"):
        c = f"{base}.connections.{n}"
        pid = r.get(f"{c}.pid")
        if (r.get(f"{c}.active") == "1" and r.get(f"{c}.engine") != "1" and pid
                and r.get(f"{c}.transport") in TRANSPORTS and not is_call(r, c)):
            pids.append(pid)
    return pids, r.get(f"{base}.verified") in ("1", "true")


def split(got: list[Participant], owned) -> tuple[list[Participant], list[Participant]]:
    """``got`` as (listed, impostors): an impostor holds, on the relay, a name ``owned(name)``
    says is an account's (P2 §3). The relay names an account's own connection guest-<hex> (the app
    never asks it for the account's name), and the hub can't tell an owner's entry from another's
    (transfix/libcvc#1657), so any such entry is one."""
    listed, impostors = [], []
    for p in got:
        if owned(p.username):
            impostors.append(p)
        else:
            listed.append(p)
    return listed, impostors


class Sync:
    """Reads the relay's registry every ``every`` seconds into ``hub.set_participants``."""

    def __init__(self, hub, tree, room: str | None, call_later, every: float = EVERY):
        self.hub = hub
        self.tree = tree
        hub.registry = tree  # for Hub.note_client: a client id's connections, now
        self.room = room
        self.call_later = call_later
        self.every = every
        self.failed = False

    def step(self) -> None:
        try:
            got = read(self.tree, self.room, self.hub.declared)
        except Exception as e:  # noqa: BLE001 - the registry is the relay's; keep the last list
            if not self.failed:
                log.warning("participants: reading the relay's registry failed: %s", e)
            self.failed = True
            return
        self.failed = False
        listed, impostors = split(got, self.hub.name_owned)
        self.hub.set_participants(listed)
        if impostors:
            self.hub.refuse_impostors(impostors)

    def start(self) -> None:
        def tick():
            self.step()
            self.call_later(self.every, tick)
        self.call_later(self.every, tick)
