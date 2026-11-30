"""Zápis do Plexu: sloučení alb, oprava autora, metadata alba a autora, návrat.

Pravidla:
- Album s více knihami (mixed_album) se nikdy nezapisuje, stejně jako kniha ze dvou kořenů
  knihovny (multi_root) a soubory přímo v kořeni (book.id == "", ani ručně).
- Původní hodnoty se uloží do Item.originals_json PŘED prvním zápisem (a při
  opakovaném použití se nepřepíšou, aby revert vrátil skutečný původní stav).
- Prázdné hodnoty z Databáze knih se nezapisují (nemažou existující data).
- Automatické volání (manual=False) nesahá na položku označenou jako ruční.
- Sloučení (alb i autorů) se nevrací.
"""
from __future__ import annotations

import json
import time

from pomocnik import names
from pomocnik.dbk import AuthorDetail, BookDetail
from pomocnik.plex import PlexError, redact
from pomocnik.store import Item, Store
from pomocnik.survey import BookState

MSG_ARTIST = "autora nelze přesunout automaticky"
MSG_NO_MERGE = "kniha je ve více albech; čeká na povolení slučování"
MSG_NO_ARTIST_MERGE = "oprava autora čeká na povolení slučování"
MSG_MIXED = "Album obsahuje více knih, nelze opravit automaticky: "
MSG_MULTI_ROOT = "Stejná složka je ve více kořenech knihovny, nelze opravit automaticky: "
MSG_ROOT ="Soubory v kořeni knihovny (bez složky knihy) se nezapisují."
MSG_FOREIGN ="Album obsahuje soubory, které do knihy nepatří; nesloučeno: "
MSG_REVERTED ="Vráceno na původní hodnoty (sloučení alb se nevrací)."
MSG_THUMB = " Původní obal vyber v Plexu ručně (zůstává mezi obaly)."


def author_item_id(artist_key: str) -> str:
    """Klíč položky autora v tabulce items (odlišený od cest ke knihám)."""
    return f"artist:{artist_key}"


# -- pomocné -------------------------------------------------------------
def _section(store: Store) -> str:
    s = store.get_setting("section_key")
    if not s:
        raise RuntimeError("Není vybraná knihovna (section_key)")
    return s


def _save(store: Store, item: Item) -> None:
    item.updated_at = time.time()
    store.upsert_item(item)


def _load(store: Store, item_id: str, kind: str, manual: bool) -> Item | None:
    """Uložená položka, nová položka, nebo None když je ruční a volání automatické."""
    item = store.item(item_id)
    if item is not None and item.manual and not manual:
        return None
    if item is None:
        item = Item(item_id, kind, "nove", None, False, "[]", None, None, time.time())
    return item


def _snapshot(plex, key: str) -> dict:
    m = plex.metadata(key) or {}
    return {
        "title": m.get("title") or "",
        "titleSort": m.get("titleSort") or "",
        "summary": m.get("summary") or "",
        "year": m.get("year"),
        "genres": [g.get("tag") for g in m.get("Genre") or [] if g.get("tag")],
        "thumb": m.get("thumb"),
    }


def title_sort(d: BookDetail) -> str | None:
    if not d.series or not d.title:
        return None
    if d.series_no is not None:
        return f"{d.series} {d.series_no:02d} {d.title}"
    return f"{d.series} {d.title}"


def summary_text(d: BookDetail) -> str | None:
    desc = (d.description or "").strip()
    if not d.series:
        return desc or None
    head = f"Série: {d.series}" + (f", díl {d.series_no}" if d.series_no is not None else "")
    return f"{head}\n\n{desc}" if desc else head


def book_fields(d: BookDetail) -> dict:
    fields: dict = {}
    if d.title and d.title.strip():
        fields["title"] = d.title.strip()
    if sort := title_sort(d):
        fields["titleSort"] = sort
    if summ := summary_text(d):
        fields["summary"] = summ
    if d.year:
        fields["year"] = d.year
    genres = [g for g in d.genres if g and g.strip()]
    if genres:
        fields["genre"] = genres
    return fields


def _part_file(m: dict) -> str | None:
    media = (m.get("Media") or [{}])[0]
    part = (media.get("Part") or [{}])[0]
    return part.get("file")


def _migrate_positions(plex, album_key: str, before: dict[str, tuple[str, int]]) -> None:
    """Po sloučení vrátí pozice stopám, kterým se změnil ratingKey nebo se ztratil viewOffset."""
    for m in plex.children(album_key):
        old = before.get(_part_file(m) or "")
        if old is None:
            continue
        old_key, offset = old
        if offset <= 0:
            continue
        new_key = str(m.get("ratingKey", ""))
        if not new_key:
            continue
        if new_key != old_key or int(m.get("viewOffset") or 0) == 0:
            plex.set_position(new_key, offset)


