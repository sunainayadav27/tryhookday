import base64
import hashlib
import hmac
import io
import json
import time
import urllib.parse

from cryptography.fernet import Fernet

from connect.instagram import InstagramError
from server import jobs
from server.app import App, Config, parse_signed_request
from server.store import Store

POSTS = [{"caption": "Folds in one hand", "at": "2026-12-01T13:30:00+0000", "type": "reel", "reach": 1200, "views": 3000, "likes": 50, "comments": 4, "shares": 12, "saves": 30, "follows": 0, "url": "https://www.instagram.com/p/a/"}]


class FakeIG:
    """Stands in for connect.instagram.Instagram; records what the server asked for."""
    calls, fail = [], {}

    def __init__(self, token="", app_id=None, app_secret=None):
        self.token = token

    def authorize_url(self, redirect_uri, state):
        return "https://www.instagram.com/oauth/authorize?" + urllib.parse.urlencode({"redirect_uri": redirect_uri, "state": state})

    def exchange_code(self, code, redirect_uri):
        FakeIG.calls.append(("code", code, redirect_uri))
        if code == "bad":
            raise InstagramError("invalid code", 100)
        self.token = "short"
        return {"access_token": "short", "user_id": 777}

    def long_lived_token(self):
        self.token = "long-token-value"
        return {"access_token": self.token, "expires_in": 5184000}

    def refresh_token(self):
        if FakeIG.fail.get("refresh"):
            raise FakeIG.fail["refresh"]
        self.token = "refreshed"
        return {"access_token": "refreshed", "expires_in": 5184000}

    def profile(self):
        return {"user_id": "777", "username": "loopie.in", "account_type": "BUSINESS"}

    def posts_for_app(self, limit):
        FakeIG.calls.append(("posts", self.token))
        if FakeIG.fail.get("posts"):
            raise FakeIG.fail["posts"]
        return POSTS


def make(tmp_path, **env):
    FakeIG.calls, FakeIG.fail = [], {}
    cfg = Config({"HOOKDAY_SECRET_KEY": "s" * 32, "HOOKDAY_TOKEN_KEY": Fernet.generate_key().decode(), "HOOKDAY_DB": str(tmp_path / "h.db"),
                  "HOOKDAY_BASE_URL": "https://hookday.in", "INSTAGRAM_APP_ID": "123", "INSTAGRAM_APP_SECRET": "appsecret", **env})
    return App(cfg, instagram=FakeIG, background=False)


class Browser:
    """Keeps cookies between requests, like a browser."""
    def __init__(self, app):
        self.app, self.jar = app, {}

    def go(self, method, path, body=b"", headers=None):
        url = urllib.parse.urlparse(path)
        env = {"REQUEST_METHOD": method, "PATH_INFO": url.path, "QUERY_STRING": url.query, "wsgi.input": io.BytesIO(body), "CONTENT_LENGTH": str(len(body)),
               "HTTP_COOKIE": "; ".join(f"{k}={v}" for k, v in self.jar.items())}
        for k, v in (headers or {}).items():
            env["HTTP_" + k.upper().replace("-", "_")] = v
        out = {}
        def start(status, hs):
            out["status"], out["headers"] = status, hs
        body = b"".join(self.app(env, start))
        for k, v in out["headers"]:
            if k == "Set-Cookie":
                name, val = v.split(";")[0].split("=", 1)
                self.jar[name] = val
        h = dict(out["headers"])
        return int(out["status"][:3]), h, body

    def json(self, method, path, **kw):
        code, h, body = self.go(method, path, **kw)
        return code, json.loads(body)


def connect(b):
    code, h, _ = b.go("GET", "/instagram/connect")
    assert code == 302
    state = urllib.parse.parse_qs(urllib.parse.urlparse(h["Location"]).query)["state"][0]
    return b.go("GET", "/instagram/callback?" + urllib.parse.urlencode({"code": "abc#_", "state": state}))


