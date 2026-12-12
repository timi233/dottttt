import http.client
import json
import threading
import time
import unittest

from botd.scheduler import Scheduler
from botd.web import App
from tests.helpers import make_engine, make_home, set_precheck


class WebTest(unittest.TestCase):
    def setUp(self):
        self.home = make_home()
        set_precheck(self.home, "hourly-patrol", "echo fine; exit 0")
        self.engine, self.runner, _ = make_engine(self.home)
        self.sched = Scheduler(self.engine, workers=1)
        self.sched.plan()
        self.server = App(self.engine, self.sched, reload_fn=lambda: []).serve("127.0.0.1", 0)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.sched.stop()
        self.engine.store.close()

    def req(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": f"127.0.0.1:{self.port}", **(headers or {})}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=h)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        try:
            return resp.status, json.loads(raw)
        except ValueError:
            return resp.status, raw.decode()

    def test_dashboard_and_state(self):
        status, html = self.req("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("botd", html)
        status, state = self.req("GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertEqual({j["name"] for j in state["jobs"]},
                         {"hourly-patrol", "daily-update-check", "weekly-memory"})
        patrol = next(j for j in state["jobs"] if j["name"] == "hourly-patrol")
        self.assertEqual(patrol["schedule_text"], "每小时第 17 分")
        self.assertIsNotNone(patrol["next_run"])

    def test_writes_need_header_and_loopback_host(self):
        status, _ = self.req("POST", "/api/jobs/hourly-patrol/run", {})
        self.assertEqual(status, 403)
        status, _ = self.req("GET", "/api/state", headers={"Host": "evil.example:80"})
        self.assertEqual(status, 403)
        status, _ = self.req("POST", "/api/jobs/hourly-patrol/run", {},
                             {"X-Botd": "1", "Origin": "https://evil.example"})
        self.assertEqual(status, 403)

    def test_run_now_records_a_run(self):
        status, _ = self.req("POST", "/api/jobs/hourly-patrol/run", {}, {"X-Botd": "1"})
        self.assertEqual(status, 202)
        for _ in range(50):
            status, runs = self.req("GET", "/api/runs?job=hourly-patrol")
            if runs and runs[0]["status"] != "running":
                break
            time.sleep(0.1)
        self.assertEqual(runs[0]["status"], "ok")
        self.assertEqual(runs[0]["trigger"], "manual")

    def test_edit_memory_with_conflict_check(self):
        name = "ops-demo"
        status, files = self.req("GET", f"/api/bots/{name}/files")
        self.assertEqual(status, 200)
        status, saved = self.req("POST", f"/api/bots/{name}/files",
                                 {"file": "memory", "text": "新记忆\n", "expected_sha": files["memory_sha"]},
                                 {"X-Botd": "1"})
        self.assertEqual(status, 200)
        self.assertEqual(saved["memory"], "新记忆\n")
        status, _ = self.req("POST", f"/api/bots/{name}/files",
                             {"file": "memory", "text": "旧页面覆盖", "expected_sha": files["memory_sha"]},
                             {"X-Botd": "1"})
        self.assertEqual(status, 409)
        status, _ = self.req("POST", f"/api/bots/{name}/files",
                             {"file": "../../botd.toml", "text": "x", "expected_sha": ""}, {"X-Botd": "1"})
        self.assertEqual(status, 400)

    def test_chinese_bot_name_in_url(self):
        (self.home / "bots" / "服务管家").mkdir()
        (self.home / "bots" / "服务管家" / "SOUL.md").write_text("测试", encoding="utf-8")
        from botd.config import load_registry
        self.engine.registry = load_registry(self.home)
        status, files = self.req("GET", "/api/bots/%E6%9C%8D%E5%8A%A1%E7%AE%A1%E5%AE%B6/files")
        self.assertEqual(status, 200)
        self.assertEqual(files["soul"], "测试")

    def test_approval_via_api(self):
        set_precheck(self.home, "hourly-patrol", "exit 2")
        self.runner.answers = ["x\nACTION: restart-demo-web\nVERDICT: notify",
                               "y\nACTION: restart-demo-web\nVERDICT: notify"]
        self.engine.run_job("hourly-patrol")
        status, state = self.req("GET", "/api/state")
        a = state["approvals"][0]
        status, out = self.req("POST", f"/api/approvals/{a['id']}",
                               {"approve": True, "binding": a["binding"]}, {"X-Botd": "1"})
        self.assertEqual(status, 200)
        self.assertEqual(out["approval"]["state"], "done")
        status, _ = self.req("POST", f"/api/approvals/{a['id']}",
                             {"approve": True, "binding": a["binding"]}, {"X-Botd": "1"})
        self.assertEqual(status, 409)


def tearDownModule():
    from tests.helpers import close_stores
    close_stores()


if __name__ == "__main__":
    unittest.main()
