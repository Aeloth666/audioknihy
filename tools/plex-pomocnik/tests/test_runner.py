import threading

from pomocnik import runner
from pomocnik.books import Track
from pomocnik.dbk import AuthorCandidate, AuthorDetail, BookCandidate, BookDetail, SourceError
from pomocnik.plex import PlexError
from pomocnik.store import Item, Store

ROOT = "/m"
WRITES = ("merge", "edit", "set_poster", "set_position")


class FakePlex:
    def __init__(self, tracks, albums, artists, fail_on=None, added=(), fail_key=None,
                 fail_status=None):
        self._tracks, self._albums, self._artists = tracks, albums, artists
        self.calls = []
        self.fail_on = fail_on
        self.fail_key = fail_key  # selže jen zápis do této položky (None = do každé)
        self.fail_status = fail_status
        self.added = list(added)

    def music_sections(self):
        return [("3", "Audioknihy", [ROOT])]

    def tracks(self, section):
        return list(self._tracks)

    def albums(self, section):
        return self._albums

    def artists(self, section):
        return self._artists

    def metadata(self, key):
        return {}

    def children(self, key):
        return []

    def recently_added(self, section, since):
        return [t for t in self.added if t.added_at > since]

    def _w(self, call):
        self.calls.append(call)
        if self.fail_on == call[0] and self.fail_key in (None, call[1]):
            raise PlexError(f"{call[0]}: HTTP {self.fail_status or 500}", status=self.fail_status)

    def merge(self, target, others):
        self._w(("merge", target, list(others)))

    def edit(self, section, key, type_, fields, lock=True, remove_genres=None):
        self._w(("edit", key, type_))

    def set_poster(self, key, url):
        self._w(("set_poster", key, url))

    def set_position(self, key, offset):
        self._w(("set_position", key, offset))

    @property
    def writes(self):
        return [c for c in self.calls if c[0] in WRITES]


class FakeDbk:
    def __init__(self, books=None, authors=None, error_for=()):
        self.books = books or {}
        self.authors = authors or {}
        self.error_for = set(error_for)
        self.searched = []

    def search_books(self, title, author):
        self.searched.append(title)
        if title in self.error_for:
            raise SourceError("HTTP 429")
        return self.books.get(title, [])

    def book(self, url):
        return BookDetail(url, "Titul", "http://c/x.jpg", "Popis", 2001, ["Fantasy"])

    def search_authors(self, name):
        if name in self.error_for:
            raise SourceError("HTTP 429")
        return self.authors.get(name, [])

    def author(self, url):
        return AuthorDetail(url, "A", "http://p/a.jpg", "Bio")


def cand(url, score, title="T"):
    return BookCandidate(url, title, "A", "http://c/s.jpg", score)


def acand(url, score):
    return AuthorCandidate(url, "A", None, score)


def trk(rk, path, album="a1", artist="r1"):
    return Track(rk, f"{ROOT}/{path}", album, artist, 0, 0)


def make(tmp_path, dbk, plex=None, confirmed=None, tracks=None, artists=None, verified=None):
    store = Store(str(tmp_path / "p.db"))
    store.set_setting("section_key", "3")
    if confirmed is not None:
        store.set_setting("confirmed", confirmed)
    if verified is not None:
        store.set_setting("merge_verified", verified)
    tracks = tracks if tracks is not None else [trk("1", "Rowling/Kniha/01.mp3")]
    plex = plex or FakePlex(tracks, {"a1": {"title": "K", "artist_key": "r1", "thumb": None}},
                            artists or {"r1": "Rowling"})
    return runner.Context(plex, store, dbk), plex, store


def confident_dbk():
    return FakeDbk(books={"Kniha": [cand("http://b/1", 0.95)]},
                   authors={"Rowling": [acand("http://a/1", 1.0)]})


def test_first_run_writes_nothing(tmp_path):
    ctx, plex, store = make(tmp_path, confident_dbk())  # confirmed unset
    runner.run_once(ctx, write=False)
    assert plex.writes == []
    assert store.item("Rowling/Kniha").status == "jiste"
    assert store.item("Rowling/Kniha").match_url == "http://b/1"
    assert store.item("artist:r1").status == "jiste"
    assert store.last_run()["ok"] is True


