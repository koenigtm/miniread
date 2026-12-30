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

- **M4 terminal foundation (2026-12-19):**
  - Public API is in `miniread.tui.term` (`Terminal`, `run_in_terminal`,
    `window_size`, `Size`, `Colors`/`ColorPair`, `setup_colors`,
    `no_color_requested`, `is_resize_key`), `miniread.tui.input` (`Key`,
    `decode_key`, `normalize_key_name`, `key_name`, `KeyReader`,
    `read_key`) and `miniread.tui.draw` (`Frame`, `ScrollableList`,
    `ListRow`, `draw_text`/`draw_header`/`draw_status`/`draw_frame`,
    `char_width`/`display_width`/`clip_text`/`fit_text`,
    `create_window`/`create_centered_window`), re-exported from
    `miniread.tui`.
  - **Key-name convention for M5–M9:** canonical names are uppercase
    named keys (`UP`, `DOWN`, `LEFT`, `RIGHT`, `PGUP`, `PGDN`, `HOME`,
    `END`, `BACKSPACE`, `DELETE`, `INSERT`, `TAB`, `BTAB`, `RESIZE`,
    `MOUSE`, `F1`–`F12`), `"ENTER"` for Return/Enter, `"ESC"`, and
    `"SPACE"` for the space bar (with `Key.char == " "`); printable UTF-8
    characters use themselves as the name and `Key.char`; control keys
    are `C-a`…`C-z` (lowercase letter, e.g. `C-b`).  MANUAL.md uses both
    `ENTER` and `RET`; `normalize_key_name()` accepts `RET`/`RETURN`/
    `ENTER` (and `PgUp`/`PgDn`, `Esc`, `Space`, `C-b`/`Ctrl-b`/`^b`,
    case-insensitive for multi-character names) and maps them to the
    canonical names.  M5/M6/M7/M9 keymap code should normalise config
    tokens with it and dispatch on `Key.name` (a `Key` also compares
    equal to its name string).  Prompts/line editors should use
    `Key.char`/`Key.text` for printable input, including `SPACE`.
  - **Curses input caveats:** `get_wch()` is preferred and returns
    printable UTF-8 directly (fallback `getch()` handles ASCII/control
    bytes and test doubles); ncurses decodes arrows/function keys via
    `keypad(True)`.  `Terminal` calls `curs_set(0)` best-effort,
    `curses.set_escdelay(25)` so a lone ESC is delivered promptly
    (`ESCDELAY_MS`), and `locale.setlocale(LC_ALL, "")` before
    `initscr()` so UTF-8 is decoded/displayed.  `0x08` and `0x7f` both
    normalise to `BACKSPACE`; `\t` to `TAB`; `\r`/`\n` and `KEY_ENTER`
    to `ENTER`; `\x1b` to `ESC`.  Consequently `C-h`, `C-i`, `C-j`, `C-m`
    are not distinct from `BACKSPACE`/`TAB`/`ENTER`; `\x03` is mapped
    to `C-c` if received, but in cbreak mode Ctrl-C normally
    raises `KeyboardInterrupt` (the demo catches it and exits 130 with
    the terminal restored).
  - **Terminal/colours/resize:** `Terminal` is an explicit
    `initscr`/`endwin` context manager that calls `endwin` on every exit
    path (body exception, setup failure after `initscr`), hides the
    cursor with unsupported-terminal fallback, sets `keypad(True)`,
    enables `noecho`/`cbreak`, and builds colour pairs only when
    `has_colors()` is true and `NO_COLOR` is unset/empty (per
    no-color.org); `use_default_colors()` failures fall back to
    `COLOR_BLACK` backgrounds and failed pairs are skipped.  `Colors.attr()`
    returns `0` when disabled.  `window_size()` uses `getmaxyx` with
    `LINES`/`COLUMNS` env then 24x80 fallbacks and clamps to at least
    1x1.  `KEY_RESIZE` decodes to `RESIZE`; M5's app loop should call
    `term.handle_resize(key)` (clears screen + `update_lines_cols`,
    returns True for resize) and then `frame.resize()` before repainting.
    `Frame` creates header/body/status child windows via `newwin` and
    degrades on tiny terminals (1 row: header only; 2 rows: header +
    status; 3+ rows: body rows-2); refresh uses per-window
    `noutrefresh()` + `curses.doupdate()`.  All curses calls should stay
    on the main thread.
  - **Drawing/UTF-8:** `draw_text`/`ScrollableList.render` clip and pad by
    display width using `unicodedata` (wide East Asian = 2 cells,
    combining marks = 0; control chars/newlines sanitised to spaces) and
    write with `addnstr`, swallowing `curses.error` at boundaries.
    `ScrollableList` items may be `str`, `ListRow(text, attr)` or
    `(text, attr)`; `render()` pads/clears unused rows by default (pass
    `pad=False` only when stale-row clearing is handled elsewhere).
    `Key` and `draw_frame`/`Frame` use no ANSI escape output; the box
    frame uses Unicode box-drawing characters (curses' ACS constants are
    not exposed by this Python build).
  - **PTY verification note:** under `script -qec`, curses optimises
    repaints, so changed status cells (e.g. cursor digit `3`, `2`, `1`)
    may appear without the full `Cursor N/60` string after the initial
    paint; this is expected curses diff behaviour, not missing redraws.
    The demo can be verified by checking the header/list/initial status
    text, the alternate-screen enter/leave (`\x1b[?1049h`/`\x1b[?1049l`),
    cursor restoration (`\x1b[?25h`), and exit code 0.

