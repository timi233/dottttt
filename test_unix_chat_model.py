"""Per-launch native Unix model, real Tk/HTTP and private synthetic profiles."""
from base64 import b64encode
from contextlib import closing, contextmanager, redirect_stderr
from io import StringIO
from datetime import datetime, timezone
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from queue import Empty, SimpleQueue
import json
import os
import sqlite3
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread, get_ident
from time import monotonic
import traceback
from weakref import ref
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_api import SYSTEM
from assistant_desktop import BASE, AssistantAPI, thread_path
from assistant_store import AssistantStore
from desktop import ClientError
import server
import unix_launcher


MODEL, ASK, REPLY = "native-unix-fixture", "Only this new synthetic request A19", "Synthetic native reply B38"
OFF_NOTE, OLD_USER, OTHER = "Private synthetic preference", "Old private synthetic question", "Other synthetic task bytes"
SUPPORTED = sys.platform in ("linux", "darwin")


@contextmanager
def model_fixture(*, entered=None, release=None):
    records = SimpleQueue()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def reply(self):
            data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            records.put((self.command, self.path, data))
            if entered is not None:
                entered.set()
            if release is not None and not release.wait(8):
                self.send_error(503)
                return
            result = json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": REPLY}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(result)))
            self.end_headers()
            self.wfile.write(result)

        do_GET = do_POST = reply

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd:
        work = Thread(target=httpd.serve_forever, kwargs={"poll_interval": .03}, daemon=True)
        work.start()
        try:
            yield httpd.server_port, records
        finally:
            httpd.shutdown()
            work.join(timeout=5)


@unittest.skipUnless(SUPPORTED, "Unix source launcher")
class UnixChatModelPreflightTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory(prefix="dot-unix-chat-check-"))).resolve() / "exact.sqlite"

    def test_flags_fail_early_with_any_missing_or_nonnumeric_component(self):
        for args in (["--chat-model", MODEL], ["--chat-model-port", "12344"],
                     ["--chat-model", "http://remote.invalid", "--chat-model-port", "8324"],
                     ["--chat-model", MODEL, "--chat-model-port", "http://127.0.0.1:5511"],
                     ["--chat-model", MODEL, "--chat-model-port", "8765"]):
            with (self.subTest(args=args), redirect_stderr(StringIO()),
                  patch.object(unix_launcher, "_tk", side_effect=AssertionError("Tk must not start"))):
                with self.assertRaises(SystemExit) as failure:
                    unix_launcher.main(["--db", str(self.path), *args])
                self.assertEqual(failure.exception.code, 2)
        self.assertFalse(self.path.exists())

    def test_trusted_server_mode_cannot_be_combined_or_point_to_other_profile(self):
        exact = server.UnixChatModelLaunch(self.path, MODEL, 49314)
        for db, override in ((self.path, {"model": MODEL}), (self.path, {"enable_file_watch": True}),
                             (self.path, {"mobile_loopback": object()}),
                             (self.path.with_name("foreign.sqlite"), {})):
            with patch.object(server, "ThreadingHTTPServer", side_effect=AssertionError("must not bind")):
                with self.assertRaises(ValueError):
                    server.serve(db, unix_chat_model=exact, **override)