def test_confident_written_after_confirm(tmp_path):
    ctx, plex, store = make(tmp_path, confident_dbk(), confirmed="1")
    runner.run_once(ctx, write=True)
    assert any(c[0] == "edit" and c[2] == 9 for c in plex.writes)
    assert any(c[0] == "edit" and c[2] == 8 for c in plex.writes)
    assert store.item("Rowling/Kniha").status == "hotovo"
    assert store.item("artist:r1").status == "hotovo"


def test_uncertain_goes_to_review(tmp_path):
    dbk = FakeDbk(books={"Kniha": [cand("http://b/1", 0.6)]},
                  authors={"Rowling": [acand("http://a/1", 0.8)]})
    ctx, plex, store = make(tmp_path, dbk, confirmed="1")
    runner.run_once(ctx, write=True)
    assert plex.writes == []
    it = store.item("Rowling/Kniha")
    assert it.status == "ke_kontrole" and "http://b/1" in it.candidates_json
    assert store.item("artist:r1").status == "ke_kontrole"


def test_not_found(tmp_path):
    ctx, plex, store = make(tmp_path, FakeDbk(books={"Kniha": [cand("u", 0.1)]}))
    runner.run_once(ctx, write=True)
    assert store.item("Rowling/Kniha").status == "nenalezeno"
    assert store.item("artist:r1").status == "nenalezeno"


def test_source_error_marks_item_and_continues(tmp_path):
    tracks = [trk("1", "Rowling/Kniha/01.mp3"), trk("2", "Rowling/Druha/01.mp3", "a2")]
    dbk = FakeDbk(books={"Druha": [cand("http://b/2", 0.95)]}, error_for={"Kniha"})
    ctx, plex, store = make(tmp_path, dbk, confirmed="1", tracks=tracks)
    runner.run_once(ctx, write=True)
    bad = store.item("Rowling/Kniha")
    assert bad.status == "chyba_zdroje" and bad.message
    assert store.item("Rowling/Druha").status == "hotovo"


def test_author_source_error(tmp_path):
    ctx, plex, store = make(tmp_path, FakeDbk(books={"Kniha": [cand("u", 0.95)]}, error_for={"Rowling"}))
    runner.run_once(ctx, write=False)
    assert store.item("artist:r1").status == "chyba_zdroje"
    assert store.item("Rowling/Kniha").status == "jiste"


def test_skips_manual_hotovo_preskoceno(tmp_path):
    tracks = [trk("1", "A/B1/01.mp3"), trk("2", "A/B2/01.mp3", "a2"), trk("3", "A/B3/01.mp3", "a3")]
    dbk = FakeDbk()
    ctx, plex, store = make(tmp_path, dbk, tracks=tracks, artists={"r1": "A"})
    for bid, status, manual in (("A/B1", "hotovo", False), ("A/B2", "preskoceno", False),
                                ("A/B3", "ke_kontrole", True)):
        store.upsert_item(Item(bid, "book", status, None, manual, "[]", None, None, 0))
    runner.run_once(ctx, write=True)
    assert dbk.searched == []
    assert store.item("A/B3").status == "ke_kontrole"


def test_mixed_album_not_queried(tmp_path):
    tracks = [trk("1", "A/B1/01.mp3", "a1"), trk("2", "A/B2/01.mp3", "a1")]
    dbk = FakeDbk()
    ctx, plex, store = make(tmp_path, dbk, confirmed="1", tracks=tracks, artists={"r1": "A"})
    runner.run_once(ctx, write=True)
    assert dbk.searched == []
    assert store.item("A/B1").status == "nelze_automaticky"
    assert plex.writes == []


def test_multi_author_folder_skips_author_step(tmp_path):
    tracks = [trk("1", "Různí autoři/Kniha/01.mp3")]
    ctx, plex, store = make(tmp_path, FakeDbk(), tracks=tracks, artists={"r1": "Různí autoři"})
    runner.run_once(ctx, write=False)
    assert [i.book_id for i in store.items() if i.kind == "author"] == []


