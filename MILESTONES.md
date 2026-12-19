# miniread — Implementation plan (milestones)

*Draft, 2026-12-07; M0 complete 2026-12-19, M1 complete
2026-12-19, M2 complete 2026-12-19, M3 complete 2026-12-19.  M4–M10
are open; implementation has not started on them yet.*

Each milestone ends in a **checkpoint**: a demonstrable, verifiable
state.  Checklist items use `[x]` = done and `[ ]` = open.  A
milestone is "done" only when all its items are `[x]` and its
checkpoint has been demonstrated.  Status summary lives at the bottom.

Verified on Debian 12 2026-12-19: Python 3.11.2, pytest 7.2.1;
runtime dependencies limited to the Python standard library
(`configparser`, `argparse`, `urllib`, `json`, `sqlite3`, `curses`,
`html.parser`), all importable.  TUI layer uses the standard-library
`curses` module (no hand-written terminal layer): `curses` 2.2 /
ncurses 6.4 is provided by `libpython3.11-stdlib` and is already
installed (no separate Debian package required).
Live test server: `http://eber/miniflux` with token auth
(`X-Auth-Token` header; API base `<server-url>/v1`), reachable
2026-12-19 (`GET /v1/me` → 200, user `test`).

---

## M0 — Project scaffolding

- [x] Verify Python 3.11+ and standard-library modules installed
      (`configparser`, `argparse`, `urllib`, `json`, `sqlite3`,
      `curses`, `html.parser`; pytest).  Check curses availability
      with `python3 -c 'import curses'`
- [x] Confirm terminal approach: standard-library `curses` (on
      Debian 12 shipped in `libpython3.11-stdlib`; checked installed),
      no custom raw-mode/ANSI layer
- [x] Confirm live test instance reachable and API base path
      (`http://eber/miniflux/v1`, token auth)
- [x] Draft README.md, MANUAL.md, MILESTONES.md
- [x] License decision: **none**.  The code is 100% AI-generated and
      does not attract copyright; all license headers removed and no
      `COPYING` file — see README "License".
- [x] Directory layout under `src/miniread/` as in README architecture
      tree (M0 creates the package root with `__init__.py`,
      `__main__.py` and `main.py`; the remaining modules are added by
      their respective milestones)
- [x] `pyproject.toml` (PEP 621) with console-script entry point
      `miniread = "miniread.main:main"` and a `test` optional extra;
      no Makefile.  Run from source with `python -m miniread`
- [x] Smoke check: `pytest` runs the suite and propagates failures
      to the exit code; `python -m miniread --help` works

**Checkpoint 0 (done, 2026-12-19):** `PYTHONPATH=src python3 -m pytest`
runs the 5-test smoke suite green (`tests/test_smoke.py`), and
`PYTHONPATH=src python3 -m miniread --help` prints usage and exits 0
(`--version` prints `miniread 0.1.0`); the smoke suite also checks the
`pyproject.toml` metadata and console-script entry point.

## M1 — Configuration

- [x] `config.py`: locate and read `~/.config/miniread/config.ini`
      (`$MINIREAD_CONFIG` override) using standard-library
      `configparser` with `interpolation=None` (so `%u` is literal)
      and inline comment support; sections `[server]`, `[reading]`,
      `[behaviour]`, `[rendering]`, `[keybindings]`
- [x] Validation with useful error messages (unknown sections/keys,
      bad types)
- [x] `api_token_from_file` support (expand `~`, check file mode 0600,
      warn otherwise)
- [x] Defaults for all documented options (see MANUAL §5)
- [x] Command-line parsing with standard-library `argparse` (`-u`,
      `-t`, `-c`, `--rebuild-cache`, `-v`, `-h`), accepting `-u URL`,
      `-uURL`, `--url URL`, `--url=URL`
- [x] Unit tests: parsing, defaults, error cases