@unittest.skipUnless(SUPPORTED, "Unix source launcher")
class UnixChatModelNativeTest(unittest.TestCase):
    def setUp(self):
        if sys.platform == "linux" and not os.environ.get("DISPLAY"):
            self.skipTest("isolated X11 required")
        temp = self.enterContext(TemporaryDirectory(prefix="dot-unix-chat-proof-"))
        self.directory = Path(temp).resolve()
        self.path = self.directory / "explicit-original.sqlite"
        self.errors = []

    @staticmethod
    def no_calls(records):
        try:
            records.get_nowait()
        except Empty:
            return
        raise AssertionError("unexpected model HTTP request")

    @staticmethod
    def browser_send(port, path, text, *, extra=None):
        body = {"id": str(uuid4()), "text": text}
        if extra:
            body.update(extra)
        conn = HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            conn.request("POST", path, json.dumps(body).encode(), {
                "Origin": f"http://127.0.0.1:{port}", "Sec-Fetch-Site": "same-origin",
                "Content-Type": "application/json",
            })
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    @staticmethod
    def check_button(window, name):
        def find(widget):
            for child in widget.winfo_children():
                if child.winfo_class() == "TButton" and child.cget("text") == name:
                    return child
                found = find(child)
                if found is not None:
                    return found
        button = find(window)
        if button is None:
            raise AssertionError("expected native control absent")
        button.invoke()

    def seed(self):
        old_mask = os.umask(0o077)
        try:
            store = AssistantStore(self.path)
            try:
                thread = store.new_thread("Selected synthetic chat")["id"]
                other = store.new_thread("Separate synthetic chat")["id"]
                store.save_memory(OFF_NOTE)
                prior = str(uuid4())
                store.begin_turn(thread, prior, OLD_USER, now=datetime.now(timezone.utc))
            finally:
                store.close()
            with patch.object(server.Workbench, "_run", lambda _worker: None):
                wb = server.Workbench(self.path)
                try:
                    queued = wb.new({"instruction": "Summarize synthetic attachment", "expected": 1})["batch_id"]
                    parsed = wb.upload(queued, {"filename": "example.txt", "event_id": "unix-chat-proof",
                                                "data": b64encode(OTHER.encode()).decode()})
                    self.assertEqual(parsed["state"], "queued")
                finally:
                    wb.close()
        finally:
            os.umask(old_mask)
        return thread, other, prior, queued

    def run_native(self, provider, driver, *, use_model=True, failure_detail=None):
        real_window, real_offer = unix_launcher._window, unix_launcher._offer_chat_model
        seen = {}

        def window(root, port, **options):
            app = real_window(root, port, **options)
            seen.update(root=root, app=app, port=port, options=options)
            limit = monotonic() + 12

            def guarded():
                try:
                    now = monotonic()
                    detail = "native progression did not finish"
                    if now >= limit and failure_detail is not None:
                        try:
                            detail += "; " + failure_detail(seen)
                        except Exception:
                            detail += "; fixture state unavailable"
                    self.assertLess(now, limit, detail)
                    if not driver(seen):
                        current = guarded_ref()
                        if current is not None:
                            seen["root"].after(35, current)
                except Exception:
                    self.errors.append(traceback.format_exc())
                    seen["root"].quit()

            guarded_ref = ref(guarded)
            root.after(40, guarded)
            return app

        def offer(*args):
            dialog = real_offer(*args)
            seen["offer"] = dialog
            return dialog

        args = ["--db", str(self.path), "--port", "0"]
        if use_model:
            args += ["--chat-model", MODEL, "--chat-model-port", str(provider)]
        try:
            with patch.object(unix_launcher, "_window", window), patch.object(unix_launcher, "_offer_chat_model", offer):
                self.assertEqual(unix_launcher.main(args), 0)
            if self.errors:
                self.fail(self.errors[0])
            return {"port": seen["port"], "options": seen["options"]}
        finally:
            # The test driver does not keep a root/offer/widget alive after
            # production teardown or leave them for another thread's GC.
            seen.clear()

    def test_real_owner_approval_native_send_only_and_offline_queue_and_web(self):
        thread, other, prior, queued = self.seed()
        with model_fixture() as (provider, seen_model):
            progress = ["start"]
            last_task = [None]
            observed = {}

            def failure_detail(seen):
                app = seen["app"]
                active = sorted(k if isinstance(k, str) else str(k[0]) for k in app.active)
                return repr({"stage": progress[0], "snapshot": bool(app.snapshot),
                             "offer": "offer" in seen, "selected": app.chat_id == thread,
                             "resume_enabled": app.snapshot.get("turn_resume_enabled"),
                             "model_enabled": app.snapshot.get("model_enabled"),
                             "active": active, "painted_reply": REPLY in app.history.get("1.0", "end-1c"),
                             "retained_draft": ASK == app.compose.get("1.0", "end-1c"),
                             "provider_records": seen_model.qsize(), "offline_state": last_task[0],
                             "turn_state": (app.tracked_turn or {}).get("state"),
                             "unacknowledged": len(app.unacknowledged_turns),
                             "last_send": observed})

            def drive(seen):
                app, port, root = seen["app"], seen["port"], seen["root"]
                if progress[0] == "start" and app.snapshot and "offer" in seen:
                    dialog = seen["offer"]
                    self.assertIsNotNone(dialog)
                    self.assertFalse(app.api.request(BASE)["model_enabled"])
                    self.no_calls(seen_model)
                    path = thread_path(other) + "/turns"
                    self.assertEqual(self.browser_send(port, path, "Browser can only be offline")[0], 200)
                    self.assertEqual(self.browser_send(port, path, "Bad extra payload", extra={"native_chat_only": True})[0], 400)
                    self.no_calls(seen_model)
                    attempt = []
                    scope = seen["options"]["native_chat"][1]
                    worker = Thread(target=lambda: attempt.append(scope.decide(confirmed=True)))
                    worker.start()
                    worker.join(timeout=2)
                    self.assertEqual(attempt, [False])
                    self.assertFalse(app.api.request(BASE)["model_enabled"])
                    app.snapshot = {}  # Approval can precede the first completed async refresh.
                    self.check_button(dialog, "仅本次启用")
                    self.assertTrue(app.snapshot.get("turn_resume_enabled"))
                    self.assertTrue(app.api.request(BASE)["model_enabled"])
                    self.assertFalse(AssistantAPI(port).request(BASE)["model_enabled"])
                    # Even same-origin Web made after approval cannot access this in-process scope.
                    self.assertEqual(self.browser_send(port, path, "New browser message after approval")[0], 200)
                    self.no_calls(seen_model)
                    old = thread_path(thread) + "/turns/" + prior
                    tracked_path = thread_path(thread) + "/turns"
                    before = app.api.request(old)
                    with self.assertRaisesRegex(ClientError, "只处理新发送"):
                        app.api.chat_post(tracked_path, {"id": prior, "retry": True, "expected_attempts": 0})
                    self.assertEqual(app.api.request(old), before)
                    # A previous persisted operation receipt is not fresh model admission.
                    checked = app.api.chat_post(tracked_path, {"id": prior, "text": OLD_USER})
                    self.assertEqual(checked["turn"], before["turn"])
                    self.no_calls(seen_model)
                    app.activate(thread)
                    app.compose.insert("1.0", ASK)
                    observed["enabled_before_invoke"] = str(app.chat_only_button.cget("state"))
                    app.chat_only_button.invoke()
                    observed["send_started"] = "send" in app.active
                    progress[0] = "send"
                elif progress[0] == "send":
                    local_result = app.api.request("/api/tasks/" + queued)
                    last_task[0] = local_result.get("state")
                    if "send" not in app.active and "first_retired_notice" not in observed:
                        notice = app.status.get()
                        observed["first_retired_notice"] = (
                            "reply_saved" if notice == "回复已保存至本机会话。" else
                            "send_uncertain" if "请先核对" in notice else
                            "ready" if notice == "会话已就绪。" else "other")
                    if (REPLY in app.history.get("1.0", "end-1c") and "send" not in app.active
                            and local_result["state"] == "complete"):
                        self.assertEqual(local_result["result"]["mode"], "offline")
                        self.assertEqual(app.api.request("/api/config")["mode"], "offline")
                        method, route, data = seen_model.get_nowait()
                        self.assertEqual((method, route), ("POST", "/v1/chat/completions"))
                        self.assertEqual(json.loads(data), {
                            "model": MODEL, "messages": [
                                {"role": "system", "content": SYSTEM},
                                {"role": "user", "content": ASK},
                            ], "stream": False, "max_tokens": 1536,
                        })
                        self.no_calls(seen_model)
                        progress[0] = "done"
                        root.quit()
                        return True
                return False

            self.run_native(provider, drive, failure_detail=failure_detail)
            self.assertEqual(progress[0], "done")

            def offline_again(seen):
                if not seen["app"].snapshot:
                    return False
                self.assertFalse(seen["app"].api.request(BASE)["model_enabled"])
                self.assertNotIn("offer", seen)
                seen["root"].quit()
                return True

            self.run_native(provider, offline_again, use_model=False)
            self.no_calls(seen_model)
        self.assertFalse((self.directory / "model-preferences").exists())

    def check_interleaved_text_receipt(self, *, lose_ack=False):
        # Stock first-party Send, owned service, actual synthetic HTTP peer.
        # A succeeds in SQLite even when its returned acknowledgment is lost.
        thread, other, _prior, _queued = self.seed()
        entered, release = Event(), Event()
        stage, op = 0, None
        marker = "正在 B 会话编辑另一条文字"
        with model_fixture(entered=entered, release=release) as (provider, records):
            def drive(seen):
                nonlocal stage, op
                app, root = seen["app"], seen["root"]
                if not app.snapshot:
                    return False
                if stage == 0:
                    if "offer" not in seen:
                        return False
                    self.no_calls(records)
                    self.check_button(seen["offer"], "仅本次启用")
                    app.activate(thread)
                    stage = 1
                elif stage == 1:
                    if app.active:
                        return False
                    if lose_ack:
                        post = app.api.chat_post

                        def lost(path, payload):
                            nonlocal op
                            reply = post(path, payload)
                            if path == thread_path(thread) + "/turns":
                                op = payload["id"]
                                raise ClientError("A 的测试回执在返回窗口前中断。")
                            return reply

                        app.api.chat_post = lost
                    self.no_calls(records)
                    app.compose.insert("1.0", ASK)
                    app.send_button.invoke()
                    stage = 2
                elif stage == 2:
                    if not entered.is_set():
                        return False
                    method, path, body = records.get_nowait()
                    self.assertEqual((method, path), ("POST", "/v1/chat/completions"))
                    self.assertEqual(
                        json.loads(body)["messages"],
                        [{"role": "system", "content": SYSTEM}, {"role": "user", "content": ASK}],
                    )
                    app.activate(other)
                    stage = 3
                elif stage == 3:
                    if any(isinstance(k, tuple) and k[0] == "history" for k in app.active):
                        return False
                    self.assertEqual(app.chat_id, other)
                    self.assertEqual(app.status.get(), "会话已就绪。")
                    app.activate(thread)
                    stage = "back-to-A"
                elif stage == "back-to-A":
                    if any(isinstance(k, tuple) and k[0] == "history" for k in app.active):
                        return False
                    self.assertIn("正在等待本机助手回复", app.status.get())
                    app.activate(other)
                    stage = "back-to-B"
                elif stage == "back-to-B":
                    if any(isinstance(k, tuple) and k[0] == "history" for k in app.active):
                        return False
                    self.assertEqual(app.status.get(), "会话已就绪。")
                    app.compose.insert("1.0", marker)
                    app.status.set(marker)
                    release.set()
                    stage = 4
                elif stage == 4:
                    if "send" in app.active:
                        return False
                    self.assertEqual(app.status.get(), marker)
                    self.assertEqual(app.compose.get("1.0", "end-1c"), marker)
                    self.assertNotIn(REPLY, app.history.get("1.0", "end-1c"))
                    self.assertNotIn(ASK, app.history.get("1.0", "end-1c"))
                    self.assertNotIn(other, app.unacknowledged_turns)
                    self.no_calls(records)
                    app.activate(thread)
                    stage = 5
                elif stage == 5:
                    if REPLY not in app.history.get("1.0", "end-1c") or app.active:
                        return False
                    self.assertEqual(app.history.get("1.0", "end-1c").count(REPLY), 1)
                    if lose_ack:
                        self.assertEqual(app.unacknowledged_turns[thread].operation, op)
                        self.assertTrue(app.turn_receipt_button.winfo_viewable())
                        app.turn_receipt_button.invoke()  # status read, never POST
                    stage = 6
                else:
                    if thread in app.unacknowledged_turns or app.active:
                        return False
                    self.assertIn(REPLY, app.history.get("1.0", "end-1c"))
                    self.assertNotIn(marker, app.history.get("1.0", "end-1c"))
                    self.no_calls(records)
                    root.quit()
                    return True
                return False
            try:
                self.run_native(provider, drive)
            finally:
                release.set()
        self.assertEqual(stage, 6)

    def test_late_saved_reply_does_not_replace_other_conversation_notice(self):
        self.check_interleaved_text_receipt()

    def test_lost_native_ack_is_reconciled_in_originating_conversation(self):
        self.check_interleaved_text_receipt(lose_ack=True)

    def test_fresh_owned_profile_decline_close_and_no_decision_stay_offline(self):
        with model_fixture() as (provider, seen_model):
            for decision in ("decline", "dialog-close", "desktop-close"):
                with self.subTest(decision=decision):
                    self.path = self.directory / (decision + ".sqlite")
                    self.assertFalse(self.path.exists())
                    reached = []

                    def drive(seen):
                        app, root = seen["app"], seen["root"]
                        if not app.snapshot or "offer" not in seen:
                            return False
                        offer = seen["offer"]
                        self.assertIsNotNone(offer)
                        self.assertFalse(app.api.request(BASE)["model_enabled"])
                        self.no_calls(seen_model)
                        if decision == "decline":
                            self.check_button(offer, "保持离线")
                        elif decision == "dialog-close":
                            offer.tk.call(offer.protocol("WM_DELETE_WINDOW"))
                        reached.append(seen["options"]["native_chat"][1])
                        self.assertFalse(app.api.request(BASE)["model_enabled"])
                        root.tk.call(root.protocol("WM_DELETE_WINDOW"))
                        return True

                    self.run_native(provider, drive)
                    self.assertTrue(self.path.exists())
                    self.assertEqual(len(reached), 1)
                    self.assertEqual(reached[0].status(), "closed")
                    self.no_calls(seen_model)

    def test_late_provider_reply_not_saved_after_close_or_profile_replacement(self):
        import tkinter as tk

        for condition in ("close", "replace"):
            with self.subTest(condition=condition):
                self.path = self.directory / (condition + "-inflight.sqlite")
                backup = self.directory / (condition + "-former.sqlite")
                thread, _other, _prior, _queued = self.seed()
                entered, release, finished = Event(), Event(), Event()
                responses, worker, tk_variables = [], [], []
                tk_roots, released_by, late_callbacks = [], [], []
                owning_default_root = []
                tk_thread = get_ident()

                def released(_weakref):
                    released_by.append(get_ident())
                expected_db = self.path if condition == "close" else backup
                rejected = []

                with model_fixture(entered=entered, release=release) as (provider, calls):
                    def drive(seen):
                        app, root = seen["app"], seen["root"]
                        if not app.snapshot or "offer" not in seen:
                            return False
                        if not worker:
                            self.check_button(seen["offer"], "仅本次启用")
                            self.assertTrue(app.api.request(BASE)["model_enabled"])
                            tk_roots.append(ref(root, released))
                            owning_default_root.append(tk._default_root is root)
                            tk_variables.append(ref(app.status, released))
                            app.open_files()
                            tk_variables.append(ref(app.files_view.status, released))
                            # Real pending callback registered to the child,
                            # not root. Root must cancel only the event.
                            token = app.files_window.after(60_000, late_callbacks.append, "ran after close")
                            command = root.tk.splitlist(root.tk.call("after", "info", token))[0]
                            self.assertIn(command, app.files_window._tclCommands)

                            def send():
                                try:
                                    responses.append(app.api.chat_post(thread_path(thread) + "/turns",
                                                     {"id": str(uuid4()), "text": ASK}))
                                except ClientError as exc:
                                    responses.append(str(exc))
                                finally:
                                    finished.set()

                            worker.append(Thread(target=send, daemon=True))
                            worker[0].start()
                            return False
                        if not entered.is_set():
                            return False
                        if not rejected:
                            self.assertFalse(finished.is_set())
                            if condition == "replace":
                                self.path.rename(backup)
                                self.path.write_bytes(backup.read_bytes())
                                self.path.chmod(0o600)
                                release.set()
                            rejected.append(True)
                        if condition == "close" or finished.is_set():
                            root.tk.call(root.protocol("WM_DELETE_WINDOW"))
                            return True
                        return False

                    start = monotonic()
                    try:
                        scope = self.run_native(provider, drive)["options"]["native_chat"][1]
                        self.assertEqual(scope.status(), "closed")
                        if condition == "close":
                            self.assertFalse(finished.is_set())  # Closing never waited for inference.
                            self.assertEqual(len(tk_variables), 2)
                            self.assertEqual(len(tk_roots), 1)
                            self.assertTrue(all(weak() is None for weak in tk_variables + tk_roots),
                                            "I/O worker retained Tcl variables or interpreter owner past teardown")
                            self.assertEqual(released_by, [tk_thread] * 3)
                            self.assertTrue(owning_default_root[0])
                            self.assertIsNone(tk._default_root)
                            self.assertLess(monotonic() - start, 7)
                    finally:
                        release.set()
                        for active in worker:
                            active.join(timeout=5)
                    self.assertTrue(finished.is_set())
                    self.assertEqual(late_callbacks, [])
                    self.assertEqual(len(responses), 1)
                    self.assertIsInstance(responses[0], str)
                    self.assertIn("未保存模型回复", responses[0])
                    self.assertEqual(calls.get_nowait()[:2], ("POST", "/v1/chat/completions"))
                    self.no_calls(calls)
                with closing(sqlite3.connect(expected_db.as_uri() + "?mode=ro", uri=True)) as read:
                    self.assertEqual(read.execute("SELECT role,text FROM assistant_messages WHERE thread_id=? ORDER BY rowid",
                                                  (thread,)).fetchall(), [("user", OLD_USER), ("user", ASK)])

    def test_retirement_during_connect_admits_no_http_bytes(self):
        # Real native launch, approval, composer and real loopback connection.
        # Hold only the return from TCP connect. The witness never runs a
        # model, stores a prompt or sends an HTTP response.
        import socket
        for condition in ("close", "replace"):
            with self.subTest(condition=condition), socket.socket(socket.AF_INET, socket.SOCK_STREAM) as peer:
                self.path = self.directory / (condition + "-wire.sqlite")
                thread, _other, _prior, _queued = self.seed()
                peer.bind(("127.0.0.1", 0))
                peer.listen(1)
                peer.settimeout(10)
                provider = peer.getsockname()[1]
                connected, release, delivered = Event(), Event(), []
                real_connect = HTTPConnection.connect
                phase = []

                def witness():
                    with peer.accept()[0] as incoming:
                        incoming.settimeout(10)
                        delivered.append(len(incoming.recv(1)))

                def held_connect(conn):
                    real_connect(conn)
                    if (conn.host, conn.port) == ("127.0.0.1", provider):
                        connected.set()
                        if not release.wait(10):
                            raise TimeoutError("fixture: missed owner decision")

                def drive(seen):
                    app, root = seen["app"], seen["root"]
                    if not phase and app.snapshot and seen.get("offer"):
                        self.check_button(seen["offer"], "仅本次启用")
                        app.activate(thread)
                        app.compose.insert("1.0", ASK)
                        app.chat_only_button.invoke()
                        phase.append("sent")
                    elif phase == ["sent"] and connected.is_set():
                        phase.append(condition)
                        if condition == "close":
                            root.tk.call(root.protocol("WM_DELETE_WINDOW"))
                            return True
                        backup = self.path.with_suffix(".original")
                        self.path.rename(backup)
                        # Permissions and contents unchanged; identity differs.
                        self.path.write_bytes(backup.read_bytes())
                        self.path.chmod(0o600)
                        release.set()
                    elif phase == ["sent", "replace"] and delivered and "send" not in app.active:
                        root.quit()
                        return True
                    return False

                observer = Thread(target=witness, daemon=True)
                observer.start()
                try:
                    with patch.object(HTTPConnection, "connect", held_connect):
                        self.run_native(provider, drive)
                finally:
                    release.set()
                    observer.join(10)
                self.assertEqual(phase, ["sent", condition])
                self.assertEqual(delivered, [0], "HTTP data sent after native owner scope retired")

    def test_approved_profile_changed_before_send_goes_offline_without_falling_back(self):
        thread, _other, _prior, _queued = self.seed()
        backup = self.directory / "original.sqlite"
        with model_fixture() as (provider, seen_model):
            def drive(seen):
                app, root = seen["app"], seen["root"]
                if not app.snapshot or "offer" not in seen:
                    return False
                self.check_button(seen["offer"], "仅本次启用")
                self.assertTrue(app.api.request(BASE)["model_enabled"])
                self.path.rename(backup)
                self.path.write_bytes(backup.read_bytes())
                self.path.chmod(0o600)
                self.assertFalse(app.api.request(BASE)["model_enabled"])
                with self.assertRaisesRegex(ClientError, "已失效"):
                    app.api.chat_post(thread_path(thread) + "/turns", {"id": str(uuid4()), "text": ASK})
                self.no_calls(seen_model)
                root.quit()
                return True

            self.run_native(provider, drive)
            self.no_calls(seen_model)

    def test_existing_nonprivate_database_can_start_offline_but_cannot_offer_model(self):
        self.seed()
        self.path.chmod(0o640)
        with model_fixture() as (provider, seen_model):
            def drive(seen):
                app, root = seen["app"], seen["root"]
                if not app.snapshot or "offer" not in seen:
                    return False
                self.assertIsNone(seen["offer"])
                self.assertFalse(app.api.request(BASE)["model_enabled"])
                self.no_calls(seen_model)
                root.quit()
                return True

            self.run_native(provider, drive)
            self.no_calls(seen_model)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o640)

    def test_profile_replaced_during_tk_review_never_activates(self):
        self.seed()
        backup = self.directory / "former.sqlite"
        with model_fixture() as (provider, seen_model):
            rejected = []

            def drive(seen):
                app, root = seen["app"], seen["root"]
                if not app.snapshot or "offer" not in seen:
                    return False
                self.path.rename(backup)
                self.path.write_bytes(backup.read_bytes())
                self.path.chmod(0o600)
                self.check_button(seen["offer"], "仅本次启用")
                self.assertIn("工作区已变化", app.status.get())
                self.assertFalse(app.api.request(BASE)["model_enabled"])
                self.no_calls(seen_model)
                rejected.append(True)
                root.quit()
                return True

            self.run_native(provider, drive)
            self.assertEqual(rejected, [True])
            self.no_calls(seen_model)


if __name__ == "__main__":
    unittest.main()