def test_app_page_sets_a_session(tmp_path):
    b = Browser(make(tmp_path))
    code, h, body = b.go("GET", "/")
    assert code == 200 and b"<title>Hookday</title>" in body and "hd" in b.jar
    assert "HttpOnly" in h["Set-Cookie"] and "Secure" in h["Set-Cookie"] and "SameSite=Lax" in h["Set-Cookie"]
    assert h["Referrer-Policy"] == "same-origin"


def test_connect_flow_stores_encrypted_token_and_syncs(tmp_path):
    app = make(tmp_path)
    b = Browser(app)
    code, h, _ = connect(b)
    assert code == 302 and h["Location"] == "/?instagram=connected"
    assert FakeIG.calls[0] == ("code", "abc#_", "https://hookday.in/instagram/callback")
    assert ("posts", "long-token-value") in FakeIG.calls
    raw = app.store.db.execute("select token_enc from ig_links").fetchone()[0]
    assert b"long-token-value" not in raw
    code, st = b.json("GET", "/api/instagram/status")
    assert st["connected"] and st["username"] == "loopie.in" and st["status"] == "ok" and st["last_sync"]
    code, res = b.json("GET", "/api/instagram/results")
    assert res["posts"] == POSTS


def test_state_is_single_use_and_tied_to_the_session(tmp_path):
    app = make(tmp_path)
    a, other = Browser(app), Browser(app)
    _, h, _ = a.go("GET", "/instagram/connect")
    state = urllib.parse.parse_qs(urllib.parse.urlparse(h["Location"]).query)["state"][0]
    other.go("GET", "/")
    # someone else's browser can't finish this login
    assert other.go("GET", f"/instagram/callback?code=abc&state={state}")[1]["Location"] == "/?instagram=expired"
    # and the state is spent
    assert a.go("GET", f"/instagram/callback?code=abc&state={state}")[1]["Location"] == "/?instagram=expired"
    assert not app.store.links()


def test_state_expires(tmp_path, monkeypatch):
    app = make(tmp_path)
    b = Browser(app)
    _, h, _ = b.go("GET", "/instagram/connect")
    state = urllib.parse.parse_qs(urllib.parse.urlparse(h["Location"]).query)["state"][0]
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 3600)
    assert b.go("GET", f"/instagram/callback?code=abc&state={state}")[1]["Location"] == "/?instagram=expired"


def test_cancel_and_failures(tmp_path):
    app = make(tmp_path)
    b = Browser(app)
    _, h, _ = b.go("GET", "/instagram/connect")
    state = urllib.parse.parse_qs(urllib.parse.urlparse(h["Location"]).query)["state"][0]
    assert b.go("GET", f"/instagram/callback?error=access_denied&state={state}")[1]["Location"] == "/?instagram=cancelled"
    _, h, _ = b.go("GET", "/instagram/connect")
    state = urllib.parse.parse_qs(urllib.parse.urlparse(h["Location"]).query)["state"][0]
    assert b.go("GET", f"/instagram/callback?code=bad&state={state}")[1]["Location"] == "/?instagram=failed"


def test_forged_cookie_is_ignored(tmp_path):
    app = make(tmp_path)
    b = Browser(app)
    connect(b)
    aid = b.jar["hd"].rsplit(".", 1)[0]
    evil = Browser(app)
    evil.jar["hd"] = aid + ".0000"
    assert evil.json("GET", "/api/instagram/status")[1]["connected"] is False


def test_post_needs_same_origin_header(tmp_path):
    app = make(tmp_path)
    b = Browser(app)
    connect(b)
    assert b.go("POST", "/api/instagram/disconnect")[0] == 403
    assert b.go("POST", "/api/instagram/disconnect", headers={"X-Hookday": "1", "Origin": "https://evil.example"})[0] == 403
    assert app.store.links()
    code, r = b.json("POST", "/api/instagram/disconnect", headers={"X-Hookday": "1", "Origin": "https://hookday.in"})
    assert code == 200 and not app.store.links() and app.store.posts(b.jar["hd"].rsplit(".", 1)[0]) == ([], None)


