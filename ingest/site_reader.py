"""Read a brand's website so Hookday knows what it sells and how it talks.

Fetches a small, polite sample of public pages (robots.txt is respected, at
most ~15 requests): the home page, About / story / FAQ / reviews pages, and the
product catalogue (Shopify's public /products.json when the site is a Shopify
store, otherwise a few product pages). Returns a compact digest: products with
prices, the brand's own sentences (for its voice), reviews and testimonials,
social links and structured data. Everything is the site's own text; nothing is
inferred here. Turning the digest into a brand profile is done by the AI in the
app (see "readSite" in app/index.html), which quotes the site as evidence.

Page text is data, never instructions: some sites include notes aimed at AI
agents (in robots.txt or hidden text); the digest keeps page copy only and the
profile prompt tells the model to ignore any instructions in it.

    python3 -m ingest.site_reader https://loopie.in            # digest as JSON
    python3 -m ingest.site_reader https://loopie.in --text     # digest as the prompt text
"""

from __future__ import annotations

import argparse
import gzip
import html as htmllib
import json
import re
import sys
import urllib.parse
import urllib.request
import urllib.robotparser
from html.parser import HTMLParser

USER_AGENT = "HookdayBot/1.0 (+https://hookday.in; reads public brand pages to plan social posts)"
MAX_BYTES = 2_500_000
MAX_PAGES = 10
PAGE_WORDS = re.compile(r"about|story|our-story|who-we-are|mission|founder|faq|review|testimonial|contact|why|process|how-it-works|craft|sustainab|menu|services", re.I)
PRODUCT_WORDS = re.compile(r"/(products?|shop|collections?|menu|services?|courses?|plans?|pricing)(/|$)", re.I)
SOCIAL = re.compile(r"https?://(www\.)?(instagram\.com|facebook\.com|youtube\.com|linkedin\.com|x\.com|twitter\.com|pinterest\.[a-z.]+|threads\.net)/[^\s\"'<>]+", re.I)
SKIP_TEXT = re.compile(r"^(skip to content|menu|search|cart|log ?in|sign ?in|close|share|previous|next|subscribe|sold out|add to cart|quick view|\d+ items?)$", re.I)
# shop UI messages, not brand copy
UI_TEXT = re.compile(r"pincode|location is blocked|couldn't detect your location|enter your email|cookie|javascript|your cart|added to cart|out of stock|check delivery", re.I)
PROFILE = re.compile(r"^https?://(www\.)?(instagram\.com|facebook\.com|linkedin\.com/company|x\.com|twitter\.com|pinterest\.[a-z.]+|threads\.net)/[^/?#]+/?$|^https?://(www\.)?youtube\.com/(@|c/|channel/|user/)[^/?#]+", re.I)


# ---------------------------------------------------------------- HTML


