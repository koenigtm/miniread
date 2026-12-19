miniread(1) — the miniread user manual
======================================

*Draft manual, 2026-12-07 — describes the intended behaviour of
miniread 0.1.  Implementation has not started yet.*

miniread is a console client for the Miniflux feed server.  It is
organised like slrn and mutt: you move between a small number of
screens, and every screen has its own set of single-key commands plus
a `:` command prompt.  This manual walks through the screens in the
order you will meet them, then documents configuration and
troubleshooting.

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

On startup miniread loads the configuration, connects to the server
and opens the **feed list**.  The first connection shows a progress
message on the status line; if the server is unreachable you get an
error box and the choice to work from the cache.

| Key | Action                                    |
|-----|-------------------------------------------|
| `Q` | quit from anywhere                        |
| `q` | leave the current screen (one level back) |

## 2. Screens

### 2.1 Feed list ("group buffer")

The top-level screen, modelled on slrn's group buffer.  It shows
categories and, indented below each, their feeds:

```
  News                                             128 unread
    Ars Technica                                    64  (2d)
    LWN.net                                         41
  Dev
    Go Blog                                         12
    Python Hacks                                     0
    [feed error] legacy.example.com                  ?  (fetch error ×7)
```

Each line shows the unread count and, in brackets, the last refresh
age or a parsing-error indicator.  Feeds with errors are highlighted.

| Key    | Action                                            |
|--------|---------------------------------------------------|
| `j`/`k`, arrows | move up/down                             |
| `ENTER`| open the selected feed's entry list               |
| `n`    | jump to next feed with unread articles            |
| `R`    | refresh all feeds                                 |
| `r`    | refresh the selected feed                         |
| `c`    | catch up: mark feed (or category with cursor on one) as read |
| `C`    | catch up everything                               |
| `1`–`9`| jump to the n-th category                         |
| `/`    | search across all entries (opens entry list of results) |
| `a`    | add a feed (asks for URL; uses server discovery)  |
| `A`    | create a new category                             |
| `e`    | edit the selected feed's title/category on the server; on a category row, rename it |
| `D`    | delete the selected feed (asks for confirmation); on a category row, delete it — only when it has no feeds (the server would delete the feeds with it) |
| `x`    | export all feeds as OPML to a file                |
| `g`    | reload feed list from server                      |
| `?`    | help                                              |
| `:`    | command prompt                                    |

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
| `ENTER`        | open the article (article view, marks it read)|
| `m` or `r`     | toggle read/unread                           |
| `d`            | mark read and move down (slrn-style catch-up)|
| `b` or `*`     | toggle starred                               |
| `n` / `p`      | next / previous unread entry                 |
| `N` / `P`      | next / previous feed (with unread)           |
| `TAB`          | toggle view: unread only ↔ all entries       |
| `s`            | toggle view: all ↔ starred only              |
| `o`            | cycle sort order (published/updated/title/unread) |
| `S`            | reverse sort direction                       |
| `/`            | search within the current view               |
| `R`            | refresh this feed and reload the list        |
| `c`            | catch up all entries in this view            |
| `G`            | fetch full content of entry from original site (server-side scraper) |
| `v`            | open the selected entry's URL in the browser |
| `w`            | save the entry to a third-party service (server-side "save") |
| `q`            | back to the feed list                        |
| `?`, `:`       | help / command prompt                        |

### 2.3 Article view (pager)

Renders the article body as plain text (links are kept as numbered
`[1]`-style markers with a link footer; images become `[image: alt]`).
The header repeats title, feed and date.

