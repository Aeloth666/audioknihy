# Pomocník metadat pro Plex – Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Docker container on Unraid that tidies the Plex audiobook music library: it merges split CD albums into one, fixes authors, and fills covers, descriptions and author photos from databazeknih.cz. A Czech web page offers manual fixes.

**Architecture:** A Python service with these modules:
- **Book grouping:** builds books from track file paths using the same rules as the Android app's `BookGrouper`.
- **Matching:** matches books and authors against Databáze knih with a confidence score.
- **Writing:** writes to Plex through its HTTP API (merge, edit, lock, poster) and keeps the original values for revert.
- **State:** stored in SQLite under `/config`.
- **Web and schedule:** a FastAPI page with Jinja templates plus a background scheduler.

**Tech Stack:** Python 3.12, FastAPI, uvicorn, Jinja2, httpx, sqlite3 (stdlib), pytest, respx. The image is built by GitHub Actions to `ghcr.io/aeloth666/plex-pomocnik`. The plan also includes one small Kotlin change in the Android app.

**Spec:** `docs/superpowers/specs/2026-11-24-plex-pomocnik-design.md`

## Global Constraints

- Never write, rename or retag anything in the library folders. Plex is the only thing modified, through its API.
- Reads use paths from Plex (`Media.Part.file`). No volume mount of the library is needed.
- Databáze knih is called at most 1 request/s, and responses are cached in SQLite for 30 days. Use a browser User-Agent (the same string as `CoverSearch.BROWSER_UA` in the app).
- Uncertain matches are never written automatically. They go to the review list.
- Original values are stored before every write so each item can be reverted. Merges are not reverted.
- The first run is a survey only. Nothing is written until the user clicks „Zapsat jisté shody“. After that first confirmation, confident matches and merges of CD folders of one book run automatically.
- The web page is LAN-only with no login. It is not exposed through a reverse proxy.
- All UI text is in Czech. The look is dark, with large buttons and nothing glaringly bright.
- Listening positions must survive merges, both in Plex (`viewOffset`, `viewCount`) and in the Audioknihy app. Merging is not run in bulk until this is verified on one book.
- The code lives in `tools/plex-pomocnik/`, with a README in Czech and English and an Unraid template.

## Review Focus

1. **One Plex album contains tracks from several book folders.** Expect status `nelze_automaticky` with the folder list and no writes. Test: `test_mixed_album_is_never_written` (Task 7).
2. **Author folder like „Různí autoři“, „A a B“ or „A, B“, or files directly at the library root.** Expect no automatic artist change; the item goes to review. Test: `test_multi_author_folder_needs_review` (Task 2) and `test_root_files_have_no_author` (Task 1).
3. **Databáze knih is down, returns 403/429/5xx, or changes its HTML.** Expect the run to stop matching for that item with status `chyba_zdroje`, retried on the next run, and never stored as „nenalezeno“. Test: `test_source_error_is_not_not_found` (Task 3).
4. **The user picked a match by hand, then a later automatic run happens.** Expect the manual choice to be kept and never overwritten. Test: `test_manual_choice_survives_rerun` (Task 9).
5. **A Plex token expires or the server is unreachable during a run.** Expect the run to end with a visible error on the overview page and no partial edit recorded as done. Test: `test_plex_error_marks_run_failed` (Task 9).

---

## File structure

```
tools/plex-pomocnik/
  pyproject.toml, Dockerfile, unraid-template.xml, README.md, README.en.md
  pomocnik/
    books.py      – grouping tracks → books (folder rules, CD merge, author folder)
    names.py      – title cleaning, search variants, author matching, multi-author detection
    dbk.py        – Databáze knih: search/detail parsing, confidence score
    plex.py       – Plex HTTP client (PIN auth, sections, tracks, edit, merge, poster, positions)
    store.py      – SQLite: settings, items, originals, runs, http cache
    survey.py     – compares books with Plex albums/artists → per-book status
    apply.py      – executes merge / artist fix / metadata write / revert
    runner.py     – one run (survey → match → apply) + scheduler
    web.py        – FastAPI routes; templates/*.html; static/style.css
  tests/ (one test file per module, fixtures/ with saved HTML)
.github/workflows/plex-pomocnik.yml
app/src/main/java/cz/audioknihy/library/BookGrouper.kt  (Task 11)
```

