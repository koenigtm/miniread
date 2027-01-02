miniread(1) — the miniread user manual
======================================

*Manual for miniread 0.1.0 (M0–M9 implemented).*

miniread is a console client for the Miniflux feed server.  It is
organised like slrn and mutt: you move between a small number of
screens, and every screen has its own set of single-key commands plus
a `:` command prompt.  This manual walks through the screens in the
order you will meet them, then documents keybindings, macros,
configuration, the cache and troubleshooting.

## 1. Starting and quitting

```
miniread [options]
```

Options:

| Option              | Meaning                                        |
|---------------------|------------------------------------------------|
| `-u, --url URL`     | Miniflux base URL (overrides config)           |
| `-t, --token TOKEN` | API token (overrides config; avoid in shells)  |
| `-c, --config FILE` | use an alternative configuration file          |
| `--rebuild-cache`   | wipe and refill the local cache, then exit     |
| `--dump-url`        | print the resolved server URL and exit         |
| `-v, --version`     | print version                                  |
| `-h, --help`        | print help                                     |

miniread requires an API token and a real terminal (standard input and
output must be a TTY).  Configuration errors, missing tokens, missing
Python dependencies and non-TTY startup produce a single `miniread: …`
diagnostic on stderr and exit status 2.  `--dump-url`, `--version` and
`--help` work without a token; `--rebuild-cache` requires both a token
and a reachable server.

From a source checkout, `src/miniread.py` is an executable launcher and
may be symlinked onto `PATH` (for example
`ln -s /opt/miniread/src/miniread.py ~/.local/bin/miniread`); no
installation or third-party Python packages are required.

On startup miniread loads the configuration, opens the **feed list**,
and shows any cached categories/feeds immediately (marked `(cached)` in
the header).  The server load then runs in the background with a
progress indicator on the status line.  If the initial connection
fails, a modal error box offers to continue from the local cache (`y`)
or quit (`n`, or `Q`); global keys do not act while it is open.  Its
keys can be rebound through the `error` screen in `[keybindings]`.

| Key | Action                                    |
|-----|-------------------------------------------|
| `Q` | quit from anywhere                        |
| `q`, `BACKSPACE` | leave the current screen (one level back); at the feed list, quit |

## 2. Screens

### 2.1 Feed list ("group buffer")

The top-level screen, modelled on slrn's group buffer.  It shows
categories and, indented below each, their feeds.  Categories start
collapsed, so initially only the category rows (with their total unread
counts) are visible:

```
▸ News                                             128 unread
▸ Dev                                                0 unread
```

`TAB` toggles the view between all categories/feeds and unread only.
In unread-only view, categories and feeds with no unread entries are
hidden; the header is marked `unread only` and category totals still
count all their feeds.  `SPACE` toggles the selected category; pressing
it on a feed toggles that feed's category and moves the cursor to the
category row.  Expanded categories show their feeds indented below
them:

```
▾ News                                             128 unread
    Ars Technica                                    64  (2d)
    LWN.net                                         41
▸ Dev                                                0 unread
```

Each line shows the unread count and, in brackets, the last refresh
age (`now`, `Xm`, `Xh`, `Xd`) or a parsing-error indicator.  Feeds
with errors are highlighted (`[feed error]`).  Categories and feeds
within each category are sorted according to `[reading] feed_sort_order`
(default `title`, ascending; see §5) and `feed_sort_direction`, and can
be re-sorted interactively with `o` and `S`.  For `unread`, a category
uses the sum of its feeds' unread counts; for `checked_at`, it uses the
most recent check time among its feeds.  Categories are numbered in the
currently displayed order for the `1`–`9` jump keys; jump keys select
the category row even when it is collapsed.  Hidden feed rows are not
selectable, while category unread counts always include all their
feeds.

