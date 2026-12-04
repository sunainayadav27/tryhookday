import io
import urllib.error

import pytest

from ingest import google_trends as gt

FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss xmlns:ht="https://trends.google.com/trending/rss" version="2.0"><channel>
<item><title>repo rate</title><ht:approx_traffic>2K+</ht:approx_traffic>
<pubDate>Thu, 3 Dec 2026 21:00:00 -0800</pubDate>
<ht:news_item><ht:news_item_title>RBI holds rates</ht:news_item_title>
<ht:news_item_url>https://example.com/rbi</ht:news_item_url><ht:news_item_source>Mint</ht:news_item_source></ht:news_item>
</item>
<item><title>Pongal</title><ht:approx_traffic>200+</ht:approx_traffic></item>
</channel></rss>"""


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def opener_for(feeds):
    calls = []

    def opener(req, timeout=30):
        calls.append(req.full_url)
        geo = req.full_url.split("geo=")[1]
        body = feeds.get(geo)
        if isinstance(body, int):
            raise urllib.error.HTTPError(req.full_url, body, "err", {}, None)
        return FakeResp(body)
    opener.calls = calls
    return opener


@pytest.mark.parametrize("text,n", [("200+", 200), ("2K+", 2000), ("1M+", 1_000_000),
                                    ("10,000+", 10000), ("", 0), (None, 0)])
def test_parse_traffic(text, n):
    assert gt.parse_traffic(text) == n


def test_parse_feed():
    trends = gt.parse_feed(FEED, "IN")
    assert [t.term for t in trends] == ["repo rate", "Pongal"]
    first = trends[0]
    assert (first.rank, first.approx_traffic, first.geo) == (1, 2000, "IN")
    assert first.started_at == "2026-12-04T05:00:00+00:00"
    assert first.news[0].source == "Mint"
    assert trends[1].news == [] and trends[1].started_at is None


def test_bad_xml():
    with pytest.raises(gt.TrendsError):
        gt.parse_feed(b"<html>blocked", "IN")


def test_fetch_all_records_state_errors():
    opener = opener_for({"IN": FEED, "IN-TN": FEED, "IN-KA": 400})
    snap = gt.fetch_all(opener, states={"IN-TN": "Tamil Nadu", "IN-KA": "Karnataka"}, pause=0)
    assert len(snap["trends"]) == 4
    assert "IN-KA" in snap["errors"]
    assert opener.calls[0].endswith("geo=IN")


def test_national_failure_is_fatal():
    with pytest.raises(gt.TrendsError):
        gt.fetch_all(opener_for({"IN": 500}), states={}, pause=0)


def test_summarise_and_compare():
    snap = gt.fetch_all(opener_for({"IN": FEED, "IN-TN": FEED}), states={"IN-TN": "TN"}, pause=0)
    rows = gt.summarise(snap)
    assert rows[0]["term"] == "repo rate" and rows[0]["states"] == ["IN-TN"]
    assert gt.compare(snap, snap) == []
    assert len(gt.compare(None, snap)) == 4


def test_snapshot_roundtrip(tmp_path):
    snap = gt.fetch_all(opener_for({"IN": FEED}), states={}, pause=0)
    gt.save_snapshot(snap, tmp_path)
    assert gt.latest_snapshot(tmp_path) == snap