def _renumber(plex, section: str, album_key: str, book) -> None:
    """Po sloučení CD přečísluje stopy 1..N v pořadí knihy (CD1 → CD2 → …).

    Soubory obvykle nemají v tazích číslo disku, takže by Plex stopy různých CD promíchal.
    """
    key_of = {(_part_file(m) or ""): str(m.get("ratingKey", "")) for m in plex.children(album_key)}
    index_of = {str(m.get("ratingKey", "")): m.get("index") for m in plex.children(album_key)}
    for n, t in enumerate(book.tracks, start=1):
        key = key_of.get(t.file)
        if key and index_of.get(key) != n:
            plex.edit(section, key, 10, {"index": n}, lock=True)


def _fresh_tracks(plex, state: BookState) -> tuple[dict[str, tuple[str, int]], list[str]]:
    """Čerstvý obsah všech alb knihy těsně před sloučením.

    Vrací ({soubor: (ratingKey, viewOffset)} pro přesun pozic, cizí soubory). Cizí soubor
    (není mezi stopami knihy) znamená neúplný seznam stop nebo cizí knihu v albu: nesloučit.
    """
    own = {t.file for t in state.book.tracks}
    before: dict[str, tuple[str, int]] = {}
    foreign: list[str] = []
    for album in sorted(state.album_keys):
        for m in plex.children(album):
            f = _part_file(m)
            if not f or f not in own:
                foreign.append(f or f"ratingKey {m.get('ratingKey', '?')}")
                continue
            before[f] = (str(m.get("ratingKey", "")), int(m.get("viewOffset") or 0))
    return before, sorted(foreign)


def _artist_plan(state: BookState) -> tuple[list[str], str | None]:
    """(chybní autoři ke sloučení do state.correct_artist, zpráva pro kontrolu)."""
    if not state.needs_artist_fix:
        return [], None
    folder = state.book.author_folder
    if folder is None or names.is_multi_author(folder):
        return [], MSG_ARTIST
    wrong = sorted(k for k in state.artist_keys - {state.correct_artist} if k)
    if not (state.artist_movable and state.correct_artist and wrong):
        return [], MSG_ARTIST
    return wrong, None


# -- veřejné --------------------------------------------------------------
def apply_book(state: BookState, detail: BookDetail, plex, store: Store,
               allow_merge: bool, manual: bool = False,
               merged_artists: set[str] | None = None) -> None:
    """merged_artists: shared by the caller across one run; artist keys already merged away."""
    book = state.book
    if not book.id:
        raise ValueError(MSG_ROOT)
    item = _load(store, book.id, "book", manual)
    if item is None:
        return
    if (not manual and item.status == "ke_kontrole" and item.match_url
            and item.match_url == detail.url):
        return  # už zapsáno a čeká na kontrolu; nepřepisovat opravy uživatele v Plexu
    if state.mixed_album:
        item.status = "nelze_automaticky"
        item.message = MSG_MIXED + ", ".join(state.mixed_folders)
        _save(store, item)
        return
    if state.multi_root:
        item.status = "nelze_automaticky"
        item.message = MSG_MULTI_ROOT + ", ".join(book.roots)
        _save(store, item)
        return
    if state.needs_merge and not allow_merge:
        item.message = MSG_NO_MERGE
        _save(store, item)
        return
    wrong_artists, artist_msg = _artist_plan(state)
    if merged_artists is not None:
        wrong_artists = [w for w in wrong_artists if w not in merged_artists]
    if wrong_artists and not allow_merge:
        item.message = MSG_NO_ARTIST_MERGE
        _save(store, item)
        return
    target = state.target_album
    if not target:
        raise ValueError(f"Kniha {book.id} nemá žádné album")
    section = _section(store)
    others = sorted(state.album_keys - {target})
    before: dict[str, tuple[str, int]] = {}
    if others:
        before, foreign = _fresh_tracks(plex, state)
        if foreign:
            item.status = "nelze_automaticky"
            item.message = MSG_FOREIGN + ", ".join(foreign)
            _save(store, item)
            return

    if item.originals_json is None:
        originals = {"kind": "book", "album_key": target, "merged": [], **_snapshot(plex, target)}
    else:
        originals = json.loads(item.originals_json)
    originals["merged"] = sorted(set(originals.get("merged", [])) | set(others))
    if wrong_artists:
        originals["artist_merged"] = sorted(set(originals.get("artist_merged", [])) | set(wrong_artists))
    fields = book_fields(detail)
    applied = originals.setdefault("applied_genres", [])
    applied += [g for g in fields.get("genre", []) if g not in applied]
    item.originals_json = json.dumps(originals, ensure_ascii=False)
    item.match_url = detail.url
    if manual:
        item.manual = True
    _save(store, item)  # původní hodnoty jsou uložené před prvním zápisem

    try:
        if others:
            plex.merge(target, others)
            _migrate_positions(plex, target, before)
            _renumber(plex, section, target, state.book)
        if wrong_artists:
            plex.merge(state.correct_artist, wrong_artists)
            if merged_artists is not None:
                merged_artists.update(wrong_artists)
        if fields:
            plex.edit(section, target, 9, fields)
        if detail.cover:
            plex.set_poster(target, detail.cover)
    except PlexError as e:
        item.message = redact(f"Chyba Plexu: {e}", store.get_setting("token"), getattr(plex, "token", None))
        _save(store, item)
        raise
    item.status = "ke_kontrole" if artist_msg else "hotovo"
    item.message = artist_msg
    _save(store, item)


