# miniread — Implementation plan (milestones)

*Draft, 2026-12-07; M0 complete 2026-12-19, M1 complete
2026-12-19, M2 complete 2026-12-19, M3 complete 2026-12-19, M4
complete 2026-12-19, M5 complete 2026-12-19, M6 complete
2026-12-20, M7 complete 2026-12-20, M8 complete 2026-12-20.  M9–M10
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

- [x] `tui/term.py`: curses initialisation and teardown using
      `curses.wrapper` or an explicit `initscr`/`endwin` context
      manager; restore the terminal on every exit path, including
      errors; configure `curs_set(0)`, `keypad(True)`, colour pairs
      via `curses.start_color`/`init_pair`, and respect `NO_COLOR`
- [x] Window size and resize handling via curses
      (`getmaxyx`, `KEY_RESIZE`), with sane fallbacks for tiny
      terminals
- [x] `tui/input.py`: key handling via curses `get_wch`/`getch`;
      normalise curses `KEY_*` constants to internal names
      (`UP`, `DOWN`, `PGUP`, `PGDN`, `HOME`, `END`, `BACKSPACE`,
      `F1`–`F12`), handle UTF-8 printable input, Ctrl keys and `ESC`;
      no hand-written escape-sequence parser or select timeout
- [x] `tui/draw.py`: build list, status-line and overlay widgets on
      curses windows (`newwin`, `addnstr`, `noutrefresh`/`doupdate`)
      with width clipping, padding and scrolling; no custom
      double-buffer or ANSI escape output
- [x] Test harness: widget/draw tests run against a mock or curses
      test double; `examples/demo_tui.py` exercises the live curses
      terminal path

**Checkpoint 4 (done, 2026-12-19):** `python3 -m pytest -q` passes the
unit suite (`219 passed, 4 skipped`; the 4 live integration tests are
still gated by `MINIREAD_TEST_URL`/`MINIREAD_TEST_TOKEN`).  The new
`tests/test_tui_term.py`, `tests/test_tui_input.py`,
`tests/test_tui_draw.py` and `tests/test_demo_tui.py` exercise the
curses layer with fake modules and windows: `Terminal` setup/teardown
on normal, body-exception and failed-setup paths, unsupported
`curs_set(0)` ignored, colour pairs/`NO_COLOR`, `window_size` and
`KEY_RESIZE` fallbacks (including 1x1 and 0x0 screens), key
normalisation (special keys, F1–F12, printable UTF-8, Ctrl keys,
ESC/TAB/ENTER/BACKSPACE, `get_wch` plus `getch` fallback), display-width
clipping/padding, scrolling lists, reversed header and status line,
frame layout degradation on tiny terminals, and centered overlay
window creation.  The live demo verifies the curses path under a pty:

```
printf 'jjkkq' | TERM=xterm-256color script -qec \
  "PYTHONPATH=src python3 examples/demo_tui.py" /tmp/opencode/demo.out
```

exits 0.  The captured transcript contains the alternate-screen entry
(`\x1b[?1049h`), reversed header (`miniread M4 curses demo — j/k move,
q quit`), rows `Entry 01`…`Entry 22` and the status line `Cursor 1/60
(j/k move, q quit)`; the `j`/`k` keypresses update the status cursor
(`Cursor 2/60` full repaint, then incremental cell updates `3`, `2`,
`1` on subsequent moves), and `q` exits cleanly with the cursor
restored (`\x1b[?25h`) and the alternate screen left
(`\x1b[?1049l`).  A delayed-input run
(`(sleep 0.2; printf j; sleep 0.15; printf j; sleep 0.15; printf k;
sleep 0.15; printf q; sleep 0.1) | TERM=xterm-256color script -qec …`)
also exits 0 with the same terminal restore.  Resize handling
(`Terminal.handle_resize`/`resize`, `Frame.resize`) is unit-tested;
wiring `KEY_RESIZE` into the app loop is exercised in M5.

## M5 — Application shell + feed list

- [x] `app.py`: screen stack state machine (feedlist → entrylist →
      article → help overlays), shared state (config, api, cache),
      global keymap dispatch, `Q`/`q` semantics; all curses calls
      stay on the main thread
