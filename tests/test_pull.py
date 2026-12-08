import json
from datetime import datetime, timezone

from ingest import pull

NOW = datetime(2026, 12, 4, 5, 7, tzinfo=timezone.utc)


def video(vid, rank, chart="overall"):
    return {"video_id": vid, "title": f"t{vid}", "channel": "c", "category_id": "10",
            "published_at": "2026-12-01T00:00:00Z", "duration_seconds": 30, "is_short": True,
            "views": 100, "likes": 5, "comments": 1, "tags": ["a"], "language": "hi",
            "rank": rank, "chart": chart}


def yt_snap(*videos):
    return {"fetched_at": "2026-12-04T05:07:00+00:00", "region": "IN", "categories": {"10": "Music"},
            "quota_units_used": 3, "videos": list(videos)}


def gt_snap(*terms):
    return {"fetched_at": "2026-12-04T05:07:00+00:00", "errors": {},
            "trends": [{"term": t, "geo": "IN", "rank": i, "approx_traffic": 200, "started_at": None,
                        "news": [{"title": "n", "url": "u", "source": "s"}]}
                       for i, t in enumerate(terms, 1)]}


def test_run_writes_both_sources(tmp_path):
    status = pull.run(tmp_path, ["youtube", "trends"], NOW,
                      yt_fetch=lambda: yt_snap(video("a", 1), video("a", 3, "10"), video("b", 2)),
                      gt_fetch=lambda: gt_snap("repo rate", "pongal"))
    assert status["errors"] == {}
    rows = pull.read_csv_gz(tmp_path / "youtube/2026-12-04/0507.csv.gz")
    assert [(r["video_id"], r["chart"], r["rank"]) for r in rows] == [("a", "overall", "1"), ("a", "10", "3"), ("b", "overall", "2")]
    details = pull.read_jsonl_gz(tmp_path / "youtube/2026-12-04/videos-0507.jsonl.gz")
    assert [d["video_id"] for d in details] == ["a", "b"] and "views" not in details[0]
    assert json.loads((tmp_path / "youtube/categories.json").read_text()) == {"10": "Music"}
    assert len(pull.read_csv_gz(tmp_path / "google_trends/2026-12-04/0507.csv.gz")) == 2
    assert json.loads((tmp_path / "status.json").read_text())["sources"]["youtube"]["new_videos_today"] == 2


def test_details_only_for_videos_new_today(tmp_path):
    pull.run(tmp_path, ["youtube"], NOW, yt_fetch=lambda: yt_snap(video("a", 1)))
    later = NOW.replace(hour=6)
    status = pull.run(tmp_path, ["youtube"], later, yt_fetch=lambda: yt_snap(video("a", 2), video("c", 1)))
    assert status["sources"]["youtube"]["new_videos_today"] == 1
    assert [d["video_id"] for d in pull.read_jsonl_gz(tmp_path / "youtube/2026-12-04/videos-0607.jsonl.gz")] == ["c"]


def test_news_only_for_new_terms(tmp_path):
    pull.run(tmp_path, ["trends"], NOW, gt_fetch=lambda: gt_snap("Repo Rate"))
    pull.run(tmp_path, ["trends"], NOW.replace(hour=6), gt_fetch=lambda: gt_snap("repo rate", "pongal"))
    news = pull.read_jsonl_gz(tmp_path / "google_trends/2026-12-04/news-0607.jsonl.gz")
    assert [n["term"] for n in news] == ["pongal"]


def test_one_source_failing_keeps_the_other(tmp_path):
    def boom():
        raise RuntimeError("quota")
    status = pull.run(tmp_path, ["youtube", "trends"], NOW, yt_fetch=boom, gt_fetch=lambda: gt_snap("x"))
    assert "quota" in status["errors"]["youtube"]
    assert status["sources"]["google_trends"]["trends"] == 1


def test_missing_secret_in_actions(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.delenv("YOUTUBE_API_KEY", raising=False)
    status = pull.run(tmp_path, ["youtube"], NOW)
    assert "secret is not set" in status["errors"]["youtube"]


def test_prune_keeps_youtube_30_days(tmp_path):
    for d in ["2026-11-03", "2026-11-04", "2026-12-04"]:
        (tmp_path / "youtube" / d).mkdir(parents=True)
    (tmp_path / "google_trends" / "2026-11-03").mkdir(parents=True)
    status = pull.run(tmp_path, [], NOW)
    assert status["pruned"] == ["youtube/2026-11-03"]
    assert (tmp_path / "google_trends/2026-11-03").exists()


def test_news_saved(tmp_path):
    snap = {"errors": {}, "items": [{"industry": "finance", "title": "RBI holds rate", "source": "Mint",
                                     "url": "https://x", "published": None}]}
    status = pull.run(tmp_path, ["news"], NOW, news_fetch=lambda: snap)
    assert status["sources"]["news"]["headlines"] == 1
    assert pull.read_jsonl_gz(tmp_path / "news/2026-12-04/0507.jsonl.gz")[0]["source"] == "Mint"