- **M5 application shell + feed list (2026-12-19):**
  - **Modules/APIs added:** `miniread.app` (`App`, `Screen`, `Binding`,
    `GLOBAL_BINDINGS`, `ErrorChoiceScreen`, background job helpers),
    `miniread.ui.command` (`LineEditor`, `InputPrompt`, curses-free and
    reusable for M8 edit prompts), `miniread.ui.feedlist`
    (`FeedListScreen`, `FeedListSnapshot`, `format_age`/`align_left_right` and snapshot helpers),
    `miniread.ui.entrylist` (`EntryListScreen`, `EntrySource`),
    `miniread.ui.help` (`HelpScreen`, `build_help_lines`).  Added
    `KeyReader.poll(timeout_ms)` (uses curses' window timeout and
    restores `timeout(-1)`) and
    `Client.mark_user_as_read(user_id)` (`PUT
    /v1/users/{userID}/mark-all-as-read`).
  - **Screen stack / event loop:** `App` owns the screen stack, shared
    `config`/`client`/`cache`, status message (error styling), prompt and
    confirmation state.  `Screen` lifecycle hooks are `on_enter`,
    `on_resume`, `on_leave`, `on_resize`, `render`, `handle_action`,
    `command`, `status_text`.  Global bindings are `?` help, `:` command,
    `q` back one level/quit at root, `Q` quit anywhere (including inside
    prompts/confirmations as documented for global quit).  A command or
    confirmation captures keys until resolved; `ESC` cancels.  All
    curses calls happen in the main loop; background workers only call
    HTTP/client/cache code and put results on a `queue.Queue`; callbacks
    run on the main thread when drained.  The loop renders immediately
    after handling a key (so a quick background refresh still paints a
    spinner frame), then polls with a 100 ms timeout while jobs are
    active (blocking timeout when idle).  `KEY_RESIZE`/`RESIZE` invokes
    `Terminal.handle_resize`, `Frame.resize`, and the current screen's
    `on_resize` before repainting.  `App.wait_for_background()` is a
    test/tool helper that joins workers and drains callbacks.
  - **Keybindings / live help:** defaults live on `Screen.default_bindings`
    as `Binding(action, keys, description, label=None)`.  `[keybindings]`
    options of the form `screen.action = keys` are normalised with
    `normalize_key_name` and validated by `App` at startup; unknown
    screens/actions/key names raise `ConfigError` (CLI exits 2 with a
    one-line diagnostic).  Supported screens are `global`, `feedlist`,
    `entrylist`, `help`.  `App.effective_bindings`/`binding_sections`
    drive dispatch and the help overlay, so overrides and live map
    changes appear without restart.  Help is an overlay listing Global
    keys plus the parent screen's bindings, scrolls with j/k/arrows/
    PgUp/PgDn/SPACE/g/G/Home/End, closes with `q` (global back) and
    delegates `:refresh`/`:catchup` to its parent.
  - **Command prompt:** `LineEditor`/`InputPrompt` supports printable
    UTF-8 insertion, LEFT/RIGHT/HOME/END, BACKSPACE/DELETE, `C-u`, UP/
    DOWN history, TAB command-name completion (single match appends a
    space; multiple matches complete the common prefix), ENTER submit
    and ESC cancel.  Commands are parsed with `shlex.split`; implemented
    `:quit`, `:help`, `:refresh [FEED]`, `:catchup [all|feed|category|
    NAME|ID]`, and `:source FILE`.  `:source` compiles/executes the file
    in a namespace containing `app`, `state`, `config`, `client`,
    `cache`, sets the hook's status message if it set one, and reports
    missing files/syntax/runtime errors as safe one-line status errors.
    `:source` is available early (M9's scripting hook item remains open
    for broader polish/documentation).
  - **Feed list:** loads cached categories/feeds/unread counts
    synchronously (`(cached)` in header when applicable), starts a
    background server load (`GET /v1/categories`, `/v1/feeds`,
    `/v1/feeds/counters`), stores categories/feeds write-through, and
    computes category unread totals by summing feed counters once
    (`unreads` keys are strings).  Feeds carry nested `category`
    objects; rows are sorted by category title then feed title.  Row
    rendering: category rows bold with `N unread`; feed rows indented
    four spaces with unread count, age (`now`/`Xm`/`Xh`/`Xd`), or
    `[feed error]` + `(fetch error ×N)` from parsing errors.  Bindings:
    j/k/arrows, `ENTER` (feeds open the entry list; categories show a
    hint), `n` next unread feed (wraps), `R` refresh all (background),
    `r` refresh selected feed (feed rows only), `c`/`C` catch-up with
    confirmation (`confirm_catchup` config skip), `1`–`9` category
    jumps by sorted category order, `g` reload from server.  Catch-up
    uses `mark_feed_read`/`mark_category_read` or `me()` +
    `mark_user_as_read(me["id"])` for all, optimistically marks cached
    entries read (`set_entries_status(..., queue=False)`), then refreshes
    the snapshot.  Initial connection failure opens `ErrorChoiceScreen`
    (`y` continue from cache, `n`/`Q` quit); later failures are status
    errors.  Placeholders `/`, `a`, `A`, `e`, `D`, `x` are dispatched
    and shown in help with M6/M8 status messages.
  - **Minimal entry list (M5 stopgap, M6 extension point):** supports
    feed/category/all/search `EntrySource` kinds; cache page renders
    first (`(cached)` header) while the server page is fetched in the
    background, unwrapped (`total`/`entries`) and written through;
    rows show `*` starred / `-` read / `N` unread flags with feed title,
    date and UTF-8-clipped title; movement (j/k/arrows/PgUp/PgDn/SPACE/
    HOME/END), `R`/`:refresh` reload, `q` back.  `ENTER` is a documented
    M7 stub and `:catchup` an M6 stub.  `_cache_filters`/`_server_fetch`
    are the hooks M6 should extend for views (`TAB`/`s`), sorting
    (`o`/`S`), pagination (`limit`/`offset`), marks and search.
  - **Startup/CLI behavior change:** normal `miniread` invocation now
    requires an API token (one-line `miniread: no API token configured;
    …`, exit 2) and a terminal (`miniread: standard input/output is not
    a terminal`, exit 2); invalid URLs and invalid keybinding configs
    are one-line exit 2; `KeyboardInterrupt` exits 130; fatal errors
    print one line and exit 1.  `Terminal` context manager restores the
    terminal on all paths.  `--dump-url`, `--rebuild-cache`,
    `--version`, `--help` and broken-config tests remain unchanged.
    `tests/test_smoke.py::test_main_without_arguments_returns_zero` was
    replaced by a test asserting exit 2 with the missing-token
    diagnostic, matching the new startup contract.
  - **Tests:** `tests/test_app.py` (screen stack, global q/Q, keymap
    overrides, background jobs/spinner, prompt/confirm/history/completion,
    :source, error-choice, run loop/resize), `tests/test_feedlist.py`
    (formatting, snapshots/no double count, cache→server load, navigation,
    refresh single/all, catch-up feed/category/all, placeholders, error
    fallback), `tests/test_entrylist.py` (flags, envelope unwrap,
    cached/offline, navigation, sources, refresh, stubs),
    `tests/test_help.py` (live keymap, scroll, overrides, delegation),
    `tests/test_app_pty.py` (real curses under a local pty + fixture HTTP
    server, blocked-refresh responsiveness and terminal restoration), plus
    a `mark_user_as_read` API test and `KeyReader.poll` tests.
  - **Open issues / notes for M6–M9:** pending-write flush from the M3
    note was not needed for M5's feed-list actions (catch-up calls the
    server API and directly updates the cache with `queue=False`), so it
    remains open for M6/M7 when per-entry marks are added (use GET entry
    + bookmark toggle for star desired state, and prune synced pending
    rows).  M6 will need to expand `EntryListScreen` and its bindings
    (config validation already accepts new actions once added to
    `default_bindings`), reuse `App.start_background`/`EntrySource`, and
    add offline pending-write handling.  M7 can add an `ArticleScreen`
    subclass pushed with `App.push_screen`/an `open_article` helper; the
    entry list's `ENTER` stub is the hook.  M8 can reuse
    `App.open_prompt`/`LineEditor` (pre-filled initial text already
    supported) and `App.start_background`; the feed-list placeholders
    `/a/A/e/D/x` are already wired in the keymap/help.  Existing
    `Client` CRUD/OPML/refresh methods cover most M8 calls, but cache
    forget helpers for deleted feeds/categories and an `app_choose`
    picker still need to be added/verified in M8.  M9 still owns macro
    support, full keybinding documentation/man page, theming polish,
    performance, and crash-safety audit (terminal restore is already
    exercised in pty tests).

