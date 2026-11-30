from pomocnik.store import HttpCache, Item, Store


def make_item(book_id="b1", status="nove", **kw):
    base = dict(
        book_id=book_id, kind="book", status=status, match_url=None,
        manual=False, candidates_json="[]", originals_json=None,
        message=None, updated_at=1.0,
    )
    base.update(kw)
    return Item(**base)


def test_setting_roundtrip(tmp_path):
    s = Store(str(tmp_path / "t.db"))
    assert s.get_setting("token") is None
    s.set_setting("token", "abc")
    s.set_setting("token", "def")
    assert s.get_setting("token") == "def"


def test_upsert_and_read_item(tmp_path):
    s = Store(str(tmp_path / "t.db"))
    s.upsert_item(make_item(match_url="http://x", manual=True, originals_json="{}"))
    got = s.item("b1")
    assert got.match_url == "http://x" and got.manual is True
    assert got.originals_json == "{}"
    s.upsert_item(make_item(status="hotovo", updated_at=2.0))
    assert s.item("b1").status == "hotovo"
    assert len(s.items()) == 1
    assert s.item("nope") is None


def test_items_filter_by_status(tmp_path):
    s = Store(str(tmp_path / "t.db"))
    s.upsert_item(make_item("a", "ke_kontrole"))
    s.upsert_item(make_item("b", "jiste"))
    assert [i.book_id for i in s.items("ke_kontrole")] == ["a"]
    assert {i.book_id for i in s.items()} == {"a", "b"}


def test_http_cache_expires(tmp_path):
    s = Store(str(tmp_path / "t.db"))
    clock = [1000.0]
    c = HttpCache(s, ttl_days=30, now=lambda: clock[0])
    assert c.get("u") is None
    c.put("u", "body")
    assert c.get("u") == "body"
    clock[0] += 29 * 86400
    assert c.get("u") == "body"
    clock[0] += 2 * 86400
    assert c.get("u") is None


def test_unfinished_run(tmp_path):
    s = Store(str(tmp_path / "t.db"))
    assert s.last_run() is None
    rid = s.start_run()
    r = s.last_run()
    assert r["id"] == rid and r["finished_at"] is None and r["ok"] is None
    s.finish_run(rid, True, "fine")
    r = s.last_run()
    assert r["finished_at"] is not None and r["ok"] is True and r["message"] == "fine"


def test_persists_across_reopen(tmp_path):
    p = str(tmp_path / "t.db")
    Store(p).set_setting("k", "v")
    assert Store(p).get_setting("k") == "v"
