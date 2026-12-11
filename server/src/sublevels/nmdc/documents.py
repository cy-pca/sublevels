"""The hub's documents (roadmap D9, P2 §7): the message of the day and the rules.

Operators edit them through the admin API (``PUT /admin/documents/<name>``), and later through the
hub's own commands (P6). Vanilla NMDC users get them as chat lines from the hub bot: the message
of the day at login, and either one on ``+motd`` and ``+rules``. Native clients read them under
``sublevels.hubs.<hub_id>.documents``, and anyone can read them at ``GET /documents/<name>``.

With a database (``sublevels.db``, D17) an edit outlives a restart: the hub reads the documents at
startup and writes each edit back through the database's writer. Without one, edits last for the
run. Until an operator edits one, a document is the configured text (``HubConfig.motd``,
``HubConfig.rules``). An admin's topic (P6 §3) is kept with them, as the document ``topic``, and so
are the hub bot's nick and description (P3 §4: ``bot_nick``, ``bot_description``) and the password
settings for the hub's own accounts (P2 §4: ``password_requires_tls``,
``plain_password_warning``), which win over the configured ones once an admin sets them.
"""

from __future__ import annotations

import logging
import time

log = logging.getLogger("sublevels.documents")

NAMES = ("motd", "rules")
# kept beside the documents: the bot (P3 §4), and whether a password may come over plain NMDC
# and what its user hears then (P2 §4)
SETTINGS = ("bot_nick", "bot_description", "password_requires_tls", "plain_password_warning")
MAX_BYTES = 8192  # each, as UTF-8
MAX_LINES = 100


class DocumentError(ValueError):
    pass


class Documents:
    def __init__(self, defaults: dict[str, tuple[str, ...]], db=None, clock=time.time):
        self.clock = clock
        self.db = db
        self.docs = {n: {"text": "\n".join(defaults.get(n, ())), "updated": None, "by": ""}
                     for n in NAMES}
        self._topic: dict | None = None  # an admin's !topic (P6 §3), kept with the documents
        self.settings: dict[str, dict] = {}  # SETTINGS an admin has set

    @staticmethod
    async def fetch(conn) -> list[dict]:
        import sqlalchemy as sa

        from ..db.models import Document

        return [dict(r._mapping) for r in await conn.execute(sa.select(Document.__table__))]

    def load(self, rows: list[dict]) -> None:
        """The edits the database has (from :meth:`fetch`), at startup."""
        for r in rows:
            d = {"text": r["text"] or "", "updated": r["updated_at"], "by": r["by_actor"] or ""}
            if r["name"] == "topic":
                self._topic = d
            elif r["name"] in SETTINGS:
                self.settings[r["name"]] = d
            elif r["name"] in NAMES:
                self.docs[r["name"]] = d

    def lines(self, name: str) -> list[str]:
        text = self.docs[name]["text"]
        return text.split("\n") if text else []

    def get(self, name: str) -> dict:
        if name not in NAMES:
            raise KeyError(name)
        return {"name": name, **self.docs[name]}

    def set(self, name: str, text: str, by: str = "") -> dict:
        """Replace document ``name``; the text is checked, saved, and returned as stored."""
        if name not in NAMES:
            raise KeyError(name)
        text = text.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
        if len(text.encode("utf-8")) > MAX_BYTES:
            raise DocumentError(f"longer than {MAX_BYTES} bytes")
        if text.count("\n") + 1 > MAX_LINES:
            raise DocumentError(f"more than {MAX_LINES} lines")
        if any(ord(c) < 32 and c not in "\n\t" for c in text):
            raise DocumentError("control characters")
        self.docs[name] = {"text": text, "updated": round(self.clock(), 3), "by": by}
        self._save(name, self.docs[name])
        return self.get(name)

    def topic(self, default: str) -> str:
        return self._topic["text"] if self._topic is not None else default

    def setting(self, name: str, default: str) -> str:
        """A stored setting (SETTINGS), or ``default`` when no admin has set it."""
        d = self.settings.get(name)
        return d["text"] if d is not None else default

    def set_setting(self, name: str, text: str, by: str = "") -> None:
        if name not in SETTINGS:
            raise KeyError(name)
        self.settings[name] = {"text": text, "updated": round(self.clock(), 3), "by": by}
        self._save(name, self.settings[name])

    def set_topic(self, text: str, by: str = "") -> None:
        self._topic = {"text": text, "updated": round(self.clock(), 3), "by": by}
        self._save("topic", self._topic)

    def _save(self, name: str, d: dict) -> None:
        if self.db is None:
            return
        from ..db.models import Document

        t = Document.__table__
        row = {"name": name, "text": d["text"], "updated_at": d["updated"], "by_actor": d["by"]}

        async def put(conn):
            await conn.execute(t.delete().where(t.c.name == name))
            await conn.execute(t.insert(), [row])
        self.db.op(put)

    def as_tree(self) -> dict:
        return {n: {"text": d["text"], "updated": d["updated"] or 0} for n, d in self.docs.items()}