- [x] `ui/feedlist.py`: category/feed rendering per MANUAL §2.1
      (unread counts, error badges, age of last check)
- [x] Movement, `ENTER` → entry list, `n` next feed with unread
- [x] Refresh single/all with spinner/progress on the status line,
      run in a background thread (`threading`), UI stays responsive
- [x] Catch-up (`c`, `C`) with confirmation
- [x] Help screen overlay (`?`) generated from the live keymap
- [x] Command prompt (`:`) with history + command table (`:quit`,
      `:refresh`, `:catchup`, `:help`, `:source`)

**Checkpoint 5 (done, 2026-12-19):** `python3 -m pytest -q` passes
(`277 passed, 4 skipped`; the live integration tests remain gated by
`MINIREAD_TEST_URL`/`MINIREAD_TEST_TOKEN`).  End-to-end against the live
server under a pty with a temporary `XDG_CACHE_HOME` (the existing
`~/.cache/miniread/cache.db` was not touched).  The live state at the
start of the run was 3 categories, 4 feeds, 575 unread:
`GET /v1/feeds/counters` reported Tildes Atom feed 284 (All 284),
Ars Technica 118 + Hackaday 99 (MyFirstCategory 217), Atlas Obscura 74
(MySecondCategory 74).  The feed list showed all categories/feeds with
those counts, error/age badges and a header total of 575 unread without
double counting; `?` showed the keymap-generated help overlay, `q`
returned to the feed list, `j` selected Tildes Atom feed, `ENTER`
opened its entry list (`N` flags and real titles, e.g. `Does anybody
know about protocols?`; server page `total=284`, 100 entries loaded,
envelope unwrapped), and `q` returned.  `c` displayed `Catch up feed
'Tildes Atom feed' (284 unread)? [y/N]` and `n` cancelled (no read
mutation).  `R` displayed the `| Refreshing all feeds…` spinner while
running in a background thread; `?` opened help while the refresh HTTP
request was still blocked, demonstrating the UI stayed responsive, and
completion showed `Refresh triggered for all feeds — 4 feeds, 575
unread`.  `:help` was accepted through the command prompt and `Q`
exited 0 with the terminal restored (`\x1b[?1049l`, `\x1b[?25h`, no
traceback).  A second live pty run verified `:source FILE` (status
`live source hook ok`) and `:quit` exiting 0 with the terminal
restored.  The only live mutation exercised was the checkpoint's
`PUT /v1/feeds/refresh` (`R`); the asynchronous server refresh fetched
one new Hackaday entry afterwards, so a follow-up read of
`GET /v1/feeds/counters` showed Hackaday 100 and total 576 (no entries
were marked read or starred).  Local pty tests in `tests/test_app_pty.py`
also run the full flow against an in-process HTTP fixture server,
including a deliberately blocked refresh request and a temporary cache.
Watchouts confirmed: the entry-list endpoints return a
`{"total": …, "entries": […]}` envelope that must be unwrapped; feeds
carry their category as a nested object, not a `category_id` field;
the feed-list header must not double-count unread entries.

## M6 — Entry list

- [x] `ui/entrylist.py`: line rendering per MANUAL §2.2 (flags,
      feed, date, title; truncation to width, UTF-8-aware)
- [x] Views: unread only / all / starred only (`TAB`, `s`), search
      view (`/`, server-side `search` param)
- [x] Sorting: order + direction cycling (`o`, `S`), both via API
      params and locally within a page
- [x] Pagination with `limit`/`offset` (page size from config), plus
      "load more" on scroll past the end
- [x] Marks: `m`/`r` toggle, `d` read-and-down, `b`/`*` star,
      `n`/`p` next/prev unread, `N`/`P` next/prev feed