---

### Task 1: Project skeleton + book grouping

**Files:** Create `tools/plex-pomocnik/pyproject.toml`, `pomocnik/__init__.py`, `pomocnik/books.py`, `tests/test_books.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) Track(rating_key: str, file: str, album_key: str, artist_key: str, index: int, view_offset: int = 0)`
  - `@dataclass Book(id: str, folder_name: str, author_folder: str | None, series_hint: str | None, tracks: list[Track])`, where `id` = the book folder path relative to the library root, with `/` separators.
  - `group_books(tracks: list[Track], roots: list[str]) -> list[Book]`. `roots` are the section's location paths. Books are sorted by id. Tracks within a book are sorted CD-number first, then by natural file-name order.

- [ ] **Step 1: Write failing tests** in `tests/test_books.py`:
  - `test_cd_folders_merge_into_one_book`: `/a/Rowlingová/HP7/CD1/01.mp3` and `/a/Rowlingová/HP7/CD2/01.mp3` with root `/a` give 1 book. Expected: `id == "Rowlingová/HP7"`, `author_folder == "Rowlingová"`, and track order is CD1/01 then CD2/01.
  - `test_disc_regex_variants`: `CD 2`, `Disk_3`, `disc-4` and `cd12` all count as disc folders (regex `^(cd|disk|disc)[ _-]*(\d+)$`, case-insensitive). `CD Extra` does not.
  - `test_series_folder_is_hint_not_author`: `/a/Kotleta/Spad/01 Kniha/x.mp3` gives `author_folder == "Kotleta"`, `series_hint == "Spad"` and `id == "Kotleta/Spad/01 Kniha"`.
  - `test_root_files_have_no_author`: `/a/x.mp3` gives `author_folder is None`.
  - `test_natural_order`: `2.mp3` sorts before `10.mp3`.
- [ ] **Step 2:** Run `cd tools/plex-pomocnik && python -m pytest tests/test_books.py -q`. Expected: FAIL (module missing).
- [ ] **Step 3:** Implement `books.py`. Normalise `\` to `/`. The longest matching root wins. Paths outside every root are ignored.
- [ ] **Step 4:** Run the same command. Expected: 5 passed.
- [ ] **Step 5:** Commit `feat(pomocnik): skeleton and book grouping`.

### Task 2: Names – cleaning and author matching

**Files:** Create `pomocnik/names.py`, `tests/test_names.py`

**Interfaces:**
- Produces:
  - `clean_title(title: str, author: str | None = None) -> str`
  - `search_variants(title: str, author: str | None = None) -> list[str]`. Both are ports of `CoverSearch.cleanTitle` and `searchVariants` in `app/src/main/java/cz/audioknihy/covers/CoverSearch.kt`, with the same regexes.
  - `fold(s: str) -> str`: strips diacritics (NFD, then removes combining marks) and lowercases.
  - `author_matches(author: str | None, people: str) -> bool`: true if any author word of 3 or more characters is contained in `fold(people)`.
  - `is_multi_author(folder: str) -> bool`: true for „Různí autoři“, „Various“, „kolektiv“, names joined with „ a “, „ & “ or „, “.
  - `title_similarity(a: str, b: str) -> float`: a value in 0..1, computed as `difflib.SequenceMatcher` on `fold(clean_title(...))`.

- [ ] **Step 1: Write failing tests:**
  - Copy the app's cases from `CoversTest.clean_title_strips_numbering_and_narrator` and `search_variants_full_title_first_then_parts` verbatim, translated to Python asserts.
  - `test_author_matches_ignores_diacritics`: `author_matches("Frantisek Kotleta", "2025, František Kotleta (p)")` is true; `author_matches("Karel Čapek", "Jan Novák")` is false.
  - `test_multi_author_folder_needs_review`: `is_multi_author` is true for `"Různí autoři"`, `"Kotleta a Žamboch"` and `"Pratchett, Gaiman"`; false for `"František Kotleta"`.
  - `test_title_similarity`: `title_similarity("01 - Kyberpunková swingers party (čte X)", "Kyberpunková swingers party") >= 0.95`.
- [ ] **Step 2:** Run `python -m pytest tests/test_names.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement `names.py`.
- [ ] **Step 4:** Run the same command. Expected: all pass.
- [ ] **Step 5:** Commit `feat(pomocnik): title cleaning and author matching`.

