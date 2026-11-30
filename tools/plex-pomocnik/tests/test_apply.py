import json

import pytest

from pomocnik import apply
from pomocnik.books import Track, group_books
from pomocnik.dbk import AuthorDetail, BookDetail
from pomocnik.plex import PlexError
from pomocnik.store import Item, Store
from pomocnik.survey import survey

ROOT = "/m"
WRITES = ("merge", "edit", "set_poster", "set_position")


class FakePlex:
    """Records every call; reads are served from dicts."""

    def __init__(self, meta=None, children=None, on_write=None, fail_on=None, children_after=None):
        self.calls: list[tuple] = []
        self.meta = meta or {}
        self.kids = children or {}
        self.kids_after = children_after  # stav alb po sloučení (None = beze změny)
        self.on_write = on_write
        self.fail_on = fail_on
        self.removed: list[list[str]] = []  # remove_genres of each edit call

    def _write(self, call):
        if self.on_write:
            self.on_write(call)
        self.calls.append(call)
        if self.fail_on == call[0]:
            raise PlexError(f"{call[0]}: HTTP 500")

    def metadata(self, key):
        self.calls.append(("metadata", key))
        return self.meta.get(key, {})

    def children(self, key):
        self.calls.append(("children", key))
        return self.kids.get(key, [])

    def merge(self, target, others):
        self._write(("merge", target, list(others)))
        if self.kids_after is not None:
            self.kids = self.kids_after

    def edit(self, section, key, type_, fields, lock=True, remove_genres=None):
        self.removed.append(list(remove_genres or []))
        self._write(("edit", section, key, type_, dict(fields)))

    def set_poster(self, key, url):
        self._write(("set_poster", key, url))

    def set_position(self, key, offset):
        self._write(("set_position", key, offset))

    @property
    def writes(self):
        return [c for c in self.calls if c[0] in WRITES]


@pytest.fixture
def store(tmp_path):
    s = Store(str(tmp_path / "p.db"))
    s.set_setting("section_key", "3")
    return s


def t(rk, path, album, artist, offset=0):
    return Track(rk, f"{ROOT}/{path}", album, artist, 0, offset)


def state_of(tracks, albums, artists, book_id):
    return {s.book.id: s for s in survey(group_books(tracks, [ROOT]), albums, artists)}[book_id]


def split_state(offsets=(0, 0, 0)):
    tracks = [
        t("11", "Autor/Kniha/CD2/01.mp3", "a2", "r1", offsets[1]),
        t("10", "Autor/Kniha/CD1/01.mp3", "a1", "r1", offsets[0]),
        t("12", "Autor/Kniha/CD3/01.mp3", "a3", "r1", offsets[2]),
    ]
    albums = {k: {"artist_key": "r1"} for k in ("a1", "a2", "a3")}
    return state_of(tracks, albums, {"r1": "Autor"}, "Autor/Kniha")


def single_state():
    return state_of([t("10", "Autor/Kniha/01.mp3", "a1", "r1")],
                    {"a1": {"artist_key": "r1"}}, {"r1": "Autor"}, "Autor/Kniha")


def detail(**kw):
    base = dict(url="https://dbk/kniha-1", title="Název", cover="https://dbk/img/bmid_x.jpg",
                description="Popis knihy.", year=2001, genres=["Fantasy", "Pro děti"])
    base.update(kw)
    return BookDetail(**base)


ORIG = {"a1": {"title": "CD1", "titleSort": "", "summary": "Starý popis", "year": 1999,
               "Genre": [{"tag": "Audiobook"}], "thumb": "/library/metadata/a1/thumb/5"}}


def test_mixed_album_is_never_written(store):
    tracks = [t("1", "Autor/Kniha1/01.mp3", "a1", "r1"), t("2", "Autor/Kniha2/01.mp3", "a1", "r1")]
    s = state_of(tracks, {"a1": {"artist_key": "r1"}}, {"r1": "Autor"}, "Autor/Kniha1")
    plex = FakePlex()
    apply.apply_book(s, detail(), plex, store, allow_merge=True)
    assert plex.calls == []
    item = store.item("Autor/Kniha1")
    assert item.status == "nelze_automaticky"
    assert "Autor/Kniha1" in item.message and "Autor/Kniha2" in item.message


