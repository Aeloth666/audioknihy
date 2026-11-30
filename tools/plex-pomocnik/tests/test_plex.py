import httpx
import pytest
import respx

from pomocnik.plex import Plex, PlexError

BASE = "http://plex.test:32400"


def make() -> Plex:
    p = Plex(httpx.Client(), "cid-1")
    p.connect(BASE, "SECRET")
    return p


def _track(i: int) -> dict:
    return {
        "ratingKey": str(i),
        "index": i,
        "viewOffset": 5,
        "parentRatingKey": "100",
        "grandparentRatingKey": "200",
        "Media": [{"Part": [{"file": f"/a/b/{i}.mp3"}]}],
    }


@respx.mock
def test_tracks_paging():
    def handler(request: httpx.Request) -> httpx.Response:
        start = int(request.headers["X-Plex-Container-Start"])
        size = int(request.headers["X-Plex-Container-Size"])
        assert size == 500
        items = [_track(i) for i in range(start, min(start + size, 501))]
        return httpx.Response(200, json={"MediaContainer": {"totalSize": 501, "Metadata": items}})

    route = respx.get(f"{BASE}/library/sections/3/all").mock(side_effect=handler)
    tracks = make().tracks("3")
    assert len(tracks) == 501
    assert route.call_count == 2
    t = tracks[7]
    assert (t.rating_key, t.file, t.album_key, t.artist_key, t.index, t.view_offset) == (
        "7", "/a/b/7.mp3", "100", "200", 7, 5)
    req = route.calls[0].request
    assert req.url.params["type"] == "10"
    assert req.headers["X-Plex-Token"] == "SECRET"
    assert req.headers["X-Plex-Client-Identifier"] == "cid-1"
    assert req.headers["X-Plex-Product"] == "Plex Pomocnik"
    assert req.headers["Accept"] == "application/json"


@respx.mock
def test_edit_builds_locked_fields():
    route = respx.put(f"{BASE}/library/sections/3/all").mock(return_value=httpx.Response(200))
    make().edit("3", "55", 9, {"title": "X", "summary": "S", "genre": ["Sci-fi", "Drama"]})
    url = str(route.calls[0].request.url)
    assert "title.value=X" in url
    assert "title.locked=1" in url
    assert "summary.locked=1" in url
    assert "genre%5B0%5D.tag.tag=Sci-fi" in url
    assert "genre%5B1%5D.tag.tag=Drama" in url
    assert "genre.locked=1" in url
    assert "type=9" in url and "id=55" in url


@respx.mock
def test_edit_remove_genres():
    route = respx.put(f"{BASE}/library/sections/3/all").mock(return_value=httpx.Response(200))
    make().edit("3", "55", 9, {"genre": ["Audiobook"]}, lock=False, remove_genres=["Sci-fi", "Drama"])
    params = route.calls[0].request.url.params
    assert params.get("genre[].tag.tag-") == "Sci-fi,Drama"
    assert params.get("genre[0].tag.tag") == "Audiobook"
    assert params.get("genre.locked") == "0"  # vrácená pole se odemknou


@respx.mock
def test_edit_without_remove_genres_sends_no_removal():
    route = respx.put(f"{BASE}/library/sections/3/all").mock(return_value=httpx.Response(200))
    make().edit("3", "55", 9, {"title": "X"}, remove_genres=[])
    assert "genre[].tag.tag-" not in route.calls[0].request.url.params


@respx.mock
def test_merge_url():
    route = respx.put(f"{BASE}/library/metadata/10/merge").mock(return_value=httpx.Response(200))
    make().merge("10", ["11", "12"])
    assert "ids=11%2C12" in str(route.calls[0].request.url)


@respx.mock
def test_401_raises_plex_error():
    respx.get(f"{BASE}/library/sections").mock(return_value=httpx.Response(401))
    with pytest.raises(PlexError) as e:
        make().music_sections()
    assert "SECRET" not in str(e.value)


