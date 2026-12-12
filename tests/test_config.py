import unittest

from botd.config import ConfigError, load_registry, load_settings
from tests.helpers import make_home


class ConfigTest(unittest.TestCase):
    def test_example_loads(self):
        reg = load_registry(make_home())
        self.assertEqual(reg.errors, [])
        self.assertEqual(set(reg.bots), {"ops-demo", "notes-demo"})
        self.assertEqual(reg.bots["ops-demo"].model, "example/flash-model")
        self.assertEqual(reg.bots["ops-demo"].review_model, "example/review-model")
        job = reg.jobs["hourly-patrol"]
        self.assertEqual(job.cron.text, "17 * * * *")
        self.assertIn("restart-demo-web", job.actions)
        self.assertEqual(reg.jobs["weekly-memory"].kind, "memory-upkeep")

    def test_model_outside_allow_list_is_rejected(self):
        home = make_home()
        (home / "bots" / "ops-demo" / "bot.toml").write_text('model = "anthropic/opus"\n', encoding="utf-8")
        reg = load_registry(home)
        self.assertNotIn("ops-demo", reg.bots)
        self.assertTrue(any("允许名单" in e for e in reg.errors))
        # its job now points at a missing bot and is reported, not crashing the daemon
        self.assertNotIn("hourly-patrol", reg.jobs)

    def test_bad_cron_and_escaping_paths(self):
        home = make_home()
        (home / "jobs" / "hourly-patrol" / "job.toml").write_text(
            'bot = "ops-demo"\nschedule = "61 * * * *"\n', encoding="utf-8")
        (home / "jobs" / "daily-update-check" / "job.toml").write_text(
            'bot = "ops-demo"\nschedule = "0 9 * * *"\nprecheck = "../../botd.toml"\n', encoding="utf-8")
        reg = load_registry(home)
        self.assertEqual(len(reg.errors), 2)
        self.assertEqual(set(reg.jobs), {"weekly-memory"})

    def test_non_loopback_rejected(self):
        home = make_home()
        text = (home / "botd.toml").read_text(encoding="utf-8").replace('host = "127.0.0.1"', 'host = "0.0.0.0"')
        (home / "botd.toml").write_text(text, encoding="utf-8")
        with self.assertRaises(ConfigError):
            load_settings(home)


def tearDownModule():
    from tests.helpers import close_stores
    close_stores()


if __name__ == "__main__":
    unittest.main()
