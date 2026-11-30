import importlib.util
from pathlib import Path

import pytest

from pomocnik.books import Track

_spec = importlib.util.spec_from_file_location(
    "probe", Path(__file__).parent.parent / "scripts" / "probe.py")
probe = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(probe)

ROOT = "/data/Audioknihy"
TOKEN = "SECRET-TOKEN-123"


class FakePlex:
    def __init__(self, bad_order=False, lose_offset=False):
        self.calls: list[tuple] = []
        self.bad_order = bad_order
        self.lose_offset = lose_offset
        # CD2 listed first on purpose: lowest CD must still win
        files = [
            ("21", "CD2/01.mp3", "11", 1, 500),
            ("22", "CD2/02.mp3", "11", 2, 0),
            ("11", "CD1/01.mp3", "10", 1, 0),
            ("12", "CD1/02.mp3", "10", 2, 900),
        ]
        self._tracks = [Track(k, f"{ROOT}/HP7/{f}", al, "5", i, vo) for k, f, al, i, vo in files]

    def music_sections(self):
        return [("3", "Audioknihy", [ROOT])]

    def tracks(self, section):
        return list(self._tracks)

    def albums(self, section):
        return {"10": {"title": "HP7 CD1", "artist_key": "5"},
                "11": {"title": "HP7 CD2", "artist_key": "5"}}

    def artists(self, section):
        return {"5": "J. K. Rowling"}

    def children(self, key):
        self.calls.append(("children", key))
        kids = [t for t in self._tracks if t.album_key == key]
        if not self.bad_order:
            kids.sort(key=lambda t: t.file)  # Plex returns disc 1 first
        return [{"ratingKey": t.rating_key, "index": i + 1, "parentIndex": 1, "title": t.file}
                for i, t in enumerate(kids)]

    def merge(self, target, others):
        self.calls.append(("merge", target, tuple(others)))
        self._tracks = [Track(t.rating_key, t.file, target, t.artist_key, t.index,
                              0 if self.lose_offset else t.view_offset)
                        for t in self._tracks]


def run(argv, fake, answer="yes"):
    lines: list[str] = []
    rc = probe.main(["--url", "http://x", "--token", TOKEN, "--section", "3", "--book", "HP7", *argv],
                    plex_factory=lambda u, t: fake, input_fn=lambda _p: answer, out=lines.append)
    return rc, "\n".join(lines)


def test_read_only_makes_no_write_calls():
    fake = FakePlex()
    rc, text = run([], fake)
    assert rc == 0
    assert not [c for c in fake.calls if c[0] == "merge"]
    assert "HP7 CD1" in text and "J. K. Rowling" in text and "900" in text


@pytest.mark.parametrize("answer", ["no", "", "y"])
def test_merge_without_yes_and_declined_does_not_merge(answer):
    fake = FakePlex()
    rc, text = run(["--merge"], fake, answer=answer)
    assert rc == 1
    assert not [c for c in fake.calls if c[0] == "merge"]


def test_merge_confirmed_interactively():
    fake = FakePlex()
    rc, _ = run(["--merge"], fake, answer="yes")
    assert rc == 0
    assert ("merge", "10", ("11",)) in fake.calls


def test_merge_yes_merges_into_lowest_cd_album_and_diffs():
    fake = FakePlex()
    rc, text = run(["--merge", "--yes"], fake)
    assert rc == 0
    assert [c for c in fake.calls if c[0] == "merge"] == [("merge", "10", ("11",))]
    assert "ratingKeys kept: 4, changed/lost: 0" in text
    assert "viewOffsets kept: 4, lost/changed: 0" in text
    assert "parentIndex=1" in text


def test_token_never_printed():
    for argv in ([], ["--merge", "--yes"]):
        _, text = run(argv, FakePlex())
        assert TOKEN not in text


def test_book_not_found():
    fake = FakePlex()
    lines: list[str] = []
    rc = probe.main(["--url", "u", "--token", TOKEN, "--section", "3", "--book", "nope"],
                    plex_factory=lambda u, t: fake, out=lines.append)
    assert rc == 1 and TOKEN not in "".join(lines)


# -- final fix 1: merge verification flag -------------------------------------
def db_with_settings(tmp_path):
    from pomocnik.store import Store
    path = str(tmp_path / "pomocnik.db")
    s = Store(path)
    s.set_setting("server_url", "http://x")
    s.set_setting("token", TOKEN)
    s.set_setting("section_key", "3")
    return path, s


def run_db(path, argv, fake):
    lines: list[str] = []
    rc = probe.main(["--db", path, *argv], plex_factory=lambda u, t: fake,
                    input_fn=lambda _p: "yes", out=lines.append)
    return rc, "\n".join(lines)


def test_clean_merge_sets_merge_verified(tmp_path):
    path, store = db_with_settings(tmp_path)
    rc, text = run_db(path, ["--book", "HP7", "--merge", "--yes"], FakePlex())
    assert rc == 0
    assert store.get_setting("merge_verified") == "1"
    assert "merge_verified=1" in text
    assert TOKEN not in text


def test_bad_track_order_does_not_verify(tmp_path):
    path, store = db_with_settings(tmp_path)
    rc, text = run_db(path, ["--book", "HP7", "--merge", "--yes"], FakePlex(bad_order=True))
    assert store.get_setting("merge_verified") is None
    assert "NOT verified" in text


def test_lost_offsets_do_not_verify(tmp_path):
    path, store = db_with_settings(tmp_path)
    rc, text = run_db(path, ["--book", "HP7", "--merge", "--yes"], FakePlex(lose_offset=True))
    assert store.get_setting("merge_verified") is None
    assert "NOT verified" in text


def test_read_only_probe_does_not_verify(tmp_path):
    path, store = db_with_settings(tmp_path)
    run_db(path, ["--book", "HP7"], FakePlex())
    assert store.get_setting("merge_verified") is None


def test_verify_ok_sets_flag_by_hand(tmp_path):
    path, store = db_with_settings(tmp_path)

    def no_plex(u, t):
        raise AssertionError("--verify-ok must not contact Plex")

    lines: list[str] = []
    rc = probe.main(["--db", path, "--verify-ok"], plex_factory=no_plex, out=lines.append)
    assert rc == 0
    assert store.get_setting("merge_verified") == "1"


def test_verify_ok_needs_db():
    lines: list[str] = []
    rc = probe.main(["--verify-ok"], out=lines.append)
    assert rc == 2
