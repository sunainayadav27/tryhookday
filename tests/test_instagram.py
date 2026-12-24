import io
import json
import urllib.error
import urllib.parse

import pytest

from connect import instagram as ig


class Fake:
    """Records requests and answers them from a list of (match, response) rules."""
    def __init__(self, rules):
        self.rules, self.calls = rules, []

    def __call__(self, req, timeout=30):
        url, body = req.full_url, (req.data or b"").decode()
        self.calls.append((req.get_method(), url, body))
        for match, resp in self.rules:
            if match in url or match in body:
                if isinstance(resp, Exception):
                    raise resp
                return io.BytesIO(json.dumps(resp(url, body) if callable(resp) else resp).encode())
        raise AssertionError("unexpected request " + url)


def http_error(code, msg):
    return urllib.error.HTTPError("u", 400, "bad", {}, io.BytesIO(json.dumps({"error": {"message": msg, "code": code}}).encode()))


def test_authorize_url_has_scopes_and_state():
    u = ig.Instagram(app_id="123").authorize_url("https://hookday.in/ig/back", "s3cret")
    q = urllib.parse.parse_qs(urllib.parse.urlparse(u).query)
    assert q["client_id"] == ["123"] and q["state"] == ["s3cret"] and q["response_type"] == ["code"]
    assert set(q["scope"][0].split(",")) == set(ig.SCOPES)


def test_login_flow_swaps_tokens():
    f = Fake([("oauth/access_token", {"data": [{"access_token": "short", "user_id": 9}]}),
              ("ig_exchange_token", {"access_token": "long", "expires_in": 5183944}),
              ("ig_refresh_token", {"access_token": "long2", "expires_in": 5183944})])
    c = ig.Instagram(app_id="1", app_secret="x", opener=f)
    assert c.exchange_code("abc#_", "https://hookday.in/ig/back")["user_id"] == 9
    assert "code=abc&" in f.calls[0][2] + "&" and c.token == "short"
    c.long_lived_token(); assert c.token == "long"
    c.refresh_token(); assert c.token == "long2"


def test_posts_for_app_pages_and_maps_types():
    pages = {"1": {"data": [{"id": "a", "caption": "Folds in one hand", "media_type": "VIDEO", "media_product_type": "REELS", "timestamp": "2026-12-01T13:30:00+0000", "permalink": "https://www.instagram.com/p/a/"}],
                   "paging": {"cursors": {"after": "2"}, "next": "x"}},
             "2": {"data": [{"id": "b", "caption": "Packing list", "media_type": "CAROUSEL_ALBUM", "like_count": 40, "comments_count": 3}], "paging": {}}}
    def media(url, body):
        return pages["2" if "after=2" in url else "1"]
    def insights(url, body):
        if "/a/" in url:
            return {"data": [{"name": "reach", "values": [{"value": 1200}]}, {"name": "saved", "values": [{"value": 30}]}, {"name": "shares", "values": [{"value": 12}]}]}
        return {"data": [{"name": "reach", "values": [{"value": 800}]}]}
    f = Fake([("me/media?", media), ("/insights", insights)])
    rows = ig.Instagram("t", opener=f).posts_for_app(10)
    assert [r["type"] for r in rows] == ["reel", "carousel"]
    assert rows[0]["reach"] == 1200 and rows[0]["saves"] == 30 and rows[0]["shares"] == 12
    assert rows[1]["likes"] == 40 and rows[1]["shares"] == 0
    assert set(rows[0]) == {"caption", "at", "type", "reach", "views", "likes", "comments", "shares", "saves", "follows", "url"}


def test_insights_fall_back_to_core_metrics():
    def insights(url, body):
        if "metric=reach%2C" in url:
            raise http_error(100, "metric not supported")
        name = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["metric"][0]
        return {"data": [{"name": name, "values": [{"value": 5}]}]}
    f = Fake([("/insights", insights)])
    assert ig.Instagram("t", opener=f).media_insights("m1") == {"reach": 5, "saved": 5, "shares": 5}


def test_rate_limit_is_retryable():
    f = Fake([("/insights", http_error(4, "Application request limit reached"))])
    with pytest.raises(ig.InstagramError) as e:
        ig.Instagram("t", opener=f).media_insights("m1")
    assert e.value.retry and e.value.code == 4


def test_publish_carousel_waits_then_publishes():
    status = iter(["IN_PROGRESS", "FINISHED", "FINISHED", "FINISHED"])
    created = iter(["k1", "k2", "parent"])
    f = Fake([("media_publish", {"id": "post9"}),
              ("fields=status_code", lambda u, b: {"status_code": next(status)}),
              ("me/media", lambda u, b: {"id": next(created)})])
    pid = ig.Instagram("t", opener=f).publish_carousel(["https://x/1.jpg", "https://x/2.jpg"], "Hi", sleep=lambda s: None)
    assert pid == "post9"
    parent = [b for m, u, b in f.calls if "media_type=CAROUSEL" in b][0]
    assert "children=k1%2Ck2" in parent
    assert f.calls[-1][2].startswith("creation_id=parent")


def test_publish_stops_on_processing_error():
    f = Fake([("fields=status_code", {"status_code": "ERROR"}), ("me/media", {"id": "c1"})])
    with pytest.raises(ig.InstagramError):
        ig.Instagram("t", opener=f).publish_image("https://x/1.jpg", "Hi", sleep=lambda s: None)


def test_carousel_needs_two_to_ten():
    with pytest.raises(ValueError):
        ig.Instagram("t").publish_carousel(["https://x/1.jpg"], "Hi")


def test_caption_for_adds_tags_and_caps_length():
    assert ig.caption_for({"caption": "Hello", "hashtags": ["#A", "B"]}) == "Hello\n\n#A"
    assert len(ig.caption_for({"post": "x" * 3000})) == 2200
