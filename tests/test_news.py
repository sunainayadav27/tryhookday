import io

from ingest import news

FEED = b"""<?xml version="1.0"?><rss><channel>
<item><title>RBI keeps repo rate unchanged - Mint</title><link>https://example.com/a</link>
<pubDate>Mon, 07 Dec 2026 06:00:00 GMT</pubDate><source url="https://livemint.com">Mint</source></item>
<item><title>UPI hits record</title><link>https://example.com/b</link></item>
</channel></rss>"""


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_parse_strips_source_suffix():
    items = news.parse(FEED, "finance")
    assert items[0]["title"] == "RBI keeps repo rate unchanged"
    assert items[0]["source"] == "Mint" and items[0]["published"] == "2026-12-07T06:00:00+00:00"
    assert items[1]["published"] is None


def test_fetch_all_retries_then_records_error(monkeypatch):
    monkeypatch.setattr(news, "INDUSTRIES", {"finance": "rbi", "auto": "siam"})
    calls = {"n": 0}

    def opener(req, timeout=30):
        calls["n"] += 1
        if "siam" in req.full_url:
            raise OSError("503")
        return Resp(FEED)
    snap = news.fetch_all(opener, pause=0)
    assert len(snap["items"]) == 2 and "auto" in snap["errors"] and calls["n"] == 4
