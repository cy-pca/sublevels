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

from .analytics import UNKNOWN_COUNTRY, split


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


def live_tree(hub) -> dict[str, Any]:
    """admin.<h>.stats.live (P11 §6.1): the live snapshots, every field text."""
    lv = hub.live_stats()
    def rows(items, fields):
        return [{k: (_bytes(r.get(src)) if k == "share" else text(r.get(src)) or "(unknown)"
                     if k == "key" else text(r.get(src)))
                 for k, src in fields.items()} for r in items]
    keyed = {"key": "key", "users": "users", "share": "share"}
    out = {"totals": {**{k: text(v) for k, v in lv["totals"].items()},
                       "share": _bytes(lv["totals"]["share"]),
                       "average_share": _bytes(lv["totals"]["average_share"])},
            "share": {**{k: _bytes(v) for k, v in lv["share"].items() if k not in ("max_nick", "zero")},
                      "max_nick": text(lv["share"]["max_nick"]), "zero": text(lv["share"]["zero"])},
            "modes": {k: text(v) for k, v in lv["modes"].items()},
            "country_count": text(lv["country_count"]),
            "clone_groups": text(lv["clone_groups"]),
            "countries": rows(lv["countries"], keyed), "regions": rows(lv["regions"], keyed),
            "cities": rows(lv["cities"], keyed),
            "addresses": [{"address": text(r["address"]), "users": text(r["users"]),
                           "nicks": text(r["nicks"]), "clone": "clone" if r["clone"] else ""}
                          for r in lv["addresses"]],
            "asn": "on" if "asns" in lv else "off"}
    if "asns" in lv:  # absent without the ASN database (P11 §6.5)
        out["asns"] = rows(lv["asns"], keyed)
    return out


# admin.<h>.stats' live charts: the tree's name for each, and the series it draws.
LIVE_CHARTS = {"users": "sessions.active", "chat": "chat", "search": "search",
               "bytes_out": "bytes.out"}


async def console_tree(service, *, connections_offset: int = 0, connections_limit: int = 50,
                       metrics: dict[str, str] = LIVE_CHARTS) -> dict[str, Any]:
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
    for name, m in metrics.items():
        pts = (await hub.analytics.query(m, "10s", since=now - 3600))["points"]
        stats[name] = ",".join(f"{v:g}" for _, v in pts)
    stats["live"] = live_tree(hub)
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


# -- people and places (D13; Joe 2026-11-30), on demand ---------------------------------------------

def _bytes(n) -> str:
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return ""


def _who(r: dict) -> str:
    return "account" if str(r.get("key", "")).startswith("account:") else "guest"


async def people_tree(hub, text_: str = "", limit: int = 50) -> dict[str, Any]:
    """admin.<h>.people: everyone seen, online or not, newest first."""
    got = await hub.people(text_, limit)
    accts = await hub.accounts_table()
    accounts = [{**_row(a, {"nick": "nick", "role": "role", "location_exempt": "location_exempt",
                            "logins": "logins", "machines": "client_ids", "address": "address",
                            "country": "country", "client": "client", "share": "share",
                            "mode": "mode", "online_since": "online_since@iso",
                            "first_seen": "first_seen@iso", "last_seen": "last_seen@iso"}),
                 "online": "online" if a["online"] else ""} for a in accts["accounts"]]
    rows = [{**_row(r, {"key": "key", "nick": "nick", "account": "account",
                        "client_id": "client_id", "address": "address", "country": "country",
                        "city": "city", "client": "client", "logins": "logins",
                        "machines": "client_ids", "addresses": "addresses",
                        "first_seen": "first_seen@iso", "last_seen": "last_seen@iso"}),
             "kind": _who(r), "online": "online" if r.get("online") else ""}
            for r in got["people"]]
    return {"query": text_, "kept": text(got["kept"]), "rows": rows, "accounts": accounts}


async def person_tree(hub, key: str, limit: int = 100, offset: int = 0,
                      actor: str = "") -> dict[str, Any]:
    """admin.<h>.person: one person's logins, machines (client ids), addresses and nicks (the view
    is recorded in the operator log, by ``actor``)."""
    got = await hub.person(key, limit, offset, actor=actor)
    conn = {"opened": "opened_at@iso", "closed": "closed_at@iso", "nick": "nick",
            "account": "account", "client_id": "client_id", "address": "address",
            "country": "country", "city": "city", "client": "client", "version": "version",
            "protocol": "protocol", "close_reason": "close_reason"}
    seen = {"value": "value", "logins": "logins", "first_seen": "first_seen@iso",
            "last_seen": "last_seen@iso", "country": "country", "client": "client"}
    return {"key": key, "total": text(got["total"]), "offset": text(offset),
            "online": [_row(r, conn) for r in got["online"]],
            "history": [_row(r, conn) for r in got["history"]],
            "machines": [_row(r, seen) for r in got["machines"]],
            "addresses": [_row(r, seen) for r in got["addresses"]],
            "nicks": [_row(r, seen) for r in got["nicks"]],
            "accounts": [_row(r, seen) for r in got["accounts"]]}


