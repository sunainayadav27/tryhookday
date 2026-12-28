# hookday.in server

`server/` is the web server for hookday.in. It serves the Hookday app and holds each brand's Instagram connection:

- the **Connect Instagram** button and its login
- a daily sync of posts and results
- disconnecting
- Meta's deletion callbacks

It is plain Python (WSGI) with SQLite. The only packages it needs are `cryptography`, to encrypt tokens, and `gunicorn`, to run it.

## Settings

Set these as environment variables on the host, never in the repository:

| Name | What it is |
|---|---|
| `HOOKDAY_BASE_URL` | `https://hookday.in` (no trailing slash). Must match the redirect URL in the Meta app. |
| `HOOKDAY_SECRET_KEY` | A long random string that signs session cookies. Make one with `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`. |
| `HOOKDAY_TOKEN_KEY` | Encrypts Instagram tokens. Make one with `python3 -m server.jobs key`, or use any long random secret (Render's generated value works). If you lose or change it, every brand has to reconnect. |
| `HOOKDAY_DB` | Path to the SQLite file, on a persistent disk, for example `/var/data/hookday.db`. |
| `INSTAGRAM_APP_ID` | From the Meta app: Instagram, then API setup with Instagram login, then Business login settings. |
| `INSTAGRAM_APP_SECRET` | From the same place. |

Until `INSTAGRAM_APP_ID` is set, the app shows "Connecting Instagram is being set up" and keeps the file upload.

## Run it

Local:

```
pip install -r requirements-server.txt
HOOKDAY_SECRET_KEY=dev-secret HOOKDAY_TOKEN_KEY=$(python3 -m server.jobs key) python3 -m server.app
```

Production:

```
gunicorn --workers 2 --threads 4 --bind 0.0.0.0:$PORT 'server.app:make_app()'
```

hookday.in runs on Render: see `docs/deploy.md` and `render.yaml`. It works on any host that runs Python and has a persistent disk, behind HTTPS (Instagram only redirects to HTTPS addresses).

The server runs the daily jobs itself (`server/scheduler.py`): it syncs every connected brand and refreshes tokens once a day. Set `HOOKDAY_JOBS=0` to turn that off and run them from cron instead:

```
python3 -m server.jobs sync      # fresh posts and results for every connected brand
python3 -m server.jobs refresh   # extend tokens that expire within 15 days
```

## URLs for the Meta app settings

| Setting | URL |
|---|---|
| OAuth redirect | `https://hookday.in/instagram/callback` |
| Deauthorize callback | `https://hookday.in/instagram/deauthorize` |
| Data deletion request | `https://hookday.in/instagram/data-deletion` |
| Privacy policy | `https://hookday.in/privacy` |
| Data deletion instructions | `https://hookday.in/data-deletion` |

## How it keeps brands safe

- **Tokens** are encrypted in the database and never sent to the browser.
- **Sessions** use a signed, HttpOnly, Secure, SameSite=Lax cookie.
- **Login state:** each login carries a random state that works once, for 10 minutes, and only in the browser that started it. A forged or stale return saves nothing.
- **Changes need the same origin:** sync and disconnect only accept same-origin requests (a custom header plus an Origin check).
- **Meta's callbacks** are checked against the app secret before anything is deleted.
- **Deletion:** disconnecting, removing Hookday in Instagram, or a deletion request deletes the token and every synced post.

## What's not built yet

- **Logins.** A Hookday account is the browser's session cookie, so a brand that clears cookies or switches device has to connect again. Proper sign-in (email or Google) comes next.
- **AI on hookday.in.** Outside Claude the app has no AI and falls back to templates. It needs Hookday's own Claude API key, used from the server.
- **Scheduling.** `connect/instagram.py` can already publish. The server still needs a job that publishes approved posts at their time, and storage for the images.
