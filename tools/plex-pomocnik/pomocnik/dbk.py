"""Klient Databáze knih (databazeknih.cz): hledání knih a autorů, detaily.

Web nemá API, parsuje se HTML (regulární výrazy + JSON-LD). Značky, na kterých
parsování stojí, jsou níže jako konstanty (ověřeno na živých stránkách 2026-11).
"""
from __future__ import annotations

import html as htmllib
import json
import re
import time
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import quote

import httpx

from pomocnik import names

CONFIDENT = 0.85
CANDIDATE_MIN = 0.4
PARTIAL_AUTHOR = 0.8  # strop pro neúplnou/nejednoznačnou shodu autora (pod CONFIDENT)
MAX_COVER_CHECKS = 5  # tolik nejlepších výsledků zkusíme povýšit na větší obálku (HEAD)

# Stejné UA jako CoverSearch.kt (web bez prohlížečového UA odmítá).
BROWSER_UA = (
    "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120 Mobile Safari/537.36"
)

# --- URL a značky (viz uložené fixtury v tests/fixtures) ---------------------
SEARCH_BOOKS_PATH = "/vyhledavani/knihy?q="      # výsledky: <p class='new'> bloky
SEARCH_AUTHORS_PATH = "/vyhledavani/autori?q="   # výsledky: <div class='autbox'>
CV_PATH = "/zivotopis/"                          # plný životopis: /zivotopis/<slug-id>

BOOK_BLOCK_SPLIT = "<p class='new'>"
BOOK_IMG = re.compile(r"""<img\s+src="([^"]*/img/books/[^"]+)"[^>]*?title="([^"]*)\"""")
BOOK_LINK = re.compile(r"""<a\s+href=["'](/prehled-knihy/[^"']+)["']""")
BOOK_POZN = re.compile(r"""<span class='pozn'>(.*?)</span>""", re.S)

AUTHOR_BOX = re.compile(r"""<div class='autbox'>(.*?)</a>""", re.S)
AUTHOR_LINK = re.compile(r"""<a href='(/autori/[^']+)'""")
AUTHOR_BG = re.compile(r"""background-image:url\("([^"]+)"\)""")
AUTHOR_NAME = re.compile(r"""</div>\s*(.*?)\s*(?:<span|$)""", re.S)

JSON_LD = re.compile(r"""<script type="application/ld\+json">(.*?)</script>""", re.S)
H1 = re.compile(r"""<h1[^>]*>(.*?)</h1>""", re.S)
OG_IMAGE = re.compile(r"""<meta property="og:image" content="([^"]+)\"""")
# Plná anotace knihy: <h2>O knize …</h2><p class='new2 odtop'>…</p> (JSON-LD ji zkracuje)
BOOK_DESC = re.compile(r"""<h2>O knize.*?</h2>\s*<p class='new2 odtop'>(.*?)</p>""", re.S)
SHOW_MORE = re.compile(r"""<a [^>]*show_hide_more[^>]*>.*?</a>""", re.S)
SERIES_BOX = re.compile(r"""class="lora book_detail_serie_info">(.*?)</div>""", re.S)
SERIES_NAME = re.compile(r"""<a[^>]*>(.*?)</a>\s*série""", re.S)
SERIES_NO = re.compile(r"""(\d+)\.\s*díl""")
YEAR_FALLBACK = re.compile(r"""lineHeightMid.*?\b((?:19|20)\d\d)\b""", re.S)
# Životopis: <h2 class='lora'>Životopis …</h2><p class='new2'>…</p>
CV_TEXT = re.compile(r"""<h2 class='lora'>Životopis.*?</h2>\s*<p class='new2'>(.*?)</p>""", re.S)
CV_SOURCE = re.compile(r"""<span class='odl pozn'>\(zdroj.*?</span>""", re.S)

# Značky, podle kterých poznáme skutečnou stránku webu (ne souhlas s cookies, ochranu
# proti robotům ani změněný vzhled). Stránka bez nich je SourceError a neukládá se.
SEARCH_FORM = re.compile(r"""<form[^>]*\bname=["']hledat["']""", re.I)
SEARCH_RESULTS = ("<p class='new'>", "<div class='autbox'>")

TAGS = re.compile(r"<[^>]+>")
BR = re.compile(r"<br\s*/?>", re.I)
SPACES = re.compile(r"[ \t\r\f\v]+")
VERSION = re.compile(r"\?v=\d*$")


class SourceError(Exception):
    """Síť, 403, 429 nebo 5xx; nikdy nezaměňovat s „nenalezeno“."""


class _Cache(Protocol):
    def get(self, url: str) -> str | None: ...
    def put(self, url: str, body: str) -> None: ...


@dataclass
class BookCandidate:
    url: str
    title: str
    people: str
    cover: str
    score: float


@dataclass
class BookDetail:
    url: str
    title: str
    cover: str | None
    description: str | None
    year: int | None
    genres: list[str] = field(default_factory=list)
    series: str | None = None
    series_no: int | None = None


