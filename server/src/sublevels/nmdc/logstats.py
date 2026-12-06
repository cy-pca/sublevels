"""P11 §6.2 and §6.3, from the connection log (D13): what any past window can be rebuilt from.

- ``sessions.active{country=<cc>}``: users online in each step of the window, per country (``ZZ``
  where unknown), for the countries with the most user-time, the rest summed as ``other``
  (geography in place of the fork's zones);
- logins per day and per hour of the day (UTC);
- session length, median and 90th percentile, of the sessions that ended in the window;
- the client mix: client and version, by share of the window's logins;
- refusals by reason.

``summarise`` is a plain function over connection rows (the log's, and the hub's live sessions as
the log would keep them), so the hub and the tests give it the same thing.
"""

from __future__ import annotations

import math
import time
from collections import Counter
from typing import Iterable

TOP = 20  # countries with series of their own; the rest are "other"
MAX_ROWS = 200_000  # the most rows read for one window, newest first
MAX_STEPS = 2000  # the most points in a country series


def percentile(sorted_values: list[float], q: float) -> float:
    """The nearest-rank ``q`` percentile (0 < q <= 1) of ``sorted_values``; 0 when empty."""
    if not sorted_values:
        return 0.0
    return sorted_values[max(0, math.ceil(q * len(sorted_values)) - 1)]


def summarise(rows: Iterable[dict], since: float, until: float, step: float,
              top: int = TOP) -> dict:
    rows = [r for r in rows if not r.get("pinger")]
    step = max(step, (until - since) / (MAX_STEPS - 1), 1.0)  # one more for the aligned start
    start = since - since % step
    n = max(1, int(math.ceil((until - start) / step)))
    per_country: dict[str, list[int]] = {}
    weight: Counter[str] = Counter()
    per_day: Counter[str] = Counter()
    per_hour = [0] * 24
    lengths: list[float] = []
    clients: Counter[tuple[str, str]] = Counter()
    refusals: Counter[str] = Counter()
    logins = 0
    for r in rows:
        on, off = r.get("online_at"), r.get("closed_at")
        if r.get("refusal") and since <= (r.get("opened_at") or 0) <= until:
            refusals[r["refusal"]] += 1
        if not on:
            continue
        if since <= on <= until:
            logins += 1
            day = time.gmtime(on)
            per_day[time.strftime("%Y-%m-%d", day)] += 1
            per_hour[day.tm_hour] += 1
            clients[(r.get("client") or "", r.get("version") or "")] += 1
        if off is not None and since <= off <= until and off >= on:
            lengths.append(off - on)
        end = until if off is None else min(off, until)
        if end < since or on > until:
            continue
        cc = r.get("country") or "ZZ"
        slots = per_country.setdefault(cc, [0] * n)
        first = min(n - 1, max(0, int((max(on, start) - start) // step)))
        last = min(n - 1, int((end - start) // step))
        for i in range(first, last + 1):
            slots[i] += 1
        weight[cc] += last - first + 1
    ranked = [cc for cc, _ in weight.most_common()]
    countries = {cc: per_country[cc] for cc in ranked[:top]}
    rest = ranked[top:]
    if rest:
        countries["other"] = [sum(per_country[cc][i] for cc in rest) for i in range(n)]
    lengths.sort()
    total = sum(clients.values())
    return {
        "since": since, "until": until, "step": step,
        "times": [start + i * step for i in range(n)],
        "countries": countries,
        "logins": logins,
        "logins_per_day": [{"day": d, "logins": c} for d, c in sorted(per_day.items())],
        "logins_per_hour": [{"hour": h, "logins": c} for h, c in enumerate(per_hour)],
        "sessions": {"count": len(lengths), "median": percentile(lengths, 0.5),
                     "p90": percentile(lengths, 0.9)},
        "clients": [{"client": c, "version": v, "logins": k,
                     "share": round(k / total, 4) if total else 0.0}
                    for (c, v), k in clients.most_common(top)],
        "refusals": [{"reason": k, "count": c} for k, c in refusals.most_common()],
    }