| Key    | Action                                            |
|--------|---------------------------------------------------|
| `j`/`k`, arrows | move up/down                             |
| `PgDn`/`f` | page down                                      |
| `PgUp`/`C-b` | page up                                    |
| `g`/`G`, `HOME`/`END` | top / bottom                       |
| `SPACE` | collapse or expand the selected category; on a feed row, toggle its parent category and move the cursor there |
| `TAB`  | toggle view: unread only ↔ all categories and feeds (unread-only hides categories/feeds with no unread entries) |
| `ENTER`| open the selected feed's entry list, or the selected category's entry list |
| `n` / `p` | jump to next / previous feed with unread articles (wraps) |
| `o`    | cycle feed sort order `title` → `unread` → `checked_at`, resetting direction to that order's default (`title` asc, `unread`/`checked_at` desc) |
| `S`    | reverse feed sort direction                       |
| `R`    | refresh all feeds (background)                    |
| `r`    | refresh the selected feed or category (background) |
| `c`    | catch up: mark feed (or category with cursor on one) as read |
| `C`    | catch up everything                               |
| `U`    | mark all read entries in the selected feed or category unread (confirmation unless `confirm_catchup = false`) |
| `1`–`9`| jump to the n-th category in the current sorted order |
| `/`    | search across all entries (opens entry list of results) |
| `a`    | add a feed (asks for URL; uses server discovery, offers a picker for multiple subscriptions, optional category) |
| `A`    | create a new category                             |
| `e`    | edit the selected feed's title/category on the server; on a category row, rename it |
| `D`    | delete the selected feed (always asks for confirmation); on a category row, delete it — only when it has no feeds (the server would cascade-delete the feeds with it) |
| `x`    | export all feeds as OPML to a file (default `~/miniread.opml`) |
| `i`    | import feeds from an OPML file (default `~/miniread.opml`) |
| `L` or `F5` | reload feed list from server                 |
| `?`    | help                                              |
| `:`    | command prompt                                    |

`SPACE` is reserved for expanding/collapsing categories in the feed
list, so page down uses `PgDn`/`f` there (the one intentional page-key
asymmetry across screens).  Catch-up and bulk mark-unread confirmations
can be skipped with `[behaviour] confirm_catchup = false`; deletes
always ask for confirmation.

Feeds without a server category appear under a synthetic
`Uncategorized` row.  That placeholder is not a real category:
open, refresh, catch-up, rename, delete and bulk mark-unread refuse it
with a status error and make no server call; act on the feed rows
inside it instead.

Feed sort keys and aliases are shared with `:sort`: `title` also
accepts `name`/`feed`, `unread`, and `checked_at` also accepts
`checked`/`age`/`updated_at`/`updated`.  They order both category rows
and feed rows on the feed list (the same category/feed order is used by
`N`/`P` from the entry list and article pager).  On the feed list the
user-facing `updated_at` means last-checked time, whereas on the entry
list it names the server's `changed_at` order (see §2.2).

### 2.2 Entry list ("article list")

Modelled on slrn's article list / newsboat's article list.  One line
per entry:

```
N  Ars Technica   12-07 14:30  Court OKs expanded use of...
*  LWN.net        12-06 09:12  Python 4.0 released
-  Go Blog        12-05 18:00  Three years of generics
```

Flags (first column): `N` unread, `*` starred (also unread), `-`
read, `d` read *and* marked in this session.  The header shows the
current view, sort order and position, e.g.
`LWN.net — unread — 12/41 — published_at desc`.

| Key            | Action                                       |
|----------------|----------------------------------------------|
| `j`/`k`, arrows| move up/down                                 |
| `PgDn`/`SPACE`/`f` | page down (loads the next page at the end) |
| `PgUp`/`C-b`   | page up                                      |
| `g`/`G`, `HOME`/`END` | top / bottom                          |
| `ENTER`        | open the article (article view, marks it read)|
| `m`            | toggle read/unread                           |
| `d`            | mark read and move down (slrn-style catch-up)|
| `C`            | mark all unread entries above the cursor read (cursor entry unchanged) |
| `U`            | mark all read entries in this view unread (asks for confirmation; no-op in unread-only view) |
| `b` or `*`     | toggle starred                               |
| `n` / `p`      | next / previous unread entry (loads more pages when needed) |
| `N` / `P`      | next / previous feed with unread entries, in the feed-list sort order (`[reading] feed_sort_order`/`feed_sort_direction`) |
| `TAB`          | toggle view: unread only ↔ all entries       |
| `s`            | toggle view: all ↔ starred only              |
| `o`            | cycle sort order (published_at → updated_at → title → unread), resetting direction to that order's default (title asc, others desc) |
| `S`            | reverse sort direction                       |
| `/`            | search within the current view (preserves unread/starred filters; server-side, cache fallback) |
| `R`            | refresh the current feed or category (or all feeds from an all-feeds view) and reload; in search results, reload the results without refreshing feeds |
| `L` or `F5`    | reload the entry list from the server without refreshing feeds |
| `c`            | catch up all entries in the current view (or whole feed/category with `:catchup feed`/`category`) |
| `r`            | fetch full content of entry from original site (server-side scraper) |
| `v`            | open the selected entry's URL in the browser |
| `w`            | save the entry to a third-party service (server-side "save") |
| `q`, `BACKSPACE` | back to the feed list                      |
| `?`, `:`       | help / command prompt                        |

