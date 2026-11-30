"""Běh pomocníka: párování knih a autorů s Databází knih, zápis do Plexu, plánovač.

Pravidla:
- Naráz běží jen jeden běh (zámek v Context); druhý požadavek hned vrátí ALREADY_RUNNING.
- Automaticky se nesahá na položky manual, hotovo ani preskoceno. Výjimka: hotová (ne ruční)
  kniha, která je znovu ve více albech, dostane se svolením ke slučování jen sloučení alb.
- Kontrola nových knih (po 15 min) bere jen stopy starší než 30 minut.
- SourceError u položky = chyba_zdroje (nikdy nenalezeno) a běh pokračuje.
- PlexError ukončí běh (finish_run ok=False) a vyhodí se dál; nic se nesmí skončit jako hotovo.
  Výjimka: HTTP 4xx kromě 401 při zápisu JEDNÉ položky označí jen tu položku („Chyba Plexu: …“,
  stav před zápisem zůstane) a běh pokračuje.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Callable

from pomocnik import apply, names
from pomocnik.books import group_books
from pomocnik.dbk import CANDIDATE_MIN, CONFIDENT, BookDetail, SourceError
from pomocnik.plex import PlexError, item_level, redact
from pomocnik.store import Item, Store
from pomocnik.survey import BookState, survey
from pomocnik.survey import summary as survey_summary

log = logging.getLogger("pomocnik.runner")

ALREADY_RUNNING = "already running"
SKIP_STATUSES = ("hotovo", "preskoceno")
CHECK_EVERY = 15 * 60
SETTLE = 30 * 60  # kontrola nových knih ignoruje stopy přidané v posledních 30 minutách
DAILY_HOUR = 4
POLL = 30.0
MAX_CANDIDATES = 5
NEAR_TIE = 0.05  # druhý kandidát s jiným názvem tak blízko vítězi -> ke kontrole
MSG_SOURCE = "Chyba zdroje (Databáze knih): "


@dataclass
class Progress:
    """Průběh aktuálního běhu pro webovou stránku (čte se z jiného vlákna)."""
    running: bool = False
    done: int = 0
    total: int = 0
    current: str = ""


@dataclass
class Context:
    plex: object
    store: Store
    dbk: object
    lock: threading.Lock = field(default_factory=threading.Lock)
    progress: Progress = field(default_factory=Progress)


def _safe(ctx: Context, text: str) -> str:
    """Text chyby bez tokenu (uložený i aktuální v klientovi Plexu)."""
    return redact(text, ctx.store.get_setting("token"), getattr(ctx.plex, "token", None))


def merges_allowed(store: Store) -> bool:
    """Slučování alb i autorů: po potvrzení průzkumu A po ověření sloučení na jedné knize."""
    return store.get_setting("confirmed") == "1" and store.get_setting("merge_verified") == "1"


def _skippable(item: Item | None) -> bool:
    return item is not None and (item.manual or item.status in SKIP_STATUSES)


def _classify(score: float) -> str:
    if score >= CONFIDENT:
        return "jiste"
    if score >= CANDIDATE_MIN:
        return "ke_kontrole"
    return "nenalezeno"


def _near_tie(cands: list) -> bool:
    """Jiný titul (bez diakritiky a velikosti písmen) se skóre >= CONFIDENT nebo do NEAR_TIE od vítěze."""
    top = cands[0]
    title = names.fold(top.title).strip()
    return any(
        names.fold(c.title).strip() != title
        and (c.score >= CONFIDENT or top.score - c.score <= NEAR_TIE)
        for c in cands[1:]
    )


def _mark(store: Store, item_id: str, kind: str, status: str, *, match_url: str | None = None,
          candidates: list | None = None, message: str | None = None) -> None:
    item = store.item(item_id)
    if item is None:
        item = Item(item_id, kind, status, None, False, "[]", None, None, time.time())
    item.status = status
    item.match_url = match_url
    item.candidates_json = json.dumps(candidates or [], ensure_ascii=False)
    item.message = message
    item.updated_at = time.time()
    store.upsert_item(item)


def _source_error(store: Store, item_id: str, kind: str, e: Exception) -> None:
    _mark(store, item_id, kind, "chyba_zdroje", message=MSG_SOURCE + str(e))


def _author_key(state: BookState) -> str | None:
    """Autor v Plexu, kterému patří metadata autora (None = nelze určit)."""
    folder = state.book.author_folder
    if folder is None or names.is_multi_author(folder):
        return None
    if not state.needs_artist_fix:
        return next(iter(state.artist_keys), None)
    if state.artist_movable and state.correct_artist:
        return state.correct_artist
    return None


class _Stats:
    def __init__(self) -> None:
        self.books = self.written = self.errors = self.plex_errors = 0


def _write_item(ctx: Context, stats: _Stats, item_id: str, write: Callable[[], None]) -> bool:
    """Zápis jedné položky. Chyba Plexu 4xx (kromě 401) se týká jen jí: položka dostane zprávu
    „Chyba Plexu: …“, její stav před zápisem zůstane a běh pokračuje. Jiné chyby ho ukončí."""
    try:
        write()
    except PlexError as e:
        if not item_level(e):
            raise
        stats.plex_errors += 1
        text = _safe(ctx, f"Chyba Plexu: {e}")
        log.warning("%s: %s", item_id, text)
        item = ctx.store.item(item_id)
        if item is not None:
            item.message = text
            item.updated_at = time.time()
            ctx.store.upsert_item(item)
        return False
    return True


def _book_step(ctx: Context, state: BookState, write: bool, allow_merge: bool,
               merged: set[str], stats: _Stats) -> None:
    store, book = ctx.store, state.book
    if not book.id:
        return  # soubory v kořeni knihovny (nebo CD složka v kořeni): nikdy nezapisovat
    existing = store.item(book.id)
    if (existing is not None and existing.status == "hotovo" and not existing.manual
            and state.needs_merge and not state.mixed_album and not state.multi_root):
        # hotová kniha, ke které později přibylo CD: jen sloučit, metadata nepřepisovat
        if write and allow_merge:
            stats.books += 1
            if _write_item(ctx, stats, book.id, lambda: apply.merge_only(state, ctx.plex, store)):
                stats.written += 1
        return
    if _skippable(existing):
        return
    stats.books += 1
    if state.mixed_album or state.multi_root:
        # bez dotazu na web; apply_book označí nelze_automaticky
        apply.apply_book(state, BookDetail("", "", None, None, None), ctx.plex, store,
                         allow_merge=allow_merge, merged_artists=merged)
        return
    author = None if (book.author_folder is None or names.is_multi_author(book.author_folder)) \
        else book.author_folder
    try:
        cands = ctx.dbk.search_books(book.folder_name, author)
    except SourceError as e:
        stats.errors += 1
        _source_error(store, book.id, "book", e)
        return
    top = cands[0] if cands else None
    status = _classify(top.score) if top else "nenalezeno"
    if status == "jiste" and _near_tie(cands):
        status = "ke_kontrole"  # např. „Metro 2033“ vs „Metro 2034“: rozhodne člověk
    pending =existing is not None and existing.status == "ke_kontrole" and bool(existing.match_url)
    if pending and (status != "jiste" or top.url == existing.match_url):
        return  # už zapsáno a čeká na kontrolu; nepřepisovat
    dumped = [asdict(c) for c in cands[:MAX_CANDIDATES]] if status != "nenalezeno" else []
    _mark(store, book.id, "book", status,
          match_url=top.url if status == "jiste" else None, candidates=dumped)
    if status != "jiste" or not write:
        return
    try:
        detail = ctx.dbk.book(top.url)
    except SourceError as e:
        stats.errors += 1
        _source_error(store, book.id, "book", e)
        return
    if _write_item(ctx, stats, book.id, lambda: apply.apply_book(
            state, detail, ctx.plex, store, allow_merge=allow_merge, merged_artists=merged)):
        stats.written += 1


def _author_step(ctx: Context, state: BookState, write: bool, seen: set[str], stats: _Stats) -> None:
    store = ctx.store
    folder = state.book.author_folder
    key = _author_key(state)
    if key is None or folder is None or key in seen:
        return
    seen.add(key)
    item_id = apply.author_item_id(key)
    existing = store.item(item_id)
    if _skippable(existing):
        return
    try:
        cands = ctx.dbk.search_authors(folder)
    except SourceError as e:
        stats.errors += 1
        _source_error(store, item_id, "author", e)
        return
    top = cands[0] if cands else None
    status = _classify(top.score) if top else "nenalezeno"
    dumped = [asdict(c) for c in cands[:MAX_CANDIDATES]] if status != "nenalezeno" else []
    _mark(store, item_id, "author", status,
          match_url=top.url if status == "jiste" else None, candidates=dumped)
    if status != "jiste" or not write:
        return
    try:
        detail = ctx.dbk.author(top.url)
    except SourceError as e:
        stats.errors += 1
        _source_error(store, item_id, "author", e)
        return
    if _write_item(ctx, stats, item_id, lambda: apply.apply_author(key, detail, ctx.plex, store)):
        stats.written += 1


def _roots(ctx: Context) -> tuple[str, list[str]]:
    section = ctx.store.get_setting("section_key")
    if not section:
        raise RuntimeError("Není vybraná knihovna (section_key)")
    for key, _title, paths in ctx.plex.music_sections():
        if key == section:
            return section, list(paths)
    raise PlexError(f"Knihovna {section} nenalezena")


def run_once(ctx: Context, write: bool, only_books: set[str] | None = None) -> str | None:
    """Jeden běh. Vrací ALREADY_RUNNING, když už jiný běh probíhá; jinak None."""
    if not ctx.lock.acquire(blocking=False):
        log.info("Běh už probíhá")
        return ALREADY_RUNNING
    run_id = None
    progress = ctx.progress
    progress.done, progress.total, progress.current = 0, 0, ""
    progress.running = True
    try:
        run_id = ctx.store.start_run()
        try:
            section, roots = _roots(ctx)
            tracks = ctx.plex.tracks(section)
            books = group_books(tracks, roots)
            states = survey(books, ctx.plex.albums(section), ctx.plex.artists(section))
            if only_books is None:
                ctx.store.set_setting("summary", json.dumps(survey_summary(states), ensure_ascii=False))
            else:
                states = [s for s in states if s.book.id in only_books]
            progress.total = len(states)
            allow_merge = write and merges_allowed(ctx.store)
            merged: set[str] = set()
            seen_authors: set[str] = set()
            stats = _Stats()
            for state in states:
                progress.current = state.book.folder_name
                _book_step(ctx, state, write, allow_merge, merged, stats)
                _author_step(ctx, state, write, seen_authors, stats)
                progress.done += 1
        except PlexError as e:
            ctx.store.finish_run(run_id, ok=False, message=_safe(ctx, f"Chyba Plexu: {e}"))
            run_id = None
            raise
        except Exception as e:
            ctx.store.finish_run(run_id, ok=False, message=_safe(ctx, f"{type(e).__name__}: {e}"))
            run_id = None
            raise
        ctx.store.finish_run(
            run_id, ok=True,
            message=f"knih {stats.books}, zapsáno {stats.written}, chyb zdroje {stats.errors}, "
                    f"chyb Plexu {stats.plex_errors}")
        run_id = None
        return None
    finally:
        if run_id is not None:  # nepředpokládané přerušení (např. BaseException)
            ctx.store.finish_run(run_id, ok=False, message="Běh přerušen")
        progress.running = False
        progress.current = ""
        ctx.lock.release()


def book_state(ctx: Context, book_id: str) -> BookState | None:
    """Aktuální stav jedné knihy v Plexu (pro ruční volbu na webu)."""
    section, roots = _roots(ctx)
    books = group_books(ctx.plex.tracks(section), roots)
    if not any(b.id == book_id for b in books):
        return None
    # survey potřebuje všechny knihy (sdílená alba, autoři)
    states = survey(books, ctx.plex.albums(section), ctx.plex.artists(section))
    return next((s for s in states if s.book.id == book_id), None)


def next_daily(now: float, hour: int = DAILY_HOUR) -> float:
    d = dt.datetime.fromtimestamp(now)
    target = d.replace(hour=hour, minute=0, second=0, microsecond=0)
    if target <= d:
        target += dt.timedelta(days=1)
    return target.timestamp()


class Scheduler(threading.Thread):
    """Denní plný běh ve 4:00 místního času a po 15 minutách kontrola nových knih."""

    def __init__(self, ctx: Context, now: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] | None = None):
        super().__init__(daemon=True, name="pomocnik-scheduler")
        self.ctx = ctx
        self._now = now
        self._stop_event = threading.Event()
        self._sleep = sleep or self._stop_event.wait
        t = now()
        self._next_daily = next_daily(t)
        self._next_check = t + CHECK_EVERY
        self._since: int | None = None  # max addedAt, které už jsme viděli

    def stop(self) -> None:
        self._stop_event.set()

    def _write_flag(self) -> bool:
        return self.ctx.store.get_setting("confirmed") == "1"

    def tick(self) -> None:
        try:
            self._tick()
        except Exception as e:  # plánovač nikdy nespadne; chyba je v tabulce běhů / logu
            log.warning("Plánovač: %s", _safe(self.ctx, f"{type(e).__name__}: {e}"))

    def _tick(self) -> None:
        now = self._now()
        if now >= self._next_daily:
            self._next_daily = next_daily(now)
            self._next_check = now + CHECK_EVERY
            run_once(self.ctx, write=self._write_flag())
            self._since = None  # po plném běhu nový základ
            return
        if now >= self._next_check:
            self._next_check = now + CHECK_EVERY
            self._check_new()

    def _check_new(self) -> None:
        section, roots = _roots(self.ctx)
        if self._since is None:
            tracks = self.ctx.plex.tracks(section)
            self._since = max((t.added_at for t in tracks), default=0)
            return
        new = self.ctx.plex.recently_added(section, self._since)
        if not new:
            return
        # Stopy z posledních SETTLE sekund Plex možná ještě skenuje: knihu s takovou stopou
        # necháme na příště (její čerstvé stopy zůstanou novější než _since).
        cutoff = self._now() - SETTLE
        settled = [t for t in new if t.added_at <= cutoff]
        if not settled:
            return
        fresh = [t for t in new if t.added_at > cutoff]
        ids = {b.id for b in group_books(settled, roots)} - {b.id for b in group_books(fresh, roots)}
        newest = max(t.added_at for t in settled)
        if not ids or run_once(self.ctx, write=self._write_flag(), only_books=ids) is None:
            self._since = newest

    def run(self) -> None:
        while not self._stop_event.is_set():
            self.tick()
            self._sleep(POLL)