def test_plex_error_aborts_run_and_not_hotovo(tmp_path):
    plex = FakePlex([trk("1", "Rowling/Kniha/01.mp3")],
                    {"a1": {"title": "K", "artist_key": "r1", "thumb": None}},
                    {"r1": "Rowling"}, fail_on="edit")
    ctx, _, store = make(tmp_path, confident_dbk(), plex=plex, confirmed="1")
    try:
        runner.run_once(ctx, write=True)
        raised = False
    except PlexError:
        raised = True
    assert raised
    run = store.last_run()
    assert run["ok"] is False and run["finished_at"] is not None
    assert store.item("Rowling/Kniha").status != "hotovo"
    assert ctx.lock.acquire(blocking=False)  # lock released
    ctx.lock.release()


def test_merged_artists_shared_across_books(tmp_path):
    tracks = [trk("1", "Rowling/B1/01.mp3", "a1", "rx"), trk("2", "Rowling/B2/01.mp3", "a2", "rx"),
              trk("3", "Rowling/B0/01.mp3", "a3", "r1")]
    albums = {k: {"title": "K", "artist_key": ak, "thumb": None}
              for k, ak in (("a1", "rx"), ("a2", "rx"), ("a3", "r1"))}
    plex = FakePlex(tracks, albums, {"r1": "Rowling", "rx": "Neznamy"})
    dbk = FakeDbk(books={"B1": [cand("u1", 0.95)], "B2": [cand("u2", 0.95)]})
    ctx, _, store = make(tmp_path, dbk, plex=plex, confirmed="1", verified="1")
    runner.run_once(ctx, write=True)
    artist_merges = [c for c in plex.writes if c[0] == "merge" and c[1] == "r1"]
    assert len(artist_merges) == 1


# -- final fix 1: merge gate ---------------------------------------------------
def split_setup(tmp_path, verified=None):
    tracks = [trk("1", "Rowling/Kniha/CD1/01.mp3", "a1"), trk("2", "Rowling/Kniha/CD2/01.mp3", "a2"),
              trk("3", "Rowling/Jina/01.mp3", "a3")]
    albums = {k: {"title": "K", "artist_key": "r1", "thumb": None} for k in ("a1", "a2", "a3")}
    plex = FakePlex(tracks, albums, {"r1": "Rowling"})
    dbk = FakeDbk(books={"Kniha": [cand("http://b/1", 0.95)], "Jina": [cand("http://b/3", 0.95)]})
    return make(tmp_path, dbk, plex=plex, confirmed="1", verified=verified)


def test_confirmed_but_unverified_run_writes_metadata_only(tmp_path):
    from pomocnik import apply
    ctx, plex, store = split_setup(tmp_path)
    runner.run_once(ctx, write=True)
    assert not [c for c in plex.writes if c[0] == "merge"]
    assert not [c for c in plex.writes if c[0] == "edit" and c[1] == "a1"]
    split = store.item("Rowling/Kniha")
    assert split.status == "jiste" and split.message == apply.MSG_NO_MERGE
    assert ("edit", "a3", 9) in plex.writes
    assert store.item("Rowling/Jina").status == "hotovo"


def test_verified_run_merges_albums(tmp_path):
    ctx, plex, store = split_setup(tmp_path, verified="1")
    runner.run_once(ctx, write=True)
    assert ("merge", "a1", ["a2"]) in plex.writes
    assert store.item("Rowling/Kniha").status == "hotovo"


def test_artist_merge_needs_verification(tmp_path):
    tracks = [trk("1", "Rowling/B1/01.mp3", "a1", "rx"), trk("3", "Rowling/B0/01.mp3", "a3", "r1")]
    albums = {k: {"title": "K", "artist_key": ak, "thumb": None} for k, ak in (("a1", "rx"), ("a3", "r1"))}
    plex = FakePlex(tracks, albums, {"r1": "Rowling", "rx": "Neznamy"})
    dbk = FakeDbk(books={"B1": [cand("u1", 0.95)]})
    ctx, _, store = make(tmp_path, dbk, plex=plex, confirmed="1")
    runner.run_once(ctx, write=True)
    assert not [c for c in plex.writes if c[0] == "merge"]
    assert store.item("Rowling/B1").status != "hotovo"


def test_merges_allowed_needs_both_flags(tmp_path):
    store = Store(str(tmp_path / "p.db"))
    assert not runner.merges_allowed(store)
    store.set_setting("merge_verified", "1")
    assert not runner.merges_allowed(store)  # first-run survey gate still holds
    store.set_setting("confirmed", "1")
    assert runner.merges_allowed(store)


