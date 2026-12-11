import random
import unittest
from datetime import date, datetime, time, timedelta

from app.stock import DAY, Schedule, pretty, units


class StockTest(unittest.TestCase):
    def setUp(self):
        self.start = datetime(2026,12,11,7)
        self.daily = [(time(8),100), (time(20),100)]
        self.base = {"id":1, "start":self.start, "slots":self.daily}
        self.plan = Schedule([self.base])

    def test_incomplete_evening_dose(self):
        self.assertEqual(self.plan.shortage(1300,self.start), datetime(2026,12,17,20))
        self.assertEqual(self.plan.balance(1300,self.start,datetime(2026,12,17,8)), 0)
        self.assertEqual(self.plan.balance(1300,self.start,datetime(2027,1,1)), 0)

    def test_anchor_at_dose_time_is_already_counted(self):
        anchor = datetime(2026,12,11,8)
        self.assertEqual(self.plan.balance(100,anchor,anchor),100)
        self.assertEqual(self.plan.shortage(100,anchor),datetime(2026,12,12,8))

    def test_fractions_and_invalid_values(self):
        self.assertEqual(units("0.25"),25)
        self.assertEqual(pretty(125),"1.25")
        for v in ["nan","inf","-0.5","1.001","100000000","0"]:
            with self.assertRaises(ValueError):
                units(v,positive=True)

    def test_opening_inventory_is_a_whole_number(self):
        for value in ("0", "12", "99999999"):
            self.assertEqual(units(value, whole=True), int(value) * 100)
        for value in ("0.1", "-1", "12.001", "", "100000000"):
            with self.assertRaisesRegex(ValueError, "整数"):
                units(value, whole=True)
        self.assertEqual(units("0.5", positive=True), 50)

    def test_initial_day_override_then_regular_schedule(self):
        p = Schedule([{**self.base, "first":[(time(22),50)]}])
        self.assertEqual(p.shortage(50,self.start),datetime(2026,12,12,8))
        self.assertEqual(p.balance(125,self.start,datetime(2026,12,11,21)),125)

    def test_skips_and_pause_boundaries(self):
        p = Schedule([self.base],[(datetime(2026,12,12,8),datetime(2026,12,13,8))],
                     [(1,date(2026,12,11),time(8))])
        self.assertEqual(p.shortage(100,self.start),datetime(2026,12,13,8))
        self.assertEqual(p.balance(300,self.start,datetime(2026,12,13,8)),100)
        self.assertEqual(p.covered_days(self.start, p.shortage(100, self.start)), 1)

    def test_future_revision_keeps_past_usage(self):
        change = {"id":2,"start":datetime(2026,12,11,20),"slots":[(time(20),50)]}
        p = Schedule([self.base,change])
        self.assertEqual(p.shortage(150,self.start),datetime(2026,12,12,20))
        self.assertEqual(p.balance(300,self.start,datetime(2026,12,11,20)),150)
        self.assertEqual(p.covered_days(self.start, p.shortage(150, self.start)), 1)
        self.assertEqual(p.covered_days(self.start, p.shortage(100, self.start)), 0)

    def test_no_daily_use_and_large_quantity(self):
        self.assertIsNone(Schedule([]).shortage(100,self.start))
        self.assertIsNone(Schedule([]).covered_days(self.start, None))
        self.assertIsNone(Schedule([{**self.base,"slots":[]}]).shortage(0,self.start))
        self.assertEqual(self.plan.shortage(20000000,self.start).date(), self.start.date()+100000*DAY)
        self.assertEqual(self.plan.covered_days(self.start, self.plan.shortage(20000000, self.start)), 100000)

    def test_projection_matches_step_by_step(self):
        rng = random.Random(12)
        for _ in range(45):
            here = self.start + timedelta(minutes=rng.randrange(1200))
            switch = here + timedelta(hours=rng.randrange(2,100))
            later = {"id":2,"start":switch,"slots":[(time(0),125),(time(15,45),50)]}
            p = Schedule([self.base,later], [(here+DAY,here+DAY*2)], [(1,here.date(),time(20))])
            initial = rng.randrange(1800)
            left, due = initial, None
            dose_dates = set()
            end = here + DAY*16
            for i in range(17):
                d = here.date()+i*DAY
                for c in [time(0),time(8),time(15,45),time(20)]:
                    t = datetime.combine(d,c)
                    if not here < t <= end:
                        continue
                    qty = dict(p.slots(t)).get(c,0)
                    if qty > left and due is None:
                        due = t
                    if qty and due is None:
                        dose_dates.add(d)
                    left = max(0,left-qty)
            self.assertEqual(p.balance(initial,here,end),left)
            self.assertEqual(p.shortage(initial,here),due)
            expected_days = len(dose_dates - {due.date()}) if due else None
            self.assertEqual(p.covered_days(here, due), expected_days)


if __name__ == "__main__":
    unittest.main()