@dataclass
class AuthorCandidate:
    url: str
    name: str
    photo: str | None
    score: float


@dataclass
class AuthorDetail:
    url: str
    name: str
    photo: str | None
    bio: str | None


def _text(fragment: str) -> str:
    """HTML úryvek na čistý text (odstavce zachová)."""
    s = BR.sub("\n", fragment)
    s = htmllib.unescape(TAGS.sub("", s))
    lines = [SPACES.sub(" ", ln).strip() for ln in s.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _inline(fragment: str) -> str:
    return SPACES.sub(" ", re.sub(r"\s+", " ", htmllib.unescape(TAGS.sub("", fragment)))).strip()


def _strip_version(url: str) -> str:
    return VERSION.sub("", url)


def _ld(page: str, kind: str) -> dict:
    for m in JSON_LD.finditer(page):
        try:
            data = json.loads(m.group(1))
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == kind:
            return data
    return {}


def is_search_page(page: str) -> bool:
    """Stránka hledání: kontejner výsledků, nebo aspoň vyhledávací formulář (prázdné výsledky)."""
    return any(m in page for m in SEARCH_RESULTS) or bool(SEARCH_FORM.search(page))


def _is_detail(kind: str):
    """Detail knihy/autora: nadpis H1, nebo JSON-LD daného typu (Book/Person)."""
    def check(page: str) -> bool:
        return bool(H1.search(page)) or bool(_ld(page, kind))
    return check


is_book_page = _is_detail("Book")
is_author_page = _is_detail("Person")


class Dbk:
    def __init__(
        self,
        http: httpx.Client,
        cache: _Cache | None = None,
        base: str = "https://www.databazeknih.cz",
        min_interval: float = 1.0,
    ):
        self.http = http
        self.cache = cache
        self.base = base.rstrip("/")
        self.min_interval = min_interval
        self._last = 0.0

    # --- síť -----------------------------------------------------------------
    def _wait(self) -> None:
        delta = time.monotonic() - self._last
        if self._last and delta < self.min_interval:
            time.sleep(self.min_interval - delta)
        self._last = time.monotonic()

    def _get(self, url: str, expect) -> str | None:
        """Tělo stránky; None při 404 (nenalezeno). Ostatní chyby = SourceError.

        expect(page) -> bool ověří, že jde o očekávanou stránku. Jinak (souhlas, ochrana
        proti robotům, změněný vzhled) SourceError a stránka se neuloží do mezipaměti.
        """
        if self.cache is not None:
            hit = self.cache.get(url)
            if hit is not None and expect(hit):
                return hit
        self._wait()
        try:
            r = self.http.get(url, headers={"User-Agent": BROWSER_UA}, follow_redirects=True)
        except httpx.HTTPError as e:
            raise SourceError(f"{url}: {e}") from e
        if r.status_code == 404:
            return None
        if r.status_code in (403, 429) or r.status_code >= 500:
            raise SourceError(f"{url}: HTTP {r.status_code}")
        if r.status_code != 200:
            raise SourceError(f"{url}: neočekávané HTTP {r.status_code}")
        body = r.text
        if not expect(body):
            raise SourceError(f"{url}: neočekávaná stránka (souhlas, ochrana proti robotům "
                              "nebo změněný vzhled webu)")
        if self.cache is not None:
            self.cache.put(url, body)
        return body

    def _abs(self, href: str) -> str:
        if href.startswith("http"):
            return href
        return self.base + (href if href.startswith("/") else "/" + href)

    def _large_cover(self, small: str) -> str:
        """Větší „bmid_“ obálka, jen když ji web opravdu má (200, image/*, bez přesměrování)."""
        slash = small.rfind("/")
        large = small[: slash + 1] + "bmid_" + small[slash + 1 :]
        self._wait()
        try:
            r = self.http.head(large, headers={"User-Agent": BROWSER_UA}, follow_redirects=False)
        except httpx.HTTPError:
            return small
        ok = r.status_code == 200 and r.headers.get("content-type", "").startswith("image/")
        return large if ok else small

    # --- knihy ---------------------------------------------------------------
    @staticmethod
    def _score(clean: str, author: str | None, title: str, people: str) -> float:
        sim = names.title_similarity(clean, title) if clean.strip() else 0.0
        has_author = bool(author and author.strip()) and names.author_matches(author, people)
        return 0.6 * sim + 0.4 * (1.0 if has_author else 0.0)

    def _parse_search(self, page: str) -> list[tuple[str, str, str, str]]:
        out = []
        for block in page.split(BOOK_BLOCK_SPLIT)[1:]:
            block = block.split("</p>", 1)[0]
            img = BOOK_IMG.search(block)
            link = BOOK_LINK.search(block)
            if not img or not link:
                continue
            src = _strip_version(img.group(1))
            pozn = BOOK_POZN.search(block)
            people = _inline(pozn.group(1)) if pozn else ""
            out.append((self._abs(link.group(1)), htmllib.unescape(img.group(2)), people, self._abs(src)))
        return out

    def search_books(self, title: str, author: str | None) -> list[BookCandidate]:
        clean = names.clean_title(title, author)
        for variant in names.search_variants(title, author):
            page = self._get(self.base + SEARCH_BOOKS_PATH + quote(variant), is_search_page)
            hits = self._parse_search(page) if page else []
            if not hits:
                continue
            cands = [
                BookCandidate(url, t, people, cover, self._score(clean, author, t, people))
                for url, t, people, cover in hits
            ]
            cands.sort(key=lambda c: c.score, reverse=True)
            checked = 0
            for c in cands:
                if c.score < CANDIDATE_MIN or checked >= MAX_COVER_CHECKS:
                    break
                c.cover = self._large_cover(c.cover)
                checked += 1
            return cands
        return []

    def book(self, url: str) -> BookDetail:
        page = self._get(url, is_book_page)
        if page is None:
            raise SourceError(f"{url}: HTTP 404")
        ld = _ld(page, "Book")
        h1 = H1.search(page)
        title = (_inline(h1.group(1)) if h1 else "") or _inline(ld.get("name", ""))
        if not title:
            raise SourceError(f"{url}: stránka knihy bez názvu (změněný vzhled webu?)")
        cover = ld.get("image")
        if not cover:
            og = OG_IMAGE.search(page)
            cover = og.group(1) if og else None
        desc_m = BOOK_DESC.search(page)
        description = _text(SHOW_MORE.sub("", desc_m.group(1))) if desc_m else (ld.get("description") or None)
        year = None
        if ld.get("datePublished"):
            m = re.match(r"(\d{4})", ld["datePublished"])
            year = int(m.group(1)) if m else None
        if year is None and (m := YEAR_FALLBACK.search(page)):
            year = int(m.group(1))
        genres = [htmllib.unescape(g) for g in ld.get("genre", []) if isinstance(g, str)]
        series = series_no = None
        box = SERIES_BOX.search(page)
        if box:
            sn = SERIES_NAME.search(box.group(1))
            series = _inline(sn.group(1)) if sn else None
            no = SERIES_NO.search(box.group(1))
            series_no = int(no.group(1)) if no else None
        return BookDetail(url, title, _strip_version(cover) if cover else None, description or None,
                          year, genres, series, series_no)

    # --- autoři --------------------------------------------------------------
    @staticmethod
    def _author_score(query: str, name: str) -> float:
        """Jen přesná shoda celého jména (bez diakritiky, na pořadí slov nezáleží) dosáhne CONFIDENT."""
        if not query.strip():
            return 0.0
        qw = sorted(w for w in re.split(r"[^a-z0-9]+", names.fold(query)) if w)
        nw = sorted(w for w in re.split(r"[^a-z0-9]+", names.fold(name)) if w)
        if qw and qw == nw:
            return 1.0
        folded = names.fold(name)
        longq = [w for w in qw if len(w) >= 3]
        if longq and all(w in folded for w in longq):
            return PARTIAL_AUTHOR  # obsahuje všechna slova dotazu, ale není to celé jméno
        return min(names.title_similarity(query, name), PARTIAL_AUTHOR)

    def search_authors(self, name: str) -> list[AuthorCandidate]:
        page = self._get(self.base + SEARCH_AUTHORS_PATH + quote(name), is_search_page)
        if not page:
            return []
        out = []
        for m in AUTHOR_BOX.finditer(page):
            box = m.group(1)
            link = AUTHOR_LINK.search(box)
            if not link:
                continue
            bg = AUTHOR_BG.search(box)
            nm = AUTHOR_NAME.search(box)
            shown = _inline(nm.group(1)) if nm else ""
            if not shown:
                continue
            photo = _strip_version(bg.group(1)) if bg else None
            out.append(AuthorCandidate(self._abs(link.group(1)), shown, photo, self._author_score(name, shown)))
        out.sort(key=lambda c: c.score, reverse=True)
        top = [c for c in out if c.score >= CONFIDENT]
        if len(top) >= 2:  # nejednoznačné (např. dva stejně pojmenovaní autoři) -> ke kontrole
            for c in top:
                c.score = PARTIAL_AUTHOR
        return out

    def author(self, url: str) -> AuthorDetail:
        page = self._get(url, is_author_page)
        if page is None:
            raise SourceError(f"{url}: HTTP 404")
        ld = _ld(page, "Person")
        h1 = H1.search(page)
        name = _inline(h1.group(1)) if h1 else htmllib.unescape(ld.get("name", ""))
        photo = ld.get("image")
        if not photo:
            og = OG_IMAGE.search(page)
            photo = og.group(1) if og else None
        bio = None
        slug = url.rstrip("/").rsplit("/", 1)[-1]
        cv = self._get(self.base + CV_PATH + slug, is_author_page)
        if cv:
            m = CV_TEXT.search(cv)
            if m:
                bio = _text(CV_SOURCE.sub("", m.group(1))) or None
        if not bio:
            bio = ld.get("description") or None  # zkrácený (…), ale lepší než nic
        return AuthorDetail(url, name, _strip_version(photo) if photo else None, bio)
