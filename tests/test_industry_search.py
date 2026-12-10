import io
import json
from datetime import datetime, timedelta, timezone

from ingest import industry_search as isrch
from ingest import news
from ingest import pull

NOW = datetime(2026, 12, 4, 5, 7, tzinfo=timezone.utc)


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def suggest_opener(answers):
    """Fake urlopen for the suggestion endpoint: query text -> list of suggestions."""
    def opener(req, timeout=None):
        url = req.full_url
        q = url.split("q=", 1)[1].split("&")[0].replace("%20", " ")
        return Resp(json.dumps([q, answers.get(q, [])]).encode())
    return opener


def test_searches_keep_topic_suggestions_and_drop_noise():
    ind = {"id": "kids", "searches": ["stroller"]}
    opener = suggest_opener({
        "stroller": ["stroller", "stroller for newborn", "stroller near me", "stroller movie", "stroller price"],
        "stroller vs": ["stroller vs pram", "stroller vs carrier"],
        "how to stroller": ["how to fold a stroller"],
    })
    got = isrch.searches_for(ind, opener, pause=0)
    qs = [g["q"] for g in got]
    assert "stroller for newborn" in qs and "stroller vs pram" in qs and "how to fold a stroller" in qs
    assert "stroller" not in qs and "stroller near me" not in qs and "stroller movie" not in qs
    assert len(qs) == len(set(q.casefold() for q in qs))  # google and youtube duplicates collapse
    assert {g["seed"] for g in got} == {"stroller"}


def test_mark_new_records_first_seen_and_prunes_old():
    seen = {"kids": {"stroller vs pram": "2026-11-01", "ancient search": "2026-01-01"}}
    snap = {"searches": {"kids": [{"q": "Stroller vs pram"}, {"q": "baby winter cap"}]}}
    isrch.mark_new(snap, seen, "2026-12-04")
    assert [i["first_seen"] for i in snap["searches"]["kids"]] == ["2026-11-01", "2026-12-04"]
    assert "ancient search" not in seen["kids"]


def test_niche_videos_sorted_by_views():
    calls = []

    def opener(req, timeout=None):
        calls.append(req.full_url)
        if "/search?" in req.full_url:
            return Resp(json.dumps({"items": [{"id": {"videoId": "a"}}, {"id": {"videoId": "b"}}]}).encode())
        return Resp(json.dumps({"items": [
            {"id": "a", "snippet": {"title": "A", "channelTitle": "c"}, "statistics": {"viewCount": "10"}, "contentDetails": {"duration": "PT30S"}},
            {"id": "b", "snippet": {"title": "B", "channelTitle": "c"}, "statistics": {"viewCount": "99"}, "contentDetails": {"duration": "PT10M"}},
        ]}).encode())
    vids = isrch.niche_videos({"yt_query": "parenting tips"}, "key", NOW, opener)
    assert [v["video_id"] for v in vids] == ["b", "a"]
    assert vids[1]["is_short"] and not vids[0]["is_short"]
    assert "regionCode=IN" in calls[0] and "publishedAfter=2026-11-27" in calls[0]


def test_pull_runs_industry_once_a_day(tmp_path):
    snap = lambda: {"fetched_at": NOW.isoformat(), "searches": {"kids": [{"q": "stroller vs pram", "source": "google", "seed": "stroller"}]},
                    "videos": {"kids": []}, "errors": {}}
    first = pull.run(tmp_path, ["industry"], NOW, industry_fetch=snap)
    assert first["sources"]["industry_search"]["searches"] == 1
    later = pull.run(tmp_path, ["industry"], NOW + timedelta(hours=1), industry_fetch=snap)
    assert "industry_search" not in later["sources"]
    seen = json.loads((tmp_path / "industry_search/seen.json").read_text())
    assert seen == {"kids": {"stroller vs pram": "2026-12-04"}}


def test_news_drops_investor_stories_for_consumer_brands_and_duplicates():
    items = [{"title": t, "industry": "kids"} for t in [
        "Swara Baby Products IPO gets bids for only 66% shares",
        "Viral post on high parenting costs ignites debate in India",
        "Viral post on high parenting costs ignites a debate across India",
        "Popees Baby Care proposes swap for 96.99% stake",
    ]]
    assert [i["title"] for i in news.clean(items, "kids")] == ["Viral post on high parenting costs ignites debate in India"]
    assert len(news.clean([{"title": "SEBI changes IPO rules", "industry": "finance"}], "finance")) == 1
