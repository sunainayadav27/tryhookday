"""Hookday's server storage: accounts, Instagram links and synced posts, in SQLite.

Instagram tokens are encrypted with Fernet (HOOKDAY_TOKEN_KEY) before they are
written; the database never holds a token in plain text.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import sqlite3
import threading
import time

from cryptography.fernet import Fernet, InvalidToken

SCHEMA = """
create table if not exists accounts (id text primary key, created real not null);
create table if not exists oauth_states (state text primary key, account_id text not null, created real not null);
create table if not exists ig_links (
  account_id text primary key, ig_user_id text not null, username text, token_enc blob not null,
  expires_at real, connected_at real not null, refreshed_at real, last_sync real, status text not null default 'ok', last_error text);
create index if not exists ig_links_user on ig_links (ig_user_id);
create table if not exists ig_posts (account_id text primary key, posts text not null, synced_at real not null);
create table if not exists deletions (code text primary key, ig_user_id text not null, at real not null);
"""
STATE_TTL = 600  # a login must come back within 10 minutes


def fernet_for(key: str) -> Fernet:
    """A Fernet key as made by `python3 -m server.jobs key`, or any long random secret
    (such as one Render generates), turned into a Fernet key the same way every time."""
    try:
        return Fernet(key)
    except (ValueError, TypeError):
        return Fernet(base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest()))


class Store:
    def __init__(self, path: str, token_key: str):
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("pragma journal_mode=wal")
        self.db.executescript(SCHEMA)
        self.fernet = fernet_for(token_key)
        self.lock = threading.Lock()

    def _x(self, sql: str, args=()):
        with self.lock:
            return self.db.execute(sql, args)

    def _one(self, sql: str, args=()):
        with self.lock:
            return self.db.execute(sql, args).fetchone()

    # ---- accounts and login state ----
    def new_account(self) -> str:
        aid = secrets.token_urlsafe(16)
        self._x("insert into accounts values (?, ?)", (aid, time.time()))
        return aid

    def has_account(self, aid: str) -> bool:
        return bool(self._one("select 1 from accounts where id = ?", (aid,)))

    def new_state(self, aid: str) -> str:
        st = secrets.token_urlsafe(32)
        self._x("delete from oauth_states where created < ?", (time.time() - STATE_TTL,))
        self._x("insert into oauth_states values (?, ?, ?)", (st, aid, time.time()))
        return st

    def take_state(self, st: str) -> str | None:
        """The account a login state belongs to; each state works once and only within 10 minutes."""
        row = self._one("select account_id, created from oauth_states where state = ?", (st,))
        self._x("delete from oauth_states where state = ?", (st,))
        return row["account_id"] if row and time.time() - row["created"] < STATE_TTL else None

    # ---- Instagram links ----
    def save_link(self, aid: str, ig_user_id: str, username: str, token: str, expires_in: float | None):
        now = time.time()
        self._x("""insert into ig_links (account_id, ig_user_id, username, token_enc, expires_at, connected_at, refreshed_at, status)
                   values (?, ?, ?, ?, ?, ?, ?, 'ok') on conflict(account_id) do update set ig_user_id = excluded.ig_user_id,
                   username = excluded.username, token_enc = excluded.token_enc, expires_at = excluded.expires_at,
                   connected_at = excluded.connected_at, refreshed_at = excluded.refreshed_at, status = 'ok', last_error = null""",
                (aid, str(ig_user_id), username, self.fernet.encrypt(token.encode()), now + expires_in if expires_in else None, now, now))

    def link(self, aid: str) -> dict | None:
        row = self._one("select * from ig_links where account_id = ?", (aid,))
        return dict(row) if row else None

    def token(self, aid: str) -> str | None:
        row = self._one("select token_enc from ig_links where account_id = ?", (aid,))
        try:
            return self.fernet.decrypt(row["token_enc"]).decode() if row else None
        except InvalidToken:
            return None

    def update_token(self, aid: str, token: str, expires_in: float | None):
        now = time.time()
        self._x("update ig_links set token_enc = ?, expires_at = ?, refreshed_at = ? where account_id = ?",
                (self.fernet.encrypt(token.encode()), now + expires_in if expires_in else None, now, aid))

    def set_status(self, aid: str, status: str, error: str | None = None):
        self._x("update ig_links set status = ?, last_error = ? where account_id = ?", (status, error, aid))

    def links(self) -> list[dict]:
        return [dict(r) for r in self._x("select * from ig_links").fetchall()]

    def save_posts(self, aid: str, posts: list[dict]):
        now = time.time()
        self._x("insert into ig_posts values (?, ?, ?) on conflict(account_id) do update set posts = excluded.posts, synced_at = excluded.synced_at",
                (aid, json.dumps(posts, ensure_ascii=False), now))
        self._x("update ig_links set last_sync = ?, status = 'ok', last_error = null where account_id = ?", (now, aid))

    def posts(self, aid: str) -> tuple[list[dict], float | None]:
        row = self._one("select posts, synced_at from ig_posts where account_id = ?", (aid,))
        return (json.loads(row["posts"]), row["synced_at"]) if row else ([], None)

    def forget(self, aid: str):
        """Disconnect: the token and every synced post go."""
        self._x("delete from ig_links where account_id = ?", (aid,))
        self._x("delete from ig_posts where account_id = ?", (aid,))

    def forget_ig_user(self, ig_user_id: str) -> int:
        rows = self._x("select account_id from ig_links where ig_user_id = ?", (str(ig_user_id),)).fetchall()
        for r in rows:
            self.forget(r["account_id"])
        return len(rows)

    def record_deletion(self, ig_user_id: str) -> str:
        code = secrets.token_hex(8)
        self._x("insert into deletions values (?, ?, ?)", (code, str(ig_user_id), time.time()))
        return code

    def deletion(self, code: str) -> dict | None:
        row = self._one("select * from deletions where code = ?", (code,))
        return dict(row) if row else None
