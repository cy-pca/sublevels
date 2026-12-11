# P11. Hub analytics: what operators see

Sources: [OBS-VHPY] (the spec writer's reading of Joe's Verlihub fork with Python, transfix/verlihub
`verlihub-py-release`, 2026-11-30: its Hub API's stats and hub routes, its dashboard pages and
single-page dashboard, and its geo enrichment), [OBS-VH] (Verlihub's stats plugin); [D-11], [D-13],
[D-14], [D-17]; P6 §7.

Joe asked (2026-11-30) that the sublevels admin console have every analytic his Verlihub fork had,
geolocation included. §1-§5 record what the fork shows, as behaviour. §6 is what sublevels provides,
with the additions Joe asked for at the same time. Nothing here is the fork's code.

## 1. What the fork shows: live snapshots

Computed when asked, from the users online at that moment. Nothing is kept.

| Analytic | What it shows | Breakdowns | Who |
|---|---|---|---|
| **Hub totals** | users online, the user limit, operators online, bots online, total share, average share per user, hub name, uptime | none | everyone (the hub page) |
| **Share distribution** | total, mean, median, largest (and whose), smallest, and the count of users sharing nothing | none | everyone |
| **Active and passive** | the count of users in each connection mode | mode | operators |
| **By country** | users and total share per country, and the number of countries, sorted by users | country (code and name) | everyone |
| **By city** | users per city | city, within its country | operators |
| **By network (ASN)** | users per autonomous system or ISP | ASN / ISP name | operators |
| **By address** | users per IP address, with clone groups: several nicks on one address (an IPv6 address counts as its /64) | IP, or IPv6 /64 | operators |
| **Online users, in detail** | one row per user: nick, class, IP, reverse host name, country, region, city, ASN, description, tag, e-mail, share, connection, client and version, mode, slots, hub counts (normal / registered / operator), status flag, `$Supports` list, login time and time online, a clone mark and its group, other users on the same IP | sortable by any column | operators |

## 2. What the fork shows: protocol counters

Counters since the hub started, read by operators:
- messages in and out;
- main chat lines, private messages, searches, `$MyINFO`, `$ConnectToMe`, `$SR` and `$MCTo`;
- messages blocked by flood control, and blocked by bans.

The protocol page reads them every 10 s and charts each counter's rate over the time the page has
been open. That history lives only in the browser.

## 3. What the fork stores: the stats plugin

A row every 300 s in a `stats` table: the time and uptime, users in total and per zone, the hub's
upload rate in total and per zone (bytes a second), the total share (GiB), and these rates per
second, averaged over the period:
- active searches;
- passive searches;
- logins;
- logouts;
- `$MyINFO` sent;
- `$MyINFO` received.

A zone is one of up to six groups of country codes that the operator configures. Zones are how the
fork breaks its stored history down by geography.

## 4. What the fork shows: cards and accounts

- **Cards:** peak users, total connections since start, and the number of registered accounts.
- **Registered users:** a table of nick, country, IP, class, share, client, mode, time online,
  registration date, last login and login count.

## 5. How the fork geolocates

A local MaxMind GeoLite2 City database gives country, region (name and code), city and time zone,
cached per address. When that is missing, the fork asks an external IP-lookup web service, which
also gives the ISP, the organisation, the AS, coordinates and the continent.

## 6. What sublevels provides

Everything in §1-§4, plus Joe's additions, shown in the admin console (spec/client/STATE.md
"Admin", docs/CLIENT_UI.md §4.9). **Operators and admins both see addresses** (Joe, 2026-11-30).

### 6.1 Live snapshots

All of §1's rows, from the online set. The geographic ones are in `admin_geo.<h>.online`
(STATE.md "People and geography"); the rest are in `admin.<h>.stats.live` (STATE.md "Live snapshots"):
- totals;
- the share distribution;
- active / passive / relay (relay is D6's third mode);
- by country, city, region and ASN, each as rows of `key, users, share` sorted by users;
- by address, with clone groups;
- the online table with §1's columns, plus the client id (D9).

### 6.2 Counters and series

§2's counters are kept per hub as D14's series:
- the native resolution is 10 s, kept for a day; then 1 min for a month; then 1 h for longer;
- they are stored in D17's database;
- the console draws them with libcvc's `chart:` over a chosen window (1 hour, 1 day, 1 week, 1
  month, all);
- a counter is drawn as a rate a second, a gauge as its value.

**Names (Joe, 2026-12-05).** sublevels and TX.WTF's traffic analytics share one list of series
names, and it is TX.WTF's: section 2 of cy-pca/txwtf `docs/roadmap/TRAFFIC_ANALYTICS.md`. A
series that means what one of TX.WTF's means has its name and label style,
`name{label=value}`; the rest are sublevels' own. A stored series carries at most one label, so
`refusals{reason=ban}` is one part of `refusals`, and `refusals` is the total where it is kept.
Stored history from before the change was renamed by migration 0005.

