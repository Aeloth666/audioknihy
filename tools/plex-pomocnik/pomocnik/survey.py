"""Průzkum knihovny (bez zápisu): v kolika albech a pod kterými autory knihy leží."""
from __future__ import annotations

from dataclasses import dataclass, field

from pomocnik import names
from pomocnik.books import Book


@dataclass
class BookState:
    book: Book
    album_keys: set[str]
    artist_keys: set[str]
    mixed_album: bool
    needs_merge: bool
    needs_artist_fix: bool
    # Doplňky pro apply (výchozí hodnoty, aby šel stav sestavit i ručně)
    mixed_folders: list[str] = field(default_factory=list)  # všechny knihy ve sdílených albech
    target_album: str | None = None    # album stop nejnižšího CD (cíl sloučení)
    correct_artist: str | None = None  # existující autor v Plexu odpovídající složce
    artist_movable: bool = False       # chybné autory lze bezpečně sloučit do correct_artist
    has_cover: bool = False
    multi_root: bool = False  # stejná relativní cesta pod více kořeny knihovny = dvě různé knihy


def artist_matches_folder(title: str | None, folder: str | None) -> bool:
    if not title or not title.strip() or not folder or not folder.strip():
        return False
    if names.fold(title).strip() == names.fold(folder).strip():
        return True
    return names.same_person(folder, title)


def _find_artist(folder: str | None, artists: dict[str, str]) -> str | None:
    """Jediný autor odpovídající složce; přesná shoda (bez diakritiky) má přednost."""
    if not folder:
        return None
    exact = [k for k, v in artists.items()
             if v and names.fold(v).strip() == names.fold(folder).strip()]
    if exact:
        return exact[0] if len(exact) == 1 else None
    loose = [k for k, v in artists.items() if artist_matches_folder(v, folder)]
    return loose[0] if len(loose) == 1 else None


def survey(books: list[Book], albums: dict[str, dict], artists: dict[str, str]) -> list[BookState]:
    album_books: dict[str, set[str]] = {}
    album_folders: dict[str, set[str | None]] = {}
    for b in books:
        for tr in b.tracks:
            album_books.setdefault(tr.album_key, set()).add(b.id)
            album_folders.setdefault(tr.album_key, set()).add(b.author_folder)
    artist_albums: dict[str, set[str]] = {}
    for key, a in albums.items():
        artist_albums.setdefault(str(a.get("artist_key", "")), set()).add(key)
    for b in books:
        for tr in b.tracks:
            artist_albums.setdefault(tr.artist_key, set()).add(tr.album_key)

    out: list[BookState] = []
    for b in books:
        album_keys = {tr.album_key for tr in b.tracks}
        artist_keys = {tr.artist_key for tr in b.tracks}
        shared = [a for a in album_keys if len(album_books.get(a, ())) > 1]
        mixed_folders = sorted(set().union(*(album_books[a] for a in shared))) if shared else []
        folder = b.author_folder
        correct = _find_artist(folder, artists)
        ok = (folder is not None and len(artist_keys) == 1
              and artist_matches_folder(artists.get(next(iter(artist_keys)), ""), folder))
        movable = False
        if not ok and folder is not None and not names.is_multi_author(folder) and correct:
            wrong = artist_keys - {correct}
            movable = bool(wrong) and all(
                w and all(album_folders.get(a) == {folder} for a in artist_albums.get(w, ()))
                for w in wrong
            )
        out.append(BookState(
            book=b,
            album_keys=album_keys,
            artist_keys=artist_keys,
            mixed_album=bool(shared),
            needs_merge=len(album_keys) > 1,
            needs_artist_fix=not ok,
            mixed_folders=mixed_folders,
            target_album=b.tracks[0].album_key if b.tracks else None,
            correct_artist=correct,
            artist_movable=movable,
            has_cover=any((albums.get(a) or {}).get("thumb") for a in album_keys),
            multi_root=len(b.roots) > 1,
        ))
    return out


def summary(states: list[BookState]) -> dict:
    return {
        "knihy": len(states),
        "rozdelene": sum(s.needs_merge for s in states),
        "bez_autora": sum(s.needs_artist_fix for s in states),
        "bez_obalu": sum(not s.has_cover for s in states),
        "nelze": sum(s.mixed_album or s.multi_root for s in states),
    }