def test_already_running_returns_immediately(tmp_path):
    ctx, plex, store = make(tmp_path, FakeDbk())
    assert ctx.lock.acquire(blocking=False)
    try:
        assert runner.run_once(ctx, write=False) == runner.ALREADY_RUNNING
    finally:
        ctx.lock.release()
    assert store.last_run() is None


def test_only_books_filter(tmp_path):
    tracks = [trk("1", "A/B1/01.mp3"), trk("2", "A/B2/01.mp3", "a2")]
    dbk = FakeDbk()
    ctx, plex, store = make(tmp_path, dbk, tracks=tracks, artists={"r1": "A"})
    runner.run_once(ctx, write=False, only_books={"A/B2"})
    assert dbk.searched == ["B2"]


# -- scheduler ---------------------------------------------------------------
def local_epoch(y, mo, d, h, mi=0):
    import datetime as dt
    return dt.datetime(y, mo, d, h, mi).timestamp()


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def test_daily_run_at_four_with_confirmed_flag(tmp_path):
    ctx, plex, store = make(tmp_path, confident_dbk(), confirmed="1")
    clock = Clock(local_epoch(2026, 11, 27, 3, 50))
    sch = runner.Scheduler(ctx, now=clock, sleep=lambda s: None)
    sch.tick()
    assert store.last_run() is None
    clock.t = local_epoch(2026, 11, 27, 4, 1)
    sch.tick()
    assert store.last_run()["ok"] is True
    assert plex.writes  # confirmed -> write
    first = store.last_run()["id"]
    clock.t = local_epoch(2026, 11, 27, 4, 5)
    sch.tick()
    assert store.last_run()["id"] == first  # not twice the same day
    clock.t = local_epoch(2026, 11, 28, 4, 1)
    sch.tick()
    assert store.last_run()["id"] != first


def test_scheduled_run_without_confirm_writes_nothing(tmp_path):
    ctx, plex, store = make(tmp_path, confident_dbk())
    clock = Clock(local_epoch(2026, 11, 27, 3, 59))
    sch = runner.Scheduler(ctx, now=clock, sleep=lambda s: None)
    sch.tick()
    clock.t = local_epoch(2026, 11, 27, 4, 0)
    sch.tick()
    assert plex.writes == []
    assert store.item("Rowling/Kniha").status == "jiste"


def test_new_books_checked_every_15_minutes(tmp_path):
    new = Track("9", f"{ROOT}/A/Nova/01.mp3", "a9", "r1", 0, 0, added_at=2000)
    tracks = [trk("1", "A/Stara/01.mp3"), new]
    plex = FakePlex(tracks, {}, {"r1": "A"}, added=[new])
    dbk = FakeDbk()
    ctx, _, store = make(tmp_path, dbk, plex=plex)
    clock = Clock(local_epoch(2026, 11, 27, 10, 0))
    sch = runner.Scheduler(ctx, now=clock, sleep=lambda s: None)
    sch.tick()  # baseline
    assert dbk.searched == []
    clock.t += 14 * 60
    sch.tick()
    assert dbk.searched == []
    sch._since = 1000  # simulate baseline before new book was added
    clock.t += 2 * 60
    sch.tick()
    assert dbk.searched == ["Nova"]
    assert sch._since == 2000


def test_scheduler_survives_errors_and_stops(tmp_path):
    plex = FakePlex([], {}, {})
    def boom(*a):
        raise PlexError("down")
    plex.music_sections = boom
    ctx, _, store = make(tmp_path, FakeDbk(), plex=plex)
    clock = Clock(local_epoch(2026, 11, 27, 4, 0))
    sch = runner.Scheduler(ctx, now=clock, sleep=lambda s: None)
    sch.tick()  # must not raise
    ev = threading.Event()
    sch2 = runner.Scheduler(ctx, now=clock, sleep=lambda s: ev.set())
    sch2.start()
    assert ev.wait(2)
    sch2.stop()
    sch2.join(2)
    assert not sch2.is_alive()


