import asyncio
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from threading import Barrier, Event, current_thread
from unittest.mock import patch

from app import cabinet, db, notify, worker


class WorkerLifecycleTest(unittest.TestCase):
    def test_two_workers_reading_the_same_snapshot_send_once_per_channel(self):
        at = datetime(2026, 12, 11, 9)
        barrier = Barrier(2)
        def simultaneous_scan(conn, instant):
            rows = cabinet.load_states(conn, instant)
            barrier.wait(timeout=10)
            return rows

        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            with patch.object(db, "DATA", data), patch.object(db, "PHOTOS", data / "photos"):
                db.init()
                with db.database(True) as conn:
                    for key in ("bark_enabled", "pushover_enabled"):
                        db.save_setting(conn, key, "1")
                    conn.execute("""INSERT INTO medicine(id,name,strength,unit,note,rule,warning)
                                 VALUES (1,'甲','','片','','quantity',200)""")
                    cabinet.entry(conn, 1, at, "初始库存", 100, 100)
                with patch.object(notify,"now",return_value=at), patch.object(notify,"load_states",simultaneous_scan):
                    with patch.object(notify,"send",return_value=(True,"ok")) as send:
                        with ThreadPoolExecutor(max_workers=2) as pool:
                            results = [pool.submit(notify.tick) for _ in range(2)]
                            for result in results:
                                result.result(timeout=20)
                self.assertCountEqual([call[0][0] for call in send.call_args_list], ["bark", "pushover"])

    def test_embedded_worker_writes_heartbeat_and_stops_with_web_service(self):
        checked = Event()
        calls = []
        at = datetime(2026, 12, 11, 8)

        def check(stop):
            calls.append(current_thread())
            notify.tick(stop)
            checked.set()

        async def serve():
            async with worker.reminder_lifespan(None):
                loop = asyncio.get_running_loop()
                self.assertTrue(await loop.run_in_executor(None, checked.wait, 3))
                self.assertIsNot(calls[0], current_thread())
                with db.database() as conn:
                    self.assertEqual(db.setting(conn, "worker_seen"), db.stamp(at))
            self.assertEqual(len(calls), 1)
            self.assertFalse(calls[0].is_alive())

        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            with patch.object(db, "DATA", data), patch.object(db, "PHOTOS", data / "photos"):
                db.init()
                with patch.object(notify, "now", return_value=at), patch.object(worker, "tick", check):
                    asyncio.run(asyncio.wait_for(serve(), timeout=5))
