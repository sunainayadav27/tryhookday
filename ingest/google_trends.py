"""Google Trends "Trending now" fetcher for India and its states.

Uses Google's public RSS feed (https://trends.google.com/trending/rss?geo=IN),
which needs no key. Each feed lists the searches rising fastest in the last day
with approximate search volume and the news stories behind them. State feeds
(geo=IN-MH, IN-TN, ...) give the regional angle.

    python3 -m ingest.google_trends check    # top searches in India now
    python3 -m ingest.google_trends fetch    # India + every state, saved snapshot
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

FEED_URL = "https://trends.google.com/trending/rss?geo={geo}"
HT = "{https://trends.google.com/trending/rss}"
DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "google_trends"
USER_AGENT = "Mozilla/5.0 (compatible; hookday-trends/1.0)"

# ISO 3166-2:IN codes Google uses for state feeds (Ladakh, IN-LA, has no feed: HTTP 400).
STATES = {
    "IN-AN": "Andaman and Nicobar Islands", "IN-AP": "Andhra Pradesh", "IN-AR": "Arunachal Pradesh",
    "IN-AS": "Assam", "IN-BR": "Bihar", "IN-CH": "Chandigarh", "IN-CT": "Chhattisgarh",
    "IN-DL": "Delhi", "IN-GA": "Goa", "IN-GJ": "Gujarat", "IN-HP": "Himachal Pradesh",
    "IN-HR": "Haryana", "IN-JH": "Jharkhand", "IN-JK": "Jammu and Kashmir", "IN-KA": "Karnataka",
    "IN-KL": "Kerala", "IN-MH": "Maharashtra", "IN-ML": "Meghalaya",
    "IN-MN": "Manipur", "IN-MP": "Madhya Pradesh", "IN-MZ": "Mizoram", "IN-NL": "Nagaland",
    "IN-OR": "Odisha", "IN-PB": "Punjab", "IN-PY": "Puducherry", "IN-RJ": "Rajasthan",
    "IN-SK": "Sikkim", "IN-TG": "Telangana", "IN-TN": "Tamil Nadu", "IN-TR": "Tripura",
    "IN-UP": "Uttar Pradesh", "IN-UT": "Uttarakhand", "IN-WB": "West Bengal",
}


class TrendsError(RuntimeError):
    pass


@dataclass
class NewsItem:
    title: str
    url: str
    source: str


@dataclass
class Trend:
    term: str
    geo: str
    rank: int
    approx_traffic: int          # lower bound, e.g. "2,000+" -> 2000
    started_at: str | None       # when Google first listed it (ISO 8601, UTC)
    news: list[NewsItem] = field(default_factory=list)


_TRAFFIC = re.compile(r"([\d.,]+)\s*([KkMm]?)")


def parse_traffic(text: str | None) -> int:
    """'200+' -> 200, '2K+' -> 2000, '1M+' -> 1000000, '10,000+' -> 10000."""
    m = _TRAFFIC.search(text or "")
    if not m:
        return 0
    n = float(m.group(1).replace(",", ""))
    return int(n * {"": 1, "k": 1_000, "m": 1_000_000}[m.group(2).lower()])


def _text(el: ET.Element, tag: str) -> str:
    found = el.find(tag)
    return (found.text or "").strip() if found is not None else ""


def parse_feed(xml_bytes: bytes, geo: str) -> list[Trend]:
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as e:
        raise TrendsError(f"{geo}: feed is not valid XML ({e})") from e
    trends = []
    for rank, item in enumerate(root.iter("item"), start=1):
        started = None
        if pub := _text(item, "pubDate"):
            try:
                started = parsedate_to_datetime(pub).astimezone(timezone.utc).isoformat(timespec="seconds")
            except (TypeError, ValueError):
                pass
        news = [
            NewsItem(_text(n, f"{HT}news_item_title"), _text(n, f"{HT}news_item_url"),
                     _text(n, f"{HT}news_item_source"))
            for n in item.findall(f"{HT}news_item")
        ]
        trends.append(Trend(_text(item, "title"), geo, rank,
                            parse_traffic(_text(item, f"{HT}approx_traffic")), started, news))
    return trends


def fetch_feed(geo: str = "IN", opener=urllib.request.urlopen, retries: int = 2) -> list[Trend]:
    req = urllib.request.Request(FEED_URL.format(geo=geo), headers={"User-Agent": USER_AGENT})
    for attempt in range(retries + 1):
        try:
            with opener(req, timeout=30) as resp:
                return parse_feed(resp.read(), geo)
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < retries:
                time.sleep(5 * (attempt + 1))
                continue
            raise TrendsError(f"{geo}: HTTP {e.code}") from e
        except urllib.error.URLError as e:
            if attempt < retries:
                time.sleep(2)
                continue
            raise TrendsError(f"{geo}: {e.reason}") from e
    raise TrendsError(f"{geo}: gave up")


def fetch_all(opener=urllib.request.urlopen, states: dict[str, str] = STATES, pause: float = 0.5) -> dict:
    """India plus every state. A failing state feed is recorded, not fatal."""
    trends, errors = [], {}
    for geo in ["IN", *states]:
        try:
            trends.extend(fetch_feed(geo, opener))
        except TrendsError as e:
            if geo == "IN":
                raise
            errors[geo] = str(e)
        if pause:
            time.sleep(pause)
    return {
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": "google_trends_rss",
        "geos": ["IN", *states],
        "errors": errors,
        "trends": [asdict(t) for t in trends],
    }


# ---------------------------------------------------------------- trend signal


def summarise(snapshot: dict) -> list[dict]:
    """One row per search term: national volume and the states it trends in."""
    terms: dict[str, dict] = {}
    for t in snapshot["trends"]:
        key = t["term"].casefold()
        row = terms.setdefault(key, {"term": t["term"], "national_traffic": 0, "national_rank": None,
                                     "states": [], "news": t["news"][:1]})
        if t["geo"] == "IN":
            row["national_traffic"], row["national_rank"] = t["approx_traffic"], t["rank"]
        else:
            row["states"].append(t["geo"])
    return sorted(terms.values(), key=lambda r: (r["national_rank"] is None, r["national_rank"] or 0,
                                                 -len(r["states"])))


def compare(previous: dict | None, current: dict) -> list[dict]:
    """Terms (national or any state) that were not in the previous snapshot."""
    seen = {(t["geo"], t["term"].casefold()) for t in (previous or {}).get("trends", [])}
    return [t for t in current["trends"] if (t["geo"], t["term"].casefold()) not in seen]


# ---------------------------------------------------------------- storage


def save_snapshot(snapshot: dict, data_dir: Path) -> Path:
    data_dir.mkdir(parents=True, exist_ok=True)
    stamp = snapshot["fetched_at"].replace(":", "").replace("-", "")
    path = data_dir / f"trends_IN_{stamp}.json"
    path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def latest_snapshot(data_dir: Path) -> dict | None:
    files = sorted(data_dir.glob("trends_*.json"))
    return json.loads(files[-1].read_text(encoding="utf-8")) if files else None


# ---------------------------------------------------------------- CLI


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Google Trends 'Trending now' fetcher (India)")
    p.add_argument("command", choices=["check", "fetch"])
    p.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    args = p.parse_args(argv)

    if args.command == "check":
        trends = fetch_feed("IN")
        print(f"Trending searches in India now ({len(trends)}):")
        for t in trends:
            print(f"{t.rank:>2}. {t.term} ({t.approx_traffic:,}+ searches)")
        return 0

    previous = latest_snapshot(args.data_dir)
    snap = fetch_all()
    path = save_snapshot(snap, args.data_dir)
    new = compare(previous, snap)
    print(f"Saved {len(snap['trends'])} trends from {len(snap['geos']) - len(snap['errors'])} feeds to {path}")
    if snap["errors"]:
        print(f"Feeds that failed: {', '.join(snap['errors'])}", file=sys.stderr)
    print(f"New since last pull: {len(new)}")
    for row in summarise(snap)[:10]:
        where = f"{len(row['states'])} states" if row["states"] else "national only"
        print(f"  {row['term']} ({row['national_traffic']:,}+ nationally, {where})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
