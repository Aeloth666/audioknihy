import pytest

from pomocnik.names import same_person
from pomocnik.survey import artist_matches_folder


@pytest.mark.parametrize("folder, plex", [
    ("J. K. Rowling", "J.K. Rowlingová"),
    ("Dmitry Glukhovsky", "Dmitrij Gluchovskij"),
    ("Jo Nesbo", "Jo Nesbø"),
    ("František Kotleta", "Frantisek Kotleta"),
    ("Tolkien J.R.R", "J.R.R. Tolkien"),
    ("Pechová Jaroslava", "Jaroslava Pechová"),
    ("Žamboch Miroslav", "Miroslav Žamboch"),
    ("Vilma Kadlečková - Mycelium", "Vilma Kadlečková"),
    ("Clive Staples Lewis - Letopisy Narnie", "Clive Staples Lewis"),
    ("Martha Wells - Z deniku robokata", "Martha Wells"),
])
def test_transliterations_and_czech_surname_forms_are_same_person(folder, plex):
    assert same_person(folder, plex)
    assert artist_matches_folder(plex, folder)


@pytest.mark.parametrize("folder, plex", [
    ("Leoš Kyša", "František Kotleta"),   # pseudonym – ke kontrole, ne automaticky
    ("Jan Novák", "Petr Novák"),          # jiné křestní jméno
    ("Karel Čapek", "Josef Čapek"),
    ("Jo Nesbo", "Stephen King"),
    ("", "Jo Nesbø"),
])
def test_different_people_are_not_same_person(folder, plex):
    assert not same_person(folder, plex)
    assert not artist_matches_folder(plex, folder)
