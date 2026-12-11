import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import db, notify, sessions


class SecurityTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        data = Path(scratch.name)
        for name, value in (("DATA", data), ("PHOTOS", data / "photos")):
            p = patch.object(db, name, value)
            p.start()
            self.addCleanup(p.stop)
        db.init()

    def test_revocation_is_per_session_and_expired_sessions_are_purged(self):
        self.assertFalse(sessions.active(None))
        with patch.object(sessions.time, "time", return_value=100):
            with db.database(True) as conn:
                first, second = sessions.issue(conn), sessions.issue(conn)
                stored = [row[0] for row in conn.execute("SELECT token_hash FROM login_sessions")]
                self.assertNotIn(first, stored)
            self.assertTrue(sessions.active(first))
            with db.database(True) as conn:
                sessions.revoke(conn, first)
            self.assertFalse(sessions.active(first))
            self.assertTrue(sessions.active(second))
        with patch.object(sessions.time, "time", return_value=100 + sessions.MAX_AGE):
            self.assertFalse(sessions.active(second))
            with db.database(True) as conn:
                sessions.issue(conn)
                self.assertEqual(conn.execute("SELECT count(*) FROM login_sessions").fetchone()[0], 1)

    def test_upgrade_binds_existing_key_only_once(self):
        with db.database(True) as conn:
            db.save_setting(conn, "bark_key", "old-device")
        with patch.dict(os.environ, {"BARK_BASE_URL":"https://existing.example/bark"}):
            db.init()
            with db.database() as conn:
                self.assertEqual(notify.settings(conn)["bark_key"], "old-device")
        with patch.dict(os.environ, {"BARK_BASE_URL":"https://new.example"}):
            db.init()
            with db.database() as conn:
                self.assertEqual(notify.settings(conn)["bark_key"], "")