def merge_only(state: BookState, plex, store: Store) -> None:
    """Sloučí alba už hotové knihy (např. později přidané CD); metadata nepřepisuje.

    Volá se jen se svolením ke slučování. Cílem je album, do kterého se dřív zapsala
    metadata (originals.album_key), aby zapsané údaje zůstaly; jinak album nejnižšího CD.
    """
    book = state.book
    if not book.id:
        raise ValueError(MSG_ROOT)
    item = store.item(book.id)
    if item is None or state.mixed_album or state.multi_root or not state.needs_merge:
        return
    originals = json.loads(item.originals_json) if item.originals_json else {}
    target = originals.get("album_key")
    if target not in state.album_keys:
        target = state.target_album
    others = sorted(state.album_keys - {target})
    if not target or not others:
        return
    before, foreign = _fresh_tracks(plex, state)
    if foreign:
        item.status = "nelze_automaticky"
        item.message = MSG_FOREIGN + ", ".join(foreign)
        _save(store, item)
        return
    if originals:
        originals["merged"] = sorted(set(originals.get("merged", [])) | set(others))
        item.originals_json = json.dumps(originals, ensure_ascii=False)
        _save(store, item)
    try:
        plex.merge(target, others)
        _migrate_positions(plex, target, before)
        _renumber(plex, _section(store), target, book)
    except PlexError as e:
        item.message = redact(f"Chyba Plexu: {e}", store.get_setting("token"), getattr(plex, "token", None))
        _save(store, item)
        raise
    item.message = None
    _save(store, item)


def apply_author(artist_key: str, detail: AuthorDetail, plex, store: Store,
                 manual: bool = False) -> None:
    item = _load(store, author_item_id(artist_key), "author", manual)
    if item is None:
        return
    section = _section(store)
    if item.originals_json is None:
        snap = _snapshot(plex, artist_key)
        item.originals_json = json.dumps(
            {"kind": "author", "key": artist_key, "summary": snap["summary"], "thumb": snap["thumb"]},
            ensure_ascii=False)
    item.match_url = detail.url
    if manual:
        item.manual = True
    _save(store, item)
    try:
        if detail.bio and detail.bio.strip():
            plex.edit(section, artist_key, 8, {"summary": detail.bio.strip()})
        if detail.photo:
            plex.set_poster(artist_key, detail.photo)
    except PlexError as e:
        item.message = redact(f"Chyba Plexu: {e}", store.get_setting("token"), getattr(plex, "token", None))
        _save(store, item)
        raise
    item.status = "hotovo"
    item.message = None
    _save(store, item)


def revert(book_id: str, plex, store: Store) -> None:
    """Vrátí uložená pole (název, řazení, popis, rok, žánry, obal). Sloučení zůstávají."""
    item = store.item(book_id)
    if item is None or not item.originals_json:
        return
    o = json.loads(item.originals_json)
    section = _section(store)
    if o.get("kind") == "author":
        key, type_ = o["key"], 8
        fields: dict = {"summary": o.get("summary") or ""}
        remove: list[str] = []
    else:
        key, type_ = o["album_key"], 9
        fields = {}
        if o.get("title"):
            fields["title"] = o["title"]
        fields["titleSort"] = o.get("titleSort") or ""
        fields["summary"] = o.get("summary") or ""
        fields["year"] = o["year"] if o.get("year") is not None else ""
        original_genres = list(o.get("genres") or [])
        if original_genres:
            fields["genre"] = original_genres
        # genre[i].tag.tag jen přidává; zapsané žánry, které tam původně nebyly, odebrat
        remove = [g for g in o.get("applied_genres") or [] if g not in original_genres]
    plex.edit(section, key, type_, fields, lock=False, remove_genres=remove or None)
    message = MSG_REVERTED
    thumb = o.get("thumb")
    if thumb and str(thumb).startswith(("http://", "https://")):
        plex.set_poster(key, thumb)
    elif thumb:
        message += MSG_THUMB
    item.status = "preskoceno"
    item.originals_json = None
    item.message = message
    _save(store, item)