- **M6 entry list (2026-12-20):**
  - **Implementation:** `miniread.ui.entrylist` now implements the full
    MANUAL §2.2 surface: line rendering/flags (`N`/`*`/`-`, plus session
    `d` for entries marked read in this session), views (`TAB`
    unread↔all, `s` all↔starred, `/` or `:search` search view), sorting
    (`o` cycles published_at/updated_at/title/unread, `S` reverses),
    pagination/load-more, marks (`m`/`r`, `d`, `b`/`*`, `n`/`p`, `N`/`P`),
    `G` fetch content, `R` refresh, `c` catch-up view, `v` browser,
    `w` save, `:sort`, `:save-entry`.  `ENTER` remains the M7 article
    view stub.
  - **Miniflux order mapping finding:** Miniflux 2.3.1's entry API does
    not accept `updated_at`; its server-side order value is
    `changed_at`.  The UI keeps the documented `updated_at` user-facing
    name and maps it to `changed_at` in `_SERVER_ORDER`; `unread` is
    local-only (fetches by `published_at` then sorts unread-first).
  - **Offline/queue behavior:** search and pagination fall back to the
    cache (local LIKE on title/url and limit/offset); failed/offline
    marks update the cache optimistically and queue pending writes.
    `App.flush_pending_writes()` was added and is triggered after
    feed-list/entry-list sync when the queue is non-empty: status
    writes replay via `PUT /v1/entries`; starred writes GET the entry
    and call `toggle_bookmark` only when the server state differs;
    successful rows are removed and failures record `last_error`
    (`pending_mark_error`).  This resolves the M3/M5 pending-flush open
    issue; synced rows are removed rather than retained.
  - **Browser spawning:** `build_browser_command` substitutes `%u`
    with a POSIX-single-quoted URL (appending the quoted URL if the
    template has no `%u`); `spawn_browser` runs `/bin/sh -c` with
    `subprocess.Popen(..., start_new_session=True,
    stdin/out/err=DEVNULL, close_fds=True)` and returns immediately.
  - **Live verification details (2026-12-20):** Tildes feed page sizes
    are 100 from config; live counters during the run were All 300
    unread / 305 total, MyFirstCategory 228, MySecondCategory 74,
    Hackaday 108, Ars Technica 120, Atlas Obscura 74.  The checkpoint's
    old fixed count 51/52 no longer matched the live instance (entries
    are added by feed refresh); code/tests use total/counter values
    dynamically.
  - **Tests:** 292 passed, 4 skipped (`python3 -m pytest -q`); M6
    adds/expands `tests/test_entrylist.py` and pty checkpoint/offline
    tests in `tests/test_app_pty.py`, including fake-server checks for
    views/search, server+cache writes, pending flush, offline fallback,
    browser `true %u`, `G` success/empty, `d`, `N` and `q`/`Q`.
  - **Notes for M7/M8:** M7's article screen should be pushed from the
    entry list's `ENTER` action (currently `Article view arrives in
    M7`) and can reuse `EntryListScreen._entry_at_cursor`, rendered
    cache content and mark/star helpers; M8 should replace the
    feed-list `a`/`A`/`e`/`D`/`x` placeholders and can reuse
    `App.open_prompt` (pre-filled initial supported), `App.request_confirm`,
    `App.start_background`, cache invalidations and `http.get_text` for
    OPML.  The M6 code also added `:browser`, `:search`, `:sort`,
    `:save-entry` command handling in `app.py`.

- **M7 article view (2026-12-20):**
  - **Implementation:** `miniread.render` adds a stdlib
    `HTMLParser`-based renderer (paragraphs/`br`, nested lists and
    blockquotes, linearised tables, preserved `<pre>`, links as `[n]`
    markers plus a numbered footer, `[image: alt]`, entity decoding,
    whitespace collapsing, script/style dropping and tolerant parsing
    of malformed HTML/void tags).  `render_html()` runs the configured
    `[rendering] html_renderer` through `/bin/sh -c` with the HTML on
    stdin, trims trailing newlines from stdout, and falls back to the
    built-in renderer on non-zero exit, timeout or execution error
    with a recorded warning.  `ArticleScreen` renders the cached HTML
    of the parent entry list's cursor entry (including cached scraped
    content), wraps at `rendering.text_width` (0 = terminal width
    minus margins), scrolls by line/page and supports `g`/`G`/HOME/END,
    `n`/`p` entry moves, `m`/`b` flags through the parent's sync
    helpers, `1`–`9` link selection/scroll-to-marker, `v` detached
    browser opening, `r` background re-fetch through `fetch_content`
    and resize reflow with no refetch.  `EntryListScreen`'s `ENTER`
    now pushes `ArticleScreen` via `App.open_article`;
    `article` is registered in the live keybinding/help validation so
    `[keybindings] article.*` overrides work.  The pager keeps no
    content of its own and updates the parent entry/cache on fetch
    completion even if the user has already navigated back.
  - **Live verification details (2026-12-20):** under a pty with a
    temporary `XDG_CACHE_HOME`
    (`/tmp/opencode/live-m7-f9si0unv/xdg-cache/miniread/cache.db`)
    against `http://eber/miniflux`: the feed list loaded 4 feeds /
    602 unread; `n` selected Tildes Atom feed (300 unread), `ENTER`
    opened its entry list (unread 1/300), and `ENTER` opened the newest
    unread entry `410594` in the pager, marking it read (server
    `status=read`, temp cache `status='read'`, unsynced pending
    queue 0).  `1` showed link 1's Bloomberg URL on the status line;
    `b` starred `410594` (server `status=read`, `starred=true`;
    cache `starred=1`, `status='read'`, pending 0); `v` with
    `:browser sleep 2 # %u` reported `Opening
    https://www.bloomberg.com/graphics/2026-finland-lapland-mining/ in
    browser` in 0.054 s while the UI remained alive; `q` repainted the
    entry list with the `*` flag for read+starred `410594`.
  - **Live checkpoint details (continued):** after moving to `410571`
    and opening it (`ENTER`, marked read), `r` fetched the server
    scraper's 2718-char YouTube page, stored it in the cache with
    `reading_time=1` while leaving the server entry content unchanged
    (no `update_content`), and re-rendered it (27 lines, 16 links);
    `G` jumped to the footer (`[16] https://www.youtube.com/new`), `g`
    returned to the top, and from the bottom `1` showed `Link 1:
    https://www.youtube.com/` while jumping back to the in-text `[1]`
    marker.  A subsequent background `r` followed immediately by `q`
    returned to the entry list in 0.060 s (with the read row flag
    visible) while the fetch remained active and finished 1.184 s
    after `q`; reopening `410571` rendered the cached scraped content
    instantly.  `SPACE` paged to the bottom of fetched `410571` without
    marking `410570`, then at the end advanced to `410570` (marked
    read); on 33-line `410570` one `SPACE` only paged (leaving `410542`
    unread) and the next `SPACE` at the end advanced to `410542`
    (marked read), giving three consecutive reads (`410571`, `410570`,
    `410542`) by `ENTER`/`SPACE` while `410593` stayed unread.  `Q`
    exited 0 with alternate-screen/cursor restoration and no
    traceback.  After restarting in the same temp cache, the Tildes
    starred view showed `410594` with the `*` flag at 1/1 (server
    starred view total 1, `status=read`, `starred=true`) and `Q` again
    exited 0 cleanly.
  - **Live mutations and restoration:** the pre-existing starred entry
    `406915` (read/starred) was temporarily unstarred via
    `PUT /v1/entries/406915/bookmark` so the Tildes starred view would
    contain only the entry starred during the checkpoint.  The run
    mutated `410594` (read+starred), `410571` (read), `410570` (read)
    and `410542` (read).  All were restored via `PUT /v1/entries`
    (`status=unread` for the four entries), `PUT
    /v1/entries/410594/bookmark` (unstar), and `PUT
    /v1/entries/406915/bookmark` (restore star).  Final API state
    matched the pre-run state: `410594` unread/unstarred (682-char
    content), `410571` unread/unstarred (758), `410570`
    unread/unstarred (1261), `410542` unread/unstarred (668),
    `406915` read/starred (600); counters before/after were identical
    (`reads {1078:5}`, `unreads {1078:300,1081:74,1084:120,1085:108}`)
    and the only starred id was again `[406915]`.
  - **Tests:** `tests/test_render.py` (rendering, links, entities,
    malformed/void/script/style, external runner and fallback
    warnings), `tests/test_article.py` (pager layout/wrapping/scroll,
    link selection/jump/browser, mark/star sync/rollback, refetch
    success/failure/background pop, config `open_read_on_next_unread`,
    resize re-render without fetch, help/key dispatch/overrides), and
    `tests/test_app_pty.py` adds a local pty Checkpoint 7 test against
    the in-process fixture server with blockable fetch-content.  Full
    suite: `328 passed, 4 skipped` (`python3 -m pytest -q`).
  - **Open issues / notes for M8/M9:** the live server scraper is
    external and occasionally rejects sites (`GET
    /v1/entries/410594/fetch-content` returned HTTP 500 `fetcher:
    access forbidden (403 status code)` on later checks) or returns
    varying page sizes (410571 yielded 2698 or 2718 chars across
    runs); the client correctly treats failures as status errors and
    stores successful results without updating server content.  M8
    should replace the feed-list `a`/`A`/`e`/`D`/`x` placeholders using
    `App.open_prompt` (pre-filled), `App.request_confirm`,
    `App.start_background`, cache invalidation helpers and
    `http.get_text` for OPML, and still needs the `app_choose` picker
    for multi-subscription discovery.  M9 still owns macro support,
    full keybinding/man-page documentation, theming, performance and
    crash-safety audit; `article.*` config keybindings and terminal
    restore are already covered.

