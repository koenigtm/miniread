# miniread

**miniread** is a console client for [Miniflux](https://miniflux.app),
the minimalist feed reader.  It is written in Python and deliberately
modelled after the classic console news readers and mail clients —
**slrn**, **mutt** and **newsboat** — rather than after modern web UIs.

*Version 0.1.0.*

## Why

Miniflux ships an excellent web UI and a clean REST API, but if you
live in a terminal you quickly miss the speed and keyboard-driven
workflow of tools like slrn: a compact group buffer, a dense article
list, a fast pager, and everything reachable with one or two keys.
miniread is that workflow, pointed at Miniflux.

The Miniflux server keeps doing the heavy lifting — fetching feeds,
parsing, deduplication, filtering — so miniread only has to be a good
*reader*: browse, read, mark, star, search.  This keeps the client
small and stateless-ish, in the spirit of mutt talking to an IMAP
server.

## Design principles

1. **Keyboard first.**  Every action is reachable via a single
   keypress; less common actions via the `:` command prompt.  vi-style
   movement (`j`/`k`) everywhere.
2. **Three-screen model**, inherited from slrn:
   *feed list* (the "group buffer") → *entry list* (the "article
   list") → *article view* (the pager), with `q` or `BACKSPACE` moving
   one screen back at every level.
3. **The server owns the truth.**  Read/unread state, starred flags
   and feed configuration live in Miniflux; the local cache is
   derivative and can be thrown away at any time.
4. **Offline-friendly, not offline-first.**  A local SQLite cache
   (feed list, entry metadata, rendered article text) makes list
   screens instant and lets you read already-fetched articles without
   a round trip.  Mutations are written through to the server.
5. **Small, hackable, Python.**  One language end to end: the
   implementation and scripting hooks are Python, configuration is a
   plain `.ini` file, and the code is meant to be read and patched.
6. **Prefer existing libraries.**  Use standard-library modules
   (`configparser`, `argparse`, `urllib`, `json`, `sqlite3`, `curses`,
   `html.parser`) instead of writing hand-rolled replacements.

## Screens and core interactions

* **Feed list** — collapsible categories and feeds with unread
  counters, like slrn's group buffer (categories start collapsed;
  `SPACE` toggles and `TAB` hides categories and feeds with no unread
  entries).  Sort categories and the feeds within each category (`o`
  cycles title/unread/last-checked and selects that order's default
  direction, `S` reverses), refresh individual feeds/categories or
  everything, reload from the server (`L`/`F5`), jump into a feed or
  whole category, import/export OPML, catch up (mark all read), and
  bulk mark a feed or category unread (`U`).
* **Entry list** — dense one-line-per-article view with slrn-style
  flags (`N` unread, `*` starred, `-` read, `d` read and marked in
  this session), sortable and filterable (unread only, starred only,
  search results that preserve the active filters), with bulk catch-up
  and mark-unread actions, refresh (`R`) and reload (`L`/`F5`).
* **Article view** — text pager with follow-up navigation: next/previous
  entry or unread entry (`n`/`p`, `]`/`[`; unread navigation loads
  further pages as needed), next/previous feed with unread entries
  (`N`/`P`), direct search (`/`, same as `:search`), refresh (`R`),
  catch-up (`c`), and jump back to the list.  Opening entries in an
  external browser is one key away (`v`).
* **Help screen** — context-sensitive keybinding overview (`?`), like
  mutt.
* **Status/command line** — a mutt-style bottom line for progress
  messages, errors and the `:` command prompt.

The full description, including every keybinding, lives in
[MANUAL.md](MANUAL.md).

## Architecture

miniread is a single Python application built from layered modules
using the standard library:

```
miniread
├── config.py      configuration loading (INI file, XDG paths)
├── options.py     command-line parsing (argparse)
├── http.py        minimal HTTP client layer (urllib.request, token auth, typed errors)
├── api.py         Miniflux REST API bindings (typed accessors)
├── cache.py       SQLite cache: entries, feed metadata, pending writes
├── render.py      HTML → plain text rendering of article bodies
├── tui/
│   ├── term.py    curses setup/teardown, colours, resize handling
│   ├── draw.py    curses windows: frames, lists, status line
│   └── input.py   key handling via curses get_wch/getch, key names
├── ui/
│   ├── command.py    line editor, prompts and text input
│   ├── feedlist.py   the group-buffer screen and feed management
│   ├── entrylist.py  the article-list screen
│   ├── article.py    the pager
│   ├── ordering.py   shared sort and feed-ordering rules
│   └── help.py       live keybinding/macro help screen
├── app.py         screen stack, command prompt, jobs and shared state
└── main.py        entry point, command line dispatch
```

The configuration loader validates every section and key; the HTTP/API
layer speaks to Miniflux with token auth and typed errors; the SQLite
cache stores feeds, categories, entry metadata and content with a
pending-write queue; and the curses UI provides the feed list, entry
list, article pager, live help, command prompt and feed/category
management (add, edit, delete, OPML export/import).

Notes on the major choices:

* **Terminal layer: curses.**  miniread uses Python's standard-library
  `curses` module (the ncurses binding) for raw mode, key decoding,
  resizing, colours and screen drawing, rather than a hand-written
  terminal layer.  On Debian 12 the module is shipped in
  `libpython3.11-stdlib` (checked: `curses` 2.2 / ncurses 6.4 is
  available and already installed); no separate Debian package is
  required.
* **Configuration.**  A simple INI file parsed with the
  standard-library `configparser` module.
* **HTTP.**  The standard-library HTTP client (`urllib.request` /
  `http.client`, with `ssl` for HTTPS), wrapped in a small request
  helper.  Authentication uses Miniflux API tokens (`X-Auth-Token`
  header) — no password handling, no interactive login.
* **JSON.**  The standard-library `json` module maps API payloads to
  dictionaries and lists.
* **Cache.**  The standard-library `sqlite3` module, one database file
  under `$XDG_CACHE_HOME/miniread/cache.db`.  The cache is disposable:
  `miniread --rebuild-cache` recreates it from the API.
* **Rendering.**  Article bodies arrive as HTML from the API; a small
  built-in HTML-to-text renderer built on the standard-library
  `html.parser.HTMLParser` (paragraphs, lists, links, images as
  `[link]` markers, blockquotes) formats them for the pager.  An
  external renderer command can be configured as an override.

## Requirements

* Python ≥ 3.11 (developed and tested against 3.11.2 on Debian 12)
* Standard library only at runtime: `configparser`, `argparse`,
  `urllib`, `json`, `sqlite3`, `curses`, `html.parser`
* `curses` (standard library; on Debian 12 provided by
  `libpython3.11-stdlib` — verified installed, no extra package
  needed)
* `pytest` ≥ 7 for the test suite
* A Unix-like OS with a VT100/xterm-compatible terminal.  Miniflux
  server ≥ 2.0 with an API token.

There are no third-party runtime dependencies, so a standard Debian 12
installation needs only `python3` (3.11) to run miniread.  If a required
Python module is missing, startup fails with a one-line `miniread:`
diagnostic naming that dependency and suggesting `pip` or the system
package manager, rather than a traceback; installation method is left
to the user.

For development and the test suite on Debian 12:

```
apt install python3 python3-venv python3-pip python3-pytest
```

## Build and install

miniread uses standard Python packaging (`pyproject.toml`) — there is
no Makefile.  `pip install .` resolves dependencies from PyPI if any are
ever added; currently there are none.

### Run directly from a source tree

`src/miniread.py` is an executable launcher that locates the package
without installation.  Symlink it onto `PATH`:

```
ln -s /opt/miniread/src/miniread.py ~/.local/bin/miniread
miniread --version
```

The launcher follows the symlink to find its source tree, so it works
from any working directory.  Running from a checkout is also possible
with `PYTHONPATH=src python3 -m miniread`.

### Install with pip

Create a virtual environment and install the project:

```
python3 -m venv .venv
. .venv/bin/activate
pip install -e '.[test]'   # editable install + pytest; provides `miniread`
pytest                     # unit + local PTY tests; live integration is gated
```

For a non-editable install, use `pip install .` (or `pipx install .`).
`pyproject.toml` declares the `miniread` console-script entry point
(`miniread.main:main`), so the installed command is on `PATH` inside
the virtual environment.  Integration tests are skipped unless
`MINIREAD_TEST_URL` and `MINIREAD_TEST_TOKEN` are set.

## Configuration

A single INI file, `~/.config/miniread/config.ini` (see
[MANUAL.md](MANUAL.md) for the complete reference and
[examples/config.ini.example](examples/config.ini.example) for an
annotated starting point), parsed with the standard-library
`configparser`:

```ini
# ~/.config/miniread/config.ini
[server]
url = https://miniflux.example.com
api_token_from_file = ~/.config/miniread/token

[reading]
browser = firefox %u
sort_order = published_at
sort_direction = desc
feed_sort_order = title
feed_sort_direction = asc
entry_page_size = 100

[keybindings]
# screen.action = key1, key2 (action IDs are shown in help)
entrylist.open = l, RET

[macros]
# trigger key sequence = comma-separated key names
gN = ENTER, m
```

`sort_order` accepts `published_at`, `updated_at`, `title` or `unread`
(the last is local-only); the user-facing `updated_at` name is mapped to
Miniflux's server-side `changed_at` order parameter.  `feed_sort_order`
accepts `title`, `unread` or `checked_at` (default `title`, direction
`asc`); it controls the order of categories and of feeds within each
category on the feed list (categories aggregate their feeds' unread
counts, and use their feeds' most recent check time for `checked_at`),
and the feed order used by `N`/`P` on the entry list and article pager.
Category jump numbers follow the currently displayed order.  On both lists `o` selects that order's natural default
direction (`title` ascending; `unread`, `checked_at`, `published_at`
and `updated_at` descending), `S` reverses only the direction, and
`:sort ORDER [asc|desc]` defaults to the order's natural direction.
`:sort` accepts common aliases: on the feed list `title`/`name`/`feed`,
`unread`, and `checked_at`/`checked`/`age`/`updated_at`/`updated`; on
the entry list `published_at`/`published`,
`updated_at`/`updated`/`changed_at`/`changed`, `title`/`name`/`feed`,
and `unread`.  Keybinding key names are comma-separated; duplicates or
conflicts between screen and global bindings are rejected at startup,
and action identifiers are shown in the live help screen along with
each screen's own bindings and `[macros]` expansions (including the
help screen's own overrides).  Macro option names are case-sensitive
per-character key sequences (for example `gN` is the sequence `g`, then
`N`), and each macro expands to a comma-separated list of key names.

The API token is generated in the Miniflux web UI
(*Settings → API keys*); miniread never asks for your login password.

## Quick start

```
$ miniread
```

opens the feed list.  `ENTER` opens the selected feed's entry list,
`ENTER` again opens an article, `q` or `BACKSPACE` walks back up, `?` shows the
keybindings for the current screen, `R` refreshes all feeds,
`Q` quits.

## Testing

The test suite uses `pytest` and covers configuration, CLI options,
HTTP/API (including recorded fixtures), cache, rendering, the curses
terminal/widget layer, every screen, keybindings/macros, and the
application shell.  Local PTY tests drive the real curses UI against an
in-process fixture server (including refresh, catch-up, feed/category
management and offline/pending-write behaviour) without needing a live
Miniflux server.

Live integration tests are skipped unless `MINIREAD_TEST_URL` and
`MINIREAD_TEST_TOKEN` are set; they exercise the API layer and cache
rebuild against a real Miniflux instance and restore any state they
temporarily mutate.

## Status

Version 0.1.0 is a complete console client: configuration, Miniflux
API and cache handling, feed/category management with OPML export/import,
three-screen reading with background refresh and offline queuing,
keybindings, macros, `:source` scripting, theming/`NO_COLOR`, live
help, and the `miniread(1)` man page.  See [MANUAL.md](MANUAL.md) or
`man ./miniread.1` for the user manual.  Implementation history and
post-0.1 ideas are tracked in [MILESTONES.md](MILESTONES.md).

## License

**None.  This code is 100% AI-generated.**

miniread is entirely machine-written: no human has made a creative
contribution to the code.  Under current law in most jurisdictions
(e.g. US Copyright Office guidance, EU originality doctrine),
purely machine-generated output without human creative contribution
does not attract copyright at all.  There is therefore no copyright
holder, no license text, no license headers in the source files, and
no `COPYING` file — nobody owns this code, and nobody can be a
licensee.  You may do with it whatever your local law permits,
which is in practice everything.

The design is modelled after slrn, mutt and newsboat, but no code
was copied from them or from any other source.