### Task 3: Databáze knih client

**Files:** Create `pomocnik/dbk.py`, `tests/test_dbk.py`, `tests/fixtures/dbk_search_books.html`, `dbk_book.html`, `dbk_search_authors.html`, `dbk_author.html`

**Interfaces:**
- Consumes: `names.author_matches`, `names.title_similarity`, `names.search_variants`
- Produces:
  - `@dataclass BookCandidate(url: str, title: str, people: str, cover: str, score: float)`
  - `@dataclass BookDetail(url: str, title: str, cover: str | None, description: str | None, year: int | None, genres: list[str], series: str | None, series_no: int | None)`
  - `@dataclass AuthorCandidate(url: str, name: str, photo: str | None, score: float)`
  - `@dataclass AuthorDetail(url: str, name: str, photo: str | None, bio: str | None)`
  - `class SourceError(Exception)`, raised on network errors and on 403, 429 or 5xx.
  - `class Dbk(http: httpx.Client, cache: store.HttpCache | None, base="https://www.databazeknih.cz", min_interval=1.0)` with these methods:
    - `search_books(title, author) -> list[BookCandidate]`: tries `search_variants` in order and stops at the first variant with hits. Results are sorted by score, descending.
    - `book(url) -> BookDetail`
    - `search_authors(name) -> list[AuthorCandidate]`
    - `author(url) -> AuthorDetail`
  - Constants `CONFIDENT = 0.85`, `CANDIDATE_MIN = 0.4`.
  - Score is `0.6 * title_similarity + 0.4 * (1 if author_matches else 0)`.
  - Covers use the `bmid_` variant when a HEAD request on it returns 200 with an `image/*` content type and no redirect. Otherwise the small image is used.

- [ ] **Step 1: Save live fixtures.** Use `curl` with the browser User-Agent:
  - `/vyhledavani/knihy?q=swingers party`
  - the page of „Kyberpunková swingers party“ (`/prehled-knihy/...-569477`)
  - the author search for „Kotleta“
  - the Kotleta author page

  Find the author search URL and the detail-page markup (description, year, genres, series and number, author photo, bio) by reading the saved HTML. Write the selectors down as module constants.
- [ ] **Step 2: Write failing tests** with respx serving the fixtures:
  - `test_search_books_scores_author_match_highest`: for (`"Kyberpunková swingers party"`, `"František Kotleta"`), the first candidate's title is `"Kyberpunková swingers party"` and its score is at least `CONFIDENT`.
  - `test_book_detail_fields`: `cover` ends with `kyberpunkova-swingers-party.jpg` (or the `bmid_` variant), `description` is non-empty, `year == 2025`, and `genres` is non-empty. Assert the series fields only if the fixture shows them.
  - `test_author_detail_has_photo_and_bio`.
  - `test_source_error_is_not_not_found`: a 429 response raises `SourceError`, and an empty results page returns `[]`.
  - `test_rate_limit`: two calls with `min_interval=0.2` take at least 0.2 s.
- [ ] **Step 3:** Run `python -m pytest tests/test_dbk.py -q`. Expected: FAIL.
- [ ] **Step 4:** Implement `dbk.py`. Parse with regex or `html.parser`; no heavy dependency.
- [ ] **Step 5:** Run the same command. Expected: all pass.
- [ ] **Step 6:** Commit `feat(pomocnik): Databáze knih client`.

