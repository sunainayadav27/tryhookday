"""What people in each industry's world are searching and watching in India.

The national trending feed (google_trends.py) only lists the day's top ~25
searches, so cricket, markets and news always win and niche topics like baby
gear or GST never appear. This module asks per industry instead:

* Google and YouTube search suggestions for a few seed words per industry
  (catalog/industries.json "searches"), with "vs" and "how to" variants, which
  show what people in India are typing right now. No key needed.
* The most-viewed YouTube videos in India from the last 7 days for the
  industry's topics (catalog/industries.json "yt_query"). Needs the YouTube API
  key (100 quota units per industry), so it runs once a day.

    python3 -m ingest.industry_search check kids    # print one industry
    python3 -m ingest.industry_search fetch         # full snapshot to stdout
"""

from __future__ import annotations

import argparse
import json
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ingest import youtube_trending as yt

ROOT = Path(__file__).resolve().parent.parent
SUGGEST = "https://suggestqueries.google.com/complete/search?client=firefox&hl=en&gl=in&q={q}"
USER_AGENT = "Mozilla/5.0 (compatible; hookday-search/1.0)"
VARIANTS = ["{s}", "{s} vs", "how to {s}"]
# suggestions that are about shopping logistics, not something to post about
NOISE = re.compile(r"\b(near me|login|customer care|share price|stock price|ipo|apk|download|pdf|meaning in|meaning|wikipedia|images?|png|logo|jobs?|vacancy|salary|movie|film|songs?|lyrics|cartoon|meme|trailer|cast|actor|actress|status|wallpaper|ringtone|shark|boss|driver|gta|game|full episode)\b", re.I)
PER_QUERY = 5  # suggestions come most-searched first; the tail is mostly noise


def industries() -> list[dict]:
    return [i for i in json.loads((ROOT / "catalog" / "industries.json").read_text()) if i.get("searches")]


def suggestions(q: str, youtube: bool = False, opener=urllib.request.urlopen) -> list[str]:
    url = SUGGEST.format(q=urllib.parse.quote(q)) + ("&ds=yt" if youtube else "")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with opener(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8", "replace"))
    return [s for s in data[1] if isinstance(s, str)]


def searches_for(ind: dict, opener=urllib.request.urlopen, pause: float = 0.2) -> list[dict]:
    """Unique suggestions for one industry: [{q, source: google|youtube, seed}]."""
    out, seen = [], set()
    for seed in ind["searches"]:
        for v in VARIANTS:
            q = v.format(s=seed)
            for source in ("google", "youtube"):
                try:
                    found = suggestions(q, source == "youtube", opener)
                except Exception:  # noqa: BLE001 - one query failing must not stop the rest
                    found = []
                for s in found[:PER_QUERY + 1]:
                    key = s.casefold().strip()
                    # skip the seed itself and bare one-word echoes; they say nothing new
                    if key in seen or key == q.casefold() or len(key.split()) < 2 or NOISE.search(key):
                        continue
                    seen.add(key)
                    out.append({"q": s.strip(), "source": source, "seed": seed})
                if pause:
                    time.sleep(pause)
    return out


def niche_videos(ind: dict, api_key: str, now: datetime, opener=urllib.request.urlopen, limit: int = 8) -> list[dict]:
    """Most-viewed videos in India this week for the industry's topics."""
    found = yt._get("search", {
        "part": "snippet", "q": ind["yt_query"], "regionCode": "IN", "type": "video", "order": "viewCount",
        "publishedAfter": (now - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ"), "maxResults": 15,
    }, api_key, opener)
    ids = [it["id"]["videoId"] for it in found.get("items", []) if it.get("id", {}).get("videoId")]
    if not ids:
        return []
    stats = yt._get("videos", {"part": "snippet,statistics,contentDetails", "id": ",".join(ids)}, api_key, opener)
    out = []
    for v in stats.get("items", []):
        secs = yt.parse_duration(v.get("contentDetails", {}).get("duration", ""))
        out.append({"video_id": v["id"], "title": v["snippet"]["title"], "channel": v["snippet"]["channelTitle"],
                    "views": int(v.get("statistics", {}).get("viewCount", 0) or 0), "is_short": 0 < secs <= 180,
                    "published_at": v["snippet"].get("publishedAt", "")})
    return sorted(out, key=lambda x: -x["views"])[:limit]


def fetch_all(api_key: str | None = None, opener=urllib.request.urlopen, now: datetime | None = None,
              only: list[str] | None = None, pause: float = 0.2) -> dict:
    now = now or datetime.now(timezone.utc)
    result = {"fetched_at": now.isoformat(timespec="seconds"), "source": "google_suggest+youtube_search",
              "searches": {}, "videos": {}, "errors": {}}
    for ind in industries():
        if only and ind["id"] not in only:
            continue
        try:
            result["searches"][ind["id"]] = searches_for(ind, opener, pause)
        except Exception as e:  # noqa: BLE001
            result["errors"][f"searches:{ind['id']}"] = f"{type(e).__name__}: {e}"
        if api_key and ind.get("yt_query"):
            try:
                result["videos"][ind["id"]] = niche_videos(ind, api_key, now, opener)
            except Exception as e:  # noqa: BLE001
                result["errors"][f"videos:{ind['id']}"] = f"{type(e).__name__}: {e}"
    return result


def mark_new(current: dict, seen: dict, today: str, keep_days: int = 90) -> dict:
    """Record when each search was first seen; returns the updated seen map.

    A search first seen in the last 7 days, when we have more than 7 days of
    history, is a rising search: people started typing it this week.
    """
    for ind, items in current["searches"].items():
        bucket = seen.setdefault(ind, {})
        for it in items:
            it["first_seen"] = bucket.setdefault(it["q"].casefold(), today)
    cutoff = (datetime.fromisoformat(today) - timedelta(days=keep_days)).date().isoformat()
    for bucket in seen.values():
        for k in [k for k, d in bucket.items() if d < cutoff]:
            del bucket[k]
    return seen


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Industry searches and niche videos (India)")
    p.add_argument("command", choices=["check", "fetch"])
    p.add_argument("industry", nargs="?")
    args = p.parse_args(argv)
    snap = fetch_all(yt._load_key(), only=[args.industry] if args.industry else None)
    if args.command == "check":
        for ind, items in snap["searches"].items():
            print(f"\n{ind}: {len(items)} searches")
            for it in items[:30]:
                print(f"  {it['source']:7} {it['q']}")
            for v in snap["videos"].get(ind, []):
                print(f"  video  {v['views']:>10,}  {v['title'][:80]}")
        print("errors:", snap["errors"] or "none")
        return 0
    print(json.dumps(snap, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