# -- průběh, souhrn, stav jedné knihy (Task 9) -------------------------------
def test_progress_reports_done_total_and_current(tmp_path):
    tracks = [trk("1", "Rowling/Kniha/01.mp3"), trk("2", "Rowling/Druha/01.mp3", album="a2")]
    seen = []

    class SpyDbk(FakeDbk):
        def search_books(self, title, author):
            p = ctx.progress
            seen.append((p.running, p.done, p.total, p.current))
            return super().search_books(title, author)

    ctx, plex, store = make(tmp_path, SpyDbk(), tracks=tracks)
    plex._albums = {"a1": {"title": "K", "artist_key": "r1", "thumb": None},
                    "a2": {"title": "D", "artist_key": "r1", "thumb": None}}
    assert ctx.progress.running is False
    runner.run_once(ctx, write=False)
    assert [s[:3] for s in seen] == [(True, 0, 2), (True, 1, 2)]
    assert {s[3] for s in seen} == {"Kniha", "Druha"}
    p = ctx.progress
    assert (p.running, p.done, p.total, p.current) == (False, 2, 2, "")


def test_progress_cleared_after_failed_run(tmp_path):
    ctx, plex, store = make(tmp_path, confident_dbk(),
                            plex=FakePlex([trk("1", "Rowling/Kniha/01.mp3")],
                                          {"a1": {"title": "K", "artist_key": "r1", "thumb": None}},
                                          {"r1": "Rowling"}, fail_on="edit"),
                            confirmed="1")
    try:
        runner.run_once(ctx, write=True)
    except PlexError:
        pass
    assert ctx.progress.running is False


def test_full_run_saves_survey_summary(tmp_path):
    import json
    ctx, plex, store = make(tmp_path, confident_dbk())
    runner.run_once(ctx, write=False)
    s = json.loads(store.get_setting("summary"))
    assert s["knihy"] == 1 and s["rozdelene"] == 0
    store.set_setting("summary", "{}")
    runner.run_once(ctx, write=False, only_books=set())  # částečný běh souhrn nepřepíše
    assert store.get_setting("summary") == "{}"


def test_book_state_finds_one_book(tmp_path):
    ctx, plex, store = make(tmp_path, confident_dbk())
    st = runner.book_state(ctx, "Rowling/Kniha")
    assert st is not None and st.book.id == "Rowling/Kniha"
    assert runner.book_state(ctx, "Nikdo/Nic") is None


# -- final fix 5: near-tie book matches ------------------------------------------
def near_tie_run(tmp_path, cands):
    ctx, plex, store = make(tmp_path, FakeDbk(books={"Kniha": cands}), confirmed="1", verified="1")
    runner.run_once(ctx, write=True)
    return plex, store.item("Rowling/Kniha")


def test_near_tie_metro_2033_vs_2034_goes_to_review(tmp_path):
    plex, item = near_tie_run(tmp_path, [cand("http://b/2033", 0.95, "Metro 2033"),
                                         cand("http://b/2034", 0.92, "Metro 2034")])
    assert item.status == "ke_kontrole" and item.match_url is None
    assert "http://b/2034" in item.candidates_json
    assert not [c for c in plex.writes if c[0] == "edit" and c[2] == 9]


def test_second_confident_candidate_goes_to_review(tmp_path):
    plex, item = near_tie_run(tmp_path, [cand("http://b/1", 0.99, "Metro 2033"),
                                         cand("http://b/2", 0.86, "Metro 2035")])
    assert item.status == "ke_kontrole"


def test_same_title_second_candidate_stays_confident(tmp_path):
    plex, item = near_tie_run(tmp_path, [cand("http://b/1", 0.95, "Metro 2033"),
                                         cand("http://b/2", 0.94, "METRO 2033")])
    assert item.status == "hotovo" and item.match_url == "http://b/1"


def test_clear_winner_stays_confident(tmp_path):
    plex, item = near_tie_run(tmp_path, [cand("http://b/1", 0.95, "Metro 2033"),
                                         cand("http://b/2", 0.70, "Metro 2034")])
    assert item.status == "hotovo"


# -- final fix 6: hotovo books merged later; half-scanned books wait --------------
HOTOVO_ORIG = '{"kind": "book", "album_key": "a1", "merged": [], "title": "K"}'