### Task 4: Store

**Files:** Create `pomocnik/store.py`, `tests/test_store.py`

**Interfaces:**
- Produces `class Store(path: str)`, which creates its tables on open. It provides:
  - `get_setting(key) -> str | None` and `set_setting(key, value)`. Keys used: `token`, `client_id`, `server_url`, `section_key`, `confirmed` (`"1"` after the first confirmation).
  - `upsert_item(item: Item)`, `items(status: str | None = None) -> list[Item]` and `item(book_id) -> Item | None`.
  - `@dataclass Item(book_id, kind: Literal["book","author"], status: str, match_url: str | None, manual: bool, candidates_json: str, originals_json: str | None, message: str | None, updated_at: float)`
  - Statuses: `nove`, `jiste`, `ke_kontrole`, `nenalezeno`, `nelze_automaticky`, `chyba_zdroje`, `hotovo`, `preskoceno`.
  - `start_run() -> int`, `finish_run(id, ok: bool, message: str)` and `last_run() -> dict | None`.
  - `class HttpCache(store, ttl_days=30)` with `get(url) -> str | None` and `put(url, body)`.

- [ ] **Step 1: Write failing tests:** round-trip of a setting; upsert then read an item; `items("ke_kontrole")` filters by status; the HttpCache entry expires after the TTL (inject `now`); a run that is never finished is reported as unfinished.
- [ ] **Step 2:** Run `python -m pytest tests/test_store.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement `store.py` with stdlib `sqlite3`, WAL mode, a single connection and a lock.
- [ ] **Step 4:** Run the same command. Expected: all pass.
- [ ] **Step 5:** Commit `feat(pomocnik): SQLite store`.

### Task 5: Plex client

**Files:** Create `pomocnik/plex.py`, `tests/test_plex.py`

**Interfaces:**
- Produces `class Plex(http: httpx.Client, client_id: str)` with these methods:
  - Auth: `start_pin() -> (pin_id, code)`, `check_pin(pin_id) -> str | None`. Discovery: `servers(token) -> list[(name, url)]`, using the same local → remote → relay probe order as `ServerConnector.kt`.
  - `connect(url, token)`
  - `music_sections() -> list[(key, title, locations)]`
  - `tracks(section) -> list[books.Track]`: `/library/sections/{k}/all?type=10`, paged 500 at a time. Fills `index`, `view_offset`, and `parentRatingKey`/`grandparentRatingKey`.
  - `albums(section) -> dict[key, {title, artist_key}]` and `artists(section) -> dict[key, title]`
  - `merge(target_key, other_keys: list[str])`: `PUT /library/metadata/{target}/merge?ids=a,b`.
  - `edit(section, key, type_: int, fields: dict[str, str|int|list[str]], lock: bool = True)`: `PUT /library/sections/{s}/all?type={8|9}&id={key}&title.value=…&title.locked=1…`. Genres are sent as `genre[i].tag.tag`.
  - `set_poster(key, url)`: `POST /library/metadata/{key}/posters?url=…`, then locks `thumb`.
  - `metadata(key) -> dict`
  - `set_position(track_key, offset_ms)`: through `/:/timeline`, the same parameters as the app's `PlexClient.timeline`.
  - `class PlexError(Exception)`

- [ ] **Step 1: Write failing tests** with respx:
  - `test_tracks_paging`: 2 pages, 501 tracks in total.
  - `test_edit_builds_locked_fields`: the query contains `title.value=X`, `title.locked=1`, `summary.locked=1` and `genre%5B0%5D.tag.tag=Sci-fi`.
  - `test_merge_url`: `PUT /library/metadata/10/merge?ids=11%2C12`.
  - `test_401_raises_plex_error`.
- [ ] **Step 2:** Run `python -m pytest tests/test_plex.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement `plex.py`. Every request sends `X-Plex-Token`, `X-Plex-Client-Identifier`, `X-Plex-Product: Plex Pomocnik` and `Accept: application/json`.
- [ ] **Step 4:** Run the same command. Expected: all pass.
- [ ] **Step 5:** Commit `feat(pomocnik): Plex client`.