- **M8 feed management (2026-12-20):**
  - **Implementation:** `miniread.api` adds `Subscription` and
    `Client.discover(url)` (alias `discover_subscriptions`) posting
    `{"url": url}` to `POST /v1/discover`.  `miniread.cache` adds
    `forget_feed` (removes feed, its entries and pending writes for
    those entries) and `forget_category` (removes category and detaches
    stale feed/entry category references without deleting feeds), plus
    module helpers `cache_forget_feed`/`cache_forget_category`; schema
    remains v1 (disposable).  `miniread.app` adds modal `ChoiceState`
    and `open_choose`/`app_choose` with j/k/arrows/PgUp/PgDn/SPACE/g/G/
    Home/End navigation, ENTER select, ESC/q cancel, Q quit, status
    hint `j/k move — ENTER select — ESC cancel`, labelled list overlay,
    and no curses calls from workers.  `miniread.ui.feedlist` replaces
    the `a`/`A`/`e`/`D`/`x` placeholders and updates binding/help
    descriptions: add-feed URL prompt → background discovery → single
    subscription proceeds or `app_choose` picker for several (0
    subscriptions is a status error) → optional category prompt
    resolving existing titles case-insensitively, creating a new
    category (persisted via returned category + snapshot), or empty
    for server default; edit feed prompts pre-filled title/category and
    sends only changed fields (unchanged = `No changes`); category
    rename pre-filled and validated; feed delete always confirms
    (`respect_config=False`, ignoring `confirm_catchup=false`); `D` on
    a category first counts feeds from the snapshot and refuses
    non-empty ones with `Category '<title>' still has <N> feed(s) —
    move or delete them first` without confirmation/API call;
    empty-category delete confirms; OPML export prompts `Export OPML
    to: ` pre-filled `~/miniread.opml`, fetches raw XML in a worker,
    creates parent directories and writes UTF-8 to the expanded path;
    successes report `feed added/updated/deleted`, `category
    created/renamed/deleted`, `OPML exported to <path>`; errors use
    `HttpError.error_message` when present.
  - **Transaction/rollback behavior:** newly created categories used
    by add-feed/edit-feed are deleted and forgotten from cache if the
    subsequent feed create/update fails, but never rolled back after a
    successful feed mutation.  Failed API deletions leave cache/UI
    intact.  After a successful mutation the worker reloads a fresh
    snapshot; if that reload fails, the mutation's cache state is kept
    and the status adds `(reload failed: ...)` rather than rolling
    back server state.
  - **Live verification details (2026-12-20):** see Checkpoint 8
    above.  Discovery for `https://www.timescale.com/blog/rss/`
    returned one subscription titled `Tiger Data Blog` at
    `https://www.tigerdata.com/blog/rss` (Miniflux redirects to
    tigerdata.com); feed creation returned feed 1100 in default
    category All (15).  Mutual category rename/create/delete verified
    under pty and via API; OPML was 1306 bytes with 4 `type="rss"`
    outlines matching `feed_url`s.  Guard message observed with live
    count `1` in `All` (only Tildes Atom feed was in `All`; the other
    three existing feeds belong to the two named categories).
  - **Live mutations and restoration:** created feed 1100, renamed it,
    deleted it; created category 24, renamed it to `M8 Test Category
    Renamed`, deleted it; wrote and removed `/home/vibes/miniread.opml`.
    Two aborted verification attempts created and cleaned up temporary
    feeds 1098 and 1099.  Final categories/feeds/counters matched
    baseline (`All` 15, `MyFirstCategory` 19, `MySecondCategory` 17;
    feeds 1084/1081/1085/1078; 602 unread); temporary `XDG_*` dirs
    under `/tmp/opencode` removed.
  - **Tests:** `tests/test_api.py` (discover success/404 with server
    message), `tests/test_cache.py` (forget feed/entries/pending,
    forget category and detach stale references), `tests/test_feedlist.py`
    (single/multi discovery + picker + background responsiveness,
    validation/discovery errors, add with default/existing/new category
    and rollback, edit feed prefill/cancel/no-op/rename/move/failure,
    category create/rename/delete and empty guard, delete confirmation
    with cache cleanup/failure, OPML default/custom/cancel/export/fs
    errors), `tests/test_app.py` (app_choose modal rendering/navigation/
    selection/cancel/quit), `tests/test_help.py` (new descriptions, no
    `(M8)` placeholder), and a local pty Checkpoint 8 test in
    `tests/test_app_pty.py` with extended fake server support for
    discover, feed/category CRUD, cascade-delete simulation and OPML
    export.  Full suite: `349 passed, 4 skipped`
    (`python3 -m pytest -q`).
  - **Open issues / notes for M9:** no M8 blockers known.  The
    add-feed category prompt resolves categories against a fresh
    `GET /v1/categories` in the worker, so a category created
    concurrently still matches; newly created categories are rolled
    back only when the following feed mutation fails.  Miniflux
    returns no category GET endpoint (only list/create/update/delete),
    which is why server verification checks the category list.  M9
    should add config keybinding redefinition/macros, `:source`/scripted
    commands, theming, performance work, crash-safety audit, MANUAL/
    README/man-page updates, and re-run the gated live integration
    suite; `feedlist.*` overrides and M8 action bindings already flow
    through the existing live keymap/help validation.

