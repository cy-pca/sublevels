# C-L. The client's layout

Sources: [OBS-EI-QT] (the spec writer's reading of EiskaltDC++'s Qt 6 client, transfix/eiskaltdcpp
master, its forms and view models, 2026-11-28, written down here as structure and behaviour only);
docs/CLIENT_UI.md §4 (the views sublevels needs); [D-6], [D-9], [D-13], [D-15], [D-16].

This is the layout the client's views follow (docs/CLIENT_UI.md §2, CU-D1). It says what a DC client
of this family shows and where, in this spec's own terms. Implementers build original Ariadne
documents from it: the arrangement, the columns and the actions below are requirements, and nothing
from the reference program's source, forms or images is to be copied. Where sublevels needs more than
the reference has (relay mode, TX.WTF accounts, conference rooms, admin), the sublevels addition is
marked **[sl]**.

## 1. The main window

- **A menu bar** with six menus:
  - **File:** open a magnet link, open a file list from disk, open your own file list, match all
    listings against the queue, refresh the share, open the download folder, compute a file's TTH,
    quit;
  - **Hubs:** quick connect, reconnect, favorite hubs, public hubs, favorite users;
  - **Tools:** transfers, the download queue, queued users, finished downloads, finished uploads,
    search, ADL search, search spy, the away message, the speed limit on or off, preferences. **[sl]**
    Admin, for operators;
  - **Views:** the open views, to switch between them;
  - **Panels:** the views panel, the tools toolbar, the quick-search field, the transfers panel;
  - **Help:** about, the project's links.
- **A tools toolbar** with the most-used Tools entries as icon buttons, and a quick-search field.
- **The central area** shows one view at a time: a hub, a private conversation, a search, the queue,
  and so on. Open views are listed, and switched between, in a **views panel**: either a tab bar
  above the area, or a side list beside it, whichever the user picks. Each entry has a close action
  and an unread mark.
- **The transfers panel** sits under the central area, can be shown or hidden, and holds the
  transfers table (§6) whatever view is in front.
- **A status bar** with segments for:
  - hubs connected (normal, registered and operator counts);
  - upload and download speed;
  - totals downloaded and uploaded;
  - free space in the download folder;
  - hashing progress;
  - the newest status message.
- **Keys:** next and previous view, close the view, next and previous unread message, and find in
  the view.

## 2. A hub

A two-pane split, resizable, with the chat on one side and the users on the other.

- **The chat pane:**
  - the main chat as a scrolling log (timestamps, nicks coloured by role, links followable);
  - a find bar, hidden until asked for (Ctrl+F), with previous, next, highlight all, and close;
  - an emoticon picker;
  - the message input, multi-line, where Enter sends;
  - under it: the hub's newest status message, and the user's own state on the hub.
