"""Industry news for India from Google News RSS (no key needed).

One search feed per industry, in English for India. Each item keeps the
headline, publisher, link and time, which is enough to suggest a timely post.

    python3 -m ingest.news check            # 3 headlines per industry
    python3 -m ingest.news fetch            # full snapshot to data/news/
"""

from __future__ import annotations

import argparse
import json
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

FEED = "https://news.google.com/rss/search?q={q}&hl=en-IN&gl=IN&ceid=IN:en"
DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "news"
USER_AGENT = "Mozilla/5.0 (compatible; hookday-news/1.0)"

# Industry id -> search query (last 7 days). Matches catalog/industries.json.
INDUSTRIES = {
    "beauty": '(skincare OR cosmetics OR beauty brand) India when:7d',
    "food": '(FSSAI OR restaurant OR "food delivery" OR "packaged food") India when:7d',
    "fashion": '(fashion OR apparel OR "ethnic wear") India brand when:7d',
    "jewellery": '("gold price" OR jewellery OR hallmarking) India when:7d',
    "education": '(CBSE OR NTA OR JEE OR NEET OR UGC OR admissions) when:7d',
    "health": '(fitness OR wellness OR "health ministry" OR ICMR) India when:7d',
    "finance": '(RBI OR SEBI OR IRDAI OR "income tax" OR UPI) when:7d',
    "realestate": '(RERA OR "home loan" OR "real estate") India when:7d',
    "travel": '(DGCA OR IRCTC OR tourism OR "long weekend") India when:7d',
    "electronics": '(smartphone launch OR gadgets OR MeitY) India when:7d',
    "auto": '(SIAM OR "car launch" OR "EV policy" OR "two-wheeler") India when:7d',
    "healthcare": '(hospital OR NMC OR "health insurance" OR clinic) India when:7d',
    "kids": '(parenting OR "baby products" OR "kids wear" OR "toy industry" OR stroller OR "baby care") India -sex -adult -pet when:7d',
    "luggage": '(luggage OR suitcase OR "travel gear" OR "travel bags" OR "travel season") India when:7d',
    "home": '("home decor" OR furniture OR "interior design") India when:7d',
    "appliances": '("air conditioner" OR refrigerator OR "home appliances" OR "consumer durables") India when:7d',
    "pets": '("pet care" OR "pet food" OR "pet adoption") India when:7d',
    "sports": '(cricket OR "sports goods" OR fitness OR marathon) India when:7d',
    "gifts": '(gifting OR stationery OR "book fair" OR publishing) India when:7d',
    "grocery": '(FMCG OR "quick commerce" OR grocery OR Blinkit OR Zepto) India when:7d',
    "software": '(SaaS OR startup OR "AI tools" OR MSME) India when:7d',
    "events": '(wedding OR "wedding season" OR "event management") India when:7d',
}


# Investor news (IPOs, share prices, funding rounds) means nothing to a consumer
# brand's followers, so it is dropped except for finance and software.
INVESTOR = re.compile(r"\b(ipo|gmp|shares?|stocks?|sensex|nifty|listing|allotment|anchor investors?|market cap|"
                      r"q[1-4] results|quarterly|funding|raises \S+ (crore|million)|valuation|subscribed|bse|nse|"
                      r"buzzing stocks|investors?|stake|acquisition|acquires?|merger|swap)\b", re.I)
INVESTOR_OK = {"finance", "software"}


def _words(title: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", title.lower()) if len(w) > 3}


def clean(items: list[dict], industry: str) -> list[dict]:
    """Drop investor news for consumer industries and near-duplicate headlines."""
    out: list[dict] = []
    for it in items:
        if industry not in INVESTOR_OK and INVESTOR.search(it["title"]):
            continue
        w = _words(it["title"])
        if any(len(w & _words(o["title"])) / max(1, min(len(w), len(_words(o["title"])))) > 0.6 for o in out):
            continue
        out.append(it)
    return out


def parse(xml_bytes: bytes, industry: str, limit: int = 10) -> list[dict]:
    root = ET.fromstring(xml_bytes)
    items = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        source = (item.findtext("source") or "").strip()
        if source and title.endswith(" - " + source):
            title = title[: -len(source) - 3]
        published = None
        if pub := item.findtext("pubDate"):
            try:
                published = parsedate_to_datetime(pub).astimezone(timezone.utc).isoformat(timespec="seconds")
            except (TypeError, ValueError):
                pass
        items.append({"industry": industry, "title": title, "source": source,
                      "url": (item.findtext("link") or "").strip(), "published": published})
    return clean(items, industry)[:limit]


def fetch_industry(industry: str, opener=urllib.request.urlopen, limit: int = 10) -> list[dict]:
    url = FEED.format(q=urllib.parse.quote(INDUSTRIES[industry]))
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with opener(req, timeout=30) as resp:
        return parse(resp.read(), industry, limit)


def fetch_all(opener=urllib.request.urlopen, pause: float = 1.5) -> dict:
    items, errors = [], {}
    for ind in INDUSTRIES:
        for attempt in range(3):
            try:
                items.extend(fetch_industry(ind, opener))
                errors.pop(ind, None)
                break
            except Exception as e:  # noqa: BLE001 - one feed failing must not stop the rest
                errors[ind] = f"{type(e).__name__}: {e}"
                if pause:
                    time.sleep(pause * 6 * (attempt + 1))
        if pause:
            time.sleep(pause)
    return {"fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "source": "google_news_rss", "errors": errors, "items": items}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Industry news fetcher (India)")
    p.add_argument("command", choices=["check", "fetch"])
    p.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    args = p.parse_args(argv)
    if args.command == "check":
        for ind in INDUSTRIES:
            print(f"\n{ind}:")
            for it in fetch_industry(ind, limit=3):
                print(f"  - {it['title']} ({it['source']})")
        return 0
    snap = fetch_all()
    args.data_dir.mkdir(parents=True, exist_ok=True)
    path = args.data_dir / f"news_IN_{snap['fetched_at'].replace(':', '').replace('-', '')}.json"
    path.write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Saved {len(snap['items'])} headlines to {path}; failed: {list(snap['errors']) or 'none'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