- [x] `G` fetch full content (server scraper) for the cursor entry
- [x] `v` open in browser (`subprocess.Popen`, don't block UI)

**Checkpoint 6 (done 2026-12-20):** end-to-end against the live server
under a pty: the entry list opened for the Tildes feed and browsed all
three view types (`TAB` unread↔all loaded 100-entry pages from totals
300/305, `s` starred loaded 1, `TAB` returned to unread, plus the `/`
search view for "Hydroelectric dams" finding entry 410594); `m` (mark
read) and `b` (star) flipped that entry and were verified server-side
via the API (`status=read`, `starred=true`), in the temp cache
(`status='read'`, `starred=1`) and with an empty unsynced pending
queue; `v` with `:browser true %u` reported the opening status without
blocking; `G` fetched full content; `N` changed to another feed;
`q` + `Q` exited 0 cleanly.  The target entry was restored to
unread/unstarred on the server afterwards.  `d` (read-and-down,
session `d` flag), pagination/load-more, offline cache fallback and
pending-write queue/reconnect flush are covered by the local pty
fixture and unit tests (`tests/test_app_pty.py`,
`tests/test_entrylist.py`).  Design decisions:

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

- [x] `render.py`: HTML → text renderer built on standard-library
      `html.parser.HTMLParser` (paragraphs, br, lists, nested
      blockquotes, tables → linearised text, `<pre>` preserved, links
      → `[n]` markers + numbered footer, images → `[image: alt]`,
      entity decoding via `html.unescape`, whitespace collapsing)
- [x] External renderer override (`[rendering] html_renderer` config)
      via `subprocess` (HTML goes to the command's stdin; non-zero
      exit falls back to the built-in renderer)
- [x] `ui/article.py`: pager with header, line and page scrolling,
      wrap at configured width, `SPACE`-at-end → next unread (config)
- [x] Link navigation: digit keys jump to link, `v` opens current link
      or entry URL in browser
- [x] Flag actions in pager (`m`, `b`) and `r` re-fetch content
- [x] Long-content strategy: content already in cache renders
      instantly; re-render from cached HTML on resize (no refetch)

**Checkpoint 7 (done 2026-12-20):** read a real article from the live server end to end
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

- [x] Add feed: prompt for URL → `POST /v1/discover` → offer choices →
      `POST /v1/feeds` (category optional; an `app_choose` list picker
      when discovery returns several subscriptions, a category prompt
      that finds, creates or defers to the server default)
- [x] Edit feed: title/category change (`PUT /v1/feeds/{id}`; `e` on a
      category row renames the category instead)
- [x] Delete feed with confirmation (`DELETE /v1/feeds/{id}`); `D` on
      a category deletes it — but only when it has no feeds, because
      Miniflux 2.3.1 cascade-deletes the feeds of a deleted category
- [x] Category management: create (`A`)/rename (`e`)/delete (`D`,
      empty only) via `/v1/categories`, `1`–`9` jumps in feed list
- [x] OPML export (`GET /v1/export` → file prompt; `x`; raw-text
      HTTP request, the endpoint answers XML not JSON)

**Checkpoint 8 (done, 2026-12-20):** verified live under a pty against
`http://eber/miniflux` with temporary `XDG_CONFIG_HOME` and
`XDG_CACHE_HOME` (helper script `/tmp/opencode/m8_live_check.py`,
token supplied via `MINIREAD_LIVE_TOKEN` in the environment, not
committed).  Baseline: categories `All` (15), `MyFirstCategory` (19),
`MySecondCategory` (17); feeds `Ars Technica` (1084), `Atlas Obscura -
Latest Places` (1081), `Hackaday` (1085), `Tildes Atom feed` (1078);
602 unread.  Run details: startup connected with 4 feeds / 602 unread;
`a` prompted `Feed URL:`, submitted
`https://www.timescale.com/blog/rss/`, discovery returned one
subscription and the optional category prompt was accepted empty;
`POST /v1/feeds` created feed **1100** titled `Tiger Data Blog` at
redirected URL `https://www.tigerdata.com/blog/rss` in default
category `All` (15), status `feed added: Tiger Data Blog`; `1` + `j`
selected it and `e` showed pre-filled `Feed title: Tiger Data Blog`
edited in place by appending ` M8 Live Renamed` (the pty diff only
echoed changed cells; server confirmed full title), category prompt
pre-filled `All`, PUT updated feed **1100** to `Tiger Data Blog M8
Live Renamed`; `D` prompted `Delete feed 'Tiger Data Blog M8 Live
Renamed'? [y/N]`, `y` deleted it (`GET /v1/feeds/1100` → 404) and the
list repainted without it with `feed deleted: ...`; `A` created
category **24** `M8 Test Category`, `2` jumped to it (second in title
order `['All', 'M8 Test Category', 'MyFirstCategory',
'MySecondCategory']`), `e` showed pre-filled `Category name: M8 Test
Category`, appended ` Renamed`, PUT renamed it to `M8 Test Category
Renamed` (server-verified), `D` + `y` deleted category **24** (id
absent from `GET /v1/categories`); `x` showed `Export OPML to:
~/miniread.opml`, ENTER wrote `/home/vibes/miniread.opml` (1306 bytes,
status `OPML exported to /home/vibes/miniread.opml`), valid OPML 2.0
with 4 feed outlines matching the 4 server feed URLs; `D` on non-empty
`All` was refused with `Category 'All' still has 1 feed(s) — move or
delete them first` and no category/feed API call was made; `Q` exited 0
with alternate-screen/cursor restoration and no traceback.  Cleanup:
temporary feed 1100, category 24 and `/home/vibes/miniread.opml` were
removed; two earlier aborted verification attempts created and removed
temporary feeds 1098 and 1099 (cleanup ran, no leftover categories or
OPML).  Final API state matched baseline exactly (same 3 categories, 4
feeds IDs, 602 unread).  Design decisions:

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

- [x] Keybinding redefinition in config + macro support
      (e.g. `[keybindings] entrylist.open = o, RET` and
      `[macros] gN = ENTER, m`)
- [x] `:source FILE` Python hook and scripted session commands
- [x] Theming: curses colour pairs for flags, errors, headers;
      light/dark defaults; respect `NO_COLOR`
- [x] Performance pass: startup < 200 ms warm, entry list repaints
      < 30 ms for 1000 entries
- [x] Crash safety: every fatal path restores the terminal (curses
      teardown) and prints the error
- [x] MANUAL.md and README.md updated to match the implementation;
      man page `miniread.1` generated from MANUAL
- [x] Full test suite green (`pytest`); integration tests re-run
      against live server

**Checkpoint 9 (done, 2026-12-30):** release 0.1.  Full suite with
the gated live integration tests enabled: **371 passed** against
`http://eber/miniflux` (local suite without env: 367 passed, 4
skipped).  Warm CLI startup measured ~132 ms median (target < 200 ms),
formatting 1,000 entry rows ~10 ms after the ASCII fast-path pass
(target < 30 ms), and visible-list repaint ~0.18 ms.  The pty suite now
includes macro dispatch from an INI config through the live help
screen and a fatal-error path proving terminal restore (`1049l`),
cursor restore and one-line diagnostic without a traceback.  Docs and
the `miniread.1` man page were updated to match the implementation and
validated with `groff -man -Tutf8 -ww` and `man -l`.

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
| M4 terminal foundation| done        | done        |
| M5 shell + feed list  | done        | done        |
| M6 entry list         | done        | done        |
| M7 article view       | done        | done        |
| M8 feed management    | done        | done        |
| M9 polish + release   | done        | done        |
| M10 post-0.1          | open        | — |

Ordering rationale: M1–M3 give a testable, headless data plane;
M4–M7 are the vertical slice that makes it a reader; M8–M9 round it
out to a release.  M2 and M4 are independent and can be developed in
parallel once M0 lands.

## Information of possible interest

- **Cache and offline data model (M3/M6):**
  - Cache read helpers return dictionaries in Miniflux API shape
    (categories, feeds with nested `category`, entries with nested
    `feed`), so UI code shares live/cached rendering.  Entries store
    metadata + HTML content; `update_entry_content` replaces scraped
    content without queueing pending writes.
  - Optimistic flag updates (`update_entry_flags`, `set_entry_read`,
    `set_entry_starred`, `set_entries_status`) update the cached entry
    immediately and enqueue/coalesce pending writes.  `store_entries`
    re-applies unsynced pending writes so a server refresh cannot clobber
    local optimistic state before it is flushed.
  - `Cache.unread_counts()` computes per-feed/category totals from cached
    entries (using the feed's category as fallback); cached `feed_count` /
    `total_unread` fields from `?counts=true` are preserved but not used
    for computed counters.  `unreads` counter keys are strings.
  - `SCHEMA_VERSION = 1`; cache schema changes are never migrated —
    version mismatches and corrupt cache files are dropped and recreated.
    `--rebuild-cache` performs a real rebuild and requires a token and a
    reachable server (one-line diagnostics, exit 2).
  - Offline marks update cache optimistically; `App.flush_pending_writes`
    replays status updates via `PUT /v1/entries` and starred desired state
    via a GET followed by `toggle_bookmark` only when the server differs.
    Successful pending rows are removed; failures retain attempts and
    `last_error`.

- **Terminal layer public API (M4):**
  - `miniread.tui.term`: `Terminal`, `run_in_terminal`, `window_size`,
    `Size`, `Colors`/`ColorPair`, `setup_colors`, `no_color_requested`,
    `is_resize_key`.
  - `miniread.tui.input`: `Key`, `decode_key`, `normalize_key_name`,
    `key_name`, `KeyReader`, `read_key`.
  - `miniread.tui.draw`: `Frame`, `ScrollableList`, `ListRow`,
    `draw_text`/`draw_header`/`draw_status`/`draw_frame`,
    `char_width`/`display_width`/`clip_text`/`fit_text`,
    `create_window`/`create_centered_window`.
  - All are re-exported from `miniread.tui`.

- **Key-name convention:**
  - Canonical names are uppercase named keys (`UP`, `DOWN`, `LEFT`,
    `RIGHT`, `PGUP`, `PGDN`, `HOME`, `END`, `BACKSPACE`, `DELETE`,
    `INSERT`, `TAB`, `BTAB`, `RESIZE`, `MOUSE`, `F1`–`F12`), `"ENTER"`
    for Return/Enter, `"ESC"`, and `"SPACE"` for space (`Key.char == " "`).
    Printable UTF-8 characters use themselves as name and `Key.char`;
    control keys are `C-a`…`C-z` with lowercase letter.
  - `normalize_key_name()` accepts `RET`/`RETURN`/`ENTER`, `PgUp`/`PgDn`,
    `Esc`, `Space`, `C-b`/`Ctrl-b`/`^b`, and case-insensitive
    multi-character names, mapping them to canonical names.  `Key` also
    compares equal to its name string.  Config keybindings, keymap code
    and macro expansions use this normalisation; prompts/line editors use
    `Key.char`/`Key.text` for printable input, including `SPACE`.

- **Curses input caveats:**
  - `KeyReader` prefers `get_wch()` (UTF-8 printable input) with
    `getch()` fallback; `keypad(True)` decodes arrows/function keys.
    `Terminal` uses `curs_set(0)` best-effort, `set_escdelay(25)`
    (`ESCDELAY_MS`) for prompt lone-ESC delivery, and
    `locale.setlocale(LC_ALL, "")` before `initscr()` for UTF-8.
  - `0x08` and `0x7f` map to `BACKSPACE`; `\t` to `TAB`; `\r`/`\n` and
    `KEY_ENTER` to `ENTER`; `\x1b` to `ESC`.  See Open issues for the
    resulting control-key alias limitation.

- **Terminal, colours, resize and drawing:**
  - `Terminal` is an explicit `initscr`/`endwin` context manager that
    restores the terminal on every exit path (body exception, setup
    failure after `initscr`, normal exit); fatal errors are reported as
    one-line diagnostics.  `NO_COLOR` (no-color.org) disables colour
    pairs; failed pair/default-background setup degrades safely and
    `Colors.attr()` returns `0` when disabled.
  - `window_size()` uses `getmaxyx`, then `LINES`/`COLUMNS`, then 24x80,
    clamped to at least 1x1.  `KEY_RESIZE` invokes `Terminal.handle_resize`
    (clear + `update_lines_cols`), `Frame.resize` and the screen's
    `on_resize`.  `Frame` degrades on tiny terminals (1 row: header only;
    2: header + status; 3+: body rows-2).  All curses calls stay on the
    main thread.
  - `draw_text`/`ScrollableList.render` clip/pad by display width using
    `unicodedata` (East Asian wide = 2, combining marks = 0; controls and
    newlines become spaces) and write via `addnstr`, ignoring
    boundary `curses.error`.  `ScrollableList` accepts `str`,
    `ListRow(text, attr)` or `(text, attr)` and clears unused rows by
    default.  Box frames use Unicode box-drawing characters because ACS
    constants are not exposed by this Python build.
  - `char_width`/`display_width`/`sanitize_text` use ASCII fast paths;
    1,000-row entry formatting is ~10 ms and warm CLI startup ~132 ms.
  - Curses optimises redraws into cursor-addressed cell diffs, so raw
    terminal bytes are not contiguous screen text.  The pty test helper
    reconstructs the visible screen (`_TerminalScreen`, `screen_text`,
    `wait_for_screen[_since]`) and checks alternate-screen enter/leave
    (`\x1b[?1049h`/`\x1b[?1049l`) and cursor restoration
    (`\x1b[?25h`).

- **Application shell and command prompt (M5–M9):**
  - `miniread.app` provides `App`, `Screen`, `Binding`,
    `GLOBAL_BINDINGS`, `ErrorChoiceScreen`, modal pickers/prompts,
    background jobs and `App.wait_for_background()`;
    `miniread.ui.command` provides curses-free `LineEditor`/`InputPrompt`;
    screens are `feedlist`, `entrylist`, `article`, `help` plus global
    bindings.
  - `App` owns screen stack, shared `config`/`client`/`cache`, status and
    modal state.  Workers only call HTTP/client/cache code and enqueue
    results; callbacks run on the main thread.  Global bindings: `?`
    help, `:` command, `q` back/quit at root, `Q` quit anywhere.  The
    loop renders after keys and polls with a 100 ms timeout while jobs are
    active (blocking when idle).
  - Default bindings live on `Screen.default_bindings` as
    `Binding(action, keys, description, label=None)`.  `[keybindings]`
    `screen.action = keys` entries are normalised/validated by `App` at
    startup (unknown screens/actions/keys raise `ConfigError`, exit 2).
    `App.effective_bindings`/`binding_sections` drive dispatch and help,
    so config overrides and macros appear live.
  - `LineEditor`/`InputPrompt` supports UTF-8 insertion, LEFT/RIGHT/HOME/
    END, BACKSPACE/DELETE, `C-u`, UP/DOWN history, TAB command-name
    completion, ENTER submit and ESC cancel.  Commands are `shlex`-split:
    `:quit`, `:help`, `:refresh [FEED]`, `:catchup [all|feed|category|
    NAME|ID]`, `:search`, `:sort`, `:save-entry`, `:browser`, and
    `:source FILE`.
  - `:source` executes a Python file with `app`, `state` (alias),
    `config`, `client`, `cache` and reports missing/syntax/runtime errors
    as one-line status errors.
  - `[macros]` supports case-sensitive per-character trigger sequences
    (`gN` = `g` then `N`) expanding to comma-separated normalised key
    names.  Triggers take priority over normal bindings on exact match;
    prefixes buffer until resolved or replayed on mismatch; `ESC` cancels
    pending prefixes; modals bypass macros; recursive expansion is capped
    at depth 16.  Help shows a `Macros` section.
  - `[server]` token comes from CLI, inline config or `api_token_from_file`
    (non-0600 modes warn).  Normal startup requires a token and TTY;
    missing token/invalid URL/config are one-line exit 2.  Branches:
    `--dump-url`, `--rebuild-cache`, `--version`, `--help`;
    `KeyboardInterrupt` exits 130, fatal errors print one line and exit 1
    with terminal restored.
  - Browser launching (`build_browser_command`/`spawn_browser`) POSIX-
    single-quotes `%u` (or appends the quoted URL), launches `/bin/sh -c`
    detached with stdin/out/err on `DEVNULL` and returns immediately.

- **Screen behaviour and rendering summary:**
  - Feed list loads cached data synchronously (`(cached)` header), then
    loads categories/feeds/feed counters in background; categories are
    sorted by title then feeds by title.  Rows show unread counts, age
    (`now`/`Xm`/`Xh`/`Xd`) or `[feed error]`/`(fetch error ×N)`.
    Bindings cover navigation, refresh, catch-up, category jumps and
    management; catch-up uses server mark APIs plus optimistic cache
    updates.  Initial connection failure opens `ErrorChoiceScreen`
    (`y` cache fallback, `n`/`Q` quit); later failures are status errors.
  - Entry list implements flags `N`/`*`/`-`/`d` (read in this session),
    views (`TAB` unread/all, `s` starred, search), sort order/direction,
    pagination/load-more, per-entry marks, catch-up, content fetch,
    browser, save, offline cache fallback and pending-write flushing.
    Long/search views fall back to local cache LIKE/limit/offset when
    offline.
  - Article view renders cached HTML with the stdlib renderer:
    paragraphs/`br`, nested lists/blockquotes, linearised tables,
    preserved `<pre>`, links as `[n]` markers plus numbered footer,
    `[image: alt]`, entity decoding, whitespace collapsing, script/style
    dropping and tolerant malformed/void-tag parsing.  Optional
    `[rendering] html_renderer` receives HTML on stdin via `/bin/sh -c`;
    non-zero exit/timeout/error falls back to the built-in renderer with
    a warning.  Pager supports wrapping/reflow, line/page scroll, `n`/`p`,
    marks/star sync, link selection/jump, browser, background `r` refetch
    through `fetch_content` and scrape caching without overwriting the
    server entry content.  `SPACE` at article end advances to the next
    unread entry per `open_read_on_next_unread`.
  - Feed management: `Client.discover(url)` posts `POST /v1/discover`;
    `ChoiceState`/`app_choose` is a modal picker; add feed resolves
    categories against a fresh category list, may create a category, and
    rolls back a newly created category only if the following feed
    mutation fails.  Edit sends only changed fields (`No changes` if
    none); category rename/creation use `/v1/categories`; feed/category
    delete and OPML export (`GET /v1/export` raw XML, prompt default
    `~/miniread.opml`, parent dirs created) run as background jobs.
    Cache forget helpers remove feed/entries/pending or detach stale
    category references.

- **Miniflux 2.3.1/API quirks:**
  - Entry API has no `updated_at` order; the server name is `changed_at`.
    UI keeps user-facing `updated_at` and maps it to `changed_at` (also
    accepts `changed_at` alias in `:sort`); `unread` order is local-only
    (fetch by `published_at`, sort unread-first).
  - Star state has only a toggle endpoint
    (`PUT /v1/entries/{id}/bookmark`), so desired-state pending writes
    require GET + conditional toggle.
  - `DELETE /v1/categories/{id}` cascade-deletes every feed in the
    category (`ON DELETE CASCADE`), so the client refuses deleting
    non-empty categories; move feeds first.  Miniflux has no category GET
    endpoint (only list/create/update/delete), so verification uses the
    category list.
  - OPML `/v1/export` returns XML, not JSON; the client uses the raw-text
    request path.
  - Live instance state changes as feeds refresh (feed counts and entry
    IDs are not fixed); tests and verification use dynamic counts.
    Live integration tests restore status/star mutations in `finally`.

## Open issues

- **External server-side scraper reliability:** live
  `GET /v1/entries/{id}/fetch-content` is external and can reject sites
  (observed HTTP 500 `fetcher: access forbidden (403 status code)`) or
  return varying page sizes across runs.  The client correctly surfaces
  failures as status errors and stores successful results without
  overwriting server content; this remains an upstream limitation.
- **Terminal control-key aliases:** in cbreak mode/terminal decoding,
  `C-h`/`C-i`/`C-j`/`C-m` are not distinguishable from
  `BACKSPACE`/`TAB`/`ENTER` (and Ctrl-C normally raises
  `KeyboardInterrupt`, exit 130).  Keybindings/macros cannot assign those
  four control chords distinctly.
- **`cache_ttl` is accepted and validated but not enforced for automatic
  expiry:** the client refreshes lists on demand and in the background
  rather than expiring cached entries automatically.
- Post-0.1 feature work is tracked separately under M10 (offline queue
  viewer, enclosure handling, tags, profiles, local filtering rules, CI
  with disposable Miniflux).

## Outdated and resolved findings and issues

*Temporary section retained for review; remove after review.*

- **M3 cache (2026-12-19 historical notes):**
  - `--rebuild-cache` replaced the M1 placeholder test expecting exit 0
    with no config; it now performs a real rebuild (documented in
    MANUAL/README).
  - Pending-write flush was open for M5 and later resolved in M6
    (status replay via `PUT /v1/entries`; star via GET + conditional
    bookmark toggle; synced rows removed instead of retained).
    `pending_mark_error` attempts/last_error diagnostics remain as
    described above.
  - Live instance snapshot on 2026-12-19: 3 categories, 4 feeds, 580
    entries (575 unread); rebuild fetched all entries in one page
    (`limit=1000`).

- **M4 terminal foundation (2026-12-19 historical notes):**
  - Notes that M5 should wire `term.handle_resize`/`frame.resize` and
    should normalise keybinding tokens are resolved in M5–M9.
  - Early `script -qec` PTY note about fragmented curses diff output was
    superseded by the M9 `_TerminalScreen` reconstruction helper; raw
    byte checks for full status strings were brittle (fixed in M9).

- **M5 application shell + feed list (2026-12-19 historical notes):**
  - Placeholders `/`, `a`, `A`, `e`, `D`, `x` were implemented in M6/M8;
    the M5 minimal entry list / `ENTER` M7 stub / `:catchup` M6 stub and
    `_cache_filters`/`_server_fetch` extension notes were superseded by
    full M6/M7 screens.
  - `:source` "remains open for broader polish/documentation" was
    completed in M9; notes for M6–M9 (pending flush, `app_choose`,
    cache forget helpers, macros, man page, theming, performance,
    crash-safety audit) were completed in subsequent milestones.
  - Historical test notes: M5 test coverage list and replacement of
    `tests/test_smoke.py::test_main_without_arguments_returns_zero` with
    missing-token exit-2 test are now covered by the current suite.

- **M6 entry list (2026-12-20 historical notes):**
  - M7/M8 integration notes (`ENTER` article stub, placeholders, browser/
    search/sort/save commands) are resolved.
  - Live counters during the 2026-12-20 run (All 300 unread/305 total,
    MyFirstCategory 228, MySecondCategory 74, Hackaday 108, Ars Technica
    120, Atlas Obscura 74) and the old fixed 51/52 count mismatch are
    historical; feeds refresh dynamically.  M6 suite was 292 passed,
    4 skipped.

- **M7 article view (2026-12-20 historical notes):**
  - M8/M9 notes (feed-list placeholders, `app_choose`, macros/man page/
    theming/performance/crash-safety) were completed; `article.*`
    keybindings and terminal restore remain covered.
  - Live pty checkpoint details (Tildes feed/entries `410594`, `410571`,
    `410570`, `410542`, `406915`, specific link counts/page sizes,
    browser timing, read/star mutations and restoration) are historical
    verification logs only; live scraper variability is noted under Open
    issues.
  - M7 suite was 328 passed, 4 skipped.

- **M8 feed management (2026-12-20 historical notes):**
  - M9 task list and "no M8 blockers known" notes are resolved by M9.
  - Live pty/API verification logs (discovery of
    `https://www.timescale.com/blog/rss/` → Tiger Data Blog, temporary
    feed 1100, category 24, `/home/vibes/miniread.opml`, cleanup of feeds
    1098/1099 and baseline restoring) are historical.  M8 suite was 349
    passed, 4 skipped.

- **M9 polish, macros, docs (2026-12-30 historical notes):**
  - Documentation update/classifier change (README/MANUAL/`miniread.1`,
    beta classifier) and groff/man validation are completed.
  - Live verification run details (`tests/test_integration.py` 4/4
    against `http://eber/miniflux`) and suite counts at the time (371
    passed with live env; 367 passed/4 skipped locally) are historical
    verification records.