- **The users pane:**
  - a filter field;
  - a choice of which column to filter or search on;
  - the user table (§9's `users` columns): nick, comment (the description), tag, connection,
    e-mail, share, exact share and IP;
  - **[sl]** the country (D13), the mode (active, passive or relay, D6), TLS, and a mark for users
    with a TX.WTF account.
- **The user context menu** (also in search results, transfers and the queue):
  - get file list, browse file list, match queue;
  - send private message;
  - add to favorites, grant an extra slot, remove from queue;
  - copy nick or IP;
  - the hub's own menu items (`$UserCommand`, P6 §5);
  - **[sl]** open the TX.WTF profile; and for operators, P6's kick, redirect, ban and info.
- **[sl] The header:** the hub's name and topic, users and share, TLS and keyprint, and buttons for
  the message of the day and the rules. It says what the hub is: a sublevels hub, with the site
  its TX.WTF is at, or an NMDC hub, with the software its lock names, and then a line naming the
  TX.WTF features that are off there (docs/CLIENT_MULTIHUB.md §3). For a hub bridged to a conference room: the room's people,
  and "join the room".

## 3. A private conversation

- The conversation as a scrolling log, the same find bar, the emoticon picker and the input.
- Buttons: go to the user's hub, and browse the user's share.
- **[sl]** a badge for the source (NMDC, TX.WTF DM or conference DM), and for TX.WTF DMs the E2EE
  state (docs/CLIENT_UI.md §4.3).

## 4. Search

- **The query bar:** the search terms (with recent searches), the file type (any, audio,
  compressed, document, executable, picture, video, folder, TTH), and Search, Stop and Clear.
- **A side panel,** which can be shown or hidden, and kept open while searching:
  - size: a number, a unit (B, KiB, MiB, GiB), and normal, at least or at most;
  - only users with free slots;
  - the hubs to search, as a checklist.
- **The results table,** grouped by TTH. A group row shows how many users have the file. Columns:
  count, file, extension, size, exact size, path, nick, free slots, total slots, IP, hub and
  host. Actions: download, download to, download the folder, get file list, search for alternates
  (by TTH), and copy magnet.
- Several searches can be open at once, each as its own view.

## 5. A file list

- A two-pane split: a tree of the folders, and a table of the selected folder's files.
- Navigation: back, forward, up, and an editable path field.
- Actions: search within the list (a find bar), filter the files, and match the list against the
  queue.
- File columns: name, size, exact size, and where known bitrate, resolution, video and audio, plus
  marks for files already downloaded or already in your own share.
- Download a file or a whole folder, to the default folder or one chosen.

## 6. Transfers

One table, uploads and downloads together. Columns: users, speed, status (with a progress bar),
flags, size, time left, file name, host, IP, and encryption. **[sl]** the mode (active, passive or
relay). Actions: force attempt, close the connection, remove the file from the queue, and the user
context menu (§2).

## 7. The download queue

- A tree of target folders, with their files under them: expand all and collapse all.
- Columns: name, status, size, downloaded, priority, users (the sources), path, exact size, errors,
  and added.
- Actions: set the priority (paused, lowest, low, normal, high, highest), move, rename, remove, and
  add or remove a source.
- A line of totals under the tree.
- **Queued users:** a separate view listing the users the queue is waiting on.

## 8. Finished

Two views, finished downloads and finished uploads. Each is a table switchable between a per-file
listing (file name, path, size, users, time, speed, check sum) and a per-user listing (user, files,
transferred, elapsed time, speed). Actions: open, open the folder, remove, and clear.

## 9. Hub lists and favorites

- **Favorite hubs:** a table with columns autoconnect, name, description, address, nick, password
  (masked), the description used there, and the encoding. Add, edit (a form with those fields), remove,
  and connect. **[sl]** the password is never kept: the column says "asks for a password", and the
  client asks for it at each connect (docs/CLIENT_MULTIHUB.md §5).
- **Public hubs:**
  - the list chosen from the configured lists (**[sl]** sublevels' own hublist mode among them, P10);
  - a filter, and a column to filter on;
  - a table with columns name, description, users, address, country, shared, min share, min slots,
    max hubs, max users, reliability and rating, plus **[sl]** TLS and the keyprint when known;
  - actions: connect, and add to favorites. Editing which lists to load is in the same view.
- **Favorite users:** nick, hub, last seen and description, with grant slot, remove, and browse.
- **Quick connect:** an address field accepting `dchub://`, `nmdcs://` (with `?kp=`) and `adc(s)://`.
  **[sl]** and `https://`, a sublevels hub's site; `adc(s)://` is refused, with a line, until ADC
  (roadmap M5).

## 10. Other tools (later)

Search spy (incoming searches, with counts), ADL search (rules that match file lists), the hash
progress dialog, the away message, the IP filter and anti-spam, and the script console. They are
not in C1 to C5 (docs/CLIENT_UI.md §6), and are listed here so the layout leaves room for them.

## 11. Preferences

Sections, each a page:
- **Personal:** nick, description, e-mail, and the away message;
- **Connection:** active, passive or **[sl]** relay mode; ports; TLS; the external address;
- **Downloads:** the folders, slots and limits;
- **Sharing:** share folders and hashing;
- **Appearance:** fonts, colours, and the views panel as tabs or a side list;
- **Notifications:** sounds and pop-ups for private messages, nick mentions and finished downloads;
- **History** and **Logs:** what to keep;
- **User commands:** the user's own context-menu commands;
- **Shortcuts;**
- **Advanced.**

## 12. [sl] Admin

Not in the reference. Specified in docs/CLIENT_UI.md §4.9, and laid out as a view with sections
(hub, documents, hub lists, policy, bans, logs, analytics, users online). Each section is a form or
a §9-style table.

## Terminal forms

Every view above must also work in `ari` with FTXUI and tvision:
- the views panel becomes a list;
- splits stack when the terminal is narrow;
- tables become aligned columns with a selected row;
- context menus are reached from a key on the selected row.
`ari snapshot` tests cover each view (docs/CLIENT_UI.md §1).