@respx.mock
def test_music_sections_albums_artists():
    respx.get(f"{BASE}/library/sections").mock(return_value=httpx.Response(200, json={
        "MediaContainer": {"Directory": [
            {"key": "3", "title": "Knihy", "type": "artist", "Location": [{"path": "/audio"}]},
            {"key": "4", "title": "Film", "type": "movie"}]}}))
    assert make().music_sections() == [("3", "Knihy", ["/audio"])]
    respx.get(f"{BASE}/library/sections/3/all", params={"type": "9"}).mock(
        return_value=httpx.Response(200, json={"MediaContainer": {"totalSize": 1, "Metadata": [
            {"ratingKey": "100", "title": "Kniha", "parentRatingKey": "200", "thumb": "/t/1"}]}}))
    assert make().albums("3") == {"100": {"title": "Kniha", "artist_key": "200", "thumb": "/t/1"}}
    respx.get(f"{BASE}/library/sections/3/all", params={"type": "8"}).mock(
        return_value=httpx.Response(200, json={"MediaContainer": {"totalSize": 1, "Metadata": [
            {"ratingKey": "200", "title": "Autor"}]}}))
    assert make().artists("3") == {"200": "Autor"}


@respx.mock
def test_set_poster_and_position():
    post = respx.post(f"{BASE}/library/metadata/5/posters").mock(return_value=httpx.Response(200))
    put = respx.put(f"{BASE}/library/metadata/5").mock(return_value=httpx.Response(200))
    make().set_poster("5", "http://img/x.jpg")
    assert post.calls[0].request.url.params["url"] == "http://img/x.jpg"
    assert "thumb.locked=1" in str(put.calls[0].request.url)

    respx.get(f"{BASE}/library/metadata/9").mock(return_value=httpx.Response(200, json={
        "MediaContainer": {"Metadata": [{"ratingKey": "9", "duration": 60000}]}}))
    tl = respx.get(f"{BASE}/:/timeline").mock(return_value=httpx.Response(200))
    make().set_position("9", 1234)
    q = tl.calls[0].request.url.params
    assert q["ratingKey"] == "9" and q["key"] == "/library/metadata/9"
    assert q["state"] == "stopped" and q["time"] == "1234" and q["duration"] == "60000"


@respx.mock
def test_pin_and_servers_probe_order():
    respx.post("https://plex.tv/api/v2/pins").mock(
        return_value=httpx.Response(201, json={"id": 7, "code": "ABCD"}))
    respx.get("https://plex.tv/api/v2/pins/7").mock(
        return_value=httpx.Response(200, json={"id": 7, "authToken": "TOK"}))
    p = Plex(httpx.Client(), "cid-1")
    assert p.start_pin() == (7, "ABCD")
    assert p.check_pin(7) == "TOK"

    respx.get("https://plex.tv/api/v2/resources").mock(return_value=httpx.Response(200, json=[
        {"name": "S", "provides": "server", "owned": True, "accessToken": "ST", "connections": [
            {"uri": "https://relay", "local": False, "relay": True},
            {"uri": "http://remote", "local": False, "relay": False},
            {"uri": "http://local", "local": True, "relay": False}]},
        {"name": "Player", "provides": "player", "connections": []}]))
    local = respx.get("http://local/identity").mock(return_value=httpx.Response(500))
    remote = respx.get("http://remote/identity").mock(return_value=httpx.Response(200))
    relay = respx.get("https://relay/identity").mock(return_value=httpx.Response(200))
    assert p.servers("USERTOK") == [("S", "http://remote", "ST")]
    assert local.called and remote.called and not relay.called


@respx.mock
def test_servers_all_unreachable_raises():
    respx.get("https://plex.tv/api/v2/resources").mock(return_value=httpx.Response(200, json=[
        {"name": "Down", "provides": "server", "owned": True, "accessToken": "ST", "connections": [
            {"uri": "http://down", "local": True, "relay": False}]}]))
    respx.get("http://down/identity").mock(return_value=httpx.Response(500))
    with pytest.raises(PlexError) as e:
        Plex(httpx.Client(), "cid-1").servers("USERTOK")
    assert "Down" in str(e.value)
    assert "USERTOK" not in str(e.value) and "ST" not in str(e.value).replace("Down", "")