Sort order names are canonical and user-facing: `published_at`,
`updated_at`, `title`, and (entry-list only) `unread`.  The Miniflux
entry API does not accept `updated_at`; it calls that order
`changed_at`, so miniread maps the user-facing `updated_at` name to
the server parameter `changed_at` (and `:sort` accepts `changed_at` as
an alias).  `:sort` also accepts `published`, `updated`, `changed`,
`name` and `feed`; on both lists, cycling with `o` selects the new
order's natural default direction (`title` ascending, `unread`/
`updated_at`/`published_at` descending), `S` reverses only the
direction, and `:sort ORDER` without a direction uses that natural
default.  The `unread` order is local-only: entries are fetched in
`published_at` order and sorted unread-first locally.  Long views load
additional pages with `limit`/`offset` as you scroll, and pages are
written through to the cache.

`/` and `:search [TEXT]` are equivalent: both search within the active
view, preserving unread-only and starred-only filters, and both prompt
for text when omitted.  From the article pager, either command filters
the parent entry list and returns to it.  `:catchup feed` and
`:catchup category` (as well as `:catchup NAME`) mark the whole feed or
category read regardless of the current view, while `c` catches up
only the current view; `:catchup all` marks everything read.

### 2.3 Article view (pager)

Renders the article body as plain text (links are kept as numbered
`[1]`-style markers with a link footer; images become `[image: alt]`).
Paragraphs, lists, blockquotes, tables and `<pre>` blocks are
linearised by the built-in `html.parser`-based renderer.  An external
`[rendering] html_renderer` command receives the HTML on stdin and
overrides the built-in renderer; on failure or timeout miniread falls
back to the built-in renderer with a warning.  The header repeats
title, feed and date.