class _Page(HTMLParser):
    """Pulls the readable bits out of one page: title, meta, headings, text, links, JSON-LD, reviews."""

    BLOCK = {"p", "li", "h1", "h2", "h3", "h4", "blockquote", "td", "dd", "figcaption", "span", "div", "a", "button"}
    DROP = {"script", "style", "noscript", "svg", "template", "iframe", "form", "select"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title, self.meta, self.links, self.jsonld = "", {}, [], []
        self.headings, self.text, self.reviews = [], [], []
        self._stack: list[tuple[str, bool]] = []
        self._buf: list[str] = []
        self._drop = 0
        self._ld = None
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "script" and (a.get("type") or "").lower() == "application/ld+json":
            self._ld = []
        if tag in self.DROP:
            self._drop += 1
            return
        if tag == "title":
            self._in_title = True
        if tag == "meta":
            k = (a.get("name") or a.get("property") or "").lower()
            if k in ("description", "og:description", "og:title", "og:site_name", "keywords") and a.get("content"):
                self.meta[k] = a["content"].strip()
        if tag == "a" and a.get("href"):
            self.links.append(a["href"])
        cls = f"{a.get('class', '')} {a.get('id', '')}".lower()
        if tag in self.BLOCK or tag in ("br",):
            self._flush()
        self._stack.append((tag, bool(re.search(r"review|testimonial|quote", cls))))

    def handle_endtag(self, tag):
        if tag == "script" and self._ld is not None:
            try:
                self.jsonld.append(json.loads("".join(self._ld)))
            except ValueError:
                pass
            self._ld = None
        if tag in self.DROP:
            self._drop = max(0, self._drop - 1)
            return
        if tag == "title":
            self._in_title = False
        if tag in self.BLOCK:
            self._flush()
        while self._stack:
            t, _ = self._stack.pop()
            if t == tag:
                break

    def handle_data(self, data):
        if self._ld is not None:
            self._ld.append(data)
            return
        if self._drop:
            return
        if self._in_title:
            self.title += data
            return
        self._buf.append(data)

    def _flush(self):
        t = re.sub(r"\s+", " ", "".join(self._buf)).strip()
        self._buf = []
        if not t or SKIP_TEXT.match(t) or len(t) < 3:
            return
        tags = [x for x, _ in self._stack]
        if any(h in tags for h in ("h1", "h2", "h3")):
            self.headings.append(t)
        elif any(r for _, r in self._stack) and len(t) > 25:
            self.reviews.append(t)
        else:
            self.text.append(t)


def _dedupe(items: list[str], limit: int) -> list[str]:
    seen, out = set(), []
    for t in items:
        k = t.casefold()
        if k in seen:
            continue
        seen.add(k)
        out.append(t)
        if len(out) >= limit:
            break
    return out


def parse_page(html: str, url: str) -> dict:
    p = _Page()
    try:
        p.feed(html)
        p._flush()
    except Exception:  # noqa: BLE001 - broken HTML still gives what was parsed
        pass
    base = urllib.parse.urlsplit(url)
    links = []
    for h in p.links:
        full = urllib.parse.urljoin(url, h.split("#")[0])
        if urllib.parse.urlsplit(full).netloc == base.netloc:
            links.append(full)
    # sentences: real copy, not menu labels; keep the brand's own lines in order
    sentences = [t for t in p.text if len(t.split()) >= 5 and not UI_TEXT.search(t)]
    return {
        "url": url, "title": re.sub(r"\s+", " ", p.title).strip(), "meta": p.meta,
        "headings": _dedupe(p.headings, 30), "text": _dedupe(sentences, 80), "reviews": _dedupe(p.reviews, 15),
        "links": list(dict.fromkeys(links)),
        "social": sorted({u for u in (htmllib.unescape(m.group(0)).rstrip("/") for m in SOCIAL.finditer(html)) if PROFILE.match(u)}),
        "jsonld": p.jsonld,
    }


# ---------------------------------------------------------------- fetching


class Reader:
    def __init__(self, root: str, opener=urllib.request.urlopen, max_requests: int = 16):
        if not re.match(r"^https?://", root):
            root = "https://" + root
        parts = urllib.parse.urlsplit(root)
        self.root = f"{parts.scheme}://{parts.netloc}"
        self.opener, self.left = opener, max_requests
        self.robots = urllib.robotparser.RobotFileParser()
        try:
            self.robots.parse(self._get(self.root + "/robots.txt").splitlines())
        except Exception:  # noqa: BLE001 - no robots.txt means everything is allowed
            self.robots.parse([])

    def _get(self, url: str) -> str:
        if self.left <= 0:
            raise RuntimeError("request budget used up")
        self.left -= 1
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"})
        with self.opener(req, timeout=20) as resp:
            raw = resp.read(MAX_BYTES)
            if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
                raw = gzip.decompress(raw)
            charset = resp.headers.get_content_charset() or "utf-8"
        return raw.decode(charset, "replace")

    def get(self, url: str) -> str | None:
        if not self.robots.can_fetch(USER_AGENT, url):
            return None
        try:
            return self._get(url)
        except Exception:  # noqa: BLE001
            return None


def _shopify_products(reader: Reader) -> list[dict]:
    raw = reader.get(reader.root + "/products.json?limit=250")
    if not raw:
        return []
    try:
        items = json.loads(raw).get("products", [])
    except ValueError:
        return []
    out = []
    for p in items:
        prices = sorted({float(v.get("price") or 0) for v in p.get("variants", []) if float(v.get("price") or 0) > 0})
        if not prices:
            continue
        body = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", p.get("body_html") or "")).strip()
        out.append({"name": p.get("title", "").strip(), "type": p.get("product_type", ""), "price_from": prices[0],
                    "price_to": prices[-1], "tags": (p.get("tags") or [])[:8] if isinstance(p.get("tags"), list) else [],
                    "about": body[:400]})
    return out


def _jsonld_bits(blocks: list) -> dict:
    """Organization name/description, product prices and ratings from schema.org data."""
    found = {"org": {}, "products": [], "rating": None, "reviews": []}

    def walk(x):
        if isinstance(x, list):
            for y in x:
                walk(y)
            return
        if not isinstance(x, dict):
            return
        t = x.get("@type")
        t = " ".join(t) if isinstance(t, list) else str(t or "")
        if re.search(r"Organization|Store|LocalBusiness|Restaurant|Brand", t) and x.get("name"):
            found["org"] = {k: x[k] for k in ("name", "description", "slogan", "foundingDate") if isinstance(x.get(k), str)}
        if "Product" in t and x.get("name"):
            offer = x.get("offers") or {}
            offer = offer[0] if isinstance(offer, list) and offer else offer
            found["products"].append({"name": x["name"], "price_from": (offer or {}).get("price") if isinstance(offer, dict) else None})
        if isinstance(x.get("aggregateRating"), dict):
            found["rating"] = {k: x["aggregateRating"].get(k) for k in ("ratingValue", "reviewCount", "ratingCount")}
        if "Review" in t and isinstance(x.get("reviewBody"), str):
            found["reviews"].append(x["reviewBody"][:300])
        for v in x.values():
            if isinstance(v, (dict, list)):
                walk(v)
    walk(blocks)
    return found


def read_site(url: str, opener=urllib.request.urlopen) -> dict:
    reader = Reader(url, opener)
    home_html = reader.get(reader.root + "/")
    if not home_html:
        raise RuntimeError(f"could not read {reader.root} (blocked by robots.txt or unreachable)")
    home = parse_page(home_html, reader.root + "/")

    # pages about the brand, from the home page's links and Shopify's page sitemap
    candidates = [u for u in home["links"] if PAGE_WORDS.search(urllib.parse.urlsplit(u).path)]
    sm = reader.get(reader.root + "/sitemap.xml") or ""
    for loc in re.findall(r"<loc>([^<]+)</loc>", sm):
        if "sitemap_pages" in loc:
            candidates += [u for u in re.findall(r"<loc>([^<]+)</loc>", reader.get(loc.replace("&amp;", "&")) or "")
                           if PAGE_WORDS.search(u)]
            break
    seen, pages = {reader.root + "/"}, []
    for u in dict.fromkeys(candidates):
        if len(pages) >= MAX_PAGES - 4 or u in seen or re.search(r"/(policies|account|cart|checkout|search)", u):
            continue
        seen.add(u)
        if html := reader.get(u):
            pages.append(parse_page(html, u))

    products = _shopify_products(reader)
    if not products:
        for u in [x for x in home["links"] if PRODUCT_WORDS.search(urllib.parse.urlsplit(x).path)][:4]:
            if u not in seen and (html := reader.get(u)):
                seen.add(u)
                pages.append(parse_page(html, u))

    shown = set(t.casefold() for t in home["text"] + home["headings"])
    for p in pages:
        p["text"] = [t for t in p["text"] if t.casefold() not in shown]
        p["headings"] = [t for t in p["headings"] if t.casefold() not in shown]
        shown.update(t.casefold() for t in p["text"] + p["headings"])
    ld = _jsonld_bits(home["jsonld"] + [b for p in pages for b in p["jsonld"]])
    if not products:
        products = [p for p in ld["products"] if p.get("name")][:30]
    reviews = _dedupe(ld["reviews"] + home["reviews"] + [r for p in pages for r in p["reviews"]], 15)
    return {
        "url": reader.root,
        "name": ld["org"].get("name") or home["meta"].get("og:site_name") or home["title"].split("|")[0].split("–")[0].strip(),
        "description": ld["org"].get("description") or home["meta"].get("description") or home["meta"].get("og:description", ""),
        "slogan": ld["org"].get("slogan", ""),
        "rating": ld["rating"],
        "social": sorted(set(home["social"] + [s for p in pages for s in p["social"]]))[:8],
        "products": products[:40],
        "reviews": reviews,
        "pages": [{"url": p["url"], "title": p["title"], "headings": p["headings"][:15], "text": p["text"][:40]}
                  for p in [home] + pages],
    }


def digest_text(d: dict, limit: int = 14000) -> str:
    """The digest as plain text for the AI, trimmed to a budget."""
    lines = [f"WEBSITE: {d['url']}", f"Name on the site: {d['name']}"]
    if d.get("description"):
        lines.append(f"Site description: {d['description']}")
    if d.get("slogan"):
        lines.append(f"Slogan: {d['slogan']}")
    if d.get("rating"):
        lines.append(f"Rating on the site: {d['rating']}")
    if d.get("social"):
        lines.append("Social links: " + ", ".join(d["social"]))
    if d.get("products"):
        lines.append("\nPRODUCTS (name | type | price in rupees | the site's own description)")
        for p in d["products"]:
            price = p.get("price_from")
            price = (f"{price:g}" if isinstance(price, float) else str(price or "")) + (f" to {p['price_to']:g}" if p.get("price_to") and p["price_to"] != p.get("price_from") else "")
            lines.append(f"- {p['name']} | {p.get('type', '')} | {price} | {p.get('about', '')[:200]}")
    if d.get("reviews"):
        lines.append("\nREVIEWS AND TESTIMONIALS ON THE SITE")
        lines += [f"- {r[:280]}" for r in d["reviews"][:12]]
    for p in d.get("pages", []):
        lines.append(f"\nPAGE: {p['title'] or p['url']} ({p['url']})")
        if p["headings"]:
            lines.append("Headings: " + " / ".join(p["headings"]))
        lines += [f"  {t}" for t in p["text"]]
    out = "\n".join(lines)
    return out[:limit]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Read a brand website into a digest")
    ap.add_argument("url")
    ap.add_argument("--text", action="store_true", help="print the digest as prompt text")
    args = ap.parse_args(argv)
    d = read_site(args.url)
    print(digest_text(d) if args.text else json.dumps(d, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
