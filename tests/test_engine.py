from datetime import date
import unittest

from botd import memory as mem
from botd.runner import RunResult
from tests.helpers import make_engine, make_home, set_precheck


class GateTest(unittest.TestCase):
    def setUp(self):
        self.home = make_home()

    def test_ok_never_calls_model(self):
        set_precheck(self.home, "hourly-patrol", 'echo "all good"; exit 0')
        engine, runner, notifier = make_engine(self.home)
        run = engine.store.run(engine.run_job("hourly-patrol", trigger="schedule"))
        self.assertEqual((run["status"], run["level"]), ("ok", "ok"))
        self.assertEqual(runner.requests, [])
        self.assertEqual(notifier.sent, [])
        self.assertIn("all good", run["precheck_output"])

    def test_warn_flash_only_and_quiet_when_ok(self):
        set_precheck(self.home, "hourly-patrol", 'echo "disk 86%"; exit 1')
        engine, runner, notifier = make_engine(self.home, ["偶发波动，无需处理\nVERDICT: ok"])
        run = engine.store.run(engine.run_job("hourly-patrol"))
        self.assertEqual(len(runner.requests), 1)
        self.assertEqual(runner.requests[0].model, "example/flash-model")
        self.assertEqual(runner.requests[0].tools, [])
        self.assertIn("disk 86%", runner.requests[0].prompt)
        self.assertIn("你是示例运维 bot", runner.requests[0].prompt)           # SOUL injected
        self.assertIn("demo-web", runner.requests[0].prompt)                  # MEMORY injected
        self.assertEqual((run["status"], run["verdict"]), ("ok", "ok"))
        self.assertEqual(notifier.sent, [])
        note = (self.home / "bots/ops-demo/memory/2026-12-12.md").read_text(encoding="utf-8")
        self.assertIn("[hourly-patrol] warn → ok", note)

    def test_warn_escalates_to_review_model(self):
        set_precheck(self.home, "hourly-patrol", 'echo "odd"; exit 1')
        engine, runner, notifier = make_engine(
            self.home, ["拿不准\nVERDICT: escalate", "确实有问题，需要处理\nVERDICT: notify"])
        run = engine.store.run(engine.run_job("hourly-patrol"))
        self.assertEqual([r.model for r in runner.requests],
                         ["example/flash-model", "example/review-model"])
        self.assertIn("拿不准", runner.requests[1].prompt)
        self.assertEqual((run["status"], run["verdict"]), ("attention", "notify"))
        self.assertEqual(len(notifier.sent), 1)
        self.assertIn("确实有问题", notifier.sent[0][1])

    def test_fail_reviews_by_default_and_proposes_declared_actions_only(self):
        set_precheck(self.home, "hourly-patrol", 'echo "demo-web down"; exit 2')
        engine, runner, notifier = make_engine(self.home, [
            "demo-web 挂了\nACTION: restart-demo-web\nACTION: rm-rf-everything\nVERDICT: notify",
            "同意重启\nACTION: restart-demo-web\nVERDICT: notify"])
        run_id = engine.run_job("hourly-patrol")
        run = engine.store.run(run_id)
        self.assertEqual(len(runner.requests), 2)
        self.assertEqual(run["level"], "fail")
        pending = engine.store.approvals(state="pending")
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["payload"]["action"], "restart-demo-web")

        # wrong binding is refused, right binding executes exactly once
        approval, msg = engine.decide(pending[0]["id"], approve=True, binding="0" * 64)
        self.assertIsNone(approval)
        approval, msg = engine.decide(pending[0]["id"], approve=True, binding=pending[0]["binding"])
        self.assertEqual(approval["state"], "done")
        self.assertIn("would restart demo-web", approval["result"])
        again, _ = engine.decide(pending[0]["id"], approve=True, binding=pending[0]["binding"])
        self.assertIsNone(again)

    def test_action_changed_after_proposal_is_not_run(self):
        set_precheck(self.home, "hourly-patrol", 'exit 2')
        engine, runner, _ = make_engine(self.home, ["x\nACTION: restart-demo-web\nVERDICT: notify",
                                                     "y\nACTION: restart-demo-web\nVERDICT: notify"])
        engine.run_job("hourly-patrol")
        pending = engine.store.approvals(state="pending")[0]
        engine.registry.jobs["hourly-patrol"].actions["restart-demo-web"].command = ["/bin/echo", "other"]
        approval, msg = engine.decide(pending["id"], approve=True, binding=pending["binding"])
        self.assertEqual(approval["state"], "failed")
        self.assertIn("已改变", approval["result"])

    def test_missing_verdict_fails_safe_to_notify(self):
        set_precheck(self.home, "hourly-patrol", 'exit 1')
        engine, _, notifier = make_engine(self.home, ["我也不知道"])
        run = engine.store.run(engine.run_job("hourly-patrol"))
        self.assertEqual(run["verdict"], "notify")
        self.assertEqual(len(notifier.sent), 1)

    def test_runner_failure_is_reported(self):
        set_precheck(self.home, "hourly-patrol", 'exit 2')
        engine, _, notifier = make_engine(self.home, [RunResult(False, error="找不到 omp")])
        run = engine.store.run(engine.run_job("hourly-patrol"))
        self.assertEqual(run["status"], "error")
        self.assertIn("模型调用失败", run["summary"])
        self.assertEqual(len(notifier.sent), 1)

    def test_precheck_timeout_is_fail(self):
        set_precheck(self.home, "hourly-patrol", 'sleep 5')
        engine, _, _ = make_engine(self.home, ["诊断\nVERDICT: notify", "复核\nVERDICT: notify"])
        engine.registry.jobs["hourly-patrol"].precheck_timeout = 1
        run = engine.store.run(engine.run_job("hourly-patrol"))
        self.assertEqual(run["level"], "fail")
        self.assertIn("预检超时", run["precheck_output"])

    def test_repeat_alert_deduped(self):
        set_precheck(self.home, "hourly-patrol", 'echo same; exit 1')
        engine, _, notifier = make_engine(self.home, ["同一个问题\nVERDICT: notify"] * 2)
        engine.run_job("hourly-patrol")
        engine.run_job("hourly-patrol")
        self.assertEqual(len(notifier.sent), 1)

    def test_overlap_is_skipped(self):
        engine, _, _ = make_engine(self.home)
        engine._claim(("job", "hourly-patrol"))
        run = engine.store.run(engine.run_job("hourly-patrol"))
        self.assertEqual(run["status"], "skipped")

    def test_ask(self):
        engine, runner, _ = make_engine(self.home, ["你好，我是示例助理"])
        run = engine.store.run(engine.ask("notes-demo", "你是谁？"))
        self.assertEqual(run["status"], "ok")
        self.assertIn("你是谁？", runner.requests[0].prompt)
        self.assertEqual(run["steps"][0]["output"], "你好，我是示例助理")


