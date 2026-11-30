import time
from pathlib import Path

import httpx
import pytest
import respx

from pomocnik.dbk import CANDIDATE_MIN, CONFIDENT, Dbk, SourceError

FIX = Path(__file__).parent / "fixtures"
BASE = "https://www.databazeknih.cz"
BOOK_PATH = "/prehled-knihy/eva-koskova-kyberpunkova-swingers-party-569477"
AUTHOR_PATH = "/autori/leos-kysa-12208"


# Prázdné výsledky hledání: stránka webu (s vyhledávacím formulářem), jen bez výsledků
EMPTY_SEARCH = ("<html><body><form name=\"hledat\" method=\"get\" action=\"/search\">"
                "<input name=\"q\"></form><p>Nic nenalezeno</p></body></html>")
CONSENT = ("<html><head><title>Souhlas</title></head><body><div class=\"consent\">"
           "Než budete pokračovat, ověřujeme, že nejste robot.</div>"
           "<button>Souhlasím</button></body></html>")


def fx(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


class DictCache:
    def __init__(self):
        self.data: dict[str, str] = {}

    def get(self, url):
        return self.data.get(url)

    def put(self, url, body):
        self.data[url] = body


def make(cache=None, min_interval=0.0) -> Dbk:
    return Dbk(httpx.Client(), cache, base=BASE, min_interval=min_interval)


@respx.mock
def test_search_books_scores_author_match_highest():
    route = respx.get(BASE + "/vyhledavani/knihy").mock(
        return_value=httpx.Response(200, text=fx("dbk_search_books.html"))
    )
    # bmid_ varianta: nic zvláštního nenabízíme, zůstane malý obrázek
    respx.head(url__regex=r".*/img/books/.*").mock(return_value=httpx.Response(404))
    cands = make().search_books("Kyberpunková swingers party", "František Kotleta")
    assert route.called
    assert cands[0].title == "Kyberpunková swingers party"
    assert cands[0].score >= CONFIDENT
    assert cands[0].url == BASE + BOOK_PATH
    assert cands[0].cover.endswith("kyberpunkova-swingers-party.jpg")
    assert "Kotleta" in cands[0].people
    assert [c.score for c in cands] == sorted((c.score for c in cands), reverse=True)


@respx.mock
def test_search_books_uses_bmid_cover_when_head_ok():
    respx.get(BASE + "/vyhledavani/knihy").mock(
        return_value=httpx.Response(200, text=fx("dbk_search_books.html"))
    )
    respx.head(url__regex=r".*/bmid_kyberpunkova-swingers-party\.jpg.*").mock(
        return_value=httpx.Response(200, headers={"content-type": "image/jpeg"})
    )
    respx.head(url__regex=r".*/img/books/.*").mock(return_value=httpx.Response(404))
    cands = make().search_books("Kyberpunková swingers party", "František Kotleta")
    assert cands[0].cover.endswith("/bmid_kyberpunkova-swingers-party.jpg")


@respx.mock
def test_search_books_empty_author_never_confirms():
    respx.get(BASE + "/vyhledavani/knihy").mock(
        return_value=httpx.Response(200, text=fx("dbk_search_books.html"))
    )
    respx.head(url__regex=r".*/img/books/.*").mock(return_value=httpx.Response(404))
    cands = make().search_books("Kyberpunková swingers party", None)
    assert cands[0].score <= 0.6 + 1e-9


@respx.mock
def test_search_books_stops_at_first_variant_with_hits():
    calls = []

    def handler(request):
        calls.append(request.url.params["q"])
        if request.url.params["q"] == "Kyberpunková swingers party: povídky":
            return httpx.Response(200, text=EMPTY_SEARCH)
        return httpx.Response(200, text=fx("dbk_search_books.html"))

    respx.get(BASE + "/vyhledavani/knihy").mock(side_effect=handler)
    respx.head(url__regex=r".*/img/books/.*").mock(return_value=httpx.Response(404))
    cands = make().search_books("Kyberpunková swingers party: povídky", "František Kotleta")
    assert calls == ["Kyberpunková swingers party: povídky", "Kyberpunková swingers party"]
    assert cands


@respx.mock
def test_book_detail_fields():
    respx.get(BASE + BOOK_PATH).mock(return_value=httpx.Response(200, text=fx("dbk_book.html")))
    d = make().book(BASE + BOOK_PATH)
    assert d.title == "Kyberpunková swingers party"
    assert d.cover and d.cover.endswith("kyberpunkova-swingers-party.jpg")
    assert d.description and "Eva Kosková" in d.description
    assert "Kniha se dá číst zcela samostatně." in d.description  # celý text, ne zkrácený
    assert d.year == 2025
    assert d.genres and "Fantasy" in d.genres
    assert d.series == "Eva Kosková"
    assert d.series_no == 1


@respx.mock
def test_author_search_and_detail_has_photo_and_bio():
    respx.get(BASE + "/vyhledavani/autori").mock(
        return_value=httpx.Response(200, text=fx("dbk_search_authors.html"))
    )
    respx.get(BASE + AUTHOR_PATH).mock(return_value=httpx.Response(200, text=fx("dbk_author.html")))
    respx.get(BASE + "/zivotopis/leos-kysa-12208").mock(
        return_value=httpx.Response(200, text=fx("dbk_author_cv.html"))
    )
    dbk = make()
    cands = dbk.search_authors("Kotleta")
    assert cands[0].url == BASE + AUTHOR_PATH
    assert "Kotleta" in cands[0].name
    assert cands[0].photo and "/img/authors/" in cands[0].photo
    assert cands[0].score >= CANDIDATE_MIN
    a = dbk.author(cands[0].url)
    assert a.name == "Leoš Kyša"
    assert a.photo and a.photo.startswith("https://") and "?v=" not in a.photo
    assert a.bio and "Hustej nářez" in a.bio  # plný životopis, ne zkrácený JSON-LD


def _author_page(*names_):
    boxes = "".join(
        f"<div class='autbox'><a href='/autori/x-{i}'><div class='circle_aut' "
        f"style='background-image:url(\"https://x/{i}.webp?v=1\")'></div>\n {n}\n </a><br />"
        f"<span class='pozn_light'>1970</span></div>"
        for i, n in enumerate(names_)
    )
    return f"<html>{boxes}</html>"


@respx.mock
def test_author_exact_full_name_is_confident():
    respx.get(BASE + "/vyhledavani/autori").mock(
        return_value=httpx.Response(200, text=_author_page("František Kotleta", "Jan Kotleta"))
    )
    cands = make().search_authors("František Kotleta")
    assert cands[0].name == "František Kotleta" and cands[0].score >= CONFIDENT
    assert cands[1].score < CONFIDENT


@respx.mock
def test_author_single_surname_ambiguous_never_confident():
    respx.get(BASE + "/vyhledavani/autori").mock(
        return_value=httpx.Response(200, text=_author_page("Jan Novák", "Petr Novák"))
    )
    cands = make().search_authors("Novák")
    assert len(cands) == 2
    assert all(c.score < CONFIDENT for c in cands)


@respx.mock
def test_author_ambiguous_exact_ties_capped():
    respx.get(BASE + "/vyhledavani/autori").mock(
        return_value=httpx.Response(200, text=_author_page("Jan Novák", "Jan Novák"))
    )
    cands = make().search_authors("Jan Novák")
    assert all(c.score < CONFIDENT for c in cands)


@respx.mock
def test_author_bio_falls_back_to_json_ld_when_cv_missing():
    respx.get(BASE + AUTHOR_PATH).mock(return_value=httpx.Response(200, text=fx("dbk_author.html")))
    respx.get(BASE + "/zivotopis/leos-kysa-12208").mock(return_value=httpx.Response(404))
    a = make().author(BASE + AUTHOR_PATH)
    assert a.bio and a.bio.startswith("Leoš Kyša alias")


@respx.mock
@pytest.mark.parametrize("status", [403, 429, 500, 503])
def test_source_error_is_not_not_found(status):
    respx.get(BASE + "/vyhledavani/knihy").mock(return_value=httpx.Response(status))
    with pytest.raises(SourceError):
        make().search_books("Cokoli", None)


@respx.mock
def test_empty_results_page_returns_empty_list():
    respx.get(BASE + "/vyhledavani/knihy").mock(
        return_value=httpx.Response(200, text=EMPTY_SEARCH)
    )
    assert make().search_books("Nenalezeno", "Nikdo") == []


@respx.mock
def test_network_error_raises_source_error():
    respx.get(BASE + "/vyhledavani/autori").mock(side_effect=httpx.ConnectError("boom"))
    with pytest.raises(SourceError):
        make().search_authors("Kotleta")


@respx.mock
def test_cache_hit_skips_network():
    route = respx.get(BASE + BOOK_PATH).mock(return_value=httpx.Response(200, text=fx("dbk_book.html")))
    cache = DictCache()
    dbk = make(cache)
    dbk.book(BASE + BOOK_PATH)
    dbk.book(BASE + BOOK_PATH)
    assert route.call_count == 1
    assert BASE + BOOK_PATH in cache.data


@respx.mock
def test_rate_limit():
    respx.get(BASE + BOOK_PATH).mock(return_value=httpx.Response(200, text=fx("dbk_book.html")))
    dbk = make(min_interval=0.2)
    t0 = time.monotonic()
    dbk.book(BASE + BOOK_PATH)
    dbk.book(BASE + BOOK_PATH)
    assert time.monotonic() - t0 >= 0.2


# -- final fix 3: anti-bot / consent / changed layout is not "not found" -------
@respx.mock
def test_consent_search_page_raises_and_is_not_cached():
    respx.get(BASE + "/vyhledavani/knihy").mock(return_value=httpx.Response(200, text=CONSENT))
    cache = DictCache()
    with pytest.raises(SourceError):
        make(cache).search_books("Cokoli", "Někdo")
    assert cache.data == {}


@respx.mock
def test_consent_author_search_page_raises_and_is_not_cached():
    respx.get(BASE + "/vyhledavani/autori").mock(return_value=httpx.Response(200, text=CONSENT))
    cache = DictCache()
    with pytest.raises(SourceError):
        make(cache).search_authors("Kotleta")
    assert cache.data == {}


@respx.mock
def test_consent_book_page_raises_and_is_not_cached():
    respx.get(BASE + BOOK_PATH).mock(return_value=httpx.Response(200, text=CONSENT))
    cache = DictCache()
    with pytest.raises(SourceError):
        make(cache).book(BASE + BOOK_PATH)
    assert cache.data == {}


@respx.mock
def test_consent_author_page_raises_and_is_not_cached():
    respx.get(BASE + AUTHOR_PATH).mock(return_value=httpx.Response(200, text=CONSENT))
    cache = DictCache()
    with pytest.raises(SourceError):
        make(cache).author(BASE + AUTHOR_PATH)
    assert cache.data == {}


@respx.mock
def test_book_with_empty_title_raises():
    page = '<html><h1 class="x"> </h1><script type="application/ld+json">{"@type": "Book"}</script></html>'
    respx.get(BASE + BOOK_PATH).mock(return_value=httpx.Response(200, text=page))
    with pytest.raises(SourceError):
        make().book(BASE + BOOK_PATH)


@respx.mock
def test_cached_page_without_marker_is_fetched_again():
    route = respx.get(BASE + BOOK_PATH).mock(return_value=httpx.Response(200, text=fx("dbk_book.html")))
    cache = DictCache()
    cache.data[BASE + BOOK_PATH] = CONSENT  # uloženo starší verzí bez kontroly
    d = make(cache).book(BASE + BOOK_PATH)
    assert route.call_count == 1
    assert d.title == "Kyberpunková swingers party"
    assert cache.data[BASE + BOOK_PATH] != CONSENT


@respx.mock
def test_empty_search_with_form_is_cached_as_empty():
    respx.get(BASE + "/vyhledavani/knihy").mock(return_value=httpx.Response(200, text=EMPTY_SEARCH))
    cache = DictCache()
    assert make(cache).search_books("Nenalezeno", None) == []
    assert cache.data  # skutečné „nic nenalezeno“ se smí uložit
