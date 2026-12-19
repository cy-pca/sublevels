# The hub app's Files tab: a redesign (FU1 to FU5)

Status: FU1 BUILT (2026-12-11; §3.1 says where it differs from this plan), agreed by Joe on
2026-12-11. FU2a BUILT (cy-pca/sublevels#200); FU2b BUILT (2026-12-12); FU2c BUILT (2026-12-13); FU3 BUILT (2026-12-14); FU4a and FU4b BUILT (2026-12-14); FU4's TX.WTF parts and FU5 PROPOSED. Q1 is decided
(§4). Joe, 2026-12-10: "the NMDC file download and share UI
needs a lot of work, it's basically unusable right now". This plan comes from a survey of
cy-pca/sublevels main at ea3029c, with renders of the current view at 80x24, 120x40 and in the
900x620 app window. The download machinery underneath (D20 F1 and F2, [FILES.md](FILES.md)) works;
the problem is the view and a few hub gaps.

## 1. What's wrong today

`client/components/sublevels/files.ari` is one unit, `sl_files_view`: a single page holding a
search box, the results table, a "Download to" box, the transfers table, sharing, and the finished
table, in that order.

- **Layout.**
  - The four tables share one long page, so the results push Transfers and Finished out of view.
  - No table has column widths or sort keys. At 80 columns the name column takes the whole width,
    so every row reads the same and size, users and path are off-screen. In the app window the
    size column wraps one character per line.
  - The path column repeats the name.
  - Text boxes have no width and come before their labels. Enter doesn't search.
  - The only snapshot test runs at 200 columns, which hides all of this.
- **Missing basics** that DC++, AirDC++ and EiskaltDC++ users expect:
  - search filters (the hub accepts type and size; the client always sends "any");
  - a search state ("searching…", "nothing found");
  - the TTH, free slots and folders in results;
  - multi-select and a context menu;
  - queue priorities and pause/resume;
  - progress bars, speed and ETA;
  - errors in words, per source;
  - opening or saving a finished file;
  - browsing a user's share;
  - a real share manager.
- **Broken flows.**
  - The queue and finished history live in the per-account DC proxy's memory. Closing the tab, or
    90 s without a call, kills running downloads and loses the history; so does a hub restart.
  - Sharing stops silently after any gap over 90 s. The proxy drops the share roots, and the client
    never sends them again that session (`files.share_sent`), even when the first send failed.
  - Settings are kept per device, but the proxy is per account.
  - Retry shows on finished rows and does nothing. Remove leaves the file in storage. Cancel
    throws away progress without asking.
  - Guests and search-only accounts see controls they can't use.
- **Performance.** The full results list (up to 500 rows) is fetched every 2 s, and the full queue
  every 3 s while busy, with the tables rebuilt each time. P5 specifies events; nothing uses them.

The client also lags its own libcvc. 4.0.14, which main pins, already has table selection,
`row_key`, `on_activate`, context menus, sort, a lazy tree, progress bars and `paged_table`;
`tables.ari` still says tables can't select.

## 2. The design

Files becomes sub-tabs, each with one table filling the page. A one-line transfer status sits in
the main window outside the tabs ("2 downloading, 38 % · 1 finished"), and `notify` announces a
finished download.

| Sub-tab | Table | Actions |
|---|---|---|
| **Search** | name (wide), size, users and free slots, type, folder (the path without the name). One row per TTH. Multi-select; double-click downloads. A status line: "Searching… 37 files from 12 users" or "Nothing found". | One row of query (Enter searches), type, size with at least / at most, Search, Clear. Context menu: Download, Download to…, Browse this user's files, Search for alternates (by TTH), Copy TTH or magnet. |
| **Transfers** | The queue and active downloads in one table: name, status in words ("Downloading from 2 of 4", "Waiting: no free slot, retry in 9 min", "Queued #3", "Paused"), a progress bar with "12.3 of 60 MiB", speed, ETA, priority. A count on the tab. | Pause or Resume, Priority, Retry now, Remove (asks first). A details pane with each source's failure in words. A totals footer. |
| **Finished** | Read from TX.WTF (the `sublevels:downloads` UserFiles), so it survives restarts: name, size, when, from, folder. | Save to this device (`save-url` of the file's content URL, with the TX.WTF credential), Open or preview (images and video through `image.auth`), Copy link, Clear from list, Delete from storage (asks first). Storage use ("1.2 of 2.0 GiB"). |
| **Share** | The roots: tag, its name in the share, files, size, left out and why, state ("indexing 412 of 2,000", "ready"). | Add (picks from your TX.WTF tags), Remove, Rename, Refresh, "Share my downloads". The opt-in warning, and "Browse my share". |
| **Browse** | A lazy folder tree beside a files table, with the path and Up. | Download a file or a folder; Find in this list. |

Rules for all of them:
- Under about 100 columns a table shows only name, size and users, with the selected row's
  details below it.
- Controls a user can't use aren't shown. A guest sees Search and a sign-in line, not an empty
  queue.
- Plain words: "file", "folder", "other people", not "NMDC", "TTH" or "tag=Name". The TTH appears
  only in Copy and in details.

## 3. Phases

1. **FU1: layout and getting your file** (client only; libcvc 4.0.14 and today's hub calls).
   - The sub-tabs, column widths, sorting, selection, context menus, Enter to search, guest
     gating, and plain wording.
   - Wire the search filters. Progress bars, with speed and ETA worked out from changes in
     `received`. Errors in words, failures per source, readable retry times, confirmations.
   - Finished from TX.WTF; Save to device; Open/preview; the status line and `notify`.
   - Fix Retry on finished rows, Remove (offer "and delete from storage"), and the share_sent bug:
     send the roots again when the hub reports none.
   - Snapshot tests at 80x24, 140x44 and arigl 900x620 with real-length names, replacing the
     200-column one.
   - **As built**, where this plan was wrong or libcvc 4.0.14 couldn't do it (§3.1).
2. **FU2: transfers you can rely on** (hub).
   - The queue and settings (download folder, share roots) per account, kept in the database, and
     applied whenever a proxy starts.
   - Resume partial files across retries, instead of starting over.
   - Pause, resume, priority and move. Report cumulative bytes, rate, start and finish times, and
     active sources.
   - Results served incrementally (`results_since`), then pushed as events (P5).
   - Q1 is answered (§4). In three parts:
     - **FU2a (built):** the queue and settings kept per account, by TX.WTF user id. Downloads
       into TX.WTF storage go on while the client is away, and the proxies of accounts with
       downloads to do start again at startup, each account checked first. Adds
       `sublevels.files.settings`. The client takes the account's settings from the hub; for an
       account with none kept, a device brings only its download folder, once (FU1 kept it per
       device). FU1's "send the roots again after a gap" is gone: the hub shares them again itself
       whenever the account's client opens its proxy, and shares nothing while the client is away
       (Joe, 2026-12-11: "no sharing while offline"; FILES §2.3).
     - **FU2b (built, 2026-12-12):**
       - **Resume:** partial files are kept and resumed across attempts and restarts (FILES
         §2.5), and orphaned `.part` files are swept at startup. A file stored before its "done"
         was written (a crash) isn't downloaded again.
       - **Bounds:** partial files count against the account's TX.WTF storage and a hub-wide
         `dc_proxy_partials_max`. A paused download expires 7 days after its last pause.
         Storing checks the file's TTH, so only its bytes are ever stored (#202 review).
       - **Follow-ups (Joe, 2026-12-12):** a download that doesn't fit the account's storage now
         waits, its partial file kept, until the user frees space ("Your storage is full: free
         some space"). Only one that could never fit fails. Hashing has two pools, resume checks
         and stored files' checks, sized by `dc_proxy_hash_threads` (half the CPUs by default).
       - **Pause and resume.** A paused download keeps its partial file.
       - **Priority:** low, normal or high, the order within the account's queue.
       - **Move:** another folder or name, for a download not yet running or done.
       - **Reports:** each download's verified bytes, rate, start and finish times, stage, and
         active sources ("Downloading from 2 of 4 users").
       - **Migration 0009** adds `priority`, `done_bytes`, `started_at`, `finished_at` and
         `paused_at` to `dc_queue`.
       - **The client:** Pause, Resume, the priorities and Move in Transfers (menu, buttons,
         details). Its statuses add "Paused at 25 %", "Queued #1, high priority", "Checking
         what's here from before" and "Storing on <host>" (the session's site, as #203 names it).
       - **Not done:** moving a stored file (that's TX.WTF folders, FU4), and moving one while
         it downloads (pause it first).
     - **FU2c, first part (built, 2026-12-13): `results_since`.**
       - **The hub:** `sublevels.files.results` takes a cursor (`since`) and answers the rows
         changed after it, whole (upserts by TTH), paged (`limit`, `more`). It also says `done`,
         `reset` and `expired` (P5's call table).
       - **The store:** each proxy keeps its 4 latest searches, until 10 minutes after each one's
         last result, with at most 1000 files a search and 50 users a file, in memory only.
       - **Search ids:** they come from one hub-wide counter that starts at a random point each
         run, so a stale cursor never names another search. Each proxy holds only its own
         account's searches.
       - **The client:** it polls with its cursor every 2 s while a search is live and merges the
         rows by file hash, sorted as the hub sorted them. An expired search says so and offers
         Search again. Against an older hub it asks for the whole set, as before.
     - **FU2c, second part (built, 2026-12-13): the latest search pushed, read only by its
       account.**
       - **The scope:** with an authenticate hook (TX.WTF, or hub accounts), the hub declares a
         `@host.read_scope` (server/src/sublevels/scope.py). Every principal reads what every
         connection read before: `sublevels.server`, `sublevels.hubs`, `sublevels.hublist` and the
         room's `conf`. A signed-in principal, or a guest connection linked to an account, also
         reads its account's `sublevels.files.<key>` (`u<id>` for a TX.WTF user, a hash for a hub
         account), and nothing of another's. A link or a sign-out asks the hook again
         (`refresh_scope`). Without the hook, nothing is written there and the client polls.
       - **The hub:** each proxy pushes its latest search to `sublevels.files.<key>.search`: the
         rows that changed, in numbered batches (`batch.<i>`, a JSON `{seq, rows}`) at most 4 a
         second, then `done`. After 200 batches it says `full`, and the client polls the rest. The
         next search replaces it, and it is cleared when the proxy goes. `sublevels.files.search`
         answers its `path` (P5's call table).
       - **The client:** while the subtree holds its search (another device's search there, or
         `full`, and it polls), it reads the new batches every 0.25 s with no call, merged as the
         poll's rows are, and its cursor follows them, so the poll can take over at any point.
3. **FU3: browsing** (hub and client). Designed and approved (2026-12-13).
   - **FU3a, the hub (built, 2026-12-14):** `sublevels.files.list` and `files.list_find`, and the
     queue's `add_folder` (P5's call table; server/src/sublevels/dc/browse.py).
     - Whose list: an NMDC user's is fetched by the caller's own proxy (full lists only);
       another account's proxy's, and the caller's own ("Browse my share"), are read from their
       index, with no network.
     - Off the hub's loop: the list is parsed, its folders sorted and totals counted once, in a
       thread, so a page is a slice. Find in this list runs in a thread, one at a time an
       account, and stops at 5000 matches. Downloading a folder goes through it in a thread too,
       stopping at 2000 new files.
     - Lists are the account's own, never another's copy: at most 2, each until 10 minutes
       unused, every account's together at most `dc_proxy_list_entries` (300,000, start-only).
       One list larger than that fails, "too large to browse on this hub", and evicts nothing.
     - Fetching: one at a time, at most 10 a minute, 64 MiB compressed, 60 s to connect and
       120 s to send. A failure is said plainly and held 30 s.
     - Downloading a folder takes its destinations from names the remote user controls: each is
       cleaned as a single file's name is, names that clean alike are told apart, and every
       destination lies under the folder asked for. At most 2000 files a call, the queue's 200
       on top.
     - The fetch's state is pushed to the account's own `sublevels.files.<key>.browse`.
   - **FU3b, the client (built, 2026-12-14):** the Browse tab, between Search and Transfers
     (components/sublevels/files.ari, `sl-files-browse`).
     - **The page:** the path with Up and Refresh; a status line ("Getting alice's file list…
       2.0 KiB", then "alice: 4 files, 355 B (as of 2 minutes ago)", or the hub's reason); Find
       in this list; and the folder's subfolders, then its files, in a paged table.
     - **Actions:** opening a folder goes in; opening a file downloads it; a found file opens its
       folder. Download takes the picked files, 8 a tick, as Search's do. Download folder takes
       the picked folder, else the one shown, through `add_folder`, and says what was left out.
     - **Opened from** the search results' "Browse this user's files" (the first who has it),
       the Users tab's "Browse files" (row menu and picked pane, for a user whose share isn't
       0), and "Browse my share" (Share, and the empty Browse tab).
     - **While the hub fetches a list:** the tick reads its state where `files.list` says the hub
       pushes it (`push`, the account's own subtree), and asks again once it is ready or failed
       (every 5 s even so); with no `push` (a relay that doesn't scope reads), every second.
4. **FU4: the share manager in depth** (hub and TX.WTF). Designed and approved (2026-12-14).
   - **FU4a, the hub (built, 2026-12-14):** `sublevels.files.share` gives each root's files,
     size, what was left out and its state, and while building the progress (done of total, the
     current file), with `refresh` (one build at a time, once a minute) and `tags` (your own file
     tags with counts, from the hub's TX.WTF database); `sublevels.files.uploads` gives who is
     downloading what (by the nick alone), the last 20 finished, the slots and how many wait.
     Both are pushed to the account's own subtree where reads are scoped. Share hashing runs on
     a pool of its own (SHARING). The TX.WTF route for tags is cy-pca/txwtf#95.
   - **FU4b, the client (built, 2026-12-14):**
     - **Share:** each root's files, size, what was left out ("3 left out") and its state
       ("ready", "indexing 412 of 2,000", "waiting"). While the hub builds, the status line is
       "Getting your share ready: 412 of 2,000 (the current file)". A picked root's line says
       what was left out of it, and why.
     - **The build's state:** where `files.share` names `push`, the tick reads it from the
       account's own subtree and asks for the share once, when it is ready. Otherwise it asks
       every 5 s (15 s with a push).
     - **Refresh:** says the hub's refusal in its words (one build at a time, once a minute).
     - **Your tags:** a table of your own file tags with their counts, asked for once each time
       Share opens. Picking one fills Tag; a tag can still be typed. A hub that can't list them
       says so ("type one").
     - **Transfers, Uploads:** "Uploads: 1 of 3 slots in use, 2 waiting", then who (the nick
       alone), the file, how much is done, the speed, and "uploading", "done" or "broke off".
       It is read every 5 s on Transfers, or where `files.uploads` names `push`, when the pushed
       view moves (and every 15 s even so). With nothing to upload from there is no line.
   - Then cy-pca/txwtf#43 (folders) replaces tags, #44 (streaming, Range) lifts the size caps and
     the whole-file-in-memory store, and #45 (content hashes) stops duplicate downloads.
5. **FU5: peers.**
   - F3 (sublevels to sublevels over relay streams): the hub's `files.offer` and stream admission.
     libcvc 4.0.16 has the streams and their encryption.
   - **Until `files.offer` exists, the hub refuses every relay stream** ("streams are off on this
     hub"; server/src/sublevels/streams.py, 0.3.16). On libcvc 4.0.17, with no `@host.stream_admit`,
     arisrvx would admit any two participants' streams, guests' included. FU5b's offer check
     replaces that hook's refusal.
   - **Until F3's client-to-client path exists** (Joe, 2026-12-18: "Keep client to client"; it
     needs TX.WTF Range, cy-pca/txwtf#44, and a libcvc stream into storage, transfix/libcvc#1947),
     downloads from another sublevels account aren't supported. Search and Browse still show
     that account's files, and the hub refuses it as a source in plain words: "downloads from
     another sublevels account need both apps; not yet supported" (P5 §6.5).
   - F4 (local folders) waits for libcvc X5, X7 and U6; F5 (direct transfers) for N4 and N5.

FU1 needs nothing from anyone else and fixes most of what makes the tab unusable, so it goes
first. FU2 and FU3 can run in parallel after it.

### 3.1 FU1 as built

`files.ari` is the four sub-tabs, `sl_files_summary` the main window's line, and
`client/tests/files_view.ari` the fixture that `run.sh` renders at 80x24 and 140x44 in FTXUI and
tvision, and in arigl's 900x620 window. Where it differs from §2:

- **Preview and Open.** An `image:`'s `auth:` is a credential name fixed when the document loads,
  and the app's (`txwtf.<host>`) is known only at run time. So a picture's preview and Open use the
  link TX.WTF's own search signs for a private file (`url`, good for a day). Save to this device is
  `save-url` with the credential, as planned. Copy link is "Copy a day-long link": that signed link,
  which anyone who has it can use for about a day, and the note after it says so. The file's
  `/content` URL takes only a Bearer header, so in a browser it would be a 401 even for its owner.
- **No count on the Transfers tab.** A tab bar's titles are fixed text in 4.0.14. The counts are in
  the Transfers totals line and the main window's line.
- **"Downloading from 2 of 4"** needs the hub to say which sources are active (FU2). FU1 says
  "Downloading from 4 users", and the details give each source's failure in its last attempt. A
  waiting row says why first, to fit 80 columns: "No free slot, retry in 9 min".
- **The narrow rule.** 4.0.14 tells a document nothing of a terminal's width. So each table's first
  columns fit 80 columns (Search: name, size, users) and the rest are cut at the window's edge.
  Each table's columns add up to more than the 900 px window, because a narrower table is squeezed
  column by column by FTXUI in a smaller terminal. A long name keeps its start and its end (an
  album's tracks differ at the end), a folder its last part. A terminal also has no panes: there a
  page holds 7 rows, what app.ari's header leaves of 24 lines (its two error lines now take none
  while empty), with the pager and the actions on a line above it. A window has a table pane and a
  details pane with a seam.
- **The search row** is one row in a window. In a terminal a field is as wide as its text, so the
  filters and buttons go on a second row there.
- **Not in FU1:** Download to… (a folder picker) and Browse this user's files (FU3) in the results'
  menu; Pause, Priority and the priority column (FU2); Add from a list of your tags, Refresh, and
  "indexing 412 of 2,000" (FU4: the hub says only whether it is building). Share my downloads is in.
- **The 90 s gap** happens only when the client stops calling the hub: `whoami` touches the proxy
  every 30 s, so a sleeping laptop, a hidden browser tab or a hub restart does it. FU1 sent a
  device's roots again after such a gap; FU2a removed that. The hub keeps the account's roots
  (by TX.WTF user id) and shares them again itself whenever the account's client opens its proxy,
  and only while the client is there (FILES §2.3). The client reads the share every 5 s on the
  Share tab (15 s where the hub pushes its build's state, FU4b), and once on first opening Files.
- **Steps.** An `on:` action may take 5000 steps, and a call of a document's function about 30.
  Rebuilding 500 results took about 460 000. So actions only ask the hub or TX.WTF and mark what
  changed, and the app's `on_tick` rebuilds: a results poll whose answer is unchanged (by its
  SHA-256) costs about 250 steps, and one where a few files changed rebuilds only their rows (keyed
  by their users). An action on many rows (Download, Retry, Remove, Delete, Clear from list) is a
  job the tick does 8 rows at a time, saying at the end what came of it ("Downloading 38 files; 12
  couldn't be queued: …"). The hub's queue takes one file a call. A queue poll whose answer is
  unchanged is skipped too, and a Transfers sort or page turn happens at the next tick.
- **Finished** shows times in UTC (the header says so), and the newest 200 files, saying "the newest
  200 of N" when TX.WTF has more. "N finished" in the main window counts this session's finished
  downloads, until Finished is opened.
- **Clear from list** is kept per device (`prefs.files_cleared`, under the hub's 256 characters a
  value: every file up to an id, and the last 30 cleared). The download folder and the share roots
  are the account's since FU2a, kept on the hub (`sublevels.files.settings`, `sublevels.files.share`)
  and the same on every device. The first device to load them after the upgrade brings only its
  download folder, then clears its own copies. A device's old share roots are never brought: the
  user is told to set them again, since they could share files the user stopped sharing elsewhere.

## 4. Questions

- **Q1: may downloads outlive the client?** Decided (Joe, 2026-12-11): "only downloads to txwtf
  storage may continue downloading if the client is disconnected. Logged in users on native
  sublevels clients can have the option to download to txwtf storage or locally. Regular NMDC
  clients that don't speak sublevels are forced to resume on return." So an account's proxy is
  kept, and started again after a restart, while a download into its TX.WTF storage is still to do.
  A local download (native only, which waits for libcvc's folders and writes at offsets, like
  native sharing: FILES §2.4) needs its client there.
- **Sharing while the client is away** (#200 review, S1): decided (Joe, 2026-12-11): "no sharing
  while offline". A proxy working on its downloads without its client keeps downloading into
  TX.WTF storage (Q1) and shares nothing; its roots come back with its client.
- **Native sharing without signing in** (Joe, 2026-12-11): a native user should share local files
  directly from their machine, like a regular NMDC client. libcvc 4.0.16 has no folder picker, range
  reads, TTH or document sockets, and none are in progress: Joe chose to wait for libcvc (F4, F5)
  over a Python helper process or relay streams through the hub.
- **Q2: the finished list's source.** Proposed: TX.WTF's `sublevels:downloads` files, the truth
  already, rather than the hub's history.
