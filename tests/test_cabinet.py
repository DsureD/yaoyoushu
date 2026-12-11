import os
import sqlite3
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta
from threading import Event
from unittest.mock import patch

from app import cabinet, notify
from app.db import SCHEMA, save_setting, stamp


class CabinetTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)
        self.start = datetime(2026,12,11,7)
        self.db.execute("""INSERT INTO medicine(id,name,strength,unit,note,rule,warning,urgent)
                         VALUES (1,'药物甲','5 mg','片','','quantity',300,100)""")
        self.db.execute("INSERT INTO plans(medicine,start,slots) VALUES (1,?,?)",
                        (stamp(self.start),'[["08:00",100],["20:00",100]]'))
        cabinet.entry(self.db,1,self.start,"初始库存",400,400)
        self.db.executemany("INSERT INTO config VALUES (?,?)",
                            [("bark_enabled","1"),("pushover_enabled","1"),("send_at","08:00")])
        @contextmanager
        def connect(write=False):
            with self.db:
                yield self.db
        self.mock_db = patch.object(notify,"database",connect)
        self.mock_db.start()
        self.addCleanup(self.mock_db.stop)

    def test_refill_after_stockout_starts_from_zero(self):
        at = self.start + timedelta(days=4)
        self.assertEqual(cabinet.state(self.db,1,at)["qty"],0)
        cabinet.entry(self.db,1,at,"补药入库",300,300)
        updated = cabinet.state(self.db,1,at)
        self.assertEqual(updated["qty"],300)
        self.assertEqual(updated["due"],datetime(2026,12,16,20))
        cabinet.entry(self.db,1,at,"实物盘点",-50,250)
        self.assertEqual(cabinet.state(self.db,1,at)["qty"],250)

    def test_inventory_reads_multiple_histories_in_four_queries(self):
        for med in range(2, 14):
            self.db.execute("""INSERT INTO medicine(id,name,strength,unit,note,rule,warning,archived)
                            VALUES (?,'乙','','片','','quantity',0,?)""", (med, int(med == 13)))
            self.db.execute("INSERT INTO plans(medicine,start,slots) VALUES (?,?,?)",
                            (med, stamp(self.start), '[["08:00",100]]'))
            cabinet.entry(self.db, med, self.start, "初始库存", 100, 100)
            cabinet.entry(self.db, med, self.start, "补药入库", med*100, (med+1)*100)
        self.db.execute("INSERT INTO skips VALUES (2,'2026-12-11','08:00')")
        self.db.execute("INSERT INTO pauses(medicine,start,stop) VALUES (3,?,?)",
                        (stamp(self.start), stamp(self.start + timedelta(days=2))))
        at = self.start + timedelta(hours=2)
        statements = []
        self.db.set_trace_callback(lambda statement: statements.append(statement))
        try:
            rows = {m["id"]: m for m in cabinet.medicines(self.db, at)}
        finally:
            self.db.set_trace_callback(None)
        self.assertEqual(len(statements), 4)
        self.assertEqual(set(rows), set(range(1,13)))
        self.assertEqual(rows[2]["qty"], 300)
        self.assertEqual(rows[3]["qty"], 400)
        self.assertTrue(rows[3]["paused"])
        self.assertEqual(rows[4]["qty"], 400)
        self.assertEqual(rows[4]["last_count"], "2026-12-11")
        self.assertEqual([m["id"] for m in cabinet.medicines(self.db,at,archived=True)], [13])

    def test_quantity_reminder_date(self):
        m = cabinet.state(self.db,1,self.start)
        dates = cabinet.reminder_dates(m,self.start)
        self.assertEqual(dates[0],(self.start.date(),"补药提醒"))
        self.assertEqual(dates[1],((self.start+timedelta(days=1)).date(),"紧急提醒"))

    def test_skipping_today_counts_one_dose_day_but_two_calendar_days_to_shortage(self):
        self.db.execute("UPDATE medicine SET rule='days',warning=1,urgent=0 WHERE id=1")
        self.db.execute("UPDATE plans SET slots=?, first='[]' WHERE id=1", ('[["08:00",100]]',))
        cabinet.entry(self.db, 1, self.start, "实物盘点", -300, 100)
        # Both the opening-day checkbox and a subsequent skip action leave today empty.
        for opening_day in (True, False):
            with self.subTest(opening_day=opening_day):
                if not opening_day:
                    self.db.execute("UPDATE plans SET first=NULL WHERE id=1")
                    self.db.execute("INSERT INTO skips VALUES (1,'2026-12-11','08:00')")
                m = cabinet.medicines(self.db, self.start)[0]
                self.assertEqual(m["qty"], 100)
                self.assertEqual(m["days"], 1)
                self.assertEqual(m["due"], datetime(2026, 12, 13, 8))
                self.assertEqual(m["level"], 0)
                self.assertEqual(cabinet.reminder_dates(m, self.start)[0],
                                 (datetime(2026, 12, 12).date(), "补药提醒"))
                after_dose = cabinet.state(self.db, 1, datetime(2026, 12, 12, 8))
                self.assertEqual(after_dose["days"], 0)
                self.assertEqual(after_dose["level"], 1)

    def test_calendar_shows_catchup_once_and_hides_delivered_tiers(self):
        at = self.start + timedelta(days=3)
        m = cabinet.state(self.db,1,at)
        self.assertEqual(cabinet.reminder_dates(m,at),[(at.date(),"紧急提醒")])
        self.assertEqual(cabinet.reminder_dates(m,at,sent_level=2),[])
        m.update(rule="days",warning=7,urgent=2)
        self.assertEqual(cabinet.reminder_dates(m,at),[(at.date(),"紧急提醒")])

    def test_independent_channels_claims_and_recovery(self):
        at = self.start + timedelta(hours=1)
        self.assertIsNone(notify.claim_job(1,"bark",self.start))
        first = notify.claim_job(1,"bark",at)
        self.assertEqual(first[2],1)
        self.assertIsNone(notify.claim_job(1,"bark",at))
        self.assertEqual(notify.claim_job(1,"pushover",at)[2],1)
        self.db.execute("UPDATE notify_state SET sent=1,claim=NULL")
        self.assertIsNone(notify.claim_job(1,"bark",at))
        urgent = at + timedelta(days=1)
        self.assertEqual(notify.claim_job(1,"bark",urgent)[2],2)
        self.db.execute("UPDATE notify_state SET sent=2,claim=NULL")
        cabinet.entry(self.db,1,urgent,"补药入库",600,700)
        cabinet.repair_alerts(self.db,1,urgent)
        self.assertEqual(self.db.execute("SELECT max(sent) FROM notify_state").fetchone()[0],0)

    def test_saved_bark_address_used_by_sender_and_worker(self):
        with patch.dict(os.environ, {"BARK_BASE_URL":"https://default.example"}):
            self.assertEqual(notify.settings(self.db)["bark_base_url"], "https://default.example")
            base = notify.clean_bark_url(" https://notify.example:8443/bark/ ")
            notify.save_bark_settings(self.db, {"bark_key":"test-device", "bark_base_url":base})
            job = notify.claim_job(1, "bark", self.start + timedelta(hours=1))
            with patch.object(notify.httpx, "post") as post:
                post.return_value.json.return_value = {"code":200}
                self.assertTrue(notify.send("bark", job[1], "测试", "测试")[0])
                self.assertEqual(post.call_args[0][0], "https://notify.example:8443/bark/push")
            with self.assertRaisesRegex(ValueError, "重新输入"):
                notify.save_bark_settings(self.db, {"bark_base_url":""})
            notify.save_bark_settings(self.db, {"bark_base_url":"", "bark_key":"other-device"})
            self.assertEqual(notify.settings(self.db)["bark_base_url"], "https://default.example")

    def test_bark_origin_checks_scheme_host_and_effective_port(self):
        notify.save_bark_settings(self.db, {"bark_key":"old-key", "bark_base_url":"https://Example.org:443/one"})
        notify.save_bark_settings(self.db, {"bark_base_url":"https://example.org/two"})
        self.assertEqual(notify.settings(self.db)["bark_key"], "old-key")
        for address in ("http://example.org", "https://other.example", "https://example.org:8443"):
            with self.assertRaisesRegex(ValueError, "重新输入"):
                notify.save_bark_settings(self.db, {"bark_base_url":address})
        notify.save_bark_settings(self.db, {"bark_base_url":address, "bark_key":"new-key"})
        self.assertEqual(notify.settings(self.db)["bark_key"], "new-key")

    def test_inherited_bark_origin_change_blocks_sending_until_confirmed(self):
        with patch.dict(os.environ, {"BARK_BASE_URL":"https://first.example"}):
            notify.save_bark_settings(self.db, {"bark_key":"old-key"})
        with patch.dict(os.environ, {"BARK_BASE_URL":"https://second.example"}):
            cfg = notify.settings(self.db)
            with patch.object(notify.httpx, "post") as post:
                self.assertFalse(notify.send("bark", cfg, "test", "test")[0])
                post.assert_not_called()
            with self.assertRaisesRegex(ValueError, "重新输入"):
                notify.save_bark_settings(self.db, {"bark_enabled":"on"})
            notify.save_bark_settings(self.db, {"bark_enabled":"on", "bark_key":"confirmed"})
            self.assertEqual(notify.settings(self.db)["bark_key"], "confirmed")

    def test_scan_rechecks_candidates_after_a_concurrent_stock_count(self):
        claim = notify.claim_job
        at = self.start + timedelta(hours=1)
        def replenish_then_claim(med, channel, instant):
            cabinet.entry(self.db, med, instant, "实物盘点", 900, 1200)
            return claim(med, channel, instant)
        with patch.object(notify, "now", return_value=at), patch.object(notify, "send") as send:
            with patch.object(notify, "claim_job", side_effect=replenish_then_claim):
                notify.tick()
            send.assert_not_called()

    def test_bark_address_validation(self):
        self.assertEqual(notify.clean_bark_url("http://bark:8080/"), "http://bark:8080")
        for url in ("bark", "https://", "file:///example", "https://user@host", "https://host:invalid",
                    "https://host?q=1", "https://host/#key"):
            with self.assertRaisesRegex(ValueError, "Bark"):
                notify.clean_bark_url(url)

    def test_failed_channel_retries_without_repeating_other_channel(self):
        at = self.start + timedelta(hours=1)
        times = [at]
        calls = []
        def fake_send(channel,*args):
            calls.append(channel)
            return (channel=="pushover" or len(calls)>2, "测试结果")
        with patch.object(notify,"now",lambda: times[0]), patch.object(notify,"send",fake_send):
            notify.tick()
            notify.tick()
            self.assertEqual(calls,["bark","pushover"])
            times[0] += timedelta(minutes=3)
            notify.tick()
            self.assertEqual(calls,["bark","pushover","bark"])
            notify.tick()
            self.assertEqual(len(calls),3)

    def test_shutdown_finishes_current_send_and_leaves_next_channel_pending(self):
        stop = Event()
        def send(channel, *args):
            stop.set()
            return True, "服务已接收"

        with patch.object(notify, "now", return_value=self.start + timedelta(hours=1)):
            with patch.object(notify, "send", side_effect=send) as first:
                notify.tick(stop)
            self.assertEqual([call[0][0] for call in first.call_args_list], ["bark"])
            with patch.object(notify, "send", return_value=(True, "服务已接收")) as next_run:
                notify.tick()
            self.assertEqual([call[0][0] for call in next_run.call_args_list], ["pushover"])