### Task 6: Live API check (spike, no bulk writes)

**Files:** Create `tools/plex-pomocnik/scripts/probe.py`, plus a note in `tools/plex-pomocnik/docs/plex-api-notes.md`

**Purpose:** Confirm the Plex behaviour that the spec leaves to the builder, on one book only, before Task 7 relies on it.

- [ ] **Step 1:** `probe.py --url … --token … --book "<relative folder>"` prints the book's albums, artists, track ratingKeys and viewOffsets. It is read-only.
- [ ] **Step 2:** Run it on the user's server for Harry Potter 7 (CD1–CD3). The token comes from the web login (Task 9), or the user pastes it into their own terminal; never into chat. Record the output in the notes file.
- [ ] **Step 3:** Ask the user before running it, because it is a live write. Then run `probe.py --merge` on that book only. It merges the albums and prints the same data again.
- [ ] **Step 4:** Record the answers in `plex-api-notes.md`:
  - Do track ratingKeys stay the same?
  - Are viewOffsets kept?
  - What is the play order after the merge (disc numbers or index)?
  - How do you move an album to another artist: does an artist merge work, and does editing the album's `parentTitle` work?
  - Do locked fields survive a library refresh?
- [ ] **Step 5:** Check that the Audioknihy app still plays HP7 and keeps its position. If track keys changed, add `set_position` migration to Task 7 and the app fix to Task 11. Record this as a ledger ruling.
- [ ] **Step 6:** Commit `docs(pomocnik): verified Plex API behaviour`.

### Task 7: Survey and apply

**Files:** Create `pomocnik/survey.py`, `pomocnik/apply.py`, `tests/test_survey.py`, `tests/test_apply.py`

**Interfaces:**
- Consumes: `books.group_books`, `names.is_multi_author`, `plex.Plex`, `store.Store`, `dbk.Dbk`, and the facts in `plex-api-notes.md`.
- Produces:
  - `@dataclass BookState(book: Book, album_keys: set[str], artist_keys: set[str], mixed_album: bool, needs_merge: bool, needs_artist_fix: bool)`. `mixed_album` is true when any of its albums also holds tracks from another book.
  - `survey(books, albums, artists) -> list[BookState]`
  - `summary(states) -> dict`, with the keys `knihy`, `rozdelene`, `bez_autora`, `bez_obalu` and `nelze`.
  - `apply_book(state, detail: BookDetail, plex, store, allow_merge: bool) -> None`
  - `apply_author(artist_key, detail: AuthorDetail, plex, store) -> None`
  - `revert(book_id, plex, store) -> None`

- [ ] **Step 1: Write failing tests** with a fake `Plex` that records calls:
  - `test_split_book_detected`: 3 albums for one folder gives `needs_merge`.
  - `test_mixed_album_is_never_written`: `apply_book` on a mixed state makes no Plex calls and sets the status to `nelze_automaticky`, with a message listing the folders.
  - `test_merge_then_edit_then_poster_order`: the calls are, in order: merge into the lowest-CD album, then edit type 9 with the title, summary, year, genres and titleSort, then the poster.
  - `test_series_sort_and_summary`: series „Spad“ number 3 gives `titleSort == "Spad 03 Název"` and a summary starting with `"Série: Spad, díl 3\n\n"`.
  - `test_originals_saved_before_write`: `originals_json` holds the previous title and summary.
  - `test_no_merge_when_not_allowed`.
  - `test_revert_restores_fields`.
  - If Task 6 found that keys change: `test_positions_migrated_after_merge`.
