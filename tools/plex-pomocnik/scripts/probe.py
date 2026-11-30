"""Probe one book against a live Plex server (read-only unless --merge)."""
from __future__ import annotations

import argparse
import sys
import uuid
from typing import Callable

import httpx

from pomocnik.books import Book, Track, group_books
from pomocnik.plex import Plex, PlexError
from pomocnik.store import Store


def _default_factory(url: str, token: str) -> Plex:
    p = Plex(httpx.Client(), "plex-pomocnik-probe-" + uuid.uuid4().hex[:8])
    p.connect(url, token)
    return p


def _disc(rel: str) -> str:
    parts = rel.split("/")
    return parts[-2] if len(parts) >= 2 else "-"


def _find_book(plex, section: str, book_id: str) -> tuple[Book | None, list[str]]:
    roots: list[str] = []
    for key, _title, locs in plex.music_sections():
        if str(key) == str(section):
            roots = list(locs)
    books = group_books(plex.tracks(section), roots)
    want = book_id.strip("/").replace("\\", "/")
    return next((b for b in books if b.id == want), None), roots


def _rel(track: Track, roots: list[str]) -> str:
    path = track.file.replace("\\", "/")
    for r in sorted((r.replace("\\", "/").rstrip("/") for r in roots), key=len, reverse=True):
        if path.startswith(r + "/"):
            return path[len(r) + 1:]
    return path


def _print_book(plex, section: str, book: Book, roots: list[str], out) -> None:
    albums = plex.albums(section)
    artists = plex.artists(section)
    album_keys = list(dict.fromkeys(t.album_key for t in book.tracks))
    artist_keys = list(dict.fromkeys(t.artist_key for t in book.tracks))
    out(f"Book: {book.id}")
    out("Albums:")
    for k in album_keys:
        out(f"  {k}  {albums.get(k, {}).get('title', '?')}")
    out("Artists:")
    for k in artist_keys:
        out(f"  {k}  {artists.get(k, '?')}")
    out("Tracks (ratingKey | disc folder | file | index | viewOffset | album):")
    for t in book.tracks:
        rel = _rel(t, roots)
        out(f"  {t.rating_key} | {_disc(rel)} | {rel.split('/')[-1]} | {t.index} | "
            f"{t.view_offset} | {t.album_key}")


def _diff(before: Book, after: Book, out) -> bool:
    """Prints the diff; True when every ratingKey and every viewOffset was kept."""
    old = {t.rating_key: t for t in before.tracks}
    new = {t.rating_key: t for t in after.tracks}
    kept = [k for k in old if k in new]
    changed = [k for k in old if k not in new]
    added = [k for k in new if k not in old]
    out("Diff summary:")
    out(f"  ratingKeys kept: {len(kept)}, changed/lost: {len(changed)}, new: {len(added)}")
    if changed:
        out("  missing after merge: " + ", ".join(changed))
    if added:
        out("  new after merge: " + ", ".join(added))
    vo_kept = [k for k in kept if old[k].view_offset == new[k].view_offset]
    vo_lost = [k for k in kept if old[k].view_offset != new[k].view_offset]
    out(f"  viewOffsets kept: {len(vo_kept)}, lost/changed: {len(vo_lost)}")
    for k in vo_lost:
        out(f"    {k}: {old[k].view_offset} -> {new[k].view_offset}")
    return not changed and not added and not vo_lost


def _print_order(plex, album_key: str, expected: list[str], out) -> bool:
    """Prints Plex's track order; True when it equals the book order (disc, then file)."""
    out(f"Track order in album {album_key} as Plex returns it:")
    got = []
    for m in plex.children(album_key):
        got.append(str(m.get("ratingKey")))
        out(f"  index={m.get('index')} parentIndex={m.get('parentIndex')} "
            f"ratingKey={m.get('ratingKey')} title={m.get('title')}")
    ok = got == expected
    out("  order: " + ("correct" if ok else "WRONG, expected " + ", ".join(expected)))
    return ok