def test_merge_then_edit_then_poster_order(store):
    plex = FakePlex(meta=ORIG)
    apply.apply_book(split_state(), detail(), plex, store, allow_merge=True)
    w = plex.writes
    assert [c[0] for c in w] == ["merge", "edit", "set_poster"]
    assert w[0] == ("merge", "a1", ["a2", "a3"])
    _, section, key, type_, fields = w[1]
    assert (section, key, type_) == ("3", "a1", 9)
    assert fields["title"] == "Název"
    assert fields["summary"] == "Popis knihy."
    assert fields["year"] == 2001
    assert fields["genre"] == ["Fantasy", "Pro děti"]
    assert "titleSort" not in fields  # no series
    assert w[2] == ("set_poster", "a1", "https://dbk/img/bmid_x.jpg")
    item = store.item("Autor/Kniha")
    assert item.status == "hotovo"
    assert item.match_url == "https://dbk/kniha-1"


def _kid(rk, path, index):
    return {"ratingKey": rk, "index": index, "Media": [{"Part": [{"file": f"{ROOT}/{path}"}]}]}


def test_tracks_renumbered_in_cd_order_after_merge(store):
    before = {"a1": [_kid("10", "Autor/Kniha/CD1/01.mp3", 1)],
              "a2": [_kid("11", "Autor/Kniha/CD2/01.mp3", 1)],
              "a3": [_kid("12", "Autor/Kniha/CD3/01.mp3", 1)]}
    after = {"a1": [_kid("10", "Autor/Kniha/CD1/01.mp3", 1), _kid("11", "Autor/Kniha/CD2/01.mp3", 1),
                    _kid("12", "Autor/Kniha/CD3/01.mp3", 1)]}
    plex = FakePlex(meta=ORIG, children=before, children_after=after)
    apply.apply_book(split_state(), detail(), plex, store, allow_merge=True)
    renumbered = [(c[2], c[4]) for c in plex.writes if c[0] == "edit" and c[3] == 10]
    assert renumbered == [("11", {"index": 2}), ("12", {"index": 3})]


def test_series_sort_and_summary(store):
    plex = FakePlex(meta=ORIG)
    apply.apply_book(single_state(), detail(series="Spad", series_no=3), plex, store, allow_merge=True)
    fields = plex.writes[0][4]
    assert fields["titleSort"] == "Spad 03 Název"
    assert fields["summary"].startswith("Série: Spad, díl 3\n\n")
    assert fields["summary"].endswith("Popis knihy.")


def test_series_summary_without_description(store):
    plex = FakePlex(meta=ORIG)
    apply.apply_book(single_state(), detail(series="Spad", series_no=3, description=None),
                     plex, store, allow_merge=True)
    assert plex.writes[0][4]["summary"] == "Série: Spad, díl 3"


def test_empty_values_are_not_written(store):
    plex = FakePlex(meta=ORIG)
    apply.apply_book(single_state(), detail(description="", year=None, genres=[], cover=None),
                     plex, store, allow_merge=True)
    assert [c[0] for c in plex.writes] == ["edit"]
    assert set(plex.writes[0][4]) == {"title"}


def test_originals_saved_before_write(store):
    seen = []

    def check(call):
        item = store.item("Autor/Kniha")
        seen.append(item is not None and item.originals_json is not None)

    plex = FakePlex(meta=ORIG, on_write=check)
    apply.apply_book(split_state(), detail(), plex, store, allow_merge=True)
    assert seen and all(seen)
    o = json.loads(store.item("Autor/Kniha").originals_json)
    assert o["title"] == "CD1"
    assert o["summary"] == "Starý popis"
    assert o["year"] == 1999
    assert o["genres"] == ["Audiobook"]
    assert o["thumb"] == "/library/metadata/a1/thumb/5"
    assert o["album_key"] == "a1"
    assert o["merged"] == ["a2", "a3"]


