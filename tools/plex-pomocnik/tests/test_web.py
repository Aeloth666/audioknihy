import html as html_mod
import json
from urllib.parse import quote

import httpx
from fastapi.testclient import TestClient

from pomocnik import runner, web
from pomocnik.plex import PlexError
from pomocnik.store import Item, Store
from test_runner import FakeDbk, FakePlex, acand, cand, trk

BOOK = "Rowling/Kniha"
ALBUMS = {"a1": {"title": "K", "artist_key": "r1", "thumb": None}}


class WebPlex(FakePlex):
    """FakePlex z test_runner + přihlášení a výběr serveru."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.pin_checks = 0
        self.connected = None

    def start_pin(self):
        return 7, "ABCD"

    def check_pin(self, pin_id):
        assert pin_id == 7
        self.pin_checks += 1
        return "USERTOKEN-SECRET" if self.pin_checks >= 2 else None

    def servers(self, token):
        assert token == "USERTOKEN-SECRET"
        return [("Domácí", "http://10.0.0.2:32400", "SERVERTOKEN-SECRET")]

    def connect(self, url, token):
        self.connected = (url, token)


def make_plex(fail_on=None):
    return WebPlex([trk("1", "Rowling/Kniha/01.mp3")], ALBUMS, {"r1": "Rowling"}, fail_on=fail_on)


def confident_dbk():
    return FakeDbk(books={"Kniha": [cand("http://b/1", 0.95), cand("http://b/2", 0.5)]},
                   authors={"Rowling": [acand("http://a/1", 1.0)]})


def _cover_transport(request):
    if request.url.host == "www.databazeknih.cz" and request.url.path.endswith(".jpg"):
        return httpx.Response(200, content=b"JPEGDATA", headers={"content-type": "image/jpeg"})
    return httpx.Response(404)


def make_app(tmp_path, plex=None, dbk=None, logged_in=True, section=True):
    store = Store(str(tmp_path / "pomocnik.db"))
    if logged_in:
        store.set_setting("server_url", "http://10.0.0.2:32400")
        store.set_setting("token", "SERVERTOKEN-SECRET")
    if section:
        store.set_setting("section_key", "3")
    plex = plex or make_plex()
    dbk = dbk or confident_dbk()
    app = web.create_app(str(tmp_path), plex=plex, dbk=dbk, store=store,
                         spawn=lambda job: job(), start_scheduler=False,
                         cover_http=httpx.Client(transport=httpx.MockTransport(_cover_transport)))
    return TestClient(app), app, plex, store


def test_cover_proxy_serves_databazeknih_images_only(tmp_path):
    client, *_ = make_app(tmp_path)
    ok = client.get("/obal", params={"u": "https://www.databazeknih.cz/img/books/1_/1/x.jpg"})
    assert ok.status_code == 200 and ok.content == b"JPEGDATA"
    assert ok.headers["content-type"].startswith("image/")
    assert client.get("/obal", params={"u": "https://evil.example/x.jpg"}).status_code == 404
    assert client.get("/obal", params={"u": "http://www.databazeknih.cz/x.jpg"}).status_code == 404
    assert client.get("/obal", params={"u": "https://www.databazeknih.cz/nic.png"}).status_code == 404


def test_item_page_hides_weak_candidates_and_proxies_covers(tmp_path):
    client, app, plex, store = make_app(tmp_path)
    store.upsert_item(Item(BOOK, "book", "ke_kontrole", None, False, json.dumps([
        {"url": "http://b/1", "title": "Dobrá shoda", "people": "", "score": 0.74,
         "cover": "https://www.databazeknih.cz/img/books/1_/1/x.jpg"},
        {"url": "http://b/2", "title": "Domácí rádce", "people": "", "score": 0.46, "cover": ""},
    ]), None, None, 0))
    html = client.get(f"/polozka/{quote(BOOK)}").text
    assert "Dobrá shoda" in html and "Domácí rádce" not in html
    assert "/obal?u=https%3A//www.databazeknih.cz/img/books/1_/1/x.jpg" in html


def url_for_item(item_id, action=""):
    return "/polozka/" + quote(item_id, safe="/") + (f"/{action}" if action else "")


# -- testy z briefu --------------------------------------------------------
def test_overview_shows_counts(tmp_path):
    client, app, plex, store = make_app(tmp_path)
    for i, status in enumerate(["hotovo", "hotovo", "ke_kontrole", "nenalezeno"]):
        store.upsert_item(Item(f"A/B{i}", "book", status, None, False, "[]", None, None, 1.0))
    store.set_setting("summary", json.dumps({"knihy": 9, "rozdelene": 3, "bez_autora": 0,
                                             "bez_obalu": 0, "nelze": 0}))
    html = client.get("/").text
    assert "Hotovo" in html and ">2<" in html
    assert "Ke kontrole" in html and "Nenalezeno" in html
    assert "Rozdělené knihy" in html and ">3<" in html
    assert "Spustit teď" in html
    assert "Zapsat jisté shody" in html  # ještě nepotvrzeno


def test_redirects_to_login_without_token(tmp_path):
    client, *_ = make_app(tmp_path, logged_in=False, section=False)
    r = client.get("/", follow_redirects=False)
    assert r.status_code in (302, 303)
    assert r.headers["location"].endswith("/prihlaseni")
    r = client.get("/seznam/hotovo", follow_redirects=False)
    assert r.headers["location"].endswith("/prihlaseni")


def test_redirects_to_section_without_section(tmp_path):
    client, *_ = make_app(tmp_path, section=False)
    r = client.get("/", follow_redirects=False)
    assert r.headers["location"].endswith("/knihovna")


def test_manual_choice_survives_rerun(tmp_path):
    client, app, plex, store = make_app(tmp_path)
    client.post("/spustit")  # průzkum: jistá shoda http://b/1
    assert store.item(BOOK).match_url == "http://b/1"
    r = client.post(url_for_item(BOOK, "pouzit"), data={"url": "http://b/2"})
    assert r.status_code == 200
    item = store.item(BOOK)
    assert item.manual is True and item.match_url == "http://b/2"
    assert item.status == "hotovo"
    assert any(c[0] == "edit" for c in plex.writes)
    store.set_setting("confirmed", "1")
    client.post("/spustit")  # zápis jistých shod; ruční volba se nesmí přepsat
    item = store.item(BOOK)
    assert item.manual is True and item.match_url == "http://b/2"


def test_plex_error_marks_run_failed(tmp_path):
    client, app, plex, store = make_app(tmp_path, plex=make_plex(fail_on="edit"))
    client.post("/potvrdit")
    html = client.get("/").text
    assert "Poslední běh selhal" in html
    assert store.items("hotovo") == []
    assert store.last_run()["ok"] is False


def test_confirm_sets_flag(tmp_path):
    client, app, plex, store = make_app(tmp_path)
    assert "Zapsat jisté shody" in client.get("/").text
    r = client.post("/potvrdit", follow_redirects=False)
    assert r.status_code == 303
    assert store.get_setting("confirmed") == "1"
    assert store.item(BOOK).status == "hotovo"  # běh s write=True zapsal jistou shodu
    assert "Zapsat jisté shody" not in client.get("/").text


# -- další ----------------------------------------------------------------
def test_slow_server_probe_keeps_login(tmp_path):
    client, app, plex, store = make_app(tmp_path, logged_in=False, section=False)
    jobs = []
    app.state.web.spawn = jobs.append  # hledání serverů ještě neskončilo
    client.post("/prihlaseni", data={"akce": "pin"})
    client.get("/prihlaseni")  # PIN potvrzen, začne hledání serverů
    for _ in range(3):  # obnovování stránky během hledání nesmí přihlášení ztratit
        html = client.get("/prihlaseni").text
        assert "Hledám váš server" in html and 'http-equiv="refresh"' in html
    assert len(jobs) == 1
    jobs[0]()
    assert "Domácí" in client.get("/prihlaseni").text


def test_login_flow_never_renders_token(tmp_path):
    client, app, plex, store = make_app(tmp_path, logged_in=False, section=False)
    pages = [client.get("/prihlaseni").text]
    pages.append(client.post("/prihlaseni", data={"akce": "pin"}).text)
    assert "https://app.plex.tv/auth#?clientID=" in html_mod.unescape(pages[-1])
    assert 'http-equiv="refresh"' in pages[-1]
    pages.append(client.get("/prihlaseni").text)  # druhá kontrola vrátí token
    assert "Domácí" in pages[-1]
    r = client.post("/prihlaseni", data={"akce": "server", "server": "0"}, follow_redirects=False)
    assert r.headers["location"].endswith("/knihovna")
    assert store.get_setting("server_url") == "http://10.0.0.2:32400"
    assert store.get_setting("token") == "SERVERTOKEN-SECRET"
    assert plex.connected == ("http://10.0.0.2:32400", "SERVERTOKEN-SECRET")
    pages.append(client.get("/knihovna").text)
    assert "Audioknihy" in pages[-1]
    r = client.post("/knihovna", data={"section": "3"}, follow_redirects=False)
    assert r.headers["location"] == "/"
    assert store.get_setting("section_key") == "3"
    pages.append(client.get("/").text)
    for html in pages:
        assert "SECRET" not in html


def test_client_id_generated_once(tmp_path):
    a = web.create_app(str(tmp_path), start_scheduler=False)
    cid = a.state.store.get_setting("client_id")
    assert cid
    a.state.close()
    b = web.create_app(str(tmp_path), start_scheduler=False)
    assert b.state.store.get_setting("client_id") == cid
    b.state.close()


def test_unknown_section_rejected(tmp_path):
    client, app, plex, store = make_app(tmp_path, section=False)
    r = client.post("/knihovna", data={"section": "99"})
    assert r.status_code == 400
    assert store.get_setting("section_key") is None


def test_list_and_item_page(tmp_path):
    client, app, plex, store = make_app(tmp_path)
    client.post("/spustit")
    html = client.get("/seznam/jiste").text
    assert BOOK in html and url_for_item(BOOK) in html
    html = client.get(url_for_item(BOOK)).text
    assert "http://b/2" in html and "Použít" in html and "Přeskočit" in html
    assert client.get("/seznam/neexistuje").status_code == 404
    assert client.get(url_for_item("nic/takoveho")).status_code == 404


def test_skip_sets_status(tmp_path):
    client, app, plex, store = make_app(tmp_path)
    client.post("/spustit")
    client.post(url_for_item(BOOK, "preskocit"))
    assert store.item(BOOK).status == "preskoceno"


def test_use_rejects_unknown_candidate(tmp_path):
    client, app, plex, store = make_app(tmp_path)
    client.post("/spustit")
    r = client.post(url_for_item(BOOK, "pouzit"), data={"url": "http://evil/x"})
    assert r.status_code == 400
    assert store.item(BOOK).manual is False
    assert plex.writes == []


def test_search_replaces_candidates(tmp_path):
    dbk = confident_dbk()
    dbk.books["Jiná kniha"] = [cand("http://b/9", 0.7)]
    client, app, plex, store = make_app(tmp_path, dbk=dbk)
    client.post("/spustit")
    html = client.post(url_for_item(BOOK, "hledat"), data={"q": "Jiná kniha"}).text
    assert "http://b/9" in html
    client.post(url_for_item(BOOK, "pouzit"), data={"url": "http://b/9"})
    assert store.item(BOOK).match_url == "http://b/9"


def test_author_use_applies_author(tmp_path):
    client, app, plex, store = make_app(tmp_path)
    client.post("/spustit")
    item_id = "artist:r1"
    assert store.item(item_id) is not None
    client.post(url_for_item(item_id, "pouzit"), data={"url": "http://a/1"})
    item = store.item(item_id)
    assert item.manual is True and item.status == "hotovo"
    assert ("set_poster", "r1", "http://p/a.jpg") in plex.writes


def test_revert_calls_apply_revert(tmp_path):
    client, app, plex, store = make_app(tmp_path)
    client.post("/spustit")
    client.post(url_for_item(BOOK, "pouzit"), data={"url": "http://b/1"})
    assert store.item(BOOK).originals_json
    client.post(url_for_item(BOOK, "vratit"))
    assert store.item(BOOK).status == "preskoceno"
    assert store.item(BOOK).originals_json is None


def test_actions_need_post(tmp_path):
    client, *_ = make_app(tmp_path)
    assert client.get("/spustit").status_code == 405
    assert client.get("/potvrdit").status_code == 405
    assert client.get(url_for_item(BOOK, "preskocit")).status_code in (404, 405)


def test_run_in_progress_shows_progress(tmp_path):
    client, app, plex, store = make_app(tmp_path)
    ctx = app.state.ctx
    ctx.lock.acquire()
    ctx.progress.running, ctx.progress.done, ctx.progress.total = True, 3, 10
    ctx.progress.current = "Harry Potter"
    try:
        html = client.get("/").text
        assert "Probíhá běh" in html and "3 / 10" in html and "Harry Potter" in html
        assert 'http-equiv="refresh"' in html
        r = client.post("/spustit")
        assert "Probíhá běh" in r.text
    finally:
        ctx.lock.release()
        ctx.progress.running = False


def test_scheduler_started_only_when_configured(tmp_path):
    started = []

    class FakeScheduler:
        def __init__(self, ctx):
            pass

        def start(self):
            started.append(True)

        def stop(self):
            pass

    store = Store(str(tmp_path / "pomocnik.db"))
    app = web.create_app(str(tmp_path), plex=make_plex(), dbk=confident_dbk(), store=store,
                         scheduler_factory=FakeScheduler)
    with TestClient(app):
        pass
    assert started == []
    store.set_setting("token", "t")
    store.set_setting("section_key", "3")
    app = web.create_app(str(tmp_path), plex=make_plex(), dbk=confident_dbk(), store=store,
                         scheduler_factory=FakeScheduler)
    with TestClient(app):
        pass
    assert started == [True]


# -- fix round 1 -----------------------------------------------------------
def test_account_token_not_persisted(tmp_path):
    client, app, plex, store = make_app(tmp_path, logged_in=False, section=False)
    client.post("/prihlaseni", data={"akce": "pin"})
    client.get("/prihlaseni")
    client.post("/prihlaseni", data={"akce": "server", "server": "0"})
    assert store.get_setting("account_token") is None
    rows = store._exec("SELECT key, value FROM settings")
    assert not any("USERTOKEN" in v for _k, v in rows)


def test_run_error_with_token_is_redacted(tmp_path):
    class LeakyPlex(WebPlex):
        def edit(self, *a, **kw):
            raise PlexError("PUT http://10.0.0.2:32400/x?X-Plex-Token=SECRET&a=1 "
                            "token SERVERTOKEN-SECRET")

    plex = LeakyPlex([trk("1", "Rowling/Kniha/01.mp3")], ALBUMS, {"r1": "Rowling"})
    client, app, plex, store = make_app(tmp_path, plex=plex)
    client.post("/potvrdit")
    html = client.get("/").text
    assert "Poslední běh selhal" in html and "***" in html
    assert "SECRET" not in html
    assert "SECRET" not in (store.last_run()["message"] or "")
    for it in store.items():
        assert "SECRET" not in (it.message or "")


def test_redact_helper():
    from pomocnik.plex import redact
    assert redact("a tok b X-Plex-Token=xyz&c=1", "tok", None, "") == "a *** b X-Plex-Token=***&c=1"


def test_overview_refreshes_right_after_start(tmp_path):
    jobs = []
    client, app, plex, store = make_app(tmp_path)
    app.state.web.spawn = jobs.append  # vlákno ještě nezačalo
    html = client.post("/spustit").text  # přesměrování na /
    assert len(jobs) == 1
    assert 'http-equiv="refresh"' in html and "Probíhá běh" in html
    jobs[0]()
    assert app.state.ctx.progress.running is False
    assert 'http-equiv="refresh"' not in client.get("/").text


# -- final fix 2: PIN login link ---------------------------------------------
def test_pin_link_is_app_plex_auth_url(tmp_path):
    client, app, plex, store = make_app(tmp_path, logged_in=False, section=False)
    cid = store.get_setting("client_id")
    page = html_mod.unescape(client.post("/prihlaseni", data={"akce": "pin"}).text)
    want = (f"https://app.plex.tv/auth#?clientID={cid}&code=ABCD"
            "&context%5Bdevice%5D%5Bproduct%5D=Plex%20Pomocnik")
    assert f'href="{want}"' in page
    assert 'target="_blank"' in page
    assert "plex.tv/link" not in page
    assert 'http-equiv="refresh"' in page  # stránka dál čeká na přihlášení


def test_pin_auth_url_helper():
    assert web.plex_auth_url("cid 1", "AB/CD") == (
        "https://app.plex.tv/auth#?clientID=cid%201&code=AB%2FCD"
        "&context%5Bdevice%5D%5Bproduct%5D=Plex%20Pomocnik")


# -- final fix 1: merge gate -------------------------------------------------
def split_plex():
    tracks = [trk("1", "Rowling/Kniha/CD1/01.mp3", "a1"), trk("2", "Rowling/Kniha/CD2/01.mp3", "a2")]
    albums = {k: {"title": "K", "artist_key": "r1", "thumb": None} for k in ("a1", "a2")}
    return WebPlex(tracks, albums, {"r1": "Rowling"})


def test_manual_use_merges_only_after_verification(tmp_path):
    from pomocnik import apply
    client, app, plex, store = make_app(tmp_path, plex=split_plex())
    client.post("/spustit")
    store.set_setting("confirmed", "1")
    html = client.post(url_for_item(BOOK, "pouzit"), data={"url": "http://b/2"}).text
    assert plex.writes == []
    assert apply.MSG_NO_MERGE in html
    store.set_setting("merge_verified", "1")
    client.post(url_for_item(BOOK, "pouzit"), data={"url": "http://b/2"})
    assert ("merge", "a1", ["a2"]) in plex.writes


def test_overview_shows_merge_verification_note(tmp_path):
    client, app, plex, store = make_app(tmp_path)
    note = "Slučování alb čeká na ověření na jedné knize"
    assert note in client.get("/").text
    store.set_setting("confirmed", "1")
    assert note in client.get("/").text
    store.set_setting("merge_verified", "1")
    assert note not in client.get("/").text


def test_progress_reset_when_already_running(tmp_path):
    jobs = []
    client, app, plex, store = make_app(tmp_path)
    app.state.web.spawn = jobs.append
    client.post("/spustit")
    ctx = app.state.ctx
    ctx.lock.acquire()  # např. ruční akce drží zámek
    try:
        jobs[0]()  # run_once vrátí ALREADY_RUNNING
    finally:
        ctx.lock.release()
    assert ctx.progress.running is False
    assert 'http-equiv="refresh"' not in client.get("/").text


# -- final fix 7: root files are never written, even by hand -------------------
def test_manual_use_on_root_item_writes_nothing(tmp_path):
    from pomocnik import apply
    plex = WebPlex([trk("1", "x.mp3")], ALBUMS, {"r1": "Rowling"})
    client, app, plex, store = make_app(tmp_path, plex=plex)
    # položka „“ z dřívější verze pomocníka
    store.upsert_item(Item("", "book", "jiste", None, False,
                           json.dumps([{"url": "http://b/1", "title": "T", "people": "A",
                                        "cover": "http://c/s.jpg", "score": 0.95}]),
                           None, None, 1.0))
    html = client.post("/polozka//pouzit", data={"url": "http://b/1"}).text
    assert plex.writes == []
    assert apply.MSG_ROOT in html
    assert store.item("").manual is False


# -- final fix 8: CSRF and error pages -----------------------------------------
def test_cross_origin_post_rejected(tmp_path):
    client, app, plex, store = make_app(tmp_path)
    for headers in ({"Origin": "http://evil.example"}, {"Referer": "http://evil.example/x"},
                    {"Origin": "null"}, {"Origin": "http://testserver.evil.example"}):
        r = client.post("/potvrdit", headers=headers, follow_redirects=False)
        assert r.status_code == 403, headers
    assert store.get_setting("confirmed") is None
    assert plex.writes == []
    r = client.post("/prihlaseni", data={"akce": "pin"}, headers={"Origin": "http://evil.example"},
                    follow_redirects=False)
    assert r.status_code == 403


def test_same_origin_or_headerless_post_allowed(tmp_path):
    client, app, plex, store = make_app(tmp_path)
    for headers in ({"Origin": "http://testserver"}, {"Referer": "http://testserver/seznam/jiste"}, {}):
        r = client.post("/spustit", headers=headers, follow_redirects=False)
        assert r.status_code == 303, headers


def test_unknown_route_renders_czech_404(tmp_path):
    client, *_ = make_app(tmp_path)
    r = client.get("/neexistuje")
    assert r.status_code == 404
    assert "Stránka nebo položka nenalezena." in r.text


def test_wrong_method_renders_czech_405(tmp_path):
    client, *_ = make_app(tmp_path)
    r = client.get("/potvrdit")
    assert r.status_code == 405
    assert "Tato akce vyžaduje odeslání formuláře." in r.text
