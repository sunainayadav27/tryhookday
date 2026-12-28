"""hookday.in's web server: serves the app and connects brands' Instagram accounts.

Routes
  GET  /                        the Hookday app (app/index.html) and its data (data.json)
  GET  /instagram/connect       start Instagram login (sets up a Hookday session if there is none)
  GET  /instagram/callback      Instagram sends the brand back here with a code
  GET  /api/instagram/status    is this browser's brand connected, as whom, when last synced
  GET  /api/instagram/results   the synced posts, in the shape the app's import uses
  POST /api/instagram/sync      sync now
  POST /api/instagram/disconnect  delete the token and synced posts
  POST /instagram/deauthorize   Meta calls this when a brand removes Hookday in Instagram
  POST /instagram/data-deletion Meta calls this when a brand asks for its data to be deleted
  GET  /instagram/deletion      status page for a deletion request
  GET  /privacy, /data-deletion the pages Meta's app settings link to

Run locally:  python3 -m server.app   (see docs/server.md for the settings)
In production: gunicorn --workers 1 --threads 8 'server.app:make_app()'  (see render.yaml)
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
import threading
import time
import urllib.parse
from http.cookies import SimpleCookie
from pathlib import Path

from connect.instagram import Instagram, InstagramError
from server.store import Store

ROOT = Path(__file__).resolve().parent.parent
APP_DIR = ROOT / "app"
COOKIE = "hd"
YEAR = 365 * 86400


class Config:
    def __init__(self, env=os.environ):
        self.base_url = env.get("HOOKDAY_BASE_URL", "http://localhost:8080").rstrip("/")
        self.secret = env.get("HOOKDAY_SECRET_KEY", "")
        self.token_key = env.get("HOOKDAY_TOKEN_KEY", "")
        self.db = env.get("HOOKDAY_DB", str(ROOT / "data" / "hookday.db"))
        self.app_id = env.get("INSTAGRAM_APP_ID", "")
        self.app_secret = env.get("INSTAGRAM_APP_SECRET", "")
        missing = [k for k, v in (("HOOKDAY_SECRET_KEY", self.secret), ("HOOKDAY_TOKEN_KEY", self.token_key)) if not v]
        if missing:
            raise SystemExit("Set " + " and ".join(missing) + " (see docs/server.md)")

    @property
    def redirect_uri(self) -> str:
        return self.base_url + "/instagram/callback"

    @property
    def secure(self) -> bool:
        return self.base_url.startswith("https://")


def parse_signed_request(sr: str, secret: str) -> dict | None:
    """Meta's signed_request: base64url(signature).base64url(json), signed with the app secret."""
    try:
        sig, payload = sr.split(".", 1)
        pad = lambda s: s + "=" * (-len(s) % 4)
        want = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest()
        if not secret or not hmac.compare_digest(base64.urlsafe_b64decode(pad(sig)), want):
            return None
        data = json.loads(base64.urlsafe_b64decode(pad(payload)))
        return data if str(data.get("algorithm", "")).upper() == "HMAC-SHA256" else None
    except Exception:
        return None