class UpkeepTest(unittest.TestCase):
    def test_only_active_bots_and_apply_with_conflict_check(self):
        home = make_home()
        engine, runner, notifier = make_engine(home, ["# 记忆索引\n- 新整理的记忆"])
        bot = engine.registry.bots["ops-demo"]
        mem.append_daily_note(bot, engine.now(), "[hourly-patrol] warn → ok：磁盘波动")
        run = engine.store.run(engine.run_job("weekly-memory"))
        self.assertEqual(run["status"], "attention")
        self.assertEqual(len(runner.requests), 1)           # notes-demo had no activity
        self.assertIn("磁盘波动", runner.requests[0].prompt)
        approval = engine.store.approvals(state="pending")[0]
        self.assertEqual(approval["kind"], "memory_apply")
        self.assertEqual(bot.memory(), approval["payload"]["old"])

        done, _ = engine.decide(approval["id"], approve=True, binding=approval["binding"])
        self.assertEqual(done["state"], "done")
        self.assertIn("新整理的记忆", bot.memory())
        self.assertTrue(list((bot.notes_dir / "archive").glob("MEMORY-*.md")))

    def test_manual_edit_after_proposal_wins(self):
        home = make_home()
        engine, _, _ = make_engine(home, ["整理后的"])
        bot = engine.registry.bots["ops-demo"]
        mem.append_daily_note(bot, engine.now(), "something")
        engine.run_job("weekly-memory")
        approval = engine.store.approvals(state="pending")[0]
        bot.memory_path.write_text("主人手改过\n", encoding="utf-8")
        done, _ = engine.decide(approval["id"], approve=True, binding=approval["binding"])
        self.assertEqual(done["state"], "failed")
        self.assertEqual(bot.memory(), "主人手改过\n")

    def test_recent_notes_window(self):
        home = make_home()
        engine, _, _ = make_engine(home)
        bot = engine.registry.bots["ops-demo"]
        bot.notes_dir.mkdir(parents=True, exist_ok=True)
        (bot.notes_dir / "2026-12-01.md").write_text("old", encoding="utf-8")
        (bot.notes_dir / "2026-12-10.md").write_text("recent", encoding="utf-8")
        notes = mem.recent_notes(bot, date(2026, 12, 12))
        self.assertIn("recent", notes)
        self.assertNotIn("old", notes)


def tearDownModule():
    from tests.helpers import close_stores
    close_stores()


if __name__ == "__main__":
    unittest.main()