def hotovo_split(tmp_path, confirmed="1", verified="1"):
    tracks = [trk("1", "Rowling/Kniha/CD1/01.mp3", "a1"), trk("2", "Rowling/Kniha/CD2/01.mp3", "a2")]
    albums = {k: {"title": "K", "artist_key": "r1", "thumb": None} for k in ("a1", "a2")}
    plex = FakePlex(tracks, albums, {"r1": "Rowling"})
    dbk = confident_dbk()
    ctx, _, store = make(tmp_path, dbk, plex=plex, confirmed=confirmed, verified=verified)
    store.upsert_item(Item("Rowling/Kniha", "book", "hotovo", "http://b/1", False, "[]",
                           HOTOVO_ORIG, None, 1.0))
    return ctx, plex, store, dbk


def test_hotovo_split_book_gets_merge_only_pass(tmp_path):
    import json
    ctx, plex, store, dbk = hotovo_split(tmp_path)
    runner.run_once(ctx, write=True)
    assert ("merge", "a1", ["a2"]) in plex.writes
    assert not [c for c in plex.writes if c[0] in ("edit", "set_poster") and c[1] == "a1"]
    assert "Kniha" not in dbk.searched  # bez nového hledání a přepisu metadat
    item = store.item("Rowling/Kniha")
    assert item.status == "hotovo"
    assert json.loads(item.originals_json)["merged"] == ["a2"]


def test_hotovo_split_book_waits_until_merges_allowed(tmp_path):
    ctx, plex, store, dbk = hotovo_split(tmp_path, verified=None)
    runner.run_once(ctx, write=True)
    assert not [c for c in plex.writes if c[0] == "merge" or c[1] == "a1"]
    assert "Kniha" not in dbk.searched
    assert store.item("Rowling/Kniha").status == "hotovo"


def test_hotovo_split_book_not_merged_on_survey_run(tmp_path):
    ctx, plex, store, dbk = hotovo_split(tmp_path)
    runner.run_once(ctx, write=False)
    assert plex.writes == []


def test_merge_only_keeps_album_with_written_metadata(tmp_path):
    # metadata jsou v a2 (dříve jediné album); nové CD1 přibylo jako a1 -> sloučit do a2
    ctx, plex, store, dbk = hotovo_split(tmp_path)
    store.upsert_item(Item("Rowling/Kniha", "book", "hotovo", "http://b/1", False, "[]",
                           HOTOVO_ORIG.replace('"a1"', '"a2"'), None, 1.0))
    runner.run_once(ctx, write=True)
    assert ("merge", "a2", ["a1"]) in plex.writes


def test_check_new_ignores_tracks_added_in_last_30_minutes(tmp_path):
    t0 = local_epoch(2026, 11, 27, 10, 0)
    new = Track("9", f"{ROOT}/A/Nova/01.mp3", "a9", "r1", 0, 0, added_at=int(t0 - 10 * 60))
    plex = FakePlex([trk("1", "A/Stara/01.mp3"), new], {}, {"r1": "A"}, added=[new])
    dbk = FakeDbk()
    ctx, _, store = make(tmp_path, dbk, plex=plex)
    clock = Clock(t0)
    sch = runner.Scheduler(ctx, now=clock, sleep=lambda s: None)
    sch._since = 1000
    clock.t = t0 + 15 * 60  # přidáno před 25 min -> ještě se skenuje
    sch.tick()
    assert dbk.searched == [] and sch._since == 1000
    clock.t = t0 + 30 * 60  # přidáno před 40 min -> zpracovat
    sch.tick()
    assert dbk.searched == ["Nova"]
    assert sch._since == new.added_at


def test_half_scanned_book_waits_for_next_check(tmp_path):
    t0 = local_epoch(2026, 11, 27, 10, 0)
    old1 = Track("7", f"{ROOT}/A/Pulka/01.mp3", "a7", "r1", 0, 0, added_at=int(t0 - 60 * 60))
    old2 = Track("8", f"{ROOT}/A/Hotova/01.mp3", "a8", "r1", 0, 0, added_at=int(t0 - 50 * 60))
    fresh = Track("9", f"{ROOT}/A/Pulka/02.mp3", "a7", "r1", 0, 0, added_at=int(t0 - 5 * 60))
    tracks = [old1, old2, fresh]
    plex = FakePlex(tracks, {}, {"r1": "A"}, added=tracks)
    dbk = FakeDbk()
    ctx, _, store = make(tmp_path, dbk, plex=plex)
    clock = Clock(t0 - 15 * 60)
    sch = runner.Scheduler(ctx, now=clock, sleep=lambda s: None)
    sch._since = 1000
    clock.t = t0
    sch.tick()
    assert dbk.searched == ["Hotova"]  # Pulka má stopu z posledních 30 minut
    clock.t = t0 + 30 * 60
    sch.tick()
    assert dbk.searched == ["Hotova", "Pulka"]


