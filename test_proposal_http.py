"""Actual loopback HTTP for chat previews and bound decisions; synthetic only."""
from contextlib import closing, contextmanager
from http.client import HTTPConnection
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest

BASE = "/api/assistant"
_CHILD = """
import sys
from time import monotonic, process_time

# On the supported Python versions monotonic() shares its epoch across
# processes. This is the parent's launch origin, not the child's entry time.
began = float(sys.argv[3])

def stage(label):
    print(f"fixture: +{monotonic() - began:.3f}s cpu={process_time():.3f}s {label}",
          file=sys.stderr, flush=True)

stage("child entered")
from pathlib import Path
from threading import Event, Thread, get_ident
stage("importing server")
import server
stage("server imported")

startup_done = Event() if sys.argv[4:] == ["observe-slow-startup"] else None
startup_locations = {}

def instrument(cls, method, label):
    original = getattr(cls, method)
    if startup_done is not None:
        startup_locations[original.__code__] = label

    def timed(*args, **kwargs):
        stage(label + " begin")
        try:
            result = original(*args, **kwargs)
        except Exception as exc:
            stage(label + f" failed ({type(exc).__name__})")
            raise
        stage(label + " end")
        return result

    # Retain the actual classes and behavior. Only this fixture child prints
    # stage boundaries for hosted startup failures.
    setattr(cls, method, timed)

instrument(server.ThreadingHTTPServer, "server_bind", "loopback bind")
instrument(server.ThreadingHTTPServer, "server_activate", "loopback listen")
instrument(server.Workbench, "__init__", "workbench and service lock")
instrument(server.Inbox, "__init__", "inbox schema")
instrument(server.Inbox, "_initialize_schema", "inbox schema statements")
instrument(server.Workbench, "_initialize_schema", "workbench schema statements")
instrument(server.AssistantStore, "__init__", "assistant schema")
instrument(server.MarkdownActions, "__init__", "action schema")

def publish(app):
    stage("server ready, publishing port marker")
    # The parent closes the pipe on success, startup failure or test failure.
    def stop_on_eof():
        sys.stdin.buffer.read(1)
        app.shutdown()
    Thread(target=stop_on_eof, daemon=True).start()
    ready = Path(sys.argv[2])
    staged = ready.with_suffix(".tmp")
    staged.write_text(str(app.server_port), encoding="ascii")
    staged.replace(ready)
    if startup_done is not None:
        startup_done.set()
    stage("port marker published")

def observe_slow_startup(owner):
    # One sample of the original serving thread before the existing gate.
    # Do not record SQL, local variables, connection names or raw stack text.
    if startup_done.wait(max(0.0, began + 7.5 - monotonic())):
        return
    try:
        frame = sys._current_frames().get(owner)
        for _ in range(24):
            if frame is None or startup_done.is_set():
                break
            label = startup_locations.get(frame.f_code)
            if label is not None:
                stage(f"near-deadline startup snapshot: {label}, source line {frame.f_lineno}")
                return
            frame = frame.f_back
    except Exception:
        pass  # Observability may not change the startup result.
    finally:
        frame = None  # No retained stack/SQLite state.

if startup_done is not None:
    startup_locations[publish.__code__] = "publishing readiness"
    Thread(target=observe_slow_startup, args=(get_ident(),), daemon=True).start()
stage("entering serve")
try:
    server.serve(Path(sys.argv[1]), 0, on_ready=publish)
finally:
    if startup_done is not None:
        startup_done.set()
stage("serve stopped")
"""