- [ ] **Step 2:** Run `python -m pytest tests/test_survey.py tests/test_apply.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement both modules. For the artist fix, use the mechanism recorded in Task 6. If no safe mechanism exists, set `ke_kontrole` with the message „autora nelze přesunout automaticky“.
- [ ] **Step 4:** Run the same command. Expected: all pass.
- [ ] **Step 5:** Commit `feat(pomocnik): survey and apply`.

### Task 8: Runner and scheduler

**Files:** Create `pomocnik/runner.py`, `tests/test_runner.py`

**Interfaces:**
- Produces:
  - `run_once(ctx: Context, write: bool) -> None`, where `Context(plex, store, dbk)`. It loads tracks, groups and surveys them, then for every book that is not `hotovo`, `manual` or `preskoceno`:
    1. it matches the book (`jiste` if the score is at least `CONFIDENT`; `ke_kontrole` if candidates are at least `CANDIDATE_MIN`; otherwise `nenalezeno`);
    2. it handles the book's author the same way;
    3. if `write` is set, it applies the `jiste` items (merges only when `confirmed == "1"`).
  - `Scheduler(ctx)`: a thread that runs `run_once(write=confirmed)` daily at 04:00. Every 15 min it checks `/library/sections/{k}/recentlyAdded`, or the max `addedAt`, and runs for new books only.

- [ ] **Step 1: Write failing tests:**
  - `test_first_run_writes_nothing` (`confirmed` unset, so the fake Plex gets no write calls).
  - `test_confident_written_after_confirm`.
  - `test_uncertain_goes_to_review`.
  - `test_source_error_marks_item_and_continues`.
- [ ] **Step 2:** Run `python -m pytest tests/test_runner.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement `runner.py`.
- [ ] **Step 4:** Run the same command. Expected: all pass.
- [ ] **Step 5:** Commit `feat(pomocnik): runner and scheduler`.

### Task 9: Web page

**Files:** Create `pomocnik/web.py`, `pomocnik/templates/{base,login,section,overview,list,item}.html`, `pomocnik/static/style.css`, `tests/test_web.py`

**Interfaces:**
- Consumes: `runner`, `store`, `plex`, `dbk`, `apply.revert`
- Produces: the FastAPI `app` with these routes:

  | Route | Purpose |
  |---|---|
  | `GET /` | Overview: last run, `summary`, buttons „Spustit teď“ and „Zapsat jisté shody“ (the latter only while unconfirmed) |
  | `GET/POST /prihlaseni` | PIN code shown plus polling, then server choice |
  | `GET/POST /knihovna` | Music section choice |
  | `GET /seznam/{status}` | List of items with that status |
  | `GET /polozka/{id}` | Candidates with cover, title, author and year; search form |
  | `POST /polozka/{id}/pouzit` (url) | Use a candidate |
  | `POST /polozka/{id}/preskocit` | Skip the item |
  | `POST /polozka/{id}/hledat` (q) | Search again |
  | `POST /polozka/{id}/vratit` | Revert the item |
  | `POST /spustit` | Start a run |
  | `POST /potvrdit` | Set `confirmed=1` and run with `write=True` |

  „Použít“ sets `manual=True` and applies immediately.

- [ ] **Step 1: Write failing tests** with FastAPI TestClient and fakes:
  - `test_overview_shows_counts`.
  - `test_redirects_to_login_without_token`.
  - `test_manual_choice_survives_rerun`.
  - `test_plex_error_marks_run_failed`: the fake raises `PlexError` mid-run, the overview shows „Poslední běh selhal“, and no item is `hotovo`.
  - `test_confirm_sets_flag`.
- [ ] **Step 2:** Run `python -m pytest tests/test_web.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement the routes and templates. Styling: dark background `#15140f`, text `#ece6d6`, accent from the app's CLOTH palette (`ui/theme/Theme.kt`), buttons at least 48 px tall, and a usable layout at phone width.
- [ ] **Step 4:** Run the same command. Expected: all pass.
- [ ] **Step 5:** Commit `feat(pomocnik): web page`.

