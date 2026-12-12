from datetime import datetime, timedelta
import unittest

from botd.scheduler import Scheduler
from tests.helpers import TZ, Clock, make_engine, make_home


class RecordingScheduler(Scheduler):
    def __init__(self, engine):
        super().__init__(engine, workers=1)
        self.fired = []

    def _submit(self, name, trigger, when):
        self.fired.append((name, trigger, when))


class SchedulerTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock(datetime(2026, 12, 12, 10, 0, tzinfo=TZ))
        self.engine, _, _ = make_engine(make_home(), clock=self.clock)
        self.sched = RecordingScheduler(self.engine)

    def tearDown(self):
        self.sched._pool.shutdown()

    def test_fires_once_when_due(self):
        self.sched.plan()
        self.assertEqual(self.sched.next_runs()["hourly-patrol"], datetime(2026, 12, 12, 10, 17, tzinfo=TZ))
        self.clock.when = datetime(2026, 12, 12, 10, 17, 5, tzinfo=TZ)
        self.assertEqual([d[0] for d in self.sched.tick()], ["hourly-patrol"])
        self.assertEqual(self.sched.tick(), [])
        self.assertEqual(self.sched.next_runs()["hourly-patrol"], datetime(2026, 12, 12, 11, 17, tzinfo=TZ))

    def test_sleep_coalesces_missed_runs(self):
        self.sched.plan()
        self.clock.when = datetime(2026, 12, 12, 15, 40, tzinfo=TZ)   # slept 5+ hours
        due = dict(self.sched.tick())
        self.assertEqual(due["hourly-patrol"], datetime(2026, 12, 12, 15, 17, tzinfo=TZ))
        self.assertEqual(len([d for d in self.sched.fired if d[0] == "hourly-patrol"]), 1)

    def test_disabled_job_does_not_fire(self):
        self.engine.registry.jobs["hourly-patrol"].enabled = False
        self.sched.plan()
        self.clock.when += timedelta(hours=1)
        self.assertNotIn("hourly-patrol", dict(self.sched.tick()))

    def test_catch_up_on_startup(self):
        # 09:30 daily job, daemon starts at 10:00 with no record -> one catch-up run
        self.sched.plan(startup=True)
        self.assertIn(("daily-update-check", "catch-up",
                       datetime(2026, 12, 12, 9, 30, tzinfo=TZ)), self.sched.fired)
        # hourly job has catch_up_hours = 0
        self.assertFalse([f for f in self.sched.fired if f[0] == "hourly-patrol"])

    def test_no_catch_up_when_already_ran(self):
        self.engine.store.start_run(job="daily-update-check", bot="ops-demo", kind="check",
                                    trigger="schedule", scheduled_for=datetime(2026, 12, 12, 9, 30, tzinfo=TZ))
        self.sched.plan(startup=True)
        self.assertFalse([f for f in self.sched.fired if f[0] == "daily-update-check"])

    def test_no_catch_up_outside_window(self):
        self.clock.when = datetime(2026, 12, 12, 16, 0, tzinfo=TZ)  # 6.5h after 09:30
        self.sched.plan(startup=True)
        self.assertFalse([f for f in self.sched.fired if f[0] == "daily-update-check"])


def tearDownModule():
    from tests.helpers import close_stores
    close_stores()


if __name__ == "__main__":
    unittest.main()