class App:
    def __init__(self, cfg: Config, store: Store | None = None, instagram=Instagram, background=True):
        self.cfg, self.store, self.ig = cfg, store or Store(cfg.db, cfg.token_key), instagram
        self.background = background  # tests run the first sync inline

    # ---- sessions: a signed, HttpOnly cookie holding the Hookday account id ----
    def _sign(self, aid: str) -> str:
        return aid + "." + hmac.new(self.cfg.secret.encode(), aid.encode(), hashlib.sha256).hexdigest()[:32]

    def account(self, environ) -> str | None:
        c = SimpleCookie(environ.get("HTTP_COOKIE", ""))
        v = c[COOKIE].value if COOKIE in c else ""
        aid = v.rsplit(".", 1)[0]
        return aid if v and hmac.compare_digest(self._sign(aid), v) and self.store.has_account(aid) else None

    def cookie(self, aid: str) -> tuple[str, str]:
        return ("Set-Cookie", f"{COOKIE}={self._sign(aid)}; Path=/; Max-Age={YEAR}; HttpOnly; SameSite=Lax" + ("; Secure" if self.cfg.secure else ""))

    def client(self, token: str = "") -> Instagram:
        return self.ig(token, app_id=self.cfg.app_id, app_secret=self.cfg.app_secret)

    # ---- syncing ----
    def sync(self, aid: str) -> int:
        token = self.store.token(aid)
        if not token:
            return 0
        try:
            posts = self.client(token).posts_for_app(100)
        except InstagramError as e:
            # 190: the brand changed its password or removed Hookday; it has to connect again
            self.store.set_status(aid, "expired" if e.code == 190 else "error", str(e)[:300])
            return 0
        self.store.save_posts(aid, posts)
        return len(posts)

    def _sync_later(self, aid: str):
        if self.background:
            threading.Thread(target=self.sync, args=(aid,), daemon=True).start()
        else:
            self.sync(aid)

    # ---- WSGI ----
    def __call__(self, environ, start_response):
        method, path = environ["REQUEST_METHOD"], environ.get("PATH_INFO", "/")
        q = {k: v[0] for k, v in urllib.parse.parse_qs(environ.get("QUERY_STRING", "")).items()}
        try:
            status, headers, body = self.route(method, path, q, environ)
        except Exception:
            status, headers, body = "500 Internal Server Error", [("Content-Type", "text/plain")], b"Something went wrong."
        headers += [("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "same-origin")]
        start_response(status, headers)
        return [body]

    def route(self, method, path, q, environ):
        if method == "GET" and path in ("/", "/index.html"):
            return self.file(APP_DIR / "index.html", "text/html; charset=utf-8", environ)
        if method == "GET" and path == "/data.json":
            return self.file(APP_DIR / "data.json", "application/json")
        if method == "GET" and path == "/healthz":
            return "200 OK", [("Content-Type", "text/plain")], b"ok"
        if method == "GET" and path == "/privacy":
            return page("Privacy policy", PRIVACY)
        if method == "GET" and path == "/data-deletion":
            return page("Delete your data", DELETION)
        if method == "GET" and path == "/instagram/connect":
            return self.connect(environ)
        if method == "GET" and path == "/instagram/callback":
            return self.callback(q, environ)
        if method == "GET" and path == "/instagram/deletion":
            d = self.store.deletion(q.get("code", ""))
            return page("Deletion request", f"<p>Request <b>{html.escape(q.get('code', ''))}</b>: " + ("your Instagram data has been deleted from Hookday.</p>" if d else "not found.</p>"))
        if method == "POST" and path in ("/instagram/deauthorize", "/instagram/data-deletion"):
            return self.meta_callback(path, environ)
        if path.startswith("/api/instagram/"):
            return self.api(method, path.rsplit("/", 1)[1], environ)
        return "404 Not Found", [("Content-Type", "text/plain")], b"Not found"

    def file(self, p: Path, ctype: str, environ=None):
        headers = [("Content-Type", ctype), ("Cache-Control", "no-cache")]
        if environ is not None and not self.account(environ):
            headers.append(self.cookie(self.store.new_account()))
        return "200 OK", headers, p.read_bytes()

    def connect(self, environ):
        if not self.cfg.app_id:
            return page("Instagram isn't set up yet", "<p>Hookday's Instagram app isn't configured on this server yet.</p>", "503 Service Unavailable")
        aid, headers = self.account(environ), []
        if not aid:
            aid = self.store.new_account()
            headers.append(self.cookie(aid))
        url = self.client().authorize_url(self.cfg.redirect_uri, self.store.new_state(aid))
        return "302 Found", headers + [("Location", url), ("Cache-Control", "no-store")], b""

    def callback(self, q, environ):
        back = lambda result: ("302 Found", [("Location", "/?instagram=" + result), ("Cache-Control", "no-store")], b"")
        aid = self.account(environ)
        owner = self.store.take_state(q.get("state", ""))
        if not aid or not owner or owner != aid:
            return back("expired")  # a stale or forged login; nothing is saved
        if q.get("error") or not q.get("code"):
            return back("cancelled")
        try:
            c = self.client()
            first = c.exchange_code(q["code"], self.cfg.redirect_uri)
            long = c.long_lived_token()
            me = c.profile()
        except InstagramError:
            return back("failed")
        if me.get("account_type") not in (None, "BUSINESS", "MEDIA_CREATOR", "CREATOR"):
            return back("not-professional")
        self.store.save_link(aid, me.get("user_id") or first.get("user_id"), me.get("username", ""), c.token, long.get("expires_in"))
        self._sync_later(aid)
        return back("connected")

    def meta_callback(self, path, environ):
        size = int(environ.get("CONTENT_LENGTH") or 0)
        form = urllib.parse.parse_qs(environ["wsgi.input"].read(min(size, 65536)).decode())
        data = parse_signed_request((form.get("signed_request") or [""])[0], self.cfg.app_secret)
        if not data or not data.get("user_id"):
            return "400 Bad Request", [("Content-Type", "text/plain")], b"bad signed_request"
        self.store.forget_ig_user(data["user_id"])
        if path.endswith("deauthorize"):
            return "200 OK", [("Content-Type", "application/json")], b"{}"
        code = self.store.record_deletion(data["user_id"])
        out = {"url": f"{self.cfg.base_url}/instagram/deletion?code={code}", "confirmation_code": code}
        return "200 OK", [("Content-Type", "application/json")], json.dumps(out).encode()

    def api(self, method, what, environ):
        j = lambda obj, status="200 OK": (status, [("Content-Type", "application/json"), ("Cache-Control", "no-store")], json.dumps(obj, ensure_ascii=False).encode())
        aid = self.account(environ)
        if method == "POST":
            # same-origin only: a plain form on another site can't add this header
            if environ.get("HTTP_X_HOOKDAY") != "1" or (environ.get("HTTP_ORIGIN") and environ["HTTP_ORIGIN"].rstrip("/") != self.cfg.base_url):
                return j({"error": "forbidden"}, "403 Forbidden")
        link = self.store.link(aid) if aid else None
        if what == "status" and method == "GET":
            if not link:
                return j({"connected": False, "available": bool(self.cfg.app_id)})
            return j({"connected": True, "username": link["username"], "status": link["status"], "last_sync": link["last_sync"], "connected_at": link["connected_at"]})
        if not link:
            return j({"error": "not connected"}, "404 Not Found")
        if what == "results" and method == "GET":
            posts, at = self.store.posts(aid)
            return j({"username": link["username"], "synced_at": at, "posts": posts})
        if what == "sync" and method == "POST":
            if link["last_sync"] and time.time() - link["last_sync"] < 600:
                return j({"ok": True, "skipped": "synced in the last 10 minutes"})
            self._sync_later(aid)
            return j({"ok": True})
        if what == "disconnect" and method == "POST":
            self.store.forget(aid)
            return j({"ok": True})
        return j({"error": "not found"}, "404 Not Found")


def page(title: str, body: str, status="200 OK"):
    doc = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)} · Hookday</title><style>body{{font:17px/1.6 system-ui,sans-serif;max-width:720px;margin:40px auto;padding:0 20px;color:#1a1714}}h1{{font-size:34px;line-height:1.1}}a{{color:#ff5a1f}}</style></head>
<body><p><a href="/">hookday</a></p><h1>{html.escape(title)}</h1>{body}</body></html>"""
    return status, [("Content-Type", "text/html; charset=utf-8")], doc.encode()


PRIVACY = """<p>This policy says what Hookday (hookday.in) collects, why, and how to delete it.</p>
<h2>What we collect</h2>
<ul><li><b>Your brand details</b> that you type into Hookday, and the calendars and posts you make.</li>
<li><b>If you connect Instagram:</b> your Instagram username and account ID, your posts' captions, dates, formats and links, and their results (reach, views, likes, comments, shares and saves). We store the access token Instagram gives us, encrypted.</li></ul>
<h2>Why</h2>
<p>To plan and write posts that suit your brand: Hookday learns which of your posts get shared and saved, and shows how the posts it planned did. If you ask it to, Hookday publishes approved posts to your Instagram account. We don't sell your data, use it for advertising, or share it with other brands.</p>
<h2>How long we keep it</h2>
<p>While your Instagram is connected. When you disconnect, or remove Hookday from your Instagram settings, we delete the token and every synced post straight away.</p>
<h2>Delete your data</h2>
<p>See <a href="/data-deletion">how to delete your data</a>.</p>"""

DELETION = """<p>You can delete the Instagram data Hookday holds at any time, in any of these ways:</p>
<ol><li>In Hookday, open <b>Results</b> and click <b>Disconnect Instagram</b>. Your token and synced posts are deleted at once.</li>
<li>In the Instagram app, go to Settings, then Website permissions, then Apps and websites, and remove Hookday. Instagram tells us, and we delete your data.</li>
<li>Ask Instagram to delete your data from Hookday through Meta's data deletion request. You get a confirmation code to check here.</li></ol>"""


def make_app():
    app = App(Config())
    if os.environ.get("HOOKDAY_JOBS", "1") != "0":
        from server import scheduler
        scheduler.start(app, app.cfg.db + ".jobs.lock")
    return app


if __name__ == "__main__":
    from wsgiref.simple_server import make_server
    port = int(os.environ.get("PORT", "8080"))
    print(f"Hookday on http://localhost:{port}")
    make_server("", port, make_app()).serve_forever()