**Checkpoint 1 (done, 2026-12-19):** `PYTHONPATH=src python3 -m pytest`
runs 110 tests green, including config parsing/defaults/validation,
token-file handling and CLI option forms.  `miniread --dump-url -c
<file>` prints the configured URL and exits 0 (`-u`/`--url` overrides
config); with a broken config (bad type, missing section header,
unknown option) it prints a single-line `miniread: …` diagnostic on
stderr and exits 2, with no traceback.  `--version` and `--help` work
with a broken config present.

## M2 — HTTP + API layer

- [x] `http.py`: request helper over the standard-library HTTP client
      (`urllib.request`/`http.client`, `ssl` for HTTPS) — base URL
      join (sub-path deployments like `/miniflux`), `X-Auth-Token`
      header, JSON body encode/decode via `json`, timeouts, error
      typing (`HttpError`/`ApiError`/`NetworkError`/`TimeoutError`).
      JSON object keys are handled consistently in one place
- [x] `api.py`: typed wrappers with a `Client` object (base URL,
      token, timeout) for: me, categories (CRUD + feeds + entries),
      feeds (CRUD, counters, refresh), entries (list + single, batch
      status update, bookmark, save, fetch-content), OPML export
- [x] Query-parameter builder for the entry filters supported by the
      server: `status`, `order`, `direction`, `limit`, `offset`,
      `feed_id`, `category_id`, `starred`, `search`, `before`,
      `after`, `before_entry_id`, `after_entry_id` (percent-encoding)
- [x] Batch entry status update (`PUT /v1/entries`)
- [x] Pagination: covered by `limit`/`offset` params; generator
      helper deferred to M6 where the entry list consumes it
- [x] Unit tests against recorded live-server fixtures (injectable
      request function)
- [x] Integration tests against the live instance (gated by
      `MINIREAD_TEST_URL`/`MINIREAD_TEST_TOKEN`; mutate one entry's
      status/star and restore both)

**Checkpoint 2 (done, 2026-12-19):** unit suite
`python3 -m pytest -q` is green (133 passed, 3 integration tests
skipped without env).  Against the live instance
(`MINIREAD_TEST_URL=http://eber/miniflux`, token in
`MINIREAD_TEST_TOKEN`), `python3 -m pytest tests/test_integration.py -v`
passes its 3 live tests: a headless client lists feeds ("Ars Technica",
"Atlas Obscura - Latest Places", "Hackaday", "Tildes Atom feed"),
fetches unread entries, marks the newest unread entry read and toggles
its star, verifies both via follow-up `GET /v1/entries/{id}`, then
restores the original unread/unstarred state (verified by a final GET;
feed counters unchanged).  A wrong token raises `ApiError` (subclass of
`HttpError`) with status 401 and `access unauthorized`, read-only.

## M3 — Cache

- [x] `cache.py`: schema v1 — feeds, categories, entries (metadata +
      content), `schema_version` table; disposable by design (WAL mode)
- [x] Write-through of API reads (bulk upserts in transactions);
      invalidation via `cache_clear` / `rebuild_cache`
- [x] Optimistic local updates for read/star with pending-write queue
      (`cache_pending_*`; retry-on-reconnect wiring lands with the
      app shell in M5)
