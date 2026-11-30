from pomocnik.books import Track, group_books


def t(file, key="1", index=1):
    return Track(rating_key=key, file=file, album_key="al", artist_key="ar", index=index)


def test_cd_folders_merge_into_one_book():
    tracks = [
        t("/a/Rowlingová/HP7/CD2/01.mp3", "2"),
        t("/a/Rowlingová/HP7/CD1/01.mp3", "1"),
    ]
    books = group_books(tracks, ["/a"])
    assert len(books) == 1
    b = books[0]
    assert b.id == "Rowlingová/HP7"
    assert b.author_folder == "Rowlingová"
    assert [x.file for x in b.tracks] == [
        "/a/Rowlingová/HP7/CD1/01.mp3",
        "/a/Rowlingová/HP7/CD2/01.mp3",
    ]


def test_disc_regex_variants():
    for name in ["CD 2", "Disk_3", "disc-4", "cd12"]:
        books = group_books([t(f"/a/Au/Book/{name}/01.mp3")], ["/a"])
        assert [b.id for b in books] == ["Au/Book"], name
    books = group_books([t("/a/Au/Book/CD Extra/01.mp3")], ["/a"])
    assert [b.id for b in books] == ["Au/Book/CD Extra"]


def test_series_folder_is_hint_not_author():
    books = group_books([t("/a/Kotleta/Spad/01 Kniha/x.mp3")], ["/a"])
    b = books[0]
    assert b.author_folder == "Kotleta"
    assert b.series_hint == "Spad"
    assert b.id == "Kotleta/Spad/01 Kniha"


def test_root_files_have_no_author():
    books = group_books([t("/a/x.mp3")], ["/a"])
    assert books[0].author_folder is None


def test_natural_order():
    tracks = [t("/a/Au/B/10.mp3", "10"), t("/a/Au/B/2.mp3", "2")]
    books = group_books(tracks, ["/a"])
    assert [x.file for x in books[0].tracks] == ["/a/Au/B/2.mp3", "/a/Au/B/10.mp3"]


def test_same_relative_path_under_two_roots_records_both_roots():
    tracks = [t("/a/Au/B/01.mp3", "1"), t("/b/Au/B/02.mp3", "2"), t("/a/Au/C/01.mp3", "3")]
    books = {b.id: b for b in group_books(tracks, ["/a", "/b/"])}
    assert books["Au/B"].roots == ["/a", "/b"]
    assert books["Au/C"].roots == ["/a"]