def _record_verification(store: Store | None, ok: bool, reasons: list[str], out) -> None:
    if not ok:
        out("Merge NOT verified (" + "; ".join(reasons) + "). merge_verified stays unset; "
            "bulk merges stay off.")
        return
    if store is None:
        out("Merge looks correct, but without --db nothing was saved. "
            "Run probe.py --db <pomocnik.db> --verify-ok to allow bulk merges.")
        return
    store.set_setting("merge_verified", "1")
    out("Merge verified: merge_verified=1 saved. Bulk merges are now allowed.")


def main(argv: list[str] | None = None,
         plex_factory: Callable[[str, str], object] = _default_factory,
         input_fn: Callable[[str], str] = input,
         out: Callable[[str], None] = print) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", help="pomocnik.db with server_url, token and section_key settings")
    ap.add_argument("--url")
    ap.add_argument("--token")
    ap.add_argument("--section")
    ap.add_argument("--book", help="book folder relative to the library root")
    ap.add_argument("--merge", action="store_true",
                    help="merge the book's albums (WRITE); with --db a clean result sets merge_verified=1")
    ap.add_argument("--yes", action="store_true", help="skip the confirmation prompt")
    ap.add_argument("--verify-ok", action="store_true",
                    help="set merge_verified=1 in --db by hand (after checking a merge yourself)")
    a = ap.parse_args(argv)

    store = Store(a.db) if a.db else None
    if a.verify_ok:
        if store is None:
            out("--verify-ok needs --db.")
            return 2
        store.set_setting("merge_verified", "1")
        out("merge_verified=1 saved. Bulk merges are now allowed.")
        return 0
    if not a.book:
        out("Need --book (or --verify-ok).")
        return 2

    url, token, section = a.url, a.token, a.section
    if store is not None:
        url = url or store.get_setting("server_url")
        token = token or store.get_setting("token")
        section = section or store.get_setting("section_key")
    if not (url and token and section):
        out("Need --db, or all of --url, --token and --section.")
        return 2

    try:
        plex = plex_factory(url, token)
        book, roots = _find_book(plex, section, a.book)
        if book is None:
            out(f"Book not found: {a.book}")
            return 1
        _print_book(plex, section, book, roots, out)
        if not a.merge:
            return 0

        target = book.tracks[0].album_key  # lowest CD (books sorted by disc, file)
        others = [k for k in dict.fromkeys(t.album_key for t in book.tracks) if k != target]
        if not others:
            out("Book is already in a single album; nothing to merge.")
            return 0
        if not a.yes:
            try:
                ans = input_fn(f"Merge albums {', '.join(others)} into {target}? Type 'yes': ")
            except EOFError:
                ans = ""
            if ans.strip().lower() != "yes":
                out("Aborted, nothing changed.")
                return 1
        plex.merge(target, others)
        out(f"Merged {', '.join(others)} into {target}.")
        after, roots = _find_book(plex, section, a.book)
        if after is None:
            out("Book not found after merge.")
            return 1
        out("--- After merge ---")
        _print_book(plex, section, after, roots, out)
        reasons = []
        if not _diff(book, after, out):
            reasons.append("ratingKeys or viewOffsets changed")
        if len({t.album_key for t in after.tracks}) != 1:
            reasons.append("book is still in more than one album")
        else:
            # stejně jako pomocník: přečíslovat stopy v pořadí CD, pak ověřit pořadí
            from pomocnik.apply import _renumber
            _renumber(plex, section, after.tracks[0].album_key, after)
        if not _print_order(plex, after.tracks[0].album_key,
                            [t.rating_key for t in after.tracks], out):
            reasons.append("track order is wrong")
        _record_verification(store, not reasons, reasons, out)
        return 0
    except PlexError as e:
        out(f"Plex error: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