- [x] `--rebuild-cache` implementation
- [x] Unread counters computed from the cache
      (`cache_unread_counts`; the `GET /v1/feeds/counters` refresh
      lands with M5's feed list)
- [x] Unit tests: CRUD, filters, upserts, counters, pending queue,
      rebuild idempotence

**Checkpoint 3 (done, 2026-12-19):** `python3 -m pytest -q` passes the
unit suite (`149 passed, 4 skipped`; the 4 live tests are gated by
`MINIREAD_TEST_URL`/`MINIREAD_TEST_TOKEN`).  `tests/test_cache.py`
round-trips categories, feeds, entries, content, flags and pending
writes through `/tmp` SQLite databases (WAL mode, schema v1), covering
CRUD, filters/search/pagination, upserts, counters, optimistic updates,
pending-queue lifecycle, clear, outdated/corrupt schema recreation and
rebuild idempotence.  `--rebuild-cache` is verified by `tests/test_cli.py`
against an in-process HTTP fixture server (and a one-line error exit 2
for a missing token or unreachable server) and against the live
instance: `PYTHONPATH=src python3 -m miniread --rebuild-cache -u
http://eber/miniflux -t <token>` rebuilt 3 categories, 4 feeds and 580
entries (575 unread), and all 4 live integration tests pass, including
`test_live_rebuild_cache_matches_server` (cache counters match
`GET /v1/feeds/counters`; second rebuild is idempotent).  The
offline-browsing scenario (unreachable server, browse from cache, queue
writes, flush on reconnect) is exercised once the app shell exists
(M5).

## M4 — Terminal foundation (curses)

- [ ] `tui/term.py`: curses initialisation and teardown using
      `curses.wrapper` or an explicit `initscr`/`endwin` context
      manager; restore the terminal on every exit path, including
      errors; configure `curs_set(0)`, `keypad(True)`, colour pairs
      via `curses.start_color`/`init_pair`, and respect `NO_COLOR`
- [ ] Window size and resize handling via curses
      (`getmaxyx`, `KEY_RESIZE`), with sane fallbacks for tiny
      terminals
- [ ] `tui/input.py`: key handling via curses `get_wch`/`getch`;
      normalise curses `KEY_*` constants to internal names
      (`UP`, `DOWN`, `PGUP`, `PGDN`, `HOME`, `END`, `BACKSPACE`,
      `F1`–`F12`), handle UTF-8 printable input, Ctrl keys and `ESC`;
      no hand-written escape-sequence parser or select timeout
- [ ] `tui/draw.py`: build list, status-line and overlay widgets on
      curses windows (`newwin`, `addnstr`, `noutrefresh`/`doupdate`)
      with width clipping, padding and scrolling; no custom
      double-buffer or ANSI escape output
- [ ] Test harness: widget/draw tests run against a mock or curses
      test double; `examples/demo_tui.py` exercises the live curses
      terminal path

**Checkpoint 4:** TUI unit tests pass; the demo program run under a
pty (`script -qec`) draws a scrolling list under a reversed header
with a status line, decodes `j`/`k`/`q` (cursor position shown on the
status line), and restores the terminal on exit.  Resize handling
(`KEY_RESIZE`) is in place; its integration into the app loop is
exercised in M5.

## M5 — Application shell + feed list

- [ ] `app.py`: screen stack state machine (feedlist → entrylist →
      article → help overlays), shared state (config, api, cache),
      global keymap dispatch, `Q`/`q` semantics; all curses calls
      stay on the main thread
- [ ] `ui/feedlist.py`: category/feed rendering per MANUAL §2.1
      (unread counts, error badges, age of last check)
- [ ] Movement, `ENTER` → entry list, `n` next feed with unread
- [ ] Refresh single/all with spinner/progress on the status line,
      run in a background thread (`threading`), UI stays responsive
- [ ] Catch-up (`c`, `C`) with confirmation
- [ ] Help screen overlay (`?`) generated from the live keymap
- [ ] Command prompt (`:`) with history + command table (`:quit`,
      `:refresh`, `:catchup`, `:help`, `:source`)

**Checkpoint 5:** end-to-end against the live server under a pty: the
feed list shows real categories and feeds with unread counts matching
`GET /v1/feeds/counters` (MyFirstCategory 27 = Ars Technica 20 +
Hackaday 7, MySecondCategory 18, All 52), `R` refreshes all feeds in
a background thread with an animated spinner while the UI stays
responsive, `ENTER` opens the entry list of the feed under the cursor
(correct entry titles and `N` flags), `?` shows the keymap-generated
help overlay, `:` accepts commands (e.g. `:quit`), and `Q` exits
cleanly with the terminal restored (exit 0).  Watchouts: the
entry-list endpoints return a `{"total": …, "entries": […]}` envelope
that must be unwrapped; feeds carry their category as a nested
object, not a `category_id` field; the feed-list header must not
double-count unread entries.

## M6 — Entry list

- [ ] `ui/entrylist.py`: line rendering per MANUAL §2.2 (flags,
      feed, date, title; truncation to width, UTF-8-aware)
- [ ] Views: unread only / all / starred only (`TAB`, `s`), search
      view (`/`, server-side `search` param)
- [ ] Sorting: order + direction cycling (`o`, `S`), both via API
      params and locally within a page
- [ ] Pagination with `limit`/`offset` (page size from config), plus
      "load more" on scroll past the end
- [ ] Marks: `m`/`r` toggle, `d` read-and-down, `b`/`*` star,
      `n`/`p` next/prev unread, `N`/`P` next/prev feed
- [ ] `G` fetch full content (server scraper) for the cursor entry
- [ ] `v` open in browser (`subprocess.Popen`, don't block UI)

**Checkpoint 6:** end-to-end against the live server under a pty: the
entry list opens for a feed and browses all three view types (`TAB`
unread↔all, `s` starred, plus the `/` search view driven by the
server-side `search` param); `m` (mark read) and `b` (star) flip on
the newest entry of the Tildes feed and are verified server-side via
the API (`read`, `starred: true`) with an empty pending-write queue;
after a full restart the unread view drops to 51/52 and the all view
shows the entry with the `*` flag — cache and server agree.
Exercise under the pty: `d` (read-and-down, session `d` flag), `G`
(server scraper; report "no content returned" when the server cannot
scrape an entry, return scraped content otherwise), `v` (browser
spawned without blocking, `true %u` test browser) and `N` (entry list
replaced with the next feed with unread).  Exercise the offline path:
with an unreachable server the list falls back to the cache
("(cached)" in the header) and flag toggles are queued as pending
writes.  Design decisions:

- The entry list is server-driven (views/sort/pagination are API
  parameters) with pages written through to the cache; the cache
  serves as the offline fallback, including a local LIKE-search on
  title/url for the search view.
- MANUAL §2.2 uses `o` to cycle the sort order and `ENTER` to open
  (M7).
- The sort cycle includes a local-only "unread" order (unread
  entries first); the server cannot order by unread-ness, so its
  pages are fetched by published_at and sorted locally.
- Browser commands run through `/bin/sh` with `%u` substitution and
  POSIX shell quoting, launched via `subprocess.Popen` in a new
  session (`start_new_session=True`) so the browser is detached from
  the UI process.
- **Cache schema policy (decision for future work):** the cache is
  not deployed anywhere yet and is disposable by design.  There will
  be no database schema migrations — on any incompatible schema
  change, recreate the cache from scratch (`--rebuild-cache`,
  bumping `SCHEMA_VERSION` so old files are rebuilt without loss of
  information) instead of writing migration code.

## M7 — Article view

- [ ] `render.py`: HTML → text renderer built on standard-library
      `html.parser.HTMLParser` (paragraphs, br, lists, nested
      blockquotes, tables → linearised text, `<pre>` preserved, links
      → `[n]` markers + numbered footer, images → `[image: alt]`,
      entity decoding via `html.unescape`, whitespace collapsing)
- [ ] External renderer override (`[rendering] html_renderer` config)
      via `subprocess` (HTML goes to the command's stdin; non-zero
      exit falls back to the built-in renderer)
- [ ] `ui/article.py`: pager with header, line and page scrolling,
      wrap at configured width, `SPACE`-at-end → next unread (config)
- [ ] Link navigation: digit keys jump to link, `v` opens current link
      or entry URL in browser
- [ ] Flag actions in pager (`m`, `b`) and `r` re-fetch content
- [ ] Long-content strategy: content already in cache renders
      instantly; re-render from cached HTML on resize (no refetch)

**Checkpoint 7:** read a real article from the live server end to end
under a pty: `n`/`ENTER` opens the Tildes feed's newest unread entry
in the pager (marked read — the entry list, the cache and the server
agree), `SPACE` pages and — with short articles — advances to the
next unread entry at the end (three entries read in a row), `1`
selects link 1 (status line shows the URL, scroll jumps to the
marker), `b` stars the entry (server-side `starred: true`, status
`read` verified via the API), `Q` quits cleanly (exit 0); after a
restart the starred view shows the entry with the `*` flag (1/1).
Also exercise live: `v` opens the selected link in the browser
without blocking, `r` re-fetches full content via the server scraper
and re-renders, `G`/`g` jump to bottom/top, `q` returns to the entry
list even while a background fetch is still running.  Design
decisions:

- MANUAL §2.3 uses `b` to toggle the star (the flag actions are
  uniform across the entry list and the pager) and `PGUP`/`C-b` for
  page up.
- The pager keeps no content of its own: it renders the cached HTML
  of the parent entry list's cursor entry, and its flag actions
  (`m`, `b`) go through the entry list's toggle functions so the
  list view, the cache and the pending-write queue stay in sync.
- Opening an article (from the list or by advancing) marks it read,
  as MANUAL §2.2 specifies for `ENTER`.
- Link markers are positioned by scanning the rendered lines for
  `[n]`; the link footer always sits after the body, so the first
  occurrence is the in-text marker.
- The built-in renderer uses `html.parser.HTMLParser` with tolerant
  error handling: malformed tags degrade to text, void elements need
  no close, and `<script>`/`<style>` contents are dropped.

## M8 — Feed management

- [ ] Add feed: prompt for URL → `POST /v1/discover` → offer choices →
      `POST /v1/feeds` (category optional; an `app_choose` list picker
      when discovery returns several subscriptions, a category prompt
      that finds, creates or defers to the server default)
- [ ] Edit feed: title/category change (`PUT /v1/feeds/{id}`; `e` on a
      category row renames the category instead)
- [ ] Delete feed with confirmation (`DELETE /v1/feeds/{id}`); `D` on
      a category deletes it — but only when it has no feeds, because
      Miniflux 2.3.1 cascade-deletes the feeds of a deleted category
- [ ] Category management: create (`A`)/rename (`e`)/delete (`D`,
      empty only) via `/v1/categories`, `1`–`9` jumps in feed list
- [ ] OPML export (`GET /v1/export` → file prompt; `x`; raw-text
      HTTP request, the endpoint answers XML not JSON)

**Checkpoint 8:** add a feed on the live server via miniread, rename
it, delete it — all under a pty and verified server-side through the
API after each step.  `a` with https://www.timescale.com/blog/rss/
discovers one subscription (the server redirects to tigerdata.com),
creates a feed in the default category ("feed added" on the status
line; `GET /v1/feeds` confirms), `e` renames it (server-side title
verified; the title prompt comes pre-filled and is edited in place),
`D` + `y` deletes it (server-side verified; the feed list repaints
without it).  Category round-trip: `A` creates "M8 Test Category",
`2` jumps to it (second category in title order), `e` renames it
(server-side verified), `D` + `y` deletes it (server-side verified).
`x` exports the OPML to `~/miniread.opml` (valid OPML 2.0, one
outline per feed).  Finally `D` on a non-empty "All" category is
refused with "still has 1 feed(s) — move or delete them first" and
all feeds stay intact.  Design decisions:

- **Miniflux cascade hazard:** 2.3.1's `DELETE /v1/categories/{id}`
  deletes every feed of the category (`feeds.category_id` is
  `ON DELETE CASCADE` in the server schema) without complaint.  The
  client therefore refuses to delete a category that still has
  feeds; move them with `e` first.
- Feed mutations run as background jobs (discovery, create, update,
  delete, export) so the UI stays responsive; category renames too.
  The cache is brought back in sync in the completion callbacks
  (fetch-and-store-meta after create/rename, cache-forget-* after
  delete).
- The OPML endpoint answers with XML, so `http.py` needs a raw-text
  request path (`get_text` through the same injectable request seam,
  keeping it testable).
- `app_read_line` gains an optional pre-filled initial buffer (for
  the edit prompts) and `app_choose` (blocking j/k list picker) is
  added for the discovery choices.

## M9 — Polish, scripting, docs

- [ ] Keybinding redefinition in config + macro support
      (e.g. `[keybindings] entrylist.open = o, RET` and
      `[macros] gN = ENTER, m`)
- [ ] `:source FILE` Python hook and scripted session commands
- [ ] Theming: curses colour pairs for flags, errors, headers;
      light/dark defaults; respect `NO_COLOR`
- [ ] Performance pass: startup < 200 ms warm, entry list repaints
      < 30 ms for 1000 entries
- [ ] Crash safety: every fatal path restores the terminal (curses
      teardown) and prints the error
- [ ] MANUAL.md and README.md updated to match the implementation;
      man page `miniread.1` generated from MANUAL
- [ ] Full test suite green (`pytest`); integration tests re-run
      against live server

**Checkpoint 9 (release 0.1):** a new user can install the deps,
configure one token, read feeds, star, search and catch up —
following only MANUAL.md.

## M10 — Post-0.1 candidates (open, unordered)

- [ ] Offline queue viewer (inspect pending writes)
- [ ] Enclosure handling (podcasts: list, `v` opens player)
- [ ] Entry tags support (API `tags` param)
- [ ] Multiple server profiles
- [ ] Local filtering rules (client-side kill/keep like slrn scores)
- [ ] Integration tests in CI with a disposable Miniflux container

---

## Status summary

| Milestone | Status  | Checkpoint |
|-----------|---------|------------|
| M0 scaffolding        | done        | done        |
| M1 configuration      | done        | done        |
| M2 HTTP + API         | done        | done        |
| M3 cache              | done        | done        |
| M4 terminal foundation| open        | — |
| M5 shell + feed list  | open        | — |
| M6 entry list         | open        | — |
| M7 article view       | open        | — |
| M8 feed management    | open        | — |
| M9 polish + release   | open        | — |
| M10 post-0.1          | open        | — |

Ordering rationale: M1–M3 give a testable, headless data plane;
M4–M7 are the vertical slice that makes it a reader; M8–M9 round it
out to a release.  M2 and M4 are independent and can be developed in
parallel once M0 lands.

## Findings / open issues

- **M3 cache (2026-12-19):**
  - `--rebuild-cache` now performs a real rebuild and requires an API
    token and reachable server: without a token it prints
    `miniread: no API token configured; …` and exits 2; network/API/cache
    failures print a single `miniread: …` line on stderr and exit 2 (no
    traceback).  The M1 placeholder test expecting exit 0 with no config
    was replaced accordingly.
  - Cache read helpers return dictionaries in Miniflux API shape
    (categories, feeds with nested `category`, entries with nested
    `feed`), so UI code can share live/cached rendering.  Entries store
    metadata + HTML content; `update_entry_content` replaces scraped
    content without queueing pending writes.
  - Optimistic flag updates (`update_entry_flags`,
    `set_entry_read`, `set_entry_starred`, `set_entries_status`) update
    the cached entry immediately and enqueue/coalesce pending writes.
    `store_entries` re-applies unsynced pending writes so a server
    refresh cannot clobber local optimistic state before it is flushed.
  - Pending-write retry/flush remains open for M5 (as planned).  Status
    writes can be replayed idempotently with `PUT /v1/entries`; starred
    writes are desired-state values (`"1"`/`"0"`) but Miniflux exposes
    only the toggle endpoint `PUT /v1/entries/{id}/bookmark`, so the M5
    flush must GET the entry and toggle only when the current star flag
    differs from `PendingWrite.desired_starred`.
  - `pending_mark_synced` records `synced_at` and keeps the row (excluded
    from default `pending_list`/`pending_count`); M5 should either remove
    synced rows after a successful flush or prune them to keep the queue
    bounded.  `pending_mark_error` records attempts/last_error for retry
    diagnostics.
  - `cache_unread_counts` / `Cache.unread_counts()` computes totals per
    feed and category from cached entries (using the feed's category as a
    fallback); cached `feed_count`/`total_unread` fields from
    `?counts=true` are preserved but not used for computed counters.
  - Live instance on 2026-12-19 held 3 categories, 4 feeds and 580 entries
    (575 unread); rebuild fetched all entries in one page (`limit=1000`).
    `SCHEMA_VERSION = 1`; version mismatches and corrupt cache files are
    dropped and recreated automatically (no migrations).