| Key              | Action                                     |
|------------------|--------------------------------------------|
| `SPACE`, `f`, `PgDn` | page down (at the end: next unread entry, per config) |
| `PgUp`, `C-b`    | page up                                    |
| `j`/`k`, arrows  | scroll one line up/down                    |
| `g`/`G`, `HOME`/`END` | top / bottom                          |
| `n` / `p`        | next / previous entry in the list          |
| `]` / `[`        | next / previous unread entry (marks the current entry read; loads the next page when needed) |
| `N` / `P`        | next / previous feed with unread entries, in feed-list sort order (replaces the pager and entry list) |
| `m`              | toggle read/unread                         |
| `b` or `*`       | toggle starred                             |
| `/`              | search the parent entry list within its active view (preserves unread/starred filters) and return to the filtered list; same as `:search` |
| `1`–`9`          | select link *n* (status line shows its URL)|
| `v`              | open the current link in the browser (the entry's URL if no link is selected) |
| `w`              | save the current article to a third-party service (server-side "save") |
| `r`              | re-fetch full content from the original site and re-render (background) |
| `R`              | refresh the current feed/category (or all feeds) and reload, like `R` on the entry list |
| `c`              | catch up all entries in the parent entry list's current view |
| `q`, `BACKSPACE` | back to the entry list                     |
| `?`, `:`         | help / command prompt                      |

Opening an article marks it read.  `n`/`p` and `]`/`[` move within the
parent entry list, requesting the next page when an unread entry is not
on the loaded page; `N`/`P` switch to the next/previous feed that has
unread entries using the same feed ordering as the feed list.  If
`reading.open_read_on_next_unread` is true, paging past the end of the
article also advances to the next unread entry.  `:search` on the
article screen behaves exactly like `/`: with text it filters the
parent list and returns there, and without text it prompts for a query.
Scraped full content is cached and re-rendered on resize without a new
request; fetching does not overwrite the server's entry content.

### 2.4 Help screen

`?` on any screen lists the keybindings in effect there, in a
scrollable pane (`j`/`k`, arrows, `PgUp`/`C-b` and `PgDn`/`SPACE`/`f`,
`g`/`G`, `HOME`/`END`; `q` or `BACKSPACE` closes).  Rows are grouped
into sections (Global, the current screen, Help, Macros) and show the
keys, the action identifier used in `[keybindings]` (for example
`entrylist.open` or `help.down`), and the description.  The help
screen's own bindings and `help.*` overrides appear in the Help
section.  It is generated from the live keymap, so `[keybindings]`
overrides and `[macros]` always appear correctly.

## 3. Marks, flags and synchronisation

* Read/unread and starred state live on the server.  Actions update
  the server immediately (batched where possible, e.g. catch-up sends
  one `PUT /v1/entries` for the whole batch) and update the cache.
* The entry list flags reflect local optimistically-updated state, so
  the UI never waits on a round trip; failures are reported on the
  status line and the line reverts.
* If the server is unreachable, read-only browsing of cached content
  works; mutating commands update the cache optimistically and queue
  pending writes.  When a later sync succeeds, the pending queue is
  flushed (status updates via `PUT /v1/entries`; starred state via a
  GET followed by the bookmark toggle only when the server differs),
  and successfully synced rows are removed.  A failed mutation during
  an offline session remains pending for the next reconnect.
* Bulk mark-unread is the reverse of catch-up on both lists: `U` in
  the entry list marks read entries in the current view unread, and
  `U` in the feed list marks read entries in the selected feed or
  category unread.  Both confirm (unless `confirm_catchup = false`) and
  update in batches of up to 1000.
* Feed and category mutations (add/edit/delete, OPML export/import,
  discovery) run as background jobs so the UI stays responsive.

## 4. The command prompt

`:` opens a mini command line (history with up/down, tab completion
for command names, `shlex` quoting).  Useful commands:

| Command            | Effect                                    |
|--------------------|-------------------------------------------|
| `:quit`            | quit                                      |
| `:help`            | open the help screen                      |
| `:refresh [all|feed|category|NAME|ID]` | refresh all feeds, the current view, or a named feed/category (feed list: no argument refreshes all; entry list: no argument refreshes the current feed/category or reloads search results; `feed`/`category` require a matching view or selected row) |
| `:catchup [all|feed|category|NAME|ID]` | mark the current view or selected row read, or a whole feed/category (by keyword or name), or all entries as read; keyword/named forms operate on the whole target regardless of active filters |
| `:search [TEXT]`   | server-side full-text search within the active view, preserving unread/starred filters (prompts if TEXT omitted; on the article pager filters the parent list and returns there) |
| `:sort ORDER [DIR]` | feed list: `title`/`name`/`feed`, `unread`, `checked_at`/`checked`/`age`/`updated_at`/`updated`; entry list: `published_at`/`published`, `updated_at`/`updated`/`changed_at`/`changed`, `title`/`name`/`feed`, `unread`; direction `asc`/`desc` (defaults to the order's natural direction) |
| `:save-entry`      | server-side save to integration (entry list/article) |
| `:browser CMD`     | show or change the browser command for this session (shell quoting in CMD is preserved; no argument shows the current command) |
| `:source FILE`     | evaluate a Python file (scripting hook)   |

Command-name TAB completion is filtered by the current screen:
global commands (`quit`, `help`, `source`, `browser`) are always
available, while `search`, `refresh`, `catchup`, `sort` and
`save-entry` are offered where the active screen (or its parent entry
list, for article/help) supports them.  `:save-entry` is not available
on the feed list; `:sort` there uses the feed-list orders (`title`,
`unread`, `checked_at`) rather than the entry-list orders.

`:source FILE` executes the file in a namespace containing `app`,
`state` (alias for `app`), `config`, `client` and `cache`.  A script
can change the session's status message, browser command or application
state; missing files, syntax errors and runtime errors are reported as
one-line status errors rather than crashing the UI.

Keybindings and macros are configured in the config file; the live help
screen always reflects them (including changes made via `:source`).

## 5. Configuration

Configuration is read from, in order of precedence: `-c/--config FILE`,
`$MINIREAD_CONFIG`, `$XDG_CONFIG_HOME/miniread/config.ini`, or
`~/.config/miniread/config.ini`.  It is a plain INI file read with the
standard-library `configparser` (`interpolation=None`, so `%u` in the
browser command is literal; inline `#`/`;` comments are supported).
An annotated, ready-to-edit example lives at
`examples/config.ini.example` in the source repository.
Unknown sections, unknown options and invalid types are rejected with a
single `miniread: …` diagnostic and exit status 2.  The API token may
be inlined or, preferably, read from a file with mode 0600 (other modes
produce a warning).

```ini
# ~/.config/miniread/config.ini

[server]
url = https://miniflux.example.com
api_token_from_file = ~/.config/miniread/token   # or: api_token = …
timeout = 15                                     # HTTP timeout, seconds

[reading]
browser = xdg-open %u                            # %u is replaced by the URL
sort_order = published_at                       # published_at|updated_at|title|unread
sort_direction = desc                           # asc|desc
feed_sort_order = title                         # title|unread|checked_at (categories+feeds; also N/P order)
feed_sort_direction = asc                       # asc|desc
entry_page_size = 100
open_read_on_next_unread = true                 # SPACE at article end advances

[behaviour]
confirm_catchup = true

[rendering]
text_width = 0                                  # 0 = terminal width - margins
html_renderer =                                 # external renderer command, optional

[keybindings]
# screen.action = key1, key2
entrylist.open = l, RET
feedlist.refresh = R

[macros]
# trigger key sequence = comma-separated key names
gN = ENTER, m
```

Booleans accept `true`/`false`, `yes`/`no`, `1`/`0` (and `on`/`off`).
Defaults: `[server] url = http://localhost:8080`, `timeout = 15`;
`[reading] browser` falls back to `$BROWSER` (with `%u` appended if
absent) then `xdg-open %u`, `sort_order = published_at`,
`sort_direction = desc`, `feed_sort_order = title`,
`feed_sort_direction = asc` (orders categories and feeds on the feed
list, and is also the order used by `N`/`P` on the entry list and
article pager), `entry_page_size = 100`,
`open_read_on_next_unread = true`; `[behaviour] confirm_catchup = true`;
`[rendering] text_width = 0`, `html_renderer` empty.  The
`[rendering] html_renderer` command receives the article HTML on its
stdin and should print plain text on stdout.  Lists refresh on demand
and in the background.

### 5.1 Keybindings

Options in `[keybindings]` have the form `screen.action = key1, key2`.
The first key is the primary binding.  Screens are `global`, `feedlist`,
`entrylist`, `article`, `help` and `error`.  Action identifiers are the
`screen.action` strings shown in the help screen's action column (for
example `entrylist.open` or `help.down`).  Unknown screens, actions or
key names are rejected at startup.  Duplicate keys within an action,
duplicate keys across actions on the same screen, and screen keys that
conflict with a global key are also rejected with a configuration error
rather than silently shadowing an action.  Binding `entrylist.open` to
`o` is therefore invalid because `o` is already bound to
`entrylist.cycle_order`; use `entrylist.open = l, RET` instead.

The `error` screen is the initial-connection error overlay (`y` continue
from cache, `n`/`Q` quit by default; its default `Q` intentionally
mirrors the global quit).  It is modal: while it is open, global keys
(`q`, `BACKSPACE`, `?`, `:`, `Q`) and macros do not act on it; only its
own bindings do, so those bindings should include a way to continue or
quit.

Parameterized actions derive their number from the pressed key.  For
`article.select_link` (default `1`–`9`) and `feedlist.jump_category`
(default `1`–`9` / digit bindings), digit keys select that number
directly; if the action is rebound to non-digit keys, the key's 1-based
position in the binding list selects the number (the first key selects
item 1, the second item 2, and so on).

Key names are normalised: multi-character names are case-insensitive
and canonical names are uppercase (`UP`, `DOWN`, `LEFT`, `RIGHT`,
`PGUP`, `PGDN`, `HOME`, `END`, `BACKSPACE`, `DELETE`, `INSERT`, `TAB`,
`BTAB`, `RESIZE`, `MOUSE`, `F1`–`F12`, `ENTER`, `ESC`, `SPACE`).
`RET` and `RETURN` are aliases for `ENTER`, `PgUp`/`PgDn` for
`PGUP`/`PGDN`, and control keys are written `C-a`…`C-z` (e.g. `C-b`;
`Ctrl-b` and `^b` are accepted too).  Printable single characters use
themselves and are case-sensitive.

A few control-key aliases are unavoidable in a terminal: `C-h`, `C-i`,
`C-j` and `C-m` cannot be distinguished from `BACKSPACE`, `TAB` and
`ENTER` (`C-j` and `C-m` both map to `ENTER`), so they cannot be bound
as distinct keys.  Ctrl-C normally interrupts miniread (exit status
130, terminal restored) rather than acting as a keybinding.

### 5.2 Macros

Macros live in the `[macros]` section.  Each option name is a
case-sensitive per-character key sequence (the trigger), and its value
is a comma-separated list of key names to send in order:

```ini
[macros]
gN = ENTER, m
```

Here typing `g` followed by `N` runs `ENTER`, then `m`.  The trigger is
case-sensitive character by character (`gN` and `GN` are different
macros), and key names in the expansion follow the same normalisation
as `[keybindings]` (so `RET` works as an alias for `ENTER`, `SPACE` is
the space bar, `C-b` a control key, and so on).  Macros are shown on
the live help screen alongside the keybindings.

### 5.3 Environment

`MINIREAD_CONFIG`, `XDG_CONFIG_HOME`, `XDG_CACHE_HOME` (cache lives in
`$XDG_CACHE_HOME/miniread/`), `BROWSER` (fallback when `browser` is
unset), and `NO_COLOR` (a non-empty value disables colour pairs per
no-color.org).

## 6. The cache

`$XDG_CACHE_HOME/miniread/cache.db`, or
`~/.cache/miniread/cache.db` when `XDG_CACHE_HOME` is unset.  The
SQLite database (WAL mode) stores categories, feeds, entry metadata and
HTML content, rendered/scraped content, and pending writes.  It is safe
to delete at any time; it will be rebuilt from the API.
`miniread --rebuild-cache` does this explicitly and prints the number of
categories, feeds and entries loaded (it requires the token and a
reachable server).  The cache never contains credentials.  Schema
changes are never migrated: an outdated or corrupt database is simply
recreated from the API (the stored schema version only decides when
this happens; current schema version is 1).

## 7. Troubleshooting

| Symptom                              | Fix                                     |
|--------------------------------------|-----------------------------------------|
| `connection refused` on start        | check `[server] url`; miniflux may live under a sub-path (`http://host/miniflux`) |
| `401 Unauthorized`                   | regenerate the API token in the Miniflux web UI; check `api_token_from_file` |
| `no API token configured` (exit 2)   | set `[server] api_token` or `api_token_from_file`, or pass `--token` |
| `unknown section` / `unknown option` | check spelling against §5; the diagnostic names the section and option |
| `standard input/output is not a terminal` | run miniread in an interactive terminal, not a pipe |
| feed shows a parsing-error badge     | server-side problem; open the Miniflux web UI for details |
| garbled display                      | your terminal may lack the used terminfo entry; try `TERM=xterm-256color`; `NO_COLOR=1` disables colours |
| list feels stale                     | `R` to force refresh, or `L`/`F5` to reload the feed or entry list |
| external renderer output missing     | check `[rendering] html_renderer`; failures fall back to the built-in renderer with a warning |
| cached data looks wrong after upgrade | run `miniread --rebuild-cache` (schema changes recreate the cache automatically) |

## 8. Reporting bugs

Please include: miniread version (`-v`), Miniflux server version, the
terminal type (`echo $TERM`) and steps to reproduce.  Do not include
your API token.  A generated roff man page is available as
`miniread.1` (`man ./miniread.1`).