def test_originals_not_overwritten_on_reapply(store):
    plex = FakePlex(meta=ORIG)
    apply.apply_book(single_state(), detail(), plex, store, allow_merge=True)
    plex.meta = {"a1": {"title": "Název", "summary": "Popis knihy."}}
    apply.apply_book(single_state(), detail(), plex, store, allow_merge=True)
    assert json.loads(store.item("Autor/Kniha").originals_json)["title"] == "CD1"


def test_no_merge_when_not_allowed(store):
    plex = FakePlex(meta=ORIG)
    apply.apply_book(split_state(), detail(), plex, store, allow_merge=False)
    assert plex.writes == []
    item = store.item("Autor/Kniha")
    assert item.status != "hotovo"
    assert item.message


def test_single_album_written_without_merge_permission(store):
    plex = FakePlex(meta=ORIG)
    apply.apply_book(single_state(), detail(), plex, store, allow_merge=False)
    assert [c[0] for c in plex.writes] == ["edit", "set_poster"]


def kid(rk, path, offset=0):
    return {"ratingKey": rk, "viewOffset": offset,
            "Media": [{"Part": [{"file": f"{ROOT}/{path}"}]}]}


BEFORE = {"a1": [kid("10", "Autor/Kniha/CD1/01.mp3", 5000)],
          "a2": [kid("11", "Autor/Kniha/CD2/01.mp3", 7000)],
          "a3": [kid("12", "Autor/Kniha/CD3/01.mp3", 9000)]}


def test_positions_migrated_after_merge(store):
    after = {"a1": [
        kid("10", "Autor/Kniha/CD1/01.mp3", 5000),   # unchanged key, offset kept
        kid("21", "Autor/Kniha/CD2/01.mp3", 7000),   # key changed -> migrate
        kid("12", "Autor/Kniha/CD3/01.mp3", 0),      # offset lost -> migrate
    ]}
    plex = FakePlex(meta=ORIG, children=BEFORE, children_after=after)
    apply.apply_book(split_state(offsets=(5000, 7000, 9000)), detail(), plex, store, allow_merge=True)
    w = [c for c in plex.writes if not (c[0] == "edit" and c[3] == 10)]  # bez přečíslování stop
    assert [c[0] for c in w] == ["merge", "set_position", "set_position", "edit", "set_poster"]
    assert sorted(c[1:] for c in w if c[0] == "set_position") == [("12", 9000), ("21", 7000)]
    assert ("children", "a1") in plex.calls


def test_manual_item_not_overwritten_by_automatic_apply(store):
    store.upsert_item(Item("Autor/Kniha", "book", "hotovo", "https://dbk/jina", True, "[]",
                           None, None, 1.0))
    plex = FakePlex(meta=ORIG)
    apply.apply_book(single_state(), detail(), plex, store, allow_merge=True)
    assert plex.calls == []
    assert store.item("Autor/Kniha").match_url == "https://dbk/jina"


def test_manual_path_overwrites_manual_item(store):
    store.upsert_item(Item("Autor/Kniha", "book", "ke_kontrole", None, True, "[]", None, None, 1.0))
    plex = FakePlex(meta=ORIG)
    apply.apply_book(single_state(), detail(), plex, store, allow_merge=True, manual=True)
    assert [c[0] for c in plex.writes] == ["edit", "set_poster"]
    item = store.item("Autor/Kniha")
    assert item.status == "hotovo" and item.manual


def test_wrong_artist_merged_into_correct_artist(store):
    tracks = [t("1", "Autor/Kniha/01.mp3", "a1", "r9"), t("2", "Autor/Jina/01.mp3", "a2", "r1")]
    albums = {"a1": {"artist_key": "r9"}, "a2": {"artist_key": "r1"}}
    s = state_of(tracks, albums, {"r1": "Autor", "r9": "Neznámý"}, "Autor/Kniha")
    plex = FakePlex(meta=ORIG)
    apply.apply_book(s, detail(), plex, store, allow_merge=True)
    assert plex.writes[0] == ("merge", "r1", ["r9"])
    assert [c[0] for c in plex.writes] == ["merge", "edit", "set_poster"]
    assert store.item("Autor/Kniha").status == "hotovo"


