import hashlib
import secrets
import time

from .db import database

MAX_AGE = 30 * 86400


def _digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def issue(db):
    now = int(time.time())
    db.execute("DELETE FROM login_sessions WHERE expires<=?", (now,))
    token = secrets.token_hex(32)
    db.execute("INSERT INTO login_sessions(token_hash,expires) VALUES (?,?)", (_digest(token), now + MAX_AGE))
    return token


def active(token):
    if not isinstance(token, str) or len(token) != 64:
        return False
    with database() as db:
        row = db.execute("SELECT 1 FROM login_sessions WHERE token_hash=? AND expires>?",
                         (_digest(token), int(time.time()))).fetchone()
    return row is not None


def revoke(db, token):
    if token:
        db.execute("DELETE FROM login_sessions WHERE token_hash=?", (_digest(token),))
