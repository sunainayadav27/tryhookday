"""Connect a brand's Instagram professional account to Hookday (server side).

This is the code hookday.in will run once it has a server and an approved Meta
app. It is not used by the demo page, which cannot reach other websites; there,
brands upload an export file instead (see "importInsta" in app/index.html).

It uses the Instagram API with Instagram Login (graph.instagram.com), which
works for Business and Creator accounts without a Facebook Page:

1. Login:   authorize_url() -> the brand approves -> exchange_code() gives a
            short-lived token -> long_lived_token() gives a 60-day token, kept
            fresh with refresh_token().
2. Learn:   recent_media() lists posts with captions, then media_insights()
            adds reach, views, saves, shares and interactions. posts_for_app()
            returns rows in the same shape the app's CSV import produces, so
            the app's "what works" analysis and result matching apply as-is.
3. Publish: publish_image(), publish_carousel() and publish_reel() create a
            media container from a public HTTPS URL, wait until Instagram has
            processed it, then publish it. Scheduling is done by Hookday's own
            job runner calling these at the planned time; the API itself
            publishes immediately.

Tokens are secrets: store them encrypted on the server, never in the page,
the repository or logs. The app ID and secret come from the environment
(INSTAGRAM_APP_ID, INSTAGRAM_APP_SECRET). See docs/instagram.md for setup.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

GRAPH = "https://graph.instagram.com"
VERSION = "v23.0"  # check the Instagram Platform changelog when upgrading
AUTH = "https://www.instagram.com/oauth/authorize"
TOKEN = "https://api.instagram.com/oauth/access_token"
# read the profile and posts, read insights, publish; comments come later
SCOPES = ("instagram_business_basic", "instagram_business_manage_insights", "instagram_business_content_publish")
MEDIA_FIELDS = "id,caption,media_type,media_product_type,timestamp,permalink,like_count,comments_count"
# metrics that exist for feed posts and Reels; Instagram leaves out any it has no data for
METRICS = ("reach", "views", "saved", "shares", "total_interactions", "likes", "comments")


class InstagramError(RuntimeError):
    def __init__(self, message: str, code: int | None = None, retry: bool = False):
        super().__init__(message)
        self.code, self.retry = code, retry


def _call(method: str, url: str, params: dict | None = None, opener=urllib.request.urlopen) -> dict:
    data = None
    if method == "GET" and params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    elif params:
        data = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(url, data=data, method=method, headers={"User-Agent": "Hookday/1.0"})
    try:
        with opener(req, timeout=30) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read().decode()).get("error", {})
        except Exception:
            err = {}
        code = err.get("code")
        # 4, 17, 32, 613: rate limits; 2: temporary; 190: token expired or revoked
        raise InstagramError(err.get("message") or f"HTTP {e.code}", code, retry=code in (2, 4, 17, 32, 613)) from None


class Instagram:
    def __init__(self, token: str = "", app_id: str | None = None, app_secret: str | None = None, opener=urllib.request.urlopen):
        self.token = token
        self.app_id = app_id or os.environ.get("INSTAGRAM_APP_ID", "")
        self.app_secret = app_secret or os.environ.get("INSTAGRAM_APP_SECRET", "")
        self.opener = opener

    def _get(self, path: str, **params) -> dict:
        return _call("GET", f"{GRAPH}/{VERSION}/{path}", {**params, "access_token": self.token}, self.opener)

    def _post(self, path: str, **params) -> dict:
        return _call("POST", f"{GRAPH}/{VERSION}/{path}", {**params, "access_token": self.token}, self.opener)

    # ---- login ----
    def authorize_url(self, redirect_uri: str, state: str) -> str:
        """Where to send the brand to approve Hookday. `state` must be random and checked on return."""
        q = {"client_id": self.app_id, "redirect_uri": redirect_uri, "response_type": "code", "scope": ",".join(SCOPES), "state": state}
        return AUTH + "?" + urllib.parse.urlencode(q)

    def exchange_code(self, code: str, redirect_uri: str) -> dict:
        """The code from the redirect -> {access_token, user_id} (valid about an hour)."""
        r = _call("POST", TOKEN, {"client_id": self.app_id, "client_secret": self.app_secret, "grant_type": "authorization_code", "redirect_uri": redirect_uri, "code": code.split("#")[0]}, self.opener)
        if isinstance(r.get("data"), list) and r["data"]:
            r = r["data"][0]
        self.token = r.get("access_token", "")
        return r

    def long_lived_token(self) -> dict:
        """Swap the short-lived token for one that lasts 60 days -> {access_token, expires_in}."""
        r = _call("GET", f"{GRAPH}/access_token", {"grant_type": "ig_exchange_token", "client_secret": self.app_secret, "access_token": self.token}, self.opener)
        self.token = r.get("access_token", self.token)
        return r

    def refresh_token(self) -> dict:
        """Extend a long-lived token by another 60 days; call it every few weeks while the brand is active."""
        r = _call("GET", f"{GRAPH}/refresh_access_token", {"grant_type": "ig_refresh_token", "access_token": self.token}, self.opener)
        self.token = r.get("access_token", self.token)
        return r

    # ---- learn ----
    def profile(self) -> dict:
        return self._get("me", fields="user_id,username,name,account_type,followers_count,media_count")

    def recent_media(self, limit: int = 100) -> list[dict]:
        out, params, path = [], {"fields": MEDIA_FIELDS, "limit": min(limit, 50)}, "me/media"
        while len(out) < limit:
            page = self._get(path, **params)
            out += page.get("data", [])
            after = page.get("paging", {}).get("cursors", {}).get("after")
            if not after or not page.get("paging", {}).get("next"):
                break
            params["after"] = after
        return out[:limit]

    def media_insights(self, media_id: str) -> dict:
        """Metrics for one post as {name: value}; missing metrics are left out, never set to 0."""
        try:
            r = self._get(f"{media_id}/insights", metric=",".join(METRICS))
        except InstagramError as e:
            if e.retry:
                raise
            # older posts or unsupported metrics: ask for the core few one by one
            r = {"data": []}
            for m in ("reach", "saved", "shares"):
                try:
                    r["data"] += self._get(f"{media_id}/insights", metric=m).get("data", [])
                except InstagramError as e2:
                    if e2.retry:
                        raise
        return {d["name"]: (d.get("values") or [{}])[0].get("value", d.get("total_value", {}).get("value")) for d in r.get("data", []) if "name" in d}

    def posts_for_app(self, limit: int = 100) -> list[dict]:
        """Recent posts with results, in the shape the app's CSV import produces."""
        rows = []
        for m in self.recent_media(limit):
            ins = self.media_insights(m["id"])
            kind = m.get("media_product_type") == "REELS" and "reel" or {"CAROUSEL_ALBUM": "carousel", "VIDEO": "reel"}.get(m.get("media_type", ""), "static")
            if m.get("media_product_type") == "STORY":
                kind = "story"
            rows.append({"caption": m.get("caption", ""), "at": m.get("timestamp", ""), "type": kind, "reach": ins.get("reach") or 0, "views": ins.get("views") or 0,
                         "likes": ins.get("likes", m.get("like_count")) or 0, "comments": ins.get("comments", m.get("comments_count")) or 0,
                         "shares": ins.get("shares") or 0, "saves": ins.get("saved") or 0, "follows": 0, "url": m.get("permalink", "")})
        return rows

    # ---- publish ----
    def publishing_limit(self) -> dict:
        """How many API posts were published in the last 24 hours (Instagram allows a limited number)."""
        return self._get("me/content_publishing_limit", fields="quota_usage,config")

    def _wait(self, container: str, tries: int = 30, pause: float = 5.0, sleep=time.sleep) -> None:
        for _ in range(tries):
            s = self._get(container, fields="status_code,status").get("status_code")
            if s == "FINISHED":
                return
            if s in ("ERROR", "EXPIRED"):
                raise InstagramError(f"Instagram could not process the media ({s})")
            sleep(pause)
        raise InstagramError("Instagram is still processing the media; try publishing again later", retry=True)

    def _publish(self, container: str, sleep=time.sleep) -> str:
        self._wait(container, sleep=sleep)
        return self._post("me/media_publish", creation_id=container)["id"]

    def publish_image(self, image_url: str, caption: str, alt_text: str = "", sleep=time.sleep) -> str:
        """A single image post. image_url must be a public HTTPS JPEG. Returns the new post's ID."""
        p = {"image_url": image_url, "caption": caption}
        if alt_text:
            p["alt_text"] = alt_text
        return self._publish(self._post("me/media", **p)["id"], sleep)

    def publish_carousel(self, image_urls: list[str], caption: str, sleep=time.sleep) -> str:
        """2 to 10 images, in order."""
        if not 2 <= len(image_urls) <= 10:
            raise ValueError("a carousel needs 2 to 10 images")
        kids = [self._post("me/media", image_url=u, is_carousel_item="true")["id"] for u in image_urls]
        for k in kids:
            self._wait(k, sleep=sleep)
        return self._publish(self._post("me/media", media_type="CAROUSEL", children=",".join(kids), caption=caption)["id"], sleep)

    def publish_reel(self, video_url: str, caption: str, cover_url: str = "", share_to_feed: bool = True, sleep=time.sleep) -> str:
        p = {"media_type": "REELS", "video_url": video_url, "caption": caption, "share_to_feed": "true" if share_to_feed else "false"}
        if cover_url:
            p["cover_url"] = cover_url
        return self._publish(self._post("me/media", **p)["id"], sleep)


def caption_for(content: dict) -> str:
    """The caption Hookday publishes: the post's caption, then its hashtags on their own line."""
    cap = (content.get("caption") or content.get("post") or "").strip()
    tags = " ".join(t for t in content.get("hashtags", []) if t.startswith("#"))
    return (cap + ("\n\n" + tags if tags else ""))[:2200]  # Instagram's caption limit
