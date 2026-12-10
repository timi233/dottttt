"""Actual loopback HTTP for chat previews and bound decisions; synthetic only."""
from contextlib import closing, contextmanager
from http.client import HTTPConnection
import json
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from server import serve

BASE = "/api/assistant"


@contextmanager
def local_app(db):
    events = Queue()
    def run():
        try:
            serve(db, 0, on_ready=events.put)
        except Exception as exc:
            events.put(exc)
    worker = Thread(target=run, daemon=True)
    worker.start()
    app = events.get(timeout=8)
    if isinstance(app, Exception):
        raise app
    try:
        yield app.server_port
    finally:
        app.shutdown()
        worker.join(8)
        if worker.is_alive():
            raise AssertionError("loopback application did not stop")


def request(port, path, body=None, *, origin=None):
    headers = {"Content-Type": "application/json"}
    if origin:
        headers["Origin"] = origin
    with closing(HTTPConnection("127.0.0.1", port, timeout=6)) as conn:
        conn.request("POST" if body is not None else "GET", path,
                     json.dumps(body, ensure_ascii=False).encode() if body is not None else None, headers)
        response = conn.getresponse()
        return response.status, json.loads(response.read())


class TestProposalHttp(unittest.TestCase):
    def call(self, port, path, body=None, status=200, origin=None):
        code, got = request(port, path, body, origin=origin)
        self.assertEqual(status, code, got)
        return got

    def test_web_or_tk_can_resume_pending_and_decision_across_process_start(self):
        with TemporaryDirectory() as name:
            db = Path(name) / "app.sqlite"
            with local_app(db) as port:
                self.assertIs(self.call(port, BASE)["chat_proposals_enabled"], True)
                first = self.call(port, BASE + "/threads", {"title":"合成一号"})["id"]
                second = self.call(port, BASE + "/threads", {"title":"合成二号"})["id"]
                history = BASE + "/threads/" + first
                route = history + "/proposals"
                other = BASE + "/threads/" + second + "/proposals"
                utterance = {"text":"十分钟后提醒我核对个人助理进度", "timezone":"+08:00"}
                missing = self.call(port, route, {**utterance,"timezone":"Invalid/TimeZone"})
                self.assertEqual((missing["status"], missing["reason"]), ("clarify", "invalid_timezone"))
                ordinary = self.call(port, route, {"text":"你好", "timezone":"Invalid/TimeZone"})
                self.assertEqual(ordinary["status"], "abstain")
                self.assertEqual(self.call(port, history)["messages"], [])
                created = self.call(port, route, utterance)["proposal"]
                self.assertEqual(created["state"], "pending")
                self.assertTrue(created["preview_local_time"].endswith("+08:00"))
                self.assertEqual(self.call(port, history)["messages"][0]["id"], created["message_id"])
                self.assertEqual(self.call(port, BASE)["reminders"], [])
                self.call(port, other, {"id":created["id"],"decision":"approve"}, status=400)
                self.call(port, route, {"id":created["id"],"decision":"approve","text":"不要落地"}, status=400)
                code, _ = request(port, route, {"id":created["id"],"decision":"approve"}, origin="https://other.invalid")
                self.assertGreaterEqual(code, 400)
                self.assertEqual(self.call(port, BASE)["reminders"], [])
            with local_app(db) as port:
                self.assertEqual(self.call(port, route)["proposals"][0], created)
                yes = {"id":created["id"],"decision":"approve"}
                first_receipt = self.call(port, route, yes)["proposal"]
                self.assertEqual(first_receipt["state"], "approved")
                self.assertEqual(self.call(port, route, yes)["proposal"], first_receipt)
                inactive = self.call(port, other, {"text":"帮我记个跟进：检查测试记录；下一步核对附件清单","timezone":"UTC"})["proposal"]
                rejected = self.call(port, other, {"id":inactive["id"],"decision":"reject"})["proposal"]
                self.assertEqual(rejected["state"], "rejected")
                snapshot = self.call(port, BASE)
                self.assertEqual([row["id"] for row in snapshot["reminders"]],
                                 [first_receipt["receipt"]["target_id"]])
                self.assertEqual(snapshot["followups"], [])


if __name__ == "__main__":
    unittest.main()