@respx.mock
def test_shared_servers_are_skipped_and_not_probed():
    respx.get("https://plex.tv/api/v2/resources").mock(return_value=httpx.Response(200, json=[
        {"name": "Kolega", "provides": "server", "owned": False, "accessToken": "X", "connections": [
            {"uri": "http://kolega", "local": False, "relay": False}]},
        {"name": "Moje", "provides": "server", "owned": True, "accessToken": "ST", "connections": [
            {"uri": "http://moje", "local": True, "relay": False}]}]))
    shared = respx.get("http://kolega/identity").mock(return_value=httpx.Response(200))
    respx.get("http://moje/identity").mock(return_value=httpx.Response(200))
    assert Plex(httpx.Client(), "cid-1").servers("USERTOK") == [("Moje", "http://moje", "ST")]
    assert not shared.called


@respx.mock
def test_servers_none_returns_empty():
    respx.get("https://plex.tv/api/v2/resources").mock(return_value=httpx.Response(200, json=[
        {"name": "Player", "provides": "player", "connections": []}]))
    assert Plex(httpx.Client(), "cid-1").servers("USERTOK") == []


@respx.mock
def test_children_lists_album_tracks():
    respx.get(f"{BASE}/library/metadata/10/children").mock(return_value=httpx.Response(
        200, json={"MediaContainer": {"totalSize": 1, "Metadata": [{"ratingKey": "1", "index": 1}]}}))
    assert make().children("10")[0]["ratingKey"] == "1"


@respx.mock
def test_recently_added_stops_at_since():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["sort"] == "addedAt:desc"
        assert request.url.params["type"] == "10"
        items = []
        for i, added in enumerate((500, 400, 300, 200, 100)):
            m = _track(i)
            m["addedAt"] = added
            items.append(m)
        return httpx.Response(200, json={"MediaContainer": {"totalSize": 5, "Metadata": items}})

    respx.get(f"{BASE}/library/sections/3/all").mock(side_effect=handler)
    got = make().recently_added("3", 250)
    assert [t.added_at for t in got] == [500, 400, 300]


# -- final fix 4: paging without totalSize -------------------------------------
@respx.mock
def test_paged_without_total_size_keeps_paging_until_short_page():
    def handler(request: httpx.Request) -> httpx.Response:
        start = int(request.headers["X-Plex-Container-Start"])
        items = [_track(i) for i in range(start, min(start + 500, 1003))]
        return httpx.Response(200, json={"MediaContainer": {"Metadata": items}})

    route = respx.get(f"{BASE}/library/sections/3/all").mock(side_effect=handler)
    assert len(make().tracks("3")) == 1003
    assert route.call_count == 3


@respx.mock
def test_paged_without_total_size_stops_on_empty_page():
    def handler(request: httpx.Request) -> httpx.Response:
        start = int(request.headers["X-Plex-Container-Start"])
        items = [_track(i) for i in range(start, min(start + 500, 500))]
        return httpx.Response(200, json={"MediaContainer": {"Metadata": items}})

    route = respx.get(f"{BASE}/library/metadata/10/children").mock(side_effect=handler)
    assert len(make().children("10")) == 500
    assert route.call_count == 2


# -- final fix 8: unlock on revert; HTTP status on PlexError ---------------------
@respx.mock
def test_edit_unlock_sends_locked_0():
    route = respx.put(f"{BASE}/library/sections/3/all").mock(return_value=httpx.Response(200))
    make().edit("3", "55", 9, {"title": "X", "year": ""}, lock=False, remove_genres=["Drama"])
    params = route.calls[0].request.url.params
    assert params.get("title.locked") == "0"
    assert params.get("year.locked") == "0"
    assert params.get("genre.locked") == "0"


@respx.mock
def test_plex_error_carries_http_status():
    respx.get(f"{BASE}/library/metadata/9").mock(return_value=httpx.Response(404))
    with pytest.raises(PlexError) as e:
        make().metadata("9")
    assert e.value.status == 404
    respx.get(f"{BASE}/library/metadata/8").mock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(PlexError) as e:
        make().metadata("8")
    assert e.value.status is None
