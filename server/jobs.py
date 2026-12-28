"""Scheduled jobs for hookday.in. Run from cron or the host's scheduler:

    python3 -m server.jobs sync      # daily: pull fresh posts and results for every connected brand
    python3 -m server.jobs refresh   # daily: extend Instagram tokens that expire within 15 days
    python3 -m server.jobs key       # print a new HOOKDAY_TOKEN_KEY (once, at setup)
"""

from __future__ import annotations

import sys
import time

from connect.instagram import InstagramError

DAY = 86400


def sync_all(app, older_than: float = 20 * 3600) -> dict:
    done = skipped = failed = 0
    for link in app.store.links():
        if link["status"] == "expired" or (link["last_sync"] and time.time() - link["last_sync"] < older_than):
            skipped += 1
            continue
        app.sync(link["account_id"])
        ok = (app.store.link(link["account_id"]) or {}).get("status") == "ok"
        done, failed = done + ok, failed + (not ok)
        time.sleep(1)  # stay well inside Instagram's rate limits
    return {"synced": done, "skipped": skipped, "failed": failed}


def refresh_all(app, within: float = 15 * DAY) -> dict:
    """Long-lived tokens last 60 days and can be extended once they are a day old."""
    done = failed = 0
    for link in app.store.links():
        if link["status"] == "expired" or not link["expires_at"] or link["expires_at"] - time.time() > within:
            continue
        if time.time() - (link["refreshed_at"] or 0) < DAY:
            continue
        c = app.client(app.store.token(link["account_id"]) or "")
        try:
            r = c.refresh_token()
            app.store.update_token(link["account_id"], c.token, r.get("expires_in"))
            done += 1
        except InstagramError as e:
            app.store.set_status(link["account_id"], "expired" if e.code == 190 else "error", str(e)[:300])
            failed += 1
    return {"refreshed": done, "failed": failed}


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "key":
        from cryptography.fernet import Fernet
        print(Fernet.generate_key().decode())
        sys.exit()
    from server.app import make_app
    app = make_app()
    if cmd == "sync":
        print(sync_all(app))
    elif cmd == "refresh":
        print(refresh_all(app))
    else:
        sys.exit(__doc__)
