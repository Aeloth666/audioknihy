from pomocnik.names import (
    author_matches,
    clean_title,
    is_multi_author,
    search_variants,
    title_similarity,
)


def test_clean_title_strips_numbering_and_narrator():
    assert clean_title("7 - Harry Potter a Relikvie smrti (čte Jan Hyhlik)") == "Harry Potter a Relikvie smrti"
    assert clean_title("01 Duna") == "Duna"
    assert clean_title("kniha 6.věž vlaštovky") == "věž vlaštovky"
    assert clean_title("Husitská triologie - 01 - Narrenturm") == "Husitská triologie Narrenturm"
    assert clean_title("01. Cry Wolf") == "Cry Wolf"
    assert clean_title("John Flanagan - 01 Vyděděnci", author="John Flanagan") == "Vyděděnci"


def test_search_variants_full_title_first_then_parts():
    assert search_variants("7 - Harry Potter a Relikvie smrti (čte Jan Hyhlik)", "J.K. Rowlingová") == [
        "Harry Potter a Relikvie smrti"
    ]
    assert search_variants("Hra o trůny: Píseň ledu a ohně 1", "G.R.R. Martin") == [
        "Hra o trůny: Píseň ledu a ohně 1",
        "Hra o trůny",
        "Píseň ledu a ohně 1",
    ]
    assert search_variants("Zaklínač - 2. Meč osudu", "Andrzej Sapkowski") == [
        "Zaklínač - 2. Meč osudu",
        "Meč osudu",
        "Zaklínač",
    ]


def test_author_matches_ignores_diacritics():
    assert author_matches("Frantisek Kotleta", "2025, František Kotleta (p)")
    assert not author_matches("Karel Čapek", "Jan Novák")


def test_multi_author_folder_needs_review():
    assert is_multi_author("Různí autoři")
    assert is_multi_author("Kotleta a Žamboch")
    assert is_multi_author("Pratchett, Gaiman")
    assert not is_multi_author("František Kotleta")


def test_title_similarity():
    assert title_similarity("01 - Kyberpunková swingers party (čte X)", "Kyberpunková swingers party") >= 0.95
