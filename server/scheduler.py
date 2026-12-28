"""Daily jobs inside the server process.

On Render a cron job can't reach the web service's disk, so the server runs
its own daily sync and token refresh. A file lock beside the database makes
sure only one process on the host runs them, and the last run is stored in
the database, so a restart doesn't run them twice in a day.
"""

from __future__ import annotations

import fcntl
import threading
import time

from server import jobs

CHECK_EVERY = 3600  # look once an hour
DAILY = 23 * 3600


def run_due(app) -> dict | None:
    """Run the daily jobs if they haven't run in the last 23 hours; returns what ran."""
    st = app.store
    st._x("create table if not exists job_runs (name text primary key, at real not null)")
    row = st._one("select at from job_runs where name = 'daily'")
    if row and time.time() - row["at"] < DAILY:
        return None
    st._x("insert into job_runs values ('daily', ?) on conflict(name) do update set at = excluded.at", (time.time(),))
    return {"refresh": jobs.refresh_all(app), "sync": jobs.sync_all(app)}


def start(app, lock_path: str):
    lock = open(lock_path, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        return None  # another process on this host already runs the jobs

    def loop():
        while True:
            try:
                ran = run_due(app)
                if ran:
                    print("daily jobs:", ran, flush=True)
            except Exception as e:  # keep the loop alive; the next hour tries again
                print("daily jobs failed:", type(e).__name__, flush=True)
            time.sleep(CHECK_EVERY)

    t = threading.Thread(target=loop, name="hookday-daily", daemon=True)
    t._lock = lock  # keep the lock open for the life of the process
    t.start()
    return t
