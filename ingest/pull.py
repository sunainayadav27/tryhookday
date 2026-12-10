"""Hourly signal pull: YouTube trending + Google Trends, saved as compact history.

Run by .github/workflows/pull-signals.yml every hour. Output goes to a folder
(the workflow uses a checkout of the `data` branch) laid out as:

    youtube/categories.json                 category id -> name
    youtube/2026-12-04/0507.csv.gz          every chart position + stats this hour
    youtube/2026-12-04/videos-0507.jsonl.gz details of videos first seen today
    google_trends/2026-12-04/0507.csv.gz    every trending search, India + states
    google_trends/2026-12-04/news-0507.jsonl.gz  news stories for terms new today
    news/2026-12-04/0507.jsonl.gz           industry headlines (Google News), 90 days
    industry_search/2026-12-04/0507.json.gz what each industry searches and watches, once a day
    industry_search/seen.json               when each search was first seen (rising = new this week)
    status.json                             last run, counts and errors

YouTube data is kept for 30 days, as the YouTube API Services policies require
stored API data to be refreshed or deleted within 30 days. Google Trends data
is kept for a year.

    python3 -m ingest.pull --out store
"""

from __future__ import annotations

import argparse
import csv
import gzip
import io
import json
import os
import shutil
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from ingest import google_trends as gt
from ingest import industry_search as isrch
from ingest import news as gn
from ingest import youtube_trending as yt

YOUTUBE_KEEP_DAYS = 30
TRENDS_KEEP_DAYS = 365
NEWS_KEEP_DAYS = 90
SEARCH_KEEP_DAYS = 90

YT_COLUMNS = ["fetched_at", "chart", "rank", "video_id", "views", "likes", "comments"]
YT_DETAILS = ["video_id", "title", "channel", "category_id", "published_at",
              "duration_seconds", "is_short", "tags", "language"]
GT_COLUMNS = ["fetched_at", "geo", "rank", "term", "approx_traffic", "started_at"]


# ---------------------------------------------------------------- file helpers


