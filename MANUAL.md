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
fails, an error box offers to continue from the local cache (`y`) or
quit (`n`).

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
it on a feed toggles that feed's category.  Expanded categories show
their feeds indented below them:

```
▾ News                                             128 unread
    Ars Technica                                    64  (2d)
    LWN.net                                         41
▸ Dev                                                0 unread
```

Each line shows the unread count and, in brackets, the last refresh
age (`now`, `Xm`, `Xh`, `Xd`) or a parsing-error indicator.  Feeds
with errors are highlighted (`[feed error]`).  Categories are listed in
title order and numbered in that order for the `1`–`9` jump keys; jump
keys select the category row even when it is collapsed.  Feeds within
each category are sorted by `[reading] feed_sort_order` (default
`title`, ascending; see §5) and can be re-sorted interactively with
`o` and `S`.  Hidden feed rows are not selectable, while category
unread counts always include all their feeds.

| Key    | Action                                            |
|--------|---------------------------------------------------|
| `j`/`k`, arrows | move up/down                             |
| `PgDn`/`f` | page down                                      |
| `PgUp`/`C-b` | page up                                    |
| `g`/`G`, `HOME`/`END` | top / bottom                       |
| `SPACE` | collapse or expand the selected category (or the selected feed's parent) |
| `TAB`  | toggle view: unread only ↔ all categories and feeds |
| `ENTER`| open the selected feed's entry list, or the selected category's entry list |
| `n` / `p` | jump to next / previous feed with unread articles (wraps) |
| `o`    | cycle feed sort order: `title` → `unread` → `checked_at` |
| `S`    | reverse feed sort direction                       |
| `R`    | refresh all feeds (background)                    |
| `r`    | refresh the selected feed or category (background) |
| `c`    | catch up: mark feed (or category with cursor on one) as read |
| `C`    | catch up everything                               |
| `1`–`9`| jump to the n-th category                         |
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
| `n` / `p`      | next / previous unread entry                 |
| `N` / `P`      | next / previous feed (with unread)           |
| `TAB`          | toggle view: unread only ↔ all entries       |
| `s`            | toggle view: all ↔ starred only              |
| `o`            | cycle sort order (published_at → updated_at → title → unread) |
| `S`            | reverse sort direction                       |
| `/`            | search within the current view (server-side, cache fallback) |
| `R`            | refresh this feed and reload the list        |
| `c`            | catch up all entries in this view            |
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
an alias).  The `unread` order is local-only: entries are fetched in
`published_at` order and sorted unread-first locally.  Long views load
additional pages with `limit`/`offset` as you scroll, and pages are
written through to the cache.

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
| `j`/`k`          | scroll one line                            |
| `g`/`G`, `HOME`/`END` | top / bottom                          |
| `n` / `p`        | next / previous entry in the list          |
| `]` / `[`        | next / previous unread entry (marks the current entry read) |
| `N` / `P`        | next / previous feed with unread entries (replaces the pager and entry list) |
| `m`              | toggle read/unread                         |
| `b` or `*`       | toggle starred                             |
| `/`              | search the parent entry list (returns to the filtered list) |
| `1`–`9`          | select link *n* (status line shows its URL)|
| `v`              | open the current link in the browser (the entry's URL if no link is selected) |
| `w`              | save the current article to a third-party service (server-side "save") |
| `r`              | re-fetch full content from the original site and re-render (background) |
| `q`, `BACKSPACE` | back to the entry list                     |
| `?`, `:`         | help / command prompt                      |

Opening an article marks it read.  `n`/`p` and `]`/`[` move within the
parent entry list; `N`/`P` switch to the next/previous feed that has
unread entries.  If `reading.open_read_on_next_unread` is true, paging
past the end of the article also advances to the next unread entry.
Scraped full content is cached and re-rendered on resize without a new
request; fetching does not overwrite the server's entry content.

### 2.4 Help screen

`?` on any screen lists the keybindings in effect there, in a
scrollable pane (`j`/`k`, arrows, `PgUp`/`C-b` and `PgDn`/`SPACE`/`f`,
`g`/`G`, `HOME`/`END`; `q` or `BACKSPACE` closes).  It is generated
from the live keymap, so `[keybindings]` overrides and `[macros]`
always appear correctly.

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
* Bulk mark-unread (`U` in the entry list) is the reverse of catch-up:
  it finds read entries in the current view, confirms (unless
  `confirm_catchup = false`) and updates them in batches of up to 1000.
* Feed and category mutations (add/edit/delete, OPML export/import,
  discovery) run as background jobs so the UI stays responsive.

## 4. The command prompt

`:` opens a mini command line (history with up/down, tab completion
for command names, `shlex` quoting).  Useful commands:

| Command            | Effect                                    |
|--------------------|-------------------------------------------|
| `:quit`            | quit                                      |
| `:help`            | open the help screen                      |
| `:refresh [all|feed|category|NAME|ID]` | refresh all feeds, the current view, or a named feed/category (feed list: no argument refreshes all) |
| `:catchup [all|feed|category|NAME|ID]` | mark the current view, a named feed/category, or all entries as read |
| `:search [TEXT]`   | server-side full-text search (prompts if TEXT omitted) |
| `:sort ORDER [DIR]` | feed list: `title`, `unread`, `checked_at`; entry list: `published_at`, `updated_at`/`changed_at`, `title`, `unread`; direction `asc`/`desc` |
| `:save-entry`      | server-side save to integration (entry list/article) |
| `:browser CMD`     | show or change the browser command for this session |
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
sort_order = published_at                       # published_at|updated_at|title
sort_direction = desc                           # asc|desc
feed_sort_order = title                         # title|unread|checked_at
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
entrylist.open = o, RET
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
`feed_sort_direction = asc`, `entry_page_size = 100`,
`open_read_on_next_unread = true`; `[behaviour] confirm_catchup = true`;
`[rendering] text_width = 0`, `html_renderer` empty.  The
`[rendering] html_renderer` command receives the article HTML on its
stdin and should print plain text on stdout.  Lists refresh on demand
and in the background.

### 5.1 Keybindings

Options in `[keybindings]` have the form `screen.action = key1, key2`.
The first key is the primary binding.  Screens are `global`, `feedlist`,
`entrylist`, `article` and `help`.  Action names are the identifiers
shown in the help screen (for example `entrylist.open`,
`feedlist.refresh`); unknown screens, actions or key names are rejected
at startup.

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
| list feels stale                     | `R` to force refresh, or `L`/`F5` to reload the feed list |
| external renderer output missing     | check `[rendering] html_renderer`; failures fall back to the built-in renderer with a warning |
| cached data looks wrong after upgrade | run `miniread --rebuild-cache` (schema changes recreate the cache automatically) |

## 8. Reporting bugs

Please include: miniread version (`-v`), Miniflux server version, the
terminal type (`echo $TERM`) and steps to reproduce.  Do not include
your API token.  A generated roff man page is available as
`miniread.1` (`man ./miniread.1`).
