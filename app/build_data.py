"""Build app/data.json: the signals the Hookday app works from.

Combines the occasion catalog, the industry list, the newest Google Trends
pull from the `data` branch, a fresh YouTube trending pull and fresh industry
news. Re-run before publishing the app to refresh its signals.

    python3 app/build_data.py
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ingest import industry_search, news, site_reader, youtube_trending  # noqa: E402


def git(*args: str) -> bytes:
    return subprocess.run(["git", "-C", str(ROOT), *args], check=True, capture_output=True).stdout


def latest_trends() -> tuple[str, list[dict]]:
    git("fetch", "-q", "origin", "data:refs/remotes/origin/data")
    files = sorted(p for p in git("ls-tree", "-r", "--name-only", "origin/data").decode().split()
                   if p.startswith("google_trends/") and p.endswith(".csv.gz") and "/news-" not in p)
    rows = list(csv.DictReader(io.StringIO(gzip.decompress(git("show", f"origin/data:{files[-1]}")).decode())))
    terms: dict[str, dict] = {}
    for r in rows:
        t = terms.setdefault(r["term"].casefold(), {"term": r["term"], "traffic": 0, "geos": [], "started": r["started_at"]})
        t["geos"].append(r["geo"])
        if r["geo"] == "IN":
            t["traffic"] = int(r["approx_traffic"] or 0)
    # news stories behind each term, from that day's news files
    day = files[-1].split("/")[1]
    for p in git("ls-tree", "-r", "--name-only", "origin/data").decode().split():
        if p.startswith(f"google_trends/{day}/news-"):
            for line in gzip.decompress(git("show", f"origin/data:{p}")).decode().splitlines():
                n = json.loads(line)
                if n["term"].casefold() in terms and n["news"]:
                    terms[n["term"].casefold()]["news"] = n["news"][0]["title"]
    return rows[0]["fetched_at"], sorted(terms.values(), key=lambda t: (-("IN" in t["geos"]), -len(t["geos"]), -t["traffic"]))


def youtube() -> dict | None:
    try:
        snap = youtube_trending.fetch_all(youtube_trending._load_key())
    except Exception as e:  # noqa: BLE001
        print("YouTube skipped:", e, file=sys.stderr)
        return None
    keep, per_cat = [], {}
    for v in snap["videos"]:
        if v["chart"] == "overall" and v["rank"] <= 30 or v["chart"] != "overall" and v["rank"] <= 6:
            key = (v["chart"], v["video_id"])
            if key in per_cat:
                continue
            per_cat[key] = 1
            keep.append({k: v[k] for k in ("video_id", "title", "channel", "category_id", "chart", "rank", "views", "is_short")})
    return {"fetched_at": snap["fetched_at"], "categories": snap["categories"], "videos": keep}


def industry() -> tuple[dict, dict]:
    """Per-industry searches (with a rising flag when we have history) and this week's top niche videos."""
    snap = industry_search.fetch_all(youtube_trending._load_key())
    try:
        seen = json.loads(git("show", "origin/data:industry_search/seen.json"))
    except subprocess.CalledProcessError:
        seen = {}
    today = datetime.now(timezone.utc).date().isoformat()
    week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).date().isoformat()
    history = {ind: bool(b) and min(b.values()) < week_ago for ind, b in seen.items()}
    industry_search.mark_new(snap, seen, today)
    searches = {}
    for ind, items in snap["searches"].items():
        for it in items:
            it["new"] = history.get(ind, False) and it["first_seen"] >= week_ago
        # rising first, then take turns across seeds so one seed can't fill the list
        by_seed: dict[str, list] = {}
        for it in sorted(items, key=lambda x: not x["new"]):
            by_seed.setdefault(it["seed"], []).append(it)
        mixed: list[dict] = []
        while any(by_seed.values()) and len(mixed) < 40:
            for v in by_seed.values():
                if v and len(mixed) < 40:
                    mixed.append(v.pop(0))
        searches[ind] = [{"q": x["q"], "source": x["source"], "new": x["new"]} for x in mixed]
    if snap["errors"]:
        print("Industry search errors:", snap["errors"], file=sys.stderr)
    return {"fetched_at": snap["fetched_at"], "items": searches}, {"fetched_at": snap["fetched_at"], "items": snap["videos"]}


def sites() -> dict:
    """Brand websites read ahead of time (catalog/sites.json), as prompt-ready text keyed by domain."""
    out = {}
    for url in json.loads((ROOT / "catalog/sites.json").read_text()):
        try:
            out[url.lower().removeprefix("www.")] = site_reader.digest_text(site_reader.read_site(url))
        except Exception as e:  # noqa: BLE001 - one site failing must not stop the build
            print(f"Site {url} skipped: {e}", file=sys.stderr)
    return out


def main() -> None:
    fetched, trends = latest_trends()
    n = news.fetch_all()
    searches, niche = industry()
    catalog = json.loads((ROOT / "catalog/occasions.json").read_text())
    out = {
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "occasions": catalog["occasions"],
        "seasons": catalog.get("seasons", []),
        "industries": json.loads((ROOT / "catalog/industries.json").read_text()),
        "trends": {"fetched_at": fetched, "items": trends[:160]},
        "news": {"fetched_at": n["fetched_at"], "items": n["items"]},
        "youtube": youtube(),
        "searches": searches,
        "niche_videos": niche,
        "sites": sites(),
    }
    path = ROOT / "app" / "data.json"
    path.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"Wrote {path} ({path.stat().st_size // 1024} KB): {len(trends)} trends, {len(n['items'])} headlines,"
          f" {len(out['youtube']['videos']) if out['youtube'] else 0} videos, {len(out['occasions'])} occasions")


if __name__ == "__main__":
    main()
