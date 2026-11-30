"""Čištění názvů a shoda autorů (port z CoverSearch.kt v aplikaci)."""
import difflib
import re
import unicodedata

_PARENS = re.compile(r"\s*\([^)]*\)")
_BOOK_NO = re.compile(r"^kniha\s*\d+\.?\s*", re.IGNORECASE)
_LEADING_NO = re.compile(r"^\d+\s*[.\-–]?\s*")
_INNER_NO = re.compile(r"\s+[-–]\s+\d+\s+[-–]\s+")
_SPACES = re.compile(r"\s+")
_DASH = re.compile(r"\s+[-–]\s+")
_NON_WORD = re.compile(r"[^a-z0-9]+")


_EXTRA_FOLD = str.maketrans({"ø": "o", "ł": "l", "đ": "d", "æ": "ae", "œ": "oe", "ß": "ss"})


def fold(s: str) -> str:
    """Bez diakritiky a malými písmeny (včetně ø, ł, đ, æ, œ, ß)."""
    nfd = unicodedata.normalize("NFD", s.lower().translate(_EXTRA_FOLD))
    return "".join(c for c in nfd if not unicodedata.category(c).startswith("M"))


def _name_words(s: str) -> list[str]:
    return [w for w in re.split(r"[^a-z0-9]+", fold(s)) if w]


def _same_surname(a: str, b: str) -> bool:
    if a == b:
        return True
    if len(a) >= 4 and len(b) >= 4 and (a.startswith(b) or b.startswith(a)):
        return True  # český tvar příjmení: Rowling / Rowlingová
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.75  # přepis: Glukhovsky / Gluchovskij


def _author_part(s: str) -> str:
    """Složka „Autor - Série“ → „Autor“."""
    return re.split(r"\s+[-–]\s+", s, maxsplit=1)[0]


def same_person(a: str | None, b: str | None) -> bool:
    """Stejný člověk i při jiném přepisu nebo pořadí jména („Tolkien J.R.R“ / „J.R.R. Tolkien“).

    Příjmení (první nebo poslední slovo) musí být podobné a zbylá jména se musí shodovat
    aspoň v prvním písmenu, pokud je mají obě strany.
    """
    wa, wb = _name_words(_author_part(a or "")), _name_words(_author_part(b or ""))
    if not wa or not wb:
        return False
    for ia in {0, len(wa) - 1}:
        for ib in {0, len(wb) - 1}:
            sa, sb = wa[ia], wb[ib]
            if len(sa) < 3 or len(sb) < 3 or not _same_surname(sa, sb):
                continue
            ra = [w for i, w in enumerate(wa) if i != ia]
            rb = [w for i, w in enumerate(wb) if i != ib]
            if not ra or not rb or {w[0] for w in ra} & {w[0] for w in rb}:
                return True
    return False


def clean_title(title: str, author: str | None = None) -> str:
    """Název pro hledání: bez čísel dílů, jména autora na začátku a „(čte …)“."""
    t = _PARENS.sub("", title)
    if author and author.strip() and t.lower().startswith(author.lower()):
        t = t[len(author):].lstrip(" -–")
    t = _BOOK_NO.sub("", t)
    for _ in range(2):
        t = _LEADING_NO.sub("", t.strip())
    t = _INNER_NO.sub(" ", t)
    return _SPACES.sub(" ", t).strip().rstrip("-– ")


def search_variants(title: str, author: str | None = None) -> list[str]:
    """Celý vyčištěný název, pak části kolem dvojtečky a pomlčky."""
    full = clean_title(title, author)
    out = [full]
    if ":" in full:
        a, b = full.split(":", 1)
        out += [clean_title(a), clean_title(b)]
    if _DASH.search(full):
        segs = _DASH.split(full)
        out += [clean_title(segs[-1]), clean_title(segs[0])]
    result: list[str] = []
    for v in (x.strip() for x in out):
        if len(v) >= 3 and v not in result:
            result.append(v)
    return result


def author_matches(author: str | None, people: str) -> bool:
    """Aspoň jedno slovo jména (3+ znaky) bez ohledu na diakritiku a velikost písmen."""
    if not author or not author.strip():
        return True
    hay = fold(people)
    return any(len(w) >= 3 and w in hay for w in _NON_WORD.split(fold(author)))


def is_multi_author(folder: str) -> bool:
    f = fold(folder)
    if "ruzni autori" in f or "various" in f or "kolektiv" in f:
        return True
    return any(sep in folder for sep in (" a ", " & ", ", "))


def title_similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, fold(clean_title(a)), fold(clean_title(b))).ratio()
