# miniread — Implementation plan (milestones)

*Draft, 2026-12-07.  All milestones are open: implementation has not
started yet.*

Each milestone ends in a **checkpoint**: a demonstrable, verifiable
state.  Checklist items use `[x]` = done and `[ ]` = open.  A
milestone is "done" only when all its items are `[x]` and its
checkpoint has been demonstrated.  Status summary lives at the bottom.

Verification environment: Debian 12, Python 3.11, pytest; runtime
dependencies limited to the Python standard library (json, sqlite3,
ssl, termios, select).  TUI layer must be self-written (stdlib
`termios`/`tty` and ANSI escapes, no curses dependency).
Live test server: `http://eber/miniflux` with token auth
(`X-Auth-Token` header; API base `<server-url>/v1`).

---

## M0 — Project scaffolding

- [ ] Verify Python 3.11+ and test tooling installed (stdlib json,
      ssl, sqlite3, termios, select; pytest)
- [ ] Confirm terminal approach: hand-written terminal layer on
      stdlib `termios`/`tty` + ANSI escapes (no curses dependency)
- [ ] Confirm live test instance reachable and API base path
      (`http://eber/miniflux/v1`, token auth)
- [ ] Draft README.md, MANUAL.md, MILESTONES.md
- [ ] License decision: **none**.  The code is 100% AI-generated and
      does not attract copyright; all license headers removed and no
      `COPYING` file — see README "License".
- [ ] Directory layout under `src/miniread/` as in README architecture
      tree
- [ ] `pyproject.toml` with console-script entry point + bare
      Makefile (check, clean, install targets); run from source with
      `python -m miniread`
- [ ] CI-style smoke script: `make check` runs the pytest suite
      (runner propagates failures to the exit code)

**Checkpoint 0:** `make check` runs and passes on an (empty) test
suite; `python -m miniread --help` works.

## M1 — Configuration

- [ ] `config.py`: locate and read `~/.config/miniread/config.py`
      (`$MINIREAD_CONFIG` override); Python config module with
      documented option names
- [ ] Validation with useful error messages (unknown keys, bad types)
- [ ] `api_token_from_file` support (expand `~`, check file mode 0600,
      warn otherwise)
- [ ] Defaults for all documented options (see MANUAL §5)
- [ ] Command-line parsing (`-u`, `-t`, `-c`, `--rebuild-cache`,
      `-v`, `-h`), supporting `-u URL`, `-uURL`, `--url URL`,
      `--url=URL` and short clusters
- [ ] Unit tests: parsing, defaults, error cases

**Checkpoint 1:** `miniread --dump-url` prints the resolved URL from a
config file; a broken config (bad type, syntax error, unknown option)
produces a one-line `miniread: …` diagnostic with exit code 2, not a
traceback.

## M2 — HTTP + API layer

- [ ] `http.py`: request helper over the standard-library HTTP client
      (`urllib.request`/`http.client`, `ssl` for HTTPS) — base URL
      join (sub-path deployments like `/miniflux`), `X-Auth-Token`
      header, JSON body encode/decode via `json`, timeouts, error
      typing (`HttpError`/`ApiError`/`NetworkError`/`TimeoutError`).
      JSON object keys are handled consistently in one place
- [ ] `api.py`: typed wrappers with a `Client` object (base URL,
      token, timeout) for: me, categories (CRUD + feeds + entries),
      feeds (CRUD, counters, refresh), entries (list + single, batch
      status update, bookmark, save, fetch-content), OPML export
- [ ] Query-parameter builder for the entry filters supported by the
      server: `status`, `order`, `direction`, `limit`, `offset`,
      `feed_id`, `category_id`, `starred`, `search`, `before`,
      `after`, `before_entry_id`, `after_entry_id` (percent-encoding)
- [ ] Batch entry status update (`PUT /v1/entries`)
- [ ] Pagination: covered by `limit`/`offset` params; generator
      helper deferred to M6 where the entry list consumes it
- [ ] Unit tests against recorded live-server fixtures (injectable
      request function)
- [ ] Integration tests against the live instance (gated by
      `MINIREAD_TEST_URL`/`MINIREAD_TEST_TOKEN`; mutate one entry's
      status/star and restore both)

**Checkpoint 2:** headless program against the live server lists feeds
("Ars Technica" et al.), fetches a page of entries, flips one entry's
status to read and stars it, verifies both server-side with follow-up
GETs, and restores the original state.  A wrong token raises
`HttpError` 401.

## M3 — Cache

- [ ] `cache.py`: schema v1 — feeds, categories, entries (metadata +
      content), `schema_version` table; disposable by design (WAL mode)
- [ ] Write-through of API reads (bulk upserts in transactions);
      invalidation via `cache_clear` / `rebuild_cache`
- [ ] Optimistic local updates for read/star with pending-write queue
      (`cache_pending_*`; retry-on-reconnect wiring lands with the
      app shell in M5)