def test_artist_merge_not_done_without_merge_permission(store):
    tracks = [t("1", "Autor/Kniha/01.mp3", "a1", "r9"), t("2", "Autor/Jina/01.mp3", "a2", "r1")]
    albums = {"a1": {"artist_key": "r9"}, "a2": {"artist_key": "r1"}}
    s = state_of(tracks, albums, {"r1": "Autor", "r9": "Neznámý"}, "Autor/Kniha")
    plex = FakePlex(meta=ORIG)
    apply.apply_book(s, detail(), plex, store, allow_merge=False)
    assert plex.writes == []
    item = store.item("Autor/Kniha")
    assert item.status != "hotovo" and item.message == apply.MSG_NO_ARTIST_MERGE


def test_unmovable_artist_goes_to_review(store):
    tracks = [t("1", "Autor/Kniha/01.mp3", "a1", "r9"), t("2", "Jiny/X/01.mp3", "a2", "r9")]
    albums = {"a1": {"artist_key": "r9"}, "a2": {"artist_key": "r9"}}
    s = state_of(tracks, albums, {"r1": "Autor", "r9": "Neznámý"}, "Autor/Kniha")
    plex = FakePlex(meta=ORIG)
    apply.apply_book(s, detail(), plex, store, allow_merge=True)
    assert not any(c[0] == "merge" for c in plex.writes)
    item = store.item("Autor/Kniha")
    assert item.status == "ke_kontrole"
    assert item.message == "autora nelze přesunout automaticky"


def test_multi_author_folder_never_changes_artist(store):
    tracks = [t("1", "Různí autoři/Povídky/01.mp3", "a1", "r9")]
    s = state_of(tracks, {"a1": {"artist_key": "r9"}}, {"r1": "Různí autoři", "r9": "X"},
                 "Různí autoři/Povídky")
    plex = FakePlex(meta=ORIG)
    apply.apply_book(s, detail(), plex, store, allow_merge=True)
    assert not any(c[0] == "merge" for c in plex.writes)
    assert store.item("Různí autoři/Povídky").status == "ke_kontrole"


def test_plex_error_recorded_and_raised(store):
    plex = FakePlex(meta=ORIG, fail_on="edit")
    with pytest.raises(PlexError):
        apply.apply_book(single_state(), detail(), plex, store, allow_merge=True)
    item = store.item("Autor/Kniha")
    assert item.status != "hotovo"
    assert "HTTP 500" in item.message
    assert item.originals_json is not None


def test_revert_restores_fields(store):
    plex = FakePlex(meta=ORIG)
    apply.apply_book(split_state(), detail(series="Spad", series_no=3), plex, store, allow_merge=True)
    plex.calls.clear()
    apply.revert("Autor/Kniha", plex, store)
    edits = [c for c in plex.writes if c[0] == "edit"]
    assert len(edits) == 1
    _, section, key, type_, fields = edits[0]
    assert (section, key, type_) == ("3", "a1", 9)
    assert fields["title"] == "CD1"
    assert fields["titleSort"] == ""
    assert fields["summary"] == "Starý popis"
    assert fields["year"] == 1999
    assert fields["genre"] == ["Audiobook"]
    assert not any(c[0] == "merge" for c in plex.writes)  # merges are not undone
    item = store.item("Autor/Kniha")
    assert item.status == "preskoceno"
    assert item.originals_json is None


def test_revert_restores_http_poster(store):
    meta = {"a1": dict(ORIG["a1"], thumb="https://img.example/old.jpg")}
    plex = FakePlex(meta=meta)
    apply.apply_book(single_state(), detail(), plex, store, allow_merge=True)
    plex.calls.clear()
    apply.revert("Autor/Kniha", plex, store)
    assert ("set_poster", "a1", "https://img.example/old.jpg") in plex.writes