async def geo_tree(hub, days: float = 7.0, top: int = 25) -> dict[str, Any]:
    """admin.<h>.geo: users online by country, region and city, and the last `days`' logins,
    people and bytes by each."""
    got = await hub.geo_stats(days, top)
    live = got["online"]
    out = {"days": text(days), "attribution": text(got["attribution"]),
           "online": {"users": text(live["users"]),
                      "countries": [_row(r, {"country": "country", "users": "users"})
                                    for r in live["countries"]],
                      "cities": [_row(r, {"country": "country", "region": "region", "city": "city",
                                          "users": "users"}) for r in live["cities"]]}}
    if "asns" in live:
        out["online"]["asns"] = [_row(r, {"asn": "asn", "asn_org": "asn_org", "users": "users"})
                                 for r in live["asns"]]
    h = got.get("history")
    if h is not None:
        def rows(level, fields):
            return [{**_row(r, {**fields, "logins": "logins", "people": "people",
                                "client_ids": "client_ids"}),
                     "bytes": _bytes(r.get("bytes"))} for r in h[level]]
        out["history"] = {"logins": text(h["logins"]), "people": text(h["people"]),
                          "client_ids": text(h["client_ids"]),
                          "countries": rows("countries", {"country": "country"}),
                          "regions": rows("regions", {"country": "country", "region": "region"}),
                          "cities": rows("cities", {"country": "country", "region": "region",
                                                    "city": "city"})}
        if "asns" in h:
            out["history"]["asns"] = rows("asns", {"asn": "asn", "asn_org": "asn_org"})
    return out


RANKS = 5  # the country chart's lines: the five countries with the most user-time


def _duration(seconds) -> str:
    s = int(round(float(seconds or 0)))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m {s % 60:02d}s"
    if s < 86400:
        return f"{s // 3600}h {s % 3600 // 60:02d}m"
    return f"{s // 86400}d {s % 86400 // 3600:02d}h"


def series_path(metric: str) -> list[str]:
    """A series' place under ``series``: its name's parts, then each label and value
    (``connections.live{proto=nmdc}`` at ``connections.live.proto.nmdc``)."""
    name, labels = split(metric)
    return name.split(".") + [p for kv in sorted(labels.items()) for p in kv]


async def series_tree(hub, window: str = "1h") -> dict[str, Any]:
    """admin_series.<h> (P11 §6.2, §6.3): the named series over a window, each as the comma-
    separated values a chart binds, nested by name and labels (:func:`series_path`; a total that
    has parts below it is ``total``); the users online by country, the top five also as
    ``country_rank.<i>``; and the connection log's analytics."""
    got = await hub.history(window)
    series: dict[str, Any] = {}
    ranked = []
    for name, s in got["series"].items():
        values = [v for _, v in s["points"]]
        base, labels = split(name)
        if base == "sessions.active" and "country" in labels:
            ranked.append((labels["country"], values))
            continue
        node = series
        *parents, leaf = series_path(name)
        for p in parents:
            child = node.setdefault(p, {})
            if not isinstance(child, dict):
                child = node[p] = {"total": child}
            node = child
        joined = ",".join(f"{v:.4g}" for v in values)
        if isinstance(node.get(leaf), dict):
            node[leaf]["total"] = joined
        else:
            node[leaf] = joined
    ranked.sort(key=lambda kv: (kv[0] == "other", -sum(kv[1])))
    named = [("(unknown)" if cc == UNKNOWN_COUNTRY else cc, vs) for cc, vs in ranked]
    log = got["log"]
    return {
        "window": window, "resolution": got["resolution"], "since": iso(got["since"]),
        "until": iso(got["until"]), "kept": text(got["kept"]), "series": series,
        "countries": [{"country": cc, "peak": text(max(vs, default=0)),
                       "mean": f"{sum(vs) / len(vs):.1f}" if vs else "0",
                       "last": text(vs[-1] if vs else 0)} for cc, vs in named],
        "country_rank": {str(i): ",".join(f"{v:g}" for v in vs)
                         for i, (_, vs) in enumerate(ranked[:RANKS])},
        "country_names": ", ".join(f"{i + 1}: {cc}" for i, (cc, _) in enumerate(named[:RANKS])),
        "log": {
            "logins": text(log["logins"]),
            "per_day": [{"day": r["day"], "logins": text(r["logins"])}
                        for r in log["logins_per_day"]],
            "per_hour": ",".join(str(r["logins"]) for r in log["logins_per_hour"]),
            "busiest_hour": text(max(log["logins_per_hour"], key=lambda r: r["logins"])["hour"])
            if log["logins"] else "",
            "sessions": {"count": text(log["sessions"]["count"]),
                         "median": _duration(log["sessions"]["median"]),
                         "p90": _duration(log["sessions"]["p90"])},
            "clients": [{"client": r["client"] or "(none)", "version": r["version"],
                         "logins": text(r["logins"]), "share": f"{100 * r['share']:.1f}%"}
                        for r in log["clients"]],
            "refusals": [{"reason": r["reason"], "count": text(r["count"])}
                         for r in log["refusals"]],
        },
    }
