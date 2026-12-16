"""Actual loopback HTTP for chat previews and bound decisions; synthetic only."""
from contextlib import closing, contextmanager
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest

BASE = "/api/assistant"
_CHILD = """
from pathlib import Path
import sys
from threading import Thread

print("fixture: importing server", file=sys.stderr, flush=True)
from server import serve

def publish(app):
    print("fixture: server ready, publishing port marker", file=sys.stderr, flush=True)
    # The parent closes the pipe on success, startup failure or test failure.
    def stop_on_eof():
        sys.stdin.buffer.read(1)
        app.shutdown()
    Thread(target=stop_on_eof, daemon=True).start()
    ready = Path(sys.argv[2])
    staged = ready.with_suffix(".tmp")
    staged.write_text(str(app.server_port), encoding="ascii")
    staged.replace(ready)

print("fixture: entering serve", file=sys.stderr, flush=True)
serve(Path(sys.argv[1]), 0, on_ready=publish)
"""


@contextmanager
def local_app(db):
    # A new interpreter really restarts the service and cannot collect Tk
    # objects belonging to the unittest process on a server worker thread.
    with TemporaryDirectory() as control:
        ready = Path(control) / "port"
        log_path = Path(control) / "startup.log"
        with log_path.open("wb") as log, subprocess.Popen(
            [sys.executable, "-X", "utf8", "-u", "-c", _CHILD, str(db), str(ready)],
            cwd=Path(__file__).resolve().parent, stdin=subprocess.PIPE,
            stdout=log, stderr=subprocess.STDOUT,
        ) as child:
            def diagnostics():
                # Independent reader: do not move the child's output position.
                try:
                    with log_path.open("rb") as snapshot:
                        excerpt = snapshot.read(8192).decode("utf-8", errors="replace").strip()
                except OSError as exc:
                    return f"startup log unavailable ({type(exc).__name__})"
                return excerpt or "no child output"

            completed = False
            try:
                deadline = time.monotonic() + 8
                while not ready.is_file():
                    if child.poll() is not None:
                        raise RuntimeError(f"local server failed to start: {diagnostics()}")
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"local server did not publish its loopback port: {diagnostics()}")
                    time.sleep(0.025)
                yield int(ready.read_text(encoding="ascii"))
                completed = True
            finally:
                child.stdin.close()
                try:
                    code = child.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
                    raise AssertionError(f"loopback application did not stop: {diagnostics()}") from None
                if completed and code != 0:
                    raise RuntimeError(f"local server failed while stopping: {diagnostics()}")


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

    def test_startup_error_is_reported_and_does_not_leave_a_service_running(self):
        with TemporaryDirectory() as name:
            db = Path(name).resolve() / "app.sqlite"
            with closing(sqlite3.connect(f"{db}.service-lock")) as owner:
                owner.execute("BEGIN IMMEDIATE")
                with self.assertRaisesRegex(RuntimeError, "该数据库正被另一服务占用"):
                    with local_app(db):
                        self.fail("service must not open another owner's workspace")
            with local_app(db) as port:
                self.assertEqual(self.call(port, BASE)["reminders"], [])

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
