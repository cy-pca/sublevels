"""The admin console's subtree (spec/client/STATE.md "Admin"; docs/CLIENT_UI.md §4.9), built from
what the admin API serves, in the shape the client writes with one ``state-set-tree``:

- rows are lists of dicts, every field text;
- times are UTC ISO 8601 ("2026-11-29T12:00:00Z"), "" for none;
- D14's series are the comma-separated numbers a ``chart:`` series reads, oldest first.

The client's fixtures (client/tests/fixtures/admin_*.json) have this shape too; a test checks
that they still do.
"""

from __future__ import annotations

import time
from typing import Any


def iso(ts) -> str:
    if not ts:
        return ""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(ts)))


def text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (list, tuple)):
        return ", ".join(text(x) for x in v)
    return str(v)


def _row(d: dict, fields: dict[str, str]) -> dict[str, str]:
    """``fields`` maps a row field to its source key; a key ending in ``@iso`` is a time."""
    out = {}
    for name, key in fields.items():
        if key.endswith("@iso"):
            out[name] = iso(d.get(key[:-4]))
        else:
            out[name] = text(d.get(key))
    return out


async def console_tree(service, *, connections_offset: int = 0, connections_limit: int = 50,
                 metrics=("users", "chat", "search", "bytes_out")) -> dict[str, Any]:
    hub = service.hub
    s = hub.settings()
    policy = s.pop("policy")
    geo = policy.pop("geo")
    settings = {k: text(v) for k, v in s.items() if k not in ("limits", "tls", "settable")}
    settings["limits"] = {k: text(v) for k, v in s["limits"].items()}
    settings["tls"] = {k: text(v) for k, v in s["tls"].items()}
    settings["settable"] = ", ".join(s["settable"])
    hl = service.admin_hublists()
    hublists = []
    for t in hl.get("targets", []):
        last = t.get("last") or t.get("last_visit") or {}
        hublists.append({"target": t["target"], "method": t["method"], "key": text(t.get("key")),
                         "failures": text(t.get("failures", "")),
                         "outcome": text(last.get("outcome") or last.get("botinfo") or ""),
                         "at": iso(last.get("at")), "next": iso(t.get("next_at"))})
    now = time.time()
    bans = [{"id": text(b["id"]), "target": b["target"], "start": iso(b["start"]),
             "end": iso(b["end"]) if b["end"] else "permanent", "reason": b["reason"],
             "by": b["by"]} for b in hub.ops.bans()]
    oplog = [_row(a, {"time": "at@iso", "actor": "actor", "action": "action",
                      "target": "target", "reason": "reason"})
             for a in reversed(list(hub.actions)[-200:])]
    conns = await hub.connections(limit=connections_limit, offset=connections_offset)
    cfields = {"opened": "opened_at@iso", "closed": "closed_at@iso", "nick": "nick",
               "account": "account", "client_id": "client_id", "address": "address",
               "country": "country", "city": "city", "client": "client", "version": "version",
               "protocol": "protocol", "tls": "tls", "close_reason": "close_reason"}
    online = []
    for u in hub.users.values():
        r = hub.log_row(u)
        i = u.info
        online.append({"nick": u.nick, "description": i.description if i else "",
                       "client": r["client"], "version": r["version"], "mode": u.mode,
                       "share": text(i.share if i else 0), "address": u.ip,
                       "country": r["country"], "protocol": u.protocol, "tls": text(u.tls),
                       "op": text(u.is_op), "role": u.role, "account": u.account,
                       "client_id": u.identity})
    online.sort(key=lambda r: r["nick"].casefold())
    stats = {}
    for m in metrics:
        pts = (await hub.analytics.query(m, "10s", since=now - 3600))["points"]
        stats[m] = ",".join(f"{v:g}" for _, v in pts)
    return {
        "role": "admin",
        "settings": settings,
        "docs": {"motd": hub.documents.get("motd")["text"],
                 "rules": hub.documents.get("rules")["text"]},
        "hublists": hublists,
        "hublists_state": {"enabled": text(hl.get("enabled")), "off": text(hl.get("off")),
                           "address": text(hl.get("address"))},
        "policy": {"mode": policy["mode"], "countries": ", ".join(policy["countries"]),
                   "exempt": ", ".join(policy["exempt"]), "unknown": policy["unknown"],
                   "exempt_roles": ", ".join(policy["exempt_roles"]),
                   "exempt_accounts": ", ".join(policy["exempt_accounts"]),
                   "geo_loaded": text(geo.get("loaded")),
                   "attribution": text(geo.get("attribution"))},
        "bans": bans,
        "oplog": oplog,
        "connections": [_row(r, cfields) for r in conns["stored"]],
        "connections_page": {"offset": text(connections_offset),
                             "limit": text(connections_limit),
                             "kept": text(conns["kept"])},
        "online": online,
        "stats": stats,
        "updated": iso(now),
    }