def test_revert_without_originals_does_nothing(store):
    plex = FakePlex()
    apply.revert("Neznama", plex, store)
    assert plex.calls == []


def test_apply_author_and_revert(store):
    plex = FakePlex(meta={"r1": {"title": "Autor", "summary": "", "thumb": None}})
    d = AuthorDetail("https://dbk/autor-1", "Autor", "https://dbk/foto.jpg", "Životopis.")
    apply.apply_author("r1", d, plex, store)
    assert plex.writes == [("edit", "3", "r1", 8, {"summary": "Životopis."}),
                           ("set_poster", "r1", "https://dbk/foto.jpg")]
    item = store.item(apply.author_item_id("r1"))
    assert item.kind == "author" and item.status == "hotovo"
    assert json.loads(item.originals_json)["summary"] == ""
    plex.calls.clear()
    apply.revert(apply.author_item_id("r1"), plex, store)
    assert plex.writes == [("edit", "3", "r1", 8, {"summary": ""})]


# -- fix round 1 -----------------------------------------------------------
def test_review_item_with_same_match_not_rewritten(store):
    store.upsert_item(Item("Autor/Kniha", "book", "ke_kontrole", "https://dbk/kniha-1", False,
                           "[]", '{"kind": "book", "album_key": "a1"}', apply.MSG_ARTIST, 1.0))
    plex = FakePlex(meta=ORIG)
    apply.apply_book(single_state(), detail(), plex, store, allow_merge=True)
    assert plex.calls == []
    assert store.item("Autor/Kniha").status == "ke_kontrole"


def test_review_item_with_other_match_is_applied(store):
    store.upsert_item(Item("Autor/Kniha", "book", "ke_kontrole", "https://dbk/jina", False,
                           "[]", None, None, 1.0))
    plex = FakePlex(meta=ORIG)
    apply.apply_book(single_state(), detail(), plex, store, allow_merge=True)
    assert [c[0] for c in plex.writes] == ["edit", "set_poster"]


def test_review_item_same_match_manual_path_applies(store):
    store.upsert_item(Item("Autor/Kniha", "book", "ke_kontrole", "https://dbk/kniha-1", False,
                           "[]", None, None, 1.0))
    plex = FakePlex(meta=ORIG)
    apply.apply_book(single_state(), detail(), plex, store, allow_merge=True, manual=True)
    assert [c[0] for c in plex.writes] == ["edit", "set_poster"]


def test_shared_wrong_artist_merged_once_per_run(store):
    tracks = [
        t("1", "Autor/Kniha1/01.mp3", "a1", "r9"),
        t("2", "Autor/Kniha2/01.mp3", "a2", "r9"),
        t("3", "Autor/Jina/01.mp3", "a3", "r1"),
    ]
    albums = {"a1": {"artist_key": "r9"}, "a2": {"artist_key": "r9"}, "a3": {"artist_key": "r1"}}
    st = {s.book.id: s for s in survey(group_books(tracks, [ROOT]), albums,
                                       {"r1": "Autor", "r9": "Neznámý"})}
    plex = FakePlex(meta=ORIG)
    merged: set[str] = set()
    apply.apply_book(st["Autor/Kniha1"], detail(), plex, store, allow_merge=True, merged_artists=merged)
    apply.apply_book(st["Autor/Kniha2"], detail(url="https://dbk/kniha-2"), plex, store,
                     allow_merge=True, merged_artists=merged)
    assert [c for c in plex.writes if c[0] == "merge"] == [("merge", "r1", ["r9"])]
    assert merged == {"r9"}
    assert store.item("Autor/Kniha1").status == "hotovo"
    assert store.item("Autor/Kniha2").status == "hotovo"