Shared with TX.WTF:

| Series | Labels (sublevels' values) | What it is here | Was |
|---|---|---|---|
| `connections.live` (gauge) | `proto` (`nmdc`, `nmdcs`, `native`) | open NMDC and NMDCS connections, pingers and logins in progress included, and the relay's native participants; NMDCS is the TLS one, so there is no `tls` label | `connections.<proto>` |
| `sessions.active` (gauge) | `country` (ISO 3166-1 alpha-2, `ZZ` unknown; the top 20) | users online | `users.online`, `users.country.<cc>` |
| `logins` | `result` (`ok`, `fail`), `method` (`password`: a hub account, `txwtf`: a TX.WTF account, `guest`: none) | logins, and wrong passwords | `logins` (ok only) |
| `refusals` | `reason` (`rate_limit`: flood control, `ban`, `country`, and the hub's other reasons as they are: `full`, `bad_password`, `nick_reserved`, ...) | refused connections; `rate_limit` also counts flood control's dropped messages | `blocked.flood`, `blocked.ban`, `refusal.<reason>` |
| `bytes.in`, `bytes.out` | `proto` (`nmdc`, `nmdcs`) | bytes read and written; native clients' go through the relay and are not counted | the same names |
| `clients` (gauge) | `family` (the client's tag, the top 20) | users online by client | `client.<tag>` |

`rate_limit` and `country` are TX.WTF's reasons for its rate limiter and its country policy (sublevels'
flood control and location policy, D12); `ban` and the
`sessions.active` `country` label are sublevels' additions to TX.WTF's list.

sublevels' own, with no TX.WTF equivalent:
- §2's protocol counters: `proto.in`, `proto.out`, `proto.chat`, `proto.pm`, `proto.search`,
  `proto.myinfo`, `proto.ctm`, `proto.sr` and `proto.mcto`;
- §3's stored history: `users.peak`, `share.total`, `search.active` and `search.passive`,
  `logouts`, `myinfo.in` and `myinfo.out`;
- and, for operators over the admin API: pingers, bans in force, TLS connections, logins in
  progress, fan-outs, pinger visits and operator actions.

**Geography replaces zones.** Per-country series, `sessions.active{country=<cc>}`, are kept for the
countries the hub has seen in the window, with everything past the top 20 summed under `other`.
They come from the connection log (D13), so they can be rebuilt for any past window.

### 6.3 From the connection log

The connection log (D13; one row per connection, in D17's database) answers, for any time window
(the geographic parts in `admin_geo.<h>.history`):
- connections and unique client ids per country, region, city and ASN;
- logins per day and per hour of day (the hub's busy hours);
- session length (median, 90th percentile);
- the client mix (client and version, by share of connections);
- refusals by reason (bans, location policy D12, capacity, wrong password).

### 6.4 People (Joe's additions, 2026-11-30)

In `admin_people.<h>` (search) and `admin_person.<h>` (one person), STATE.md "People and geography".


- **User lookup,** including users not online, by nick, account, client id, IP or range.
- **Login history** by IP, by client id, and by account, each row a connection from the log.
- **An account's client ids:** one per machine (D9). A guest is identified by its client id alone.
- **The registered-accounts table** of §4, with the account's client ids and last-seen time.

### 6.5 Geolocation

Local databases only (D11): GeoLite2 City for country, region, city and time zone, and GeoLite2 ASN
for the ASN and organisation, when the operator installs it. **The hub never sends users' addresses
to an external lookup service.** Without the ASN database, the ASN breakdowns are absent, not
guessed.

### 6.6 Who sees what

- **Everyone:** the hub totals, the share distribution and the by-country breakdown (§1's
  "everyone" rows), as the fork does, at `GET /stats/live`. Where a figure means what one of
  TX.WTF's `GET /stats/public` does, it has that name, so one page can show both: `live`
  (`connections`, `users_online`, and `connections_by_proto`), and `countries.now` (`total`, rows
  of `country, users, share` with `share` the fraction of the users online and `share_bytes` the
  DC share, and `other`). An unknown country is in `other`. Countries are listed whatever their
  count, as the fork does; TX.WTF lists one only past a number of distinct clients.
- **Operators and admins:** everything else, including addresses.
- Every view an operator opens of a person's history (§6.4) is recorded in the operator log (P6 §7).

## To capture

- The fork's "peak users" and "total connections": since start, or across restarts.
- Whether operators on wintermute and paladin use the zone settings today, and which zones (for the
  migration: MIGRATION_FROM_VERLIHUB.md).