def test_expired_token_asks_to_reconnect(tmp_path):
    app = make(tmp_path)
    b = Browser(app)
    FakeIG.fail["posts"] = InstagramError("Session has expired", 190)
    connect(b)
    assert b.json("GET", "/api/instagram/status")[1]["status"] == "expired"


def signed(payload, secret="appsecret"):
    p = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    s = base64.urlsafe_b64encode(hmac.new(secret.encode(), p.encode(), hashlib.sha256).digest()).decode().rstrip("=")
    return s + "." + p


def test_meta_deletion_callback(tmp_path):
    app = make(tmp_path)
    b = Browser(app)
    connect(b)
    body = urllib.parse.urlencode({"signed_request": signed({"algorithm": "HMAC-SHA256", "user_id": "777"})}).encode()
    code, r = b.json("POST", "/instagram/data-deletion", body=body)
    assert code == 200 and r["url"].startswith("https://hookday.in/instagram/deletion?code=") and not app.store.links()
    assert b"has been deleted" in b.go("GET", "/instagram/deletion?code=" + r["confirmation_code"])[2]


def test_meta_callback_rejects_bad_signature(tmp_path):
    app = make(tmp_path)
    b = Browser(app)
    connect(b)
    body = urllib.parse.urlencode({"signed_request": signed({"algorithm": "HMAC-SHA256", "user_id": "777"}, secret="wrong")}).encode()
    assert b.go("POST", "/instagram/deauthorize", body=body)[0] == 400 and app.store.links()
    assert parse_signed_request("garbage", "appsecret") is None


def test_jobs_refresh_and_sync(tmp_path):
    app = make(tmp_path)
    b = Browser(app)
    connect(b)
    aid = b.jar["hd"].rsplit(".", 1)[0]
    assert jobs.sync_all(app) == {"synced": 0, "skipped": 1, "failed": 0}  # just synced
    app.store.db.execute("update ig_links set expires_at = ?, refreshed_at = ?, last_sync = 0", (time.time() + 86400 * 5, time.time() - 86400 * 2))
    assert jobs.refresh_all(app) == {"refreshed": 1, "failed": 0} and app.store.token(aid) == "refreshed"
    assert jobs.sync_all(app)["synced"] == 1


def test_connect_without_app_id_explains(tmp_path):
    app = make(tmp_path, INSTAGRAM_APP_ID="")
    assert Browser(app).go("GET", "/instagram/connect")[0] == 503
    assert Browser(app).json("GET", "/api/instagram/status")[1] == {"connected": False, "available": False}


def test_store_never_keeps_plain_tokens(tmp_path):
    s = Store(str(tmp_path / "x.db"), Fernet.generate_key().decode())
    aid = s.new_account()
    s.save_link(aid, "1", "u", "secret-token", 100)
    assert s.token(aid) == "secret-token"
    assert b"secret-token" not in (tmp_path / "x.db").read_bytes()


def test_any_long_secret_works_as_token_key(tmp_path):
    s = Store(str(tmp_path / "y.db"), "B0jrphAPOY7pg92AN0c9MN4yecczLMdwnx4OkA1KFUk+/w==")
    aid = s.new_account()
    s.save_link(aid, "1", "u", "tok", 100)
    again = Store(str(tmp_path / "y.db"), "B0jrphAPOY7pg92AN0c9MN4yecczLMdwnx4OkA1KFUk+/w==")
    assert again.token(aid) == "tok"


def test_daily_jobs_run_once_a_day(tmp_path):
    from server import scheduler
    app = make(tmp_path)
    b = Browser(app)
    connect(b)
    app.store.db.execute("update ig_links set last_sync = 0")
    first = scheduler.run_due(app)
    assert first["sync"]["synced"] == 1
    assert scheduler.run_due(app) is None  # not again today
    t = scheduler.start(app, str(tmp_path / "lock"))
    assert t is not None and scheduler.start(app, str(tmp_path / "lock")) is None  # one runner per host


def test_health_check(tmp_path):
    assert Browser(make(tmp_path)).go("GET", "/healthz")[0] == 200