# -- final fix 7: two library roots; files at the root ------------------------
class TwoRootPlex(FakePlex):
    def music_sections(self):
        return [("3", "Audioknihy", [ROOT, "/n"])]


def test_book_under_two_roots_marked_not_automatic(tmp_path):
    tracks = [trk("1", "Rowling/Kniha/01.mp3", "a1"),
              Track("2", "/n/Rowling/Kniha/01.mp3", "a2", "r1", 0, 0)]
    albums = {k: {"title": "K", "artist_key": "r1", "thumb": None} for k in ("a1", "a2")}
    plex = TwoRootPlex(tracks, albums, {"r1": "Rowling"})
    dbk = confident_dbk()
    ctx, _, store = make(tmp_path, dbk, plex=plex, confirmed="1", verified="1")
    runner.run_once(ctx, write=True)
    item = store.item("Rowling/Kniha")
    assert item.status == "nelze_automaticky"
    assert "Kniha" not in dbk.searched
    assert not [c for c in plex.writes if c[0] == "merge" or c[1] in ("a1", "a2")]


def test_root_files_are_never_written(tmp_path):
    tracks = [trk("1", "x.mp3"), trk("2", "CD1/01.mp3")]
    dbk = FakeDbk(books={"m": [cand("http://b/m", 0.99)]})
    ctx, plex, store = make(tmp_path, dbk, tracks=tracks, confirmed="1", verified="1")
    runner.run_once(ctx, write=True)
    assert store.item("") is None
    assert dbk.searched == []
    assert plex.writes == []


# -- final fix 8: item-level Plex errors -----------------------------------------
def two_books(tmp_path, **fail):
    tracks = [trk("1", "Rowling/Kniha/01.mp3", "a1"), trk("2", "Rowling/Druha/01.mp3", "a2")]
    albums = {k: {"title": "K", "artist_key": "r1", "thumb": None} for k in ("a1", "a2")}
    plex = FakePlex(tracks, albums, {"r1": "Rowling"}, **fail)
    dbk = FakeDbk(books={"Kniha": [cand("http://b/1", 0.95)], "Druha": [cand("http://b/2", 0.95)]},
                  authors={"Rowling": [acand("http://a/1", 1.0)]})
    return make(tmp_path, dbk, plex=plex, confirmed="1", verified="1")


def test_item_level_plex_error_marks_item_and_run_continues(tmp_path):
    ctx, plex, store = two_books(tmp_path, fail_on="edit", fail_key="a1", fail_status=404)
    runner.run_once(ctx, write=True)  # nesmí vyhodit
    bad = store.item("Rowling/Kniha")
    assert bad.status == "jiste"  # stav před zápisem zůstal
    assert bad.message.startswith("Chyba Plexu:") and "404" in bad.message
    assert store.item("Rowling/Druha").status == "hotovo"
    run = store.last_run()
    assert run["ok"] is True and "chyb Plexu 1" in run["message"]


def test_item_level_plex_error_on_author_continues(tmp_path):
    ctx, plex, store = two_books(tmp_path, fail_on="set_poster", fail_key="r1", fail_status=400)
    runner.run_once(ctx, write=True)
    author = store.item("artist:r1")
    assert author.status == "jiste" and author.message.startswith("Chyba Plexu:")
    assert store.last_run()["ok"] is True


def test_401_still_aborts_run(tmp_path):
    ctx, plex, store = two_books(tmp_path, fail_on="edit", fail_key="a1", fail_status=401)
    try:
        runner.run_once(ctx, write=True)
        raised = False
    except PlexError:
        raised = True
    assert raised
    assert store.last_run()["ok"] is False
    assert store.item("Rowling/Kniha").status != "hotovo"