### Task 10: Packaging

**Files:** Create `tools/plex-pomocnik/Dockerfile`, `unraid-template.xml`, `README.md` (cs), `README.en.md`, `.github/workflows/plex-pomocnik.yml`, `pomocnik/__main__.py`

**Interfaces:**
- Produces:
  - Image `ghcr.io/aeloth666/plex-pomocnik:latest` that serves on port `8765` and uses volume `/config`. Env `TZ` defaults to `Europe/Prague`.
  - The workflow builds and pushes on changes under `tools/plex-pomocnik/**`.
- The Unraid template includes `<WebUI>http://[IP]:[PORT:8765]/</WebUI>`, an icon (`art/icon-512.png` raw GitHub URL), the port 8765 mapping, `/config` → `/mnt/user/appdata/plex-pomocnik` and `TZ`. The user wants the web UI reachable from the Unraid Docker menu.
- [ ] **Step 1:** Run `docker build tools/plex-pomocnik -t pomocnik:test`. Expected: success. Then `docker run --rm pomocnik:test python -m pytest -q`. Expected: all pass. If Docker is unavailable locally, rely on the workflow run instead.
- [ ] **Step 2:** The READMEs cover:
  - what it does,
  - installing on Unraid (Docker → Add Container → template URL),
  - the first run is a survey, then the confirmation,
  - it never touches files,
  - LAN only.
- [ ] **Step 3:** Commit `build(pomocnik): docker image, Unraid template, README`.

### Task 11: Audioknihy app – album title for merged CD books

**Files:** Modify `app/src/main/java/cz/audioknihy/library/BookGrouper.kt` (`toBook`) and `app/src/test/java/cz/audioknihy/library/BookGrouperTest.kt`

**Interfaces:**
- Consumes: the existing `PlexTrack.parentTitle` and `parentRatingKey` (album).
- Produces: `Book.title`. When all tracks of the book share one album key, `Book.title` is the album title, also for CD-split folders. Otherwise it stays the folder name, as now.

- [ ] **Step 1: Write failing tests:**
  - `cd_book_in_single_album_uses_album_title`: tracks in `HP7/CD1` and `HP7/CD2`, both with album key `"10"` and album title `"Harry Potter a relikvie smrti"`, give that title.
  - `cd_book_across_albums_keeps_folder_name`.
- [ ] **Step 2:** Run `./gradlew -q :app:testDebugUnitTest --tests "cz.audioknihy.library.*"`. Expected: FAIL.
- [ ] **Step 3:** Implement the change in `toBook`.
- [ ] **Step 4:** Run the same command, then the full `:app:testDebugUnitTest`. Expected: all pass.
- [ ] **Step 5:** If Task 6 found that track keys change: make local progress resolve by `(book id, file path)` when the stored `trackRatingKey` is missing, with a test `progress_survives_track_key_change`.
- [ ] **Step 6:** Bump the app version, then commit `feat(app): show Plex album title for merged CD books`.

### Task 12: Rollout on the user's server

- [ ] **Step 1:** Deploy over SSH (`ssh <unraid>`, key already authorised): copy the template to `/boot/config/plugins/dockerMan/templates-user/my-plex-pomocnik.xml` and start the container with the matching `docker run` (same name, port, volume and image as the template), so it appears in the Unraid Docker tab with its WebUI link. The user then opens `http://<unraid-ip>:8765`, logs in and picks the audiobook library.
- [ ] **Step 2:** The survey runs. Report the `summary` numbers to the user.
- [ ] **Step 3:** HP7 should already be merged from Task 6. Check that the app shows one book with the Databáze knih title, plays, and keeps its position.
- [ ] **Step 4:** The user clicks „Zapsat jisté shody“. After the run, report the counts for `hotovo`, `ke_kontrole`, `nenalezeno` and `nelze_automaticky`.
- [ ] **Step 5:** Release the app (signed APK, GitHub release) and push to GitHub with the usual sanitized-worktree process.