def write_csv_gz(path: Path, columns: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
    path.write_bytes(gzip.compress(buf.getvalue().encode("utf-8"), mtime=0))


def read_csv_gz(path: Path) -> list[dict]:
    return list(csv.DictReader(io.StringIO(gzip.decompress(path.read_bytes()).decode("utf-8"))))


def write_jsonl_gz(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    path.write_bytes(gzip.compress(text.encode("utf-8"), mtime=0))


def read_jsonl_gz(path: Path) -> list[dict]:
    return [json.loads(line) for line in gzip.decompress(path.read_bytes()).decode("utf-8").splitlines() if line]


def _seen_today(day_dir: Path, pattern: str, key) -> set:
    return {key(r) for f in sorted(day_dir.glob(pattern)) for r in read_jsonl_gz(f)}


# ---------------------------------------------------------------- sources


def save_youtube(snapshot: dict, out: Path, now: datetime) -> dict:
    day_dir = out / "youtube" / now.strftime("%Y-%m-%d")
    hhmm = now.strftime("%H%M")
    (out / "youtube").mkdir(parents=True, exist_ok=True)
    (out / "youtube" / "categories.json").write_text(
        json.dumps(snapshot["categories"], ensure_ascii=False, indent=1), encoding="utf-8")

    rows = [{**v, "fetched_at": snapshot["fetched_at"]} for v in snapshot["videos"]]
    write_csv_gz(day_dir / f"{hhmm}.csv.gz", YT_COLUMNS, rows)

    known = _seen_today(day_dir, "videos-*.jsonl.gz", lambda r: r["video_id"])
    new, seen = [], set(known)
    for v in snapshot["videos"]:
        if v["video_id"] not in seen:
            seen.add(v["video_id"])
            new.append({k: v[k] for k in YT_DETAILS})
    if new:
        write_jsonl_gz(day_dir / f"videos-{hhmm}.jsonl.gz", new)
    return {"positions": len(rows), "new_videos_today": len(new),
            "quota_units_used": snapshot["quota_units_used"]}


def save_trends(snapshot: dict, out: Path, now: datetime) -> dict:
    day_dir = out / "google_trends" / now.strftime("%Y-%m-%d")
    hhmm = now.strftime("%H%M")
    rows = [{**t, "fetched_at": snapshot["fetched_at"]} for t in snapshot["trends"]]
    write_csv_gz(day_dir / f"{hhmm}.csv.gz", GT_COLUMNS, rows)

    known = _seen_today(day_dir, "news-*.jsonl.gz", lambda r: r["term"].casefold())
    new, seen = [], set(known)
    for t in snapshot["trends"]:
        key = t["term"].casefold()
        if key not in seen and t["news"]:
            seen.add(key)
            new.append({"term": t["term"], "news": t["news"]})
    if new:
        write_jsonl_gz(day_dir / f"news-{hhmm}.jsonl.gz", new)
    return {"trends": len(rows), "new_terms_today": len(new), "feed_errors": snapshot["errors"]}


def save_news(snapshot: dict, out: Path, now: datetime) -> dict:
    write_jsonl_gz(out / "news" / now.strftime("%Y-%m-%d") / f"{now.strftime('%H%M')}.jsonl.gz", snapshot["items"])
    return {"headlines": len(snapshot["items"]), "feed_errors": snapshot["errors"]}


def save_industry(snapshot: dict, out: Path, now: datetime) -> dict:
    base = out / "industry_search"
    seen_path = base / "seen.json"
    seen = json.loads(seen_path.read_text()) if seen_path.exists() else {}
    isrch.mark_new(snapshot, seen, now.date().isoformat(), SEARCH_KEEP_DAYS)
    day_dir = base / now.strftime("%Y-%m-%d")
    day_dir.mkdir(parents=True, exist_ok=True)
    (day_dir / f"{now.strftime('%H%M')}.json.gz").write_bytes(
        gzip.compress(json.dumps(snapshot, ensure_ascii=False).encode("utf-8"), mtime=0))
    seen_path.write_text(json.dumps(seen, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return {"searches": sum(len(v) for v in snapshot["searches"].values()),
            "videos": sum(len(v) for v in snapshot["videos"].values()), "feed_errors": snapshot["errors"]}


def prune(out: Path, source: str, keep_days: int, today: date) -> list[str]:
    """Delete day folders older than keep_days. Returns the folders removed."""
    removed = []
    for d in sorted((out / source).glob("????-??-??")):
        try:
            day = date.fromisoformat(d.name)
        except ValueError:
            continue
        if (today - day).days > keep_days:
            shutil.rmtree(d)
            removed.append(f"{source}/{d.name}")
    return removed


# ---------------------------------------------------------------- run


def run(out: Path, sources: list[str], now: datetime | None = None,
        yt_fetch=None, gt_fetch=None, news_fetch=None, industry_fetch=None) -> dict:
    now = now or datetime.now(timezone.utc)
    status = {"run_at": now.isoformat(timespec="seconds"), "sources": {}, "errors": {}}

    if "youtube" in sources:
        key = os.environ.get("YOUTUBE_API_KEY", "")
        if not key and os.environ.get("GITHUB_ACTIONS") == "true":
            status["errors"]["youtube"] = "YOUTUBE_API_KEY repository secret is not set"
        else:
            try:
                snap = (yt_fetch or (lambda: yt.fetch_all(key or yt._load_key())))()
                status["sources"]["youtube"] = save_youtube(snap, out, now)
            except Exception as e:  # noqa: BLE001 - one source failing must not stop the other
                status["errors"]["youtube"] = f"{type(e).__name__}: {e}"

    if "trends" in sources:
        try:
            snap = (gt_fetch or gt.fetch_all)()
            status["sources"]["google_trends"] = save_trends(snap, out, now)
        except Exception as e:  # noqa: BLE001
            status["errors"]["google_trends"] = f"{type(e).__name__}: {e}"

    if "news" in sources:
        try:
            status["sources"]["news"] = save_news((news_fetch or gn.fetch_all)(), out, now)
        except Exception as e:  # noqa: BLE001
            status["errors"]["news"] = f"{type(e).__name__}: {e}"

    # once a day: the YouTube search part costs 100 quota units per industry
    if "industry" in sources and not list((out / "industry_search" / now.strftime("%Y-%m-%d")).glob("*.json.gz")):
        try:
            key = os.environ.get("YOUTUBE_API_KEY", "") or (None if os.environ.get("GITHUB_ACTIONS") == "true" else yt._load_key())
            status["sources"]["industry_search"] = save_industry((industry_fetch or (lambda: isrch.fetch_all(key)))(), out, now)
        except Exception as e:  # noqa: BLE001
            status["errors"]["industry_search"] = f"{type(e).__name__}: {e}"

    status["pruned"] = (prune(out, "youtube", YOUTUBE_KEEP_DAYS, now.date())
                        + prune(out, "industry_search", SEARCH_KEEP_DAYS, now.date())
                        + prune(out, "google_trends", TRENDS_KEEP_DAYS, now.date())
                        + prune(out, "news", NEWS_KEEP_DAYS, now.date()))
    out.mkdir(parents=True, exist_ok=True)
    (out / "status.json").write_text(json.dumps(status, ensure_ascii=False, indent=1), encoding="utf-8")
    return status


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Pull YouTube + Google Trends into a history folder")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--sources", default="youtube,trends,news,industry")
    args = p.parse_args(argv)
    status = run(args.out, args.sources.split(","))
    print(json.dumps(status, ensure_ascii=False, indent=1))
    return 1 if status["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
