from pomocnik.books import Track, group_books
from pomocnik.survey import survey, summary

ROOT = "/m"


def t(rk, path, album, artist, offset=0):
    return Track(rk, f"{ROOT}/{path}", album, artist, 0, offset)


def states(tracks, albums, artists):
    return {s.book.id: s for s in survey(group_books(tracks, [ROOT]), albums, artists)}


def test_split_book_detected():
    tracks = [
        t("1", "Rowling/HP7/CD1/01.mp3", "a1", "r1"),
        t("2", "Rowling/HP7/CD2/01.mp3", "a2", "r1"),
        t("3", "Rowling/HP7/CD3/01.mp3", "a3", "r1"),
    ]
    albums = {k: {"title": "HP", "artist_key": "r1", "thumb": None} for k in ("a1", "a2", "a3")}
    s = states(tracks, albums, {"r1": "Rowling"})["Rowling/HP7"]
    assert s.needs_merge
    assert s.album_keys == {"a1", "a2", "a3"}
    assert s.target_album == "a1"
    assert not s.mixed_album
    assert not s.needs_artist_fix


def test_target_album_is_lowest_cd_not_lowest_key():
    tracks = [
        t("1", "A/B/CD2/01.mp3", "a1", "r1"),
        t("2", "A/B/CD1/01.mp3", "a9", "r1"),
    ]
    albums = {"a1": {"artist_key": "r1"}, "a9": {"artist_key": "r1"}}
    assert states(tracks, albums, {"r1": "A"})["A/B"].target_album == "a9"


def test_mixed_album_detected_with_folders():
    tracks = [
        t("1", "Autor/Kniha1/01.mp3", "a1", "r1"),
        t("2", "Autor/Kniha2/01.mp3", "a1", "r1"),
    ]
    st = states(tracks, {"a1": {"artist_key": "r1"}}, {"r1": "Autor"})
    s = st["Autor/Kniha1"]
    assert s.mixed_album and st["Autor/Kniha2"].mixed_album
    assert s.mixed_folders == ["Autor/Kniha1", "Autor/Kniha2"]
    assert not s.needs_merge


def test_artist_matching_folder_needs_no_fix():
    tracks = [t("1", "Karel Čapek/Krakatit/01.mp3", "a1", "r1")]
    s = states(tracks, {"a1": {"artist_key": "r1"}}, {"r1": "Karel Capek"})["Karel Čapek/Krakatit"]
    assert not s.needs_artist_fix
    assert s.correct_artist == "r1"


def test_wrong_artist_movable_when_it_only_holds_this_author():
    tracks = [
        t("1", "Jo Nesbø/Sněhulák/01.mp3", "a1", "r9"),
        t("2", "Jo Nesbø/Netopýr/01.mp3", "a2", "r1"),
    ]
    albums = {"a1": {"artist_key": "r9"}, "a2": {"artist_key": "r1"}}
    s = states(tracks, albums, {"r1": "Jo Nesbø", "r9": "Neznámý interpret"})["Jo Nesbø/Sněhulák"]
    assert s.needs_artist_fix
    assert s.correct_artist == "r1"
    assert s.artist_movable


def test_wrong_artist_not_movable_when_it_holds_other_authors():
    tracks = [
        t("1", "Jo Nesbø/Sněhulák/01.mp3", "a1", "r9"),
        t("2", "Jo Nesbø/Netopýr/01.mp3", "a2", "r1"),
        t("3", "Agatha Christie/Vraždy/01.mp3", "a3", "r9"),
    ]
    albums = {"a1": {"artist_key": "r9"}, "a2": {"artist_key": "r1"}, "a3": {"artist_key": "r9"}}
    artists = {"r1": "Jo Nesbø", "r9": "Neznámý interpret"}
    s = states(tracks, albums, artists)["Jo Nesbø/Sněhulák"]
    assert s.needs_artist_fix and not s.artist_movable


def test_wrong_artist_not_movable_without_correct_artist():
    tracks = [t("1", "Jo Nesbø/Sněhulák/01.mp3", "a1", "r9")]
    s = states(tracks, {"a1": {"artist_key": "r9"}}, {"r9": "Neznámý"})["Jo Nesbø/Sněhulák"]
    assert s.needs_artist_fix and s.correct_artist is None and not s.artist_movable


def test_multi_author_and_root_books_never_movable():
    tracks = [
        t("1", "Různí autoři/Povídky/01.mp3", "a1", "r9"),
        t("2", "Kniha v kořeni/01.mp3", "a2", "r9"),
    ]
    albums = {"a1": {"artist_key": "r9"}, "a2": {"artist_key": "r9"}}
    st = states(tracks, albums, {"r9": "Neznámý", "r1": "Různí autoři"})
    assert st["Různí autoři/Povídky"].needs_artist_fix
    assert not st["Různí autoři/Povídky"].artist_movable
    root = st["Kniha v kořeni"]
    assert root.book.author_folder is None
    assert root.needs_artist_fix and not root.artist_movable


def test_summary_counts():
    tracks = [
        t("1", "A/Split/CD1/01.mp3", "a1", "r1"),
        t("2", "A/Split/CD2/01.mp3", "a2", "r1"),
        t("3", "A/Ok/01.mp3", "a3", "r1"),
        t("4", "B/X/01.mp3", "a4", "r1"),
        t("5", "B/Y/01.mp3", "a4", "r1"),
    ]
    albums = {
        "a1": {"artist_key": "r1", "thumb": "/library/metadata/a1/thumb/1"},
        "a2": {"artist_key": "r1", "thumb": None},
        "a3": {"artist_key": "r1", "thumb": "/t"},
        "a4": {"artist_key": "r1"},
    }
    st = survey(group_books(tracks, [ROOT]), albums, {"r1": "A"})
    assert summary(st) == {"knihy": 4, "rozdelene": 1, "bez_autora": 2, "bez_obalu": 2, "nelze": 2}


def test_book_under_two_roots_is_multi_root():
    tracks = [Track("1", "/a/Au/B/01.mp3", "a1", "r1", 0), Track("2", "/b/Au/B/01.mp3", "a2", "r1", 0)]
    s = survey(group_books(tracks, ["/a", "/b"]), {}, {"r1": "Au"})[0]
    assert s.multi_root
    assert summary([s])["nelze"] == 1
