from datetime import datetime
import unittest

from botd.cron import Cron, describe
from tests.helpers import TZ


class CronTest(unittest.TestCase):
    def test_hourly_at_17(self):
        c = Cron.parse("17 * * * *")
        self.assertEqual(c.next_after(datetime(2026, 12, 12, 10, 17, tzinfo=TZ)),
                         datetime(2026, 12, 12, 11, 17, tzinfo=TZ))
        self.assertEqual(c.next_after(datetime(2026, 12, 12, 10, 16, 59, tzinfo=TZ)),
                         datetime(2026, 12, 12, 10, 17, tzinfo=TZ))

    def test_daily_and_month_rollover(self):
        c = Cron.parse("0 9 * * *")
        self.assertEqual(c.next_after(datetime(2026, 12, 31, 9, 0, tzinfo=TZ)),
                         datetime(2027, 1, 1, 9, 0, tzinfo=TZ))

    def test_weekly_sunday(self):
        c = Cron.parse("0 21 * * 0")
        nxt = c.next_after(datetime(2026, 12, 12, 10, 0, tzinfo=TZ))  # Saturday
        self.assertEqual(nxt, datetime(2026, 12, 13, 21, 0, tzinfo=TZ))
        self.assertEqual(Cron.parse("0 21 * * 7").weekdays, c.weekdays)

    def test_steps_ranges_lists(self):
        c = Cron.parse("*/15 8-18 * * 1-5")
        self.assertEqual(c.minutes, {0, 15, 30, 45})
        self.assertTrue(c.matches(datetime(2026, 12, 14, 8, 30, tzinfo=TZ)))     # Monday
        self.assertFalse(c.matches(datetime(2026, 12, 13, 8, 30, tzinfo=TZ)))    # Sunday
        self.assertEqual(Cron.parse("5,35 * * * *").minutes, {5, 35})

    def test_dom_or_dow(self):
        c = Cron.parse("0 9 1 * 1")   # 1st of month OR Monday
        self.assertTrue(c.matches(datetime(2026, 12, 1, 9, 0, tzinfo=TZ)))      # Tuesday the 1st
        self.assertTrue(c.matches(datetime(2026, 12, 14, 9, 0, tzinfo=TZ)))     # Monday

    def test_prev(self):
        c = Cron.parse("0 9 * * *")
        self.assertEqual(c.prev_at_or_before(datetime(2026, 12, 12, 8, 59, tzinfo=TZ)),
                         datetime(2026, 12, 11, 9, 0, tzinfo=TZ))

    def test_invalid(self):
        for bad in ("", "* * * *", "60 * * * *", "a * * * *", "*/0 * * * *", "5-1 * * * *"):
            with self.assertRaises(ValueError, msg=bad):
                Cron.parse(bad)

    def test_describe(self):
        self.assertEqual(describe("17 * * * *"), "每小时第 17 分")
        self.assertEqual(describe("0 9 * * *"), "每天 09:00")
        self.assertEqual(describe("0 21 * * 0"), "每周日 21:00")


if __name__ == "__main__":
    unittest.main()