def test_applied_genres_stored_and_removed_on_revert(store):
    plex = FakePlex(meta=ORIG)  # original genres: ["Audiobook"]
    apply.apply_book(single_state(), detail(genres=["Fantasy", "Audiobook", "Pro děti"]),
                     plex, store, allow_merge=True)
    o = json.loads(store.item("Autor/Kniha").originals_json)
    assert o["applied_genres"] == ["Fantasy", "Audiobook", "Pro děti"]
    plex.calls.clear()
    plex.removed.clear()
    apply.revert("Autor/Kniha", plex, store)
    assert plex.removed == [["Fantasy", "Pro děti"]]
    edit = [c for c in plex.writes if c[0] == "edit"][0]
    assert edit[4]["genre"] == ["Audiobook"]


def test_revert_removes_genres_when_original_list_empty(store):
    plex = FakePlex(meta={"a1": {"title": "CD1"}})
    apply.apply_book(single_state(), detail(), plex, store, allow_merge=True)
    plex.calls.clear()
    plex.removed.clear()
    apply.revert("Autor/Kniha", plex, store)
    assert plex.removed == [["Fantasy", "Pro děti"]]
    assert "genre" not in [c for c in plex.writes if c[0] == "edit"][0][4]


# -- final fix 4: fresh children before merge ---------------------------------
def test_merge_aborted_when_album_has_foreign_tracks(store):
    children = dict(BEFORE, a2=[kid("11", "Autor/Kniha/CD2/01.mp3"), kid("99", "Autor/Cizi/01.mp3")])
    plex = FakePlex(meta=ORIG, children=children)
    apply.apply_book(split_state(), detail(), plex, store, allow_merge=True)
    assert plex.writes == []
    item = store.item("Autor/Kniha")
    assert item.status == "nelze_automaticky"
    assert "/m/Autor/Cizi/01.mp3" in item.message
    assert "/m/Autor/Kniha/CD2/01.mp3" not in item.message


def test_all_albums_listed_fresh_before_merge(store):
    plex = FakePlex(meta=ORIG, children=BEFORE)
    apply.apply_book(split_state(), detail(), plex, store, allow_merge=True)
    merge_at = plex.calls.index(("merge", "a1", ["a2", "a3"]))
    listed = {c[1] for c in plex.calls[:merge_at] if c[0] == "children"}
    assert listed == {"a1", "a2", "a3"}


def test_positions_use_fresh_offsets_not_survey(store):
    # průzkum je starý (offsety 0); Plex mezitím ukládá poslech -> rozhoduje čerstvý stav
    after = {"a1": [kid("10", "Autor/Kniha/CD1/01.mp3", 5000),
                    kid("21", "Autor/Kniha/CD2/01.mp3", 0),
                    kid("12", "Autor/Kniha/CD3/01.mp3", 0)]}
    plex = FakePlex(meta=ORIG, children=BEFORE, children_after=after)
    apply.apply_book(split_state(offsets=(0, 0, 0)), detail(), plex, store, allow_merge=True)
    assert sorted(c[1:] for c in plex.writes if c[0] == "set_position") == [("12", 9000), ("21", 7000)]


# -- final fix 7: two library roots; files at the root ------------------------
def test_book_under_two_roots_is_never_written(store):
    tracks = [Track("1", "/m/Autor/Kniha/01.mp3", "a1", "r1", 0),
              Track("2", "/n/Autor/Kniha/01.mp3", "a1", "r1", 0)]
    s = {x.book.id: x for x in survey(group_books(tracks, ["/m", "/n"]),
                                      {"a1": {"artist_key": "r1"}}, {"r1": "Autor"})}["Autor/Kniha"]
    plex = FakePlex(meta=ORIG)
    apply.apply_book(s, detail(), plex, store, allow_merge=True, manual=True)
    assert plex.calls == []
    item = store.item("Autor/Kniha")
    assert item.status == "nelze_automaticky"
    assert "/m" in item.message and "/n" in item.message


def test_root_book_never_written_even_manually(store):
    s = state_of([t("1", "x.mp3", "a1", "r1")], {"a1": {"artist_key": "r1"}}, {"r1": "Autor"}, "")
    plex = FakePlex(meta=ORIG)
    with pytest.raises(ValueError):
        apply.apply_book(s, detail(), plex, store, allow_merge=True, manual=True)
    assert plex.calls == []
    assert store.item("") is None