| Key              | Action                                     |
|------------------|--------------------------------------------|
| `SPACE`, `f`, PgDn | page down (at the end: next unread entry)|
| PgUp, `C-b`      | page up                                    |
| `j`/`k`          | scroll one line                            |
| `g`/`G`, HOME/END| top / bottom                               |
| `n` / `p`        | next / previous entry in the list          |
| `m`              | toggle read                                |
| `b`              | toggle starred                             |
| `1`–`9`          | select link *n* (status line shows its URL)|
| `v`              | open the current link in the browser (the entry's URL if no link is selected) |
| `r`              | re-fetch full content from the original site and re-render |
| `q`, `BACKSPACE` | back to the entry list                     |
| `?`, `:`         | help / command prompt                      |



### 2.4 Help screen

`?` on any screen lists the keybindings in effect there, in a
scrollable pane.  It is generated from the live keymap, so custom
bindings are always shown correctly.

## 3. Marks, flags and synchronisation

* Read/unread and starred state live on the server.  Actions update
  the server immediately (batched where possible, e.g. catch-up sends
  one `PUT /v1/entries` for the whole batch) and update the cache.
* The entry list flags reflect local optimistically-updated state, so
  the UI never waits on a round trip; failures are reported on the
  status line and the line reverts.
* If the server is unreachable, read-only browsing of cached content
  works; mutating commands show an error instead.

## 4. The command prompt

`:` opens a mini command line (history with up/down, tab completion
for command names).  Useful commands:

| Command            | Effect                                    |
|--------------------|-------------------------------------------|
| `:quit`            | quit                                      |
| `:refresh [feed]`  | refresh all or the named feed             |
| `:catchup [view]`  | mark current view/feed as read            |
| `:search TEXT`     | server-side full-text search              |
| `:goto URL`        | add a feed by URL (with discovery)        |
| `:sort ORDER DIR`  | e.g. `:sort updated_at desc`              |
| `:save-entry`      | server-side save to integration           |
| `:browser CMD`     | change the browser command for this session|
| `:source FILE`     | evaluate a Python file (scripting hook)   |

Keys can be rebound and macros defined in the config file; the
help screen always reflects them.

## 5. Configuration

`~/.config/miniread/config.ini` (or `$MINIREAD_CONFIG`).  It is a
plain INI file read with the standard-library `configparser`
(`interpolation=None`, so `%u` in the browser command is literal).
The API token may be inlined or, preferably, read from a file with
mode 0600.

```ini
# ~/.config/miniread/config.ini

[server]
url = https://miniflux.example.com
api_token_from_file = ~/.config/miniread/token   # or: api_token = …
timeout = 15                                     # HTTP timeout, seconds

[reading]
browser = xdg-open %u
sort_order = published_at                       # published_at|updated_at|title
sort_direction = desc                           # asc|desc
entry_page_size = 100
open_read_on_next_unread = true                 # SPACE at article end advances

[behaviour]
confirm_catchup = true
cache_ttl = 300                                 # feed list cache, seconds

[rendering]
text_width = 0                                  # 0 = terminal width - margins
html_renderer =                                 # external renderer command, optional

[keybindings]
# screen.action = key1, key2
entrylist.open = o, RET
feedlist.refresh = R
```

Booleans accept the usual INI spellings (`true`/`false`, `yes`/`no`,
`1`/`0`).  Key names in `[keybindings]` are comma-separated; the
first key is the primary binding.

Environment variables: `MINIREAD_CONFIG`, `XDG_CONFIG_HOME`,
`XDG_CACHE_HOME` (cache lives in `$XDG_CACHE_HOME/miniread/`),
`BROWSER` (fallback when `browser` is unset).

## 6. The cache

`~/.cache/miniread/cache.db` (SQLite) stores feeds, categories, entry
metadata and rendered text.  It is safe to delete at any time; it
will be rebuilt from the API.  `miniread --rebuild-cache` does this
explicitly.  The cache never contains credentials.  Schema changes
are never migrated: an outdated database is simply recreated from
the API (the stored schema version only decides when this happens).

## 7. Troubleshooting

| Symptom                              | Fix                                     |
|--------------------------------------|-----------------------------------------|
| `connection refused` on start        | check `[server] url`; miniflux may live under a sub-path (`http://host/miniflux`) |
| `401 Unauthorized`                   | regenerate the API token in the Miniflux web UI; check `api_token_from_file` |
| feed shows a parsing-error badge     | server-side problem; open the Miniflux web UI for details |
| garbled display                      | your terminal may lack the used terminfo entry; try `TERM=xterm-256color` |
| list feels stale                     | `R` to force refresh, or raise `cache_ttl` |

## 8. Reporting bugs

Please include: miniread version (`-v`), Miniflux server version, the
terminal type (`echo $TERM`) and steps to reproduce.  Do not include
your API token.
