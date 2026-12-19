# miniread

**miniread** is a console client for [Miniflux](https://miniflux.app),
the minimalist feed reader.  It is written in Python and deliberately
modelled after the classic console news readers and mail clients —
**slrn**, **mutt** and **newsboat** — rather than after modern web UIs.

*Draft document, 2026-12-07.*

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
   list") → *article view* (the pager), with `q` moving one screen
   back at every level.
3. **The server owns the truth.**  Read/unread state, starred flags
   and feed configuration live in Miniflux; the local cache is
   derivative and can be thrown away at any time.
4. **Offline-friendly, not offline-first.**  A local SQLite cache
   (feed list, entry metadata, rendered article text) makes list
   screens instant and lets you read already-fetched articles without
   a round trip.  Mutations are written through to the server.
5. **Small, hackable, Python.**  One language end to end: config
   files are Python, the UI is programmable, the code is meant to be
   read and patched.

## Screens and core interactions

* **Feed list** — categories and feeds with unread counters, like
  slrn's group buffer.  Refresh individual feeds or everything, jump
  into a feed, catch up (mark all read).
* **Entry list** — dense one-line-per-article view with slrn-style
  flags (`N` unread, `*` starred, `-` read), sortable and filterable
  (unread only, starred only, search results).
* **Article view** — text pager with follow-up navigation: next
  unread entry, next feed, jump back to the list.  Opening entries in
  an external browser is one key away (`v`).
* **Help screen** — context-sensitive keybinding overview (`?`), like
  mutt.
* **Status/command line** — a mutt-style bottom line for progress
  messages, errors and the `:` command prompt.

The full description, including every keybinding, lives in
[MANUAL.md](MANUAL.md).

## Architecture

miniread is a single Python application built from layered modules:

```
miniread
├── config.py      configuration loading (Python config file, XDG paths)
├── options.py     command-line parsing
├── http.py        minimal HTTP client layer (token auth, typed errors)
├── api.py         Miniflux REST API bindings (typed accessors)
├── cache.py       SQLite cache: entries, feed metadata, pending writes
├── render.py      HTML → plain text rendering of article bodies (M7)
├── tui/
│   ├── term.py    terminal control: termios raw mode, ANSI output,
│   │              SIGWINCH, window size
│   ├── draw.py    double-buffered drawing: frames, lists, status line
│   └── input.py   key decoding (CSI/SS3 sequences, UTF-8, meta keys)
├── ui/
│   ├── feedlist.py   the group-buffer screen (M5)
│   ├── entrylist.py  the article-list screen (M6)
│   ├── article.py    the pager (M7)
│   └── help.py       keybinding help screen (M5)
├── app.py         screen state machine and shared application state (M5)
└── main.py        entry point, command line parsing
```

No modules are implemented yet; the implementation plan lives in
[MILESTONES.md](MILESTONES.md).

Notes on the major choices:

* **Terminal layer, not curses.**  miniread talks to the terminal
  directly using Python's standard-library `termios` and `tty` modules
  for raw mode and writes ANSI escape sequences itself, with `signal`
  handling for `SIGWINCH` and `os.get_terminal_size`/`ioctl` for
  window size.  This is exactly the subset of S-Lang that slrn needs;
  it keeps the dependency footprint at zero.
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
  built-in HTML-to-text renderer (paragraphs, lists, links, images as
  `[link]` markers, blockquotes) formats them for the pager.  An
  external renderer command can be configured as an override.

## Requirements

* Python ≥ 3.11 (developed and tested against 3.11 on Debian 12)
* Standard library only at runtime (HTTP, JSON, SQLite, terminal
  handling)
* `pytest` ≥ 7 for the test suite
* A Unix-like OS with a VT100/xterm-compatible terminal.  Miniflux
  server ≥ 2.0 with an API token.

On Debian 12 this is:

```
apt install python3 python3-pytest
```

## Build and install

There is nothing to compile to run it — Python is the runtime — but we
install the package so the `miniread` console script is on `PATH`:

```
make            # verify the source tree imports cleanly
make check      # unit tests + integration tests against a live server
make install    # install to $prefix (default /usr/local)
```

Integration tests are skipped unless `MINIREAD_TEST_URL` and
`MINIREAD_TEST_TOKEN` are set.

Manual usage from the source tree:

```
python -m miniread
```

or, after an editable install:

```
pip install -e .
miniread
```

## Configuration

A single Python file, `~/.config/miniread/config.py` (see
[MANUAL.md](MANUAL.md) for the complete reference):

```python
# ~/.config/miniread/config.py
server_url = "https://miniflux.example.com"
api_token_from_file = "~/.config/miniread/token"  # or api_token = "…"
browser = "firefox %u"
sort_order = "published_at"
sort_direction = "desc"
entry_page_size = 100
keybindings = {
    ("entrylist", "open"): ("o", "RET"),
}
```

The API token is generated in the Miniflux web UI
(*Settings → API keys*); miniread never asks for your login password.

## Quick start

```
$ miniread
```

opens the feed list.  `ENTER` opens the selected feed's entry list,
`ENTER` again opens an article, `q` walks back up, `?` shows the
keybindings for the current screen, `R` refreshes all feeds,
`Q` quits.

## Testing

Unit tests use `pytest` (`make check`).  Integration tests are skipped
unless `MINIREAD_TEST_URL` and `MINIREAD_TEST_TOKEN` are set; they
exercise the API layer against a real Miniflux instance and are
read-only except for a dedicated test feed.

## Status

Pre-alpha.  Just starting out — no code has been written yet.  The
implementation plan is in [MILESTONES.md](MILESTONES.md).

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
