import hashlib
import os
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime

from . import bark
from .config import DATA, ZONE

PHOTOS = DATA / "photos"


def now():
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo(ZONE)).replace(tzinfo=None)


def stamp(t):
    return t.isoformat(timespec="microseconds")


def connect():
    db = sqlite3.connect(DATA / "cabinet.sqlite3", timeout=20, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


@contextmanager
def database(write=False):
    db = connect()
    try:
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


SCHEMA = """
CREATE TABLE IF NOT EXISTS config (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS medicine (
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, strength TEXT NOT NULL, unit TEXT NOT NULL,
 note TEXT NOT NULL, photo TEXT NOT NULL DEFAULT '', rule TEXT NOT NULL,
 warning INTEGER NOT NULL, urgent INTEGER, archived INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS plans (
 id INTEGER PRIMARY KEY, medicine INTEGER NOT NULL REFERENCES medicine(id), start TEXT NOT NULL,
 slots TEXT NOT NULL, first TEXT, UNIQUE(medicine,start)
);
CREATE TABLE IF NOT EXISTS pauses (
 id INTEGER PRIMARY KEY, medicine INTEGER NOT NULL REFERENCES medicine(id), start TEXT NOT NULL, stop TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS pauses_med_start ON pauses(medicine,start);
CREATE TABLE IF NOT EXISTS skips (
 plan INTEGER NOT NULL REFERENCES plans(id), day TEXT NOT NULL, clock TEXT NOT NULL, PRIMARY KEY(plan,day,clock)
);
CREATE TABLE IF NOT EXISTS ledger (
 id INTEGER PRIMARY KEY, medicine INTEGER NOT NULL REFERENCES medicine(id), at TEXT NOT NULL,
 kind TEXT NOT NULL, delta INTEGER NOT NULL, balance INTEGER NOT NULL, note TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ledger_med_at ON ledger(medicine,at,id);
CREATE INDEX IF NOT EXISTS ledger_count_at ON ledger(medicine,at,id) WHERE kind IN ('初始库存','实物盘点');
CREATE TABLE IF NOT EXISTS actions (token TEXT PRIMARY KEY, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS notify_state (
 medicine INTEGER NOT NULL REFERENCES medicine(id), channel TEXT NOT NULL, sent INTEGER NOT NULL DEFAULT 0,
 claim TEXT, expires TEXT, failures INTEGER NOT NULL DEFAULT 0, retry TEXT, PRIMARY KEY(medicine,channel)
);
CREATE TABLE IF NOT EXISTS deliveries (
 id INTEGER PRIMARY KEY, medicine INTEGER REFERENCES medicine(id), channel TEXT NOT NULL,
 at TEXT NOT NULL, ok INTEGER NOT NULL, detail TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS login_fail (ip TEXT PRIMARY KEY, count INTEGER NOT NULL, since TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS login_sessions (token_hash TEXT PRIMARY KEY, expires INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS login_sessions_expiry ON login_sessions(expires);
"""


def setting(db, key, default=""):
    row = db.execute("SELECT value FROM config WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def save_setting(db, key, value):
    db.execute("INSERT OR REPLACE INTO config VALUES (?,?)", (key, value))


def init():
    PHOTOS.mkdir(parents=True, exist_ok=True)
    db = connect()
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA)
    finally:
        db.close()
    with database(True) as db:
        if setting(db, "timezone", ZONE) != ZONE:
            raise RuntimeError("现有库存使用其他时区，请恢复原 APP_TIMEZONE。")
        save_setting(db, "timezone", ZONE)
        if not setting(db, "session_key"):
            save_setting(db, "session_key", secrets.token_hex(32))
        if setting(db, "bark_key") and setting(db, "bark_key_origin", None) is None:
            try:
                destination = bark.origin(setting(db, "bark_base_url") or bark.default_url())
            except ValueError:
                destination = ""
            save_setting(db, "bark_key_origin", destination)


def session_key():
    with database() as db:
        seed = setting(db, "session_key")
    return hashlib.sha256((seed + os.environ["APP_PASSWORD"]).encode()).hexdigest()
