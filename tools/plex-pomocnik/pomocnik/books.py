"""Group Plex audiobook tracks into books by folder (CD/Disk subfolders merge)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

DISC_RE = re.compile(r"^(cd|disk|disc)[ _-]*(\d+)$", re.IGNORECASE)
_TOKEN_RE = re.compile(r"\d+|\D+")


@dataclass(frozen=True)
class Track:
    rating_key: str
    file: str
    album_key: str
    artist_key: str
    index: int
    view_offset: int = 0
    added_at: int = 0


@dataclass
class Book:
    id: str
    folder_name: str
    author_folder: str | None
    series_hint: str | None
    tracks: list[Track] = field(default_factory=list)
    roots: list[str] = field(default_factory=list)  # kořeny knihovny, ze kterých stopy jsou


def disc_number(folder_name: str) -> int | None:
    m = DISC_RE.match(folder_name.strip())
    return int(m.group(2)) if m else None


def _norm(path: str) -> str:
    return path.replace("\\", "/").rstrip("/")


def natural_key(s: str) -> list:
    """Natural sort key: '2' < '10'. Digits and text are kept type-aligned."""
    key: list = []
    for tok in _TOKEN_RE.findall(s):
        if tok[0].isdigit():
            key.append((0, int(tok), len(tok), ""))
        else:
            key.append((1, 0, 0, tok.casefold()))
    return key


def _find_root(path: str, roots: list[str]) -> str | None:
    best = None
    for r in roots:
        if path == r or path.startswith(r + "/"):
            if best is None or len(r) > len(best):
                best = r
    return best


def group_books(tracks: list[Track], roots: list[str]) -> list[Book]:
    norm_roots = [_norm(r) for r in roots]
    groups: dict[str, list[tuple[int, str, Track]]] = {}
    meta: dict[str, tuple[str, list[str]]] = {}
    book_roots: dict[str, set[str]] = {}
    for t in tracks:
        path = _norm(t.file)
        root = _find_root(path, norm_roots)
        if root is None:
            continue
        rel_parts = [p for p in path[len(root):].split("/") if p]
        if not rel_parts:
            continue
        dir_parts, file_name = rel_parts[:-1], rel_parts[-1]
        disc = 0
        if dir_parts:
            d = disc_number(dir_parts[-1])
            if d is not None:
                disc = d
                dir_parts = dir_parts[:-1]
        book_id = "/".join(dir_parts)
        groups.setdefault(book_id, []).append((disc, file_name, t))
        meta[book_id] = (root, dir_parts)
        book_roots.setdefault(book_id, set()).add(root)

    books: list[Book] = []
    for book_id, items in groups.items():
        root, parts = meta[book_id]
        items.sort(key=lambda it: (it[0], natural_key(it[1])))
        folder_name = parts[-1] if parts else root.rsplit("/", 1)[-1]
        author = parts[0] if len(parts) >= 2 else None
        series = parts[1] if len(parts) >= 3 else None
        books.append(Book(book_id, folder_name, author, series, [it[2] for it in items],
                          sorted(book_roots[book_id])))
    books.sort(key=lambda b: b.id)
    return books