- **M9 polish, macros, docs (2026-12-30):**
  - **Macros:** config gained `[macros]` with case-sensitive per-character
    trigger sequences (`gN` means `g` then `N`) and comma-separated
    expansion key names validated through `normalize_key_name`; other
    sections remain case-insensitive via a case-preserving parser plus
    normalised option maps.  `App` buffers trigger prefixes, prioritises
    exact macro matches over normal bindings, replays buffered keys on
    prefix mismatch, lets `ESC` cancel a pending prefix, bypasses macros
    while prompts/confirmations/pickers are active, and guards recursive
    expansion at depth 16.  The live help screen lists a `Macros` section.
  - **Performance:** `char_width`/`display_width`/`sanitize_text` gained
    ASCII fast paths; 1,000-row formatting dropped from ~85 ms to ~10 ms
    and warm CLI startup measured ~132 ms median.
  - **Crash safety:** added pty coverage for an injected fatal screen
    exception (exit 1, one-line `miniread:` diagnostic, no traceback,
    alternate-screen and cursor restoration) alongside existing Terminal
    teardown tests.
  - **PTY robustness:** the pty test helper now reconstructs the visible
    VT/xterm screen from curses diff output (`_TerminalScreen`,
    `screen_text`, `wait_for_screen[_since]`); the OPML export test waits
    on the reconstructed screen so it no longer depends on contiguous raw
    diff bytes.
  - **Docs:** README/MANUAL updated to the implemented 0.1 behaviour;
    added validated roff man page `miniread.1`; pyproject classifier moved
    to beta.
  - **Live verification:** `tests/test_integration.py` 4/4 against
    `http://eber/miniflux` (read-only API surface, read/star mutation with
    restore, cache rebuild matching server counters).  Full local pty and
    unit suite passed.