@contextmanager
def local_app(db, *, observe_slow_startup=False):
    # A new interpreter really restarts the service and cannot collect Tk
    # objects belonging to the unittest process on a server worker thread.
    with TemporaryDirectory() as control:
        ready = Path(control) / "port"
        log_path = Path(control) / "startup.log"
        began = time.monotonic()
        args = [sys.executable, "-X", "utf8", "-u", "-c", _CHILD, str(db), str(ready), str(began)]
        if observe_slow_startup:
            args.append("observe-slow-startup")
        with log_path.open("wb") as log, subprocess.Popen(
            args, cwd=Path(__file__).resolve().parent, stdin=subprocess.PIPE,
            stdout=log, stderr=subprocess.STDOUT,
        ) as child:
            returned = time.monotonic()

            def diagnostics():
                # Independent reader: do not move the child's output position.
                try:
                    with log_path.open("rb") as snapshot:
                        size = snapshot.seek(0, 2)
                        snapshot.seek(max(0, size - 8192))
                        excerpt = snapshot.read(8192).decode("utf-8", errors="replace").strip()
                except OSError as exc:
                    excerpt = f"startup log unavailable ({type(exc).__name__})"
                return (f"parent: spawn returned +{returned - began:.3f}s; "
                        f"sampled +{time.monotonic() - began:.3f}s\n"
                        + (excerpt or "no child output"))

            completed = timed_out = False
            try:
                deadline = time.monotonic() + 8
                while True:
                    # A late marker is not success. Import, real server setup
                    # and publication still share one original 8s budget.
                    if time.monotonic() >= deadline:
                        timed_out = True
                        raise TimeoutError(f"local server did not publish its loopback port: {diagnostics()}")
                    if child.poll() is not None:
                        raise RuntimeError(f"local server failed to start: {diagnostics()}")
                    if ready.is_file():
                        port = int(ready.read_text(encoding="ascii"))
                        if time.monotonic() >= deadline:
                            timed_out = True
                            raise TimeoutError(f"local server published too late: {diagnostics()}")
                        break
                    time.sleep(0.025)
                yield port
                completed = True
            finally:
                child.stdin.close()
                # Before publishing, the child might not have installed the
                # stdin shutdown reader. A timed-out fixture is owned here:
                # stop it exactly once without turning a startup failure into
                # a second independent shutdown timeout.
                if timed_out and child.poll() is None:
                    child.kill()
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
            lock = db.with_name(db.name + ".service-lock")
            with closing(sqlite3.connect(lock, timeout=0, isolation_level=None)) as owner:
                # An already initialized fixture lock avoids generating a
                # rollback journal merely to reserve a zero-byte SQLite file.
                owner.execute("CREATE TABLE fixture_lock(v INTEGER)")
                owner.execute("BEGIN IMMEDIATE")
                with self.assertRaisesRegex(RuntimeError, "该数据库正被另一服务占用") as refused:
                    with local_app(db):
                        self.fail("service must not open another owner's workspace")
                # Compare parent and child on ONE monotonic timeline. Process
                # creation can return either side of the child's first marker.
                trace = str(refused.exception)
                parent = re.search(r"parent: spawn returned \+([0-9.]+)s; sampled \+([0-9.]+)s", trace)
                self.assertIsNotNone(parent, trace)
                returned, sampled = map(float, parent.groups())
                self.assertLessEqual(returned, sampled)
                stages = re.findall(r"fixture: \+([0-9.]+)s cpu=([0-9.]+)s ([^\r\n]+)", trace)
                self.assertEqual([label for _, _, label in stages[:3]],
                                 ["child entered", "importing server", "server imported"])
                elapsed = [float(wall) for wall, _, _ in stages]
                cpu = [float(value) for _, value, _ in stages]
                self.assertEqual(elapsed, sorted(elapsed))
                self.assertEqual(cpu, sorted(cpu))
                self.assertLessEqual(elapsed[-1], sampled)
                self.assertTrue(owner.in_transaction)
            # The refusal child has exited, never published a port and never
            # initialized App state. Check release on a fresh connection, not
            # by adding an unrelated cold App launch to this fault test. The
            # following HTTP scenario still requires cold start and restart.
            self.assertFalse(db.exists())
            with closing(sqlite3.connect(lock.as_uri() + "?mode=rw", uri=True,
                                         timeout=0, isolation_level=None)) as released:
                released.execute("BEGIN IMMEDIATE")
                released.rollback()

    def test_readonly_recurrence_date_preview_then_explicit_one_off(self):
        with TemporaryDirectory() as name:
            db = Path(name) / "app.sqlite"
            with local_app(db) as port:
                key = self.call(port, BASE + "/threads", {"title": "只读日历"})["id"]
                history = BASE + "/threads/" + key
                route = history + "/proposals"
                query = {"text": "预览每周一 09:00 的提醒日期", "timezone": "+08:00"}
                bad = self.call(port, route, {**query, "timezone": "Invalid/Timezone"})
                self.assertEqual((bad["status"], bad["reason"]), ("clarify", "invalid_timezone"))
                for _ in range(2):
                    preview = self.call(port, route, query)
                    self.assertEqual((preview["status"], preview["reason"]), ("clarify", "recurrence_date_preview"))
                    self.assertNotIn("proposal", preview)
                    dates = re.findall(r"(\d{4}-\d{2}-\d{2} 09:00)\+08:00", preview["message"])
                    self.assertEqual(len(set(dates)), 3)
            with local_app(db) as port:
                self.assertEqual(self.call(port, route)["proposals"], [])
                self.assertEqual(self.call(port, history)["messages"], [])
                state = self.call(port, BASE)
                self.assertEqual((state["reminders"], state["alerts"], state["followups"]), ([], [], []))
                once = dates[-1] + "提醒我核对清单"
                pending = self.call(port, route, {"text": once, "timezone": "+08:00"})["proposal"]
                self.assertEqual(pending["state"], "pending")
                self.assertEqual(self.call(port, BASE)["reminders"], [])
                decision = {"id": pending["id"], "decision": "approve"}
                approved = self.call(port, route, decision)["proposal"]
            with local_app(db) as port:
                self.assertEqual(self.call(port, route, decision)["proposal"], approved)
                self.assertEqual([m["text"] for m in self.call(port, history)["messages"]], [once])
                self.assertEqual([r["id"] for r in self.call(port, BASE)["reminders"]],
                                 [approved["receipt"]["target_id"]])

    def test_interval_cadence_is_not_silently_saved_as_a_one_off_after_restart(self):
        with TemporaryDirectory() as name:
            db = Path(name) / "app.sqlite"
            with local_app(db) as port:
                key = self.call(port, BASE + "/threads", {"title":"周期核对"})["id"]
                history = BASE + "/threads/" + key
                route = history + "/proposals"
                cases = (("明天上午九点提醒我核对清单，之后每两个工作日一次", "reminder"),
                         ("提醒我明天上午九点核对清单，之后隔周一次", "reminder"),
                         ("明天上午九点提醒我核对清单，往后每２天一次", "reminder"),
                         ("明天上午九点提醒我核对清单，从那以后每个工作日上午九点", "reminder"),
                         ("十分钟后提醒我核对清单, then repeat every other week.", "reminder"),
                         ("记个跟进：清单；下一步核对结果；提醒时间：明天上午九点，以后每个工作日一次", "followup"))
                for text, kind in cases:
                    with self.subTest(text=text):
                        result = self.call(port, route, {"text":text,"timezone":"+08:00"})
                        self.assertEqual((result["status"], result.get("kind"), result.get("reason")),
                                         ("clarify", kind, "recurring_not_supported"))
                        self.assertNotIn("proposal", result)
                self.assertEqual(self.call(port, route)["proposals"], [])
                self.assertEqual(self.call(port, history)["messages"], [])
                # This interval describes a report, not the reminder cadence.
                one_time = "明天上午九点提醒我核对每两个工作日一次的汇总"
                pending = self.call(port, route, {"text":one_time, "timezone":"+08:00"})["proposal"]
                self.assertEqual(pending["payload"]["text"], "核对每两个工作日一次的汇总")
                decision = {"id":pending["id"], "decision":"approve"}
                approved = self.call(port, route, decision)["proposal"]
            with local_app(db) as port:
                self.assertEqual(self.call(port, route, decision)["proposal"], approved)
                self.assertEqual(self.call(port, route)["proposals"], [approved])
                self.assertEqual([m["text"] for m in self.call(port, history)["messages"]], [one_time])
                state = self.call(port, BASE)
                self.assertEqual([(r["id"], r["state"]) for r in state["reminders"]],
                                 [(approved["receipt"]["target_id"], "scheduled")])
                self.assertEqual((state["followups"], state["alerts"]), ([], []))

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