- [ ] `--rebuild-cache` implementation
- [ ] Unread counters computed from the cache
      (`cache_unread_counts`; the `GET /v1/feeds/counters` refresh
      lands with M5's feed list)
- [ ] Unit tests: CRUD, filters, upserts, counters, pending queue,
      rebuild idempotence

**Checkpoint 3:** cache round-trips feeds, entries, flags and pending
writes through `/tmp` SQLite databases in tests.  The offline-browsing
scenario (unreachable server, browse from cache, queue writes, flush
on reconnect) is exercised once the app shell exists (M5).

## M4 — Terminal foundation

- [ ] `tui/term.py`: raw mode via stdlib `termios`/`tty` with saved
      state and restore (no `stty` dependency), SIGWINCH handling,
      sane teardown (`terminal_restore_on_error`, context manager)
- [ ] Window size via `os.get_terminal_size`/`ioctl(TIOCGWINSZ)` with
      `$LINES`/`$COLUMNS` and 24x80 fallbacks
- [ ] ANSI escape output (alt screen, cursor, clear, SGR styling);
      colour is plain 8-colour ANSI (terminfo-lite is not needed for
      the used capability set; revisit only if a terminal proves
      incompatible)
- [ ] `tui/input.py`: key decoder — printable UTF-8, CSI/SS3
      sequences (arrows, PgUp/PgDn, Home/End, Insert/Delete, F1-F12,
      backtab), Ctrl keys, ESC-vs-sequence disambiguation with a
      50 ms select timeout, graceful degradation for unknown
      sequences; `read_key` consumes exactly one keypress so buffered
      input decodes one key at a time
- [ ] `tui/draw.py`: double-buffered frame output (diff against the
      previous frame, only changed lines rewritten), SGR-aware
      clipping, padded lines, status line, scrolling list widget
- [ ] Test harness: draw layer verified against an in-memory output
      buffer with exact escape-sequence assertions; `examples/demo_tui.py`
      exercises the live terminal path

**Checkpoint 4:** TUI unit tests pass; the demo program run under a
pty (`script -qec`) draws a scrolling list under a reversed header
with a status line, decodes `j`/`k`/`q` (cursor position shown on the
status line), repaints only changed lines, and restores the terminal
on exit.  Resize handling (SIGWINCH flag) is in place; its integration
into the app loop is exercised in M5.

## M5 — Application shell + feed list

- [ ] `app.py`: screen stack state machine (feedlist → entrylist →
      article → help overlays), shared state (config, api, cache),
      global keymap dispatch, `Q`/`q` semantics
- [ ] `ui/feedlist.py`: category/feed rendering per MANUAL §2.1
      (unread counts, error badges, age of last check)
- [ ] Movement, `ENTER` → entry list, `n` next feed with unread
- [ ] Refresh single/all with spinner/progress on the status line,
      run in a background thread, UI stays responsive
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
- [ ] `v` open in browser (spawn, don't block UI)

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
- MANUAL §2.2 listed `o` both for "open article" and "cycle sort";
  use `o` to cycle the sort order and `ENTER` to open (M7).  MANUAL
  will be corrected in M9.
- The sort cycle includes a local-only "unread" order (unread
  entries first); the server cannot order by unread-ness, so its
  pages are fetched by published_at and sorted locally.
- Browser commands run through `/bin/sh` with `%u` substitution and
  POSIX shell quoting, double-forked/started in a new session so the
  browser is reparented to init (SIGCHLD reaper installed as a
  backstop).
- **Cache schema policy (decision for future work):** the cache is
  not deployed anywhere yet and is disposable by design.  There will
  be no database schema migrations — on any incompatible schema
  change, recreate the cache from scratch (`--rebuild-cache`,
  bumping `SCHEMA_VERSION` so old files are rebuilt without loss of
  information) instead of writing migration code.

## M7 — Article view

- [ ] `render.py`: HTML → text renderer (paragraphs, br, lists,
      nested blockquotes, tables → linearised text, `<pre>` preserved,
      links → `[n]` markers + numbered footer, images → `[image: alt]`,
      entity decoding, aggressive whitespace collapsing)
- [ ] External renderer override (`html_renderer` config) via pipe
      (HTML goes to the command's stdin via a temp file; non-zero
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

- MANUAL §2.3 listed `b` both for "page up" and "toggle starred";
  use `b` to toggle the star (the flag actions are uniform across the
  entry list and the pager) and `PGUP`/`C-b` for page up.  MANUAL
  corrected with this milestone.
- The pager keeps no content of its own: it renders the cached HTML
  of the parent entry list's cursor entry, and its flag actions
  (`m`, `b`) go through the entry list's toggle functions so the
  list view, the cache and the pending-write queue stay in sync.
- Opening an article (from the list or by advancing) marks it read,
  as MANUAL §2.2 specifies for `ENTER`.
- Link markers are positioned by scanning the rendered lines for
  `[n]`; the link footer always sits after the body, so the first
  occurrence is the in-text marker.
- The built-in renderer uses a hand-rolled tolerant tokenizer (no
  HTML parsing dependency): malformed tags degrade to text, void
  elements need no close, and `<script>`/`<style>` contents are
  dropped.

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
      (e.g. `keybindings = {("entrylist", "open"): ("o", "RET")}`;
      simple macro sequences `macros = {"gN": ("ENTER", "m")}`)
- [ ] `:source FILE` Python hook and scripted session commands
- [ ] Theming: colour pairs for flags, errors, headers; light/dark
      defaults; respect `NO_COLOR`
- [ ] Performance pass: startup < 200 ms warm, entry list repaints
      < 30 ms for 1000 entries
- [ ] Crash safety: every fatal path restores the terminal and prints
      the error
- [ ] MANUAL.md and README.md updated to match the implementation;
      man page `miniread.1` generated from MANUAL
- [ ] Full test suite green; integration tests re-run against live server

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
| M0 scaffolding        | open        | — |
| M1 configuration      | open        | — |
| M2 HTTP + API         | open        | — |
| M3 cache              | open        | — |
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
