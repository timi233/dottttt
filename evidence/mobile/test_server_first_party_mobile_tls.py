"""Ordinary server.serve() with live desktop HTTP and separately paired TLS.

CHROME=/path/to/chromium PYTHONPATH=. python3 -B evidence/mobile/test_server_first_party_mobile_tls.py
Only the disposable model reply and TLS material are synthetic. No connected
computer, real account, device, remote network or existing workspace is used.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
from http.client import HTTPConnection
import base64
import json
import os
from pathlib import Path
from queue import Empty, Queue
from shutil import rmtree
import socket
import sqlite3
import ssl
import sys
from tempfile import mkdtemp
from threading import Event, Lock, Thread
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from playwright.sync_api import expect

from assistant_api import OFFLINE
from assistant_store import AssistantStore
from mobile_first_party_send_bootstrap import BOOTSTRAP_HEADER, BOOTSTRAP_ROUTE
from server import DesktopMobileLoopback, MarkdownActions, ThreadingHTTPServer, Workbench, serve
import test_mobile_first_party_host_tls as phone_evidence
from test_mobile_browser_origin_contract import _make_tls_assets, _openssl
from test_mobile_local_provider_composed import _ANSWER, _synthetic_provider


BASE = "/api/assistant/threads"
PHONE = "手机发给普通桌面进程的合成问题。"
LOCAL = "桌面自己的合成问题。"
STOPPED = "关闭服务时正在处理的消息。"
PRIVATE = "另一个会话的合成内容。"
# The real SQLite constructors can wait up to 20 seconds on contention.
# Keep a bounded readiness budget, but treat expiry as an owned shutdown.
STARTUP_SECONDS = 25
EXIT_SECONDS = 30


# Capture only an allowlisted Python code location in the fixture service.
# A sample locates a wait; it does not identify its cause or expose locals.
_SERVICE_STAGES = {
    ThreadingHTTPServer.server_bind.__code__: "desktop-bind",
    ThreadingHTTPServer.server_activate.__code__: "desktop-listen",
    Workbench._initialize_schema.__code__: "workbench-schema",
    Workbench.__init__.__code__: "workbench-open",
    AssistantStore._initialize_schema.__code__: "assistant-schema",
    AssistantStore.__init__.__code__: "assistant-open",
    MarkdownActions.__init__.__code__: "actions-open",
    ThreadingHTTPServer.serve_forever.__code__: "desktop-serving",
    Workbench._close_runtime.__code__: "workbench-close",
    serve.__code__: "desktop-serve-other",
}


def _fixture_stage(thread):
    if not thread.is_alive():
        return "ended"
    try:
        frame = sys._current_frames().get(thread.ident)
    except (AttributeError, RuntimeError, PermissionError):
        return "unavailable"
    while frame is not None:
        if frame.f_code in _SERVICE_STAGES:
            return _SERVICE_STAGES[frame.f_code]
        frame = frame.f_back
    return "unclassified"


class _AbandonedStartup(Exception):
    pass


def desktop(port, route, body=None):
    with closing(HTTPConnection("127.0.0.1", port, timeout=8)) as conn:
        conn.request("GET" if body is None else "POST", route,
                     body=None if body is None else json.dumps(body, ensure_ascii=True),
                     headers={} if body is None else {"Content-Type": "application/json"})
        reply = conn.getresponse()
        return reply.status, json.loads(reply.read())


def poll(get, accept, wait=5):
    deadline = monotonic() + wait
    while True:
        value = get()
        if accept(value):
            return value
        if monotonic() >= deadline:
            raise AssertionError("expected local state was not observed before the deadline")
        sleep(.01)


class SameTitlePhoneSubmitDiagnostics(unittest.TestCase):
    def test_empty_snapshot_and_unrelated_route_stay_empty(self):
        from same_title_turn_fixture import PhoneSubmitObservations
        from types import SimpleNamespace
        stages = PhoneSubmitObservations()
        adapter = SimpleNamespace(reply=lambda **kw: kw["body"])
        original = adapter.reply
        with stages.observe(adapter):
            self.assertEqual(adapter.reply(raw_target="/unrelated", body=b"synthetic-private"), b"synthetic-private")
            self.assertEqual(stages.snapshot(), "none")
        self.assertIs(adapter.reply, original)

    def test_host_status_and_expected_or_other_provider_are_bounded(self):
        from same_title_turn_fixture import PhoneSubmitObservations
        from mobile_first_party_chat import SEND_ROUTE
        from types import SimpleNamespace
        stages = PhoneSubmitObservations()
        responses = [SimpleNamespace(status=v) for v in (200, 403, 529, 529)]
        results = iter(responses)
        forwarded = []
        def reply(**kw):
            forwarded.append(kw)
            return next(results)
        adapter = SimpleNamespace(reply=reply)
        with stages.observe(adapter):
            for idx, result in enumerate(responses):
                route = BOOTSTRAP_ROUTE if not idx else SEND_ROUTE
                original = dict(raw_target=route, headers={"Cookie": "synthetic-private"}, body=b"personal")
                self.assertIs(adapter.reply(**original), result)
                self.assertEqual(forwarded[-1], original)
                stages.browser_send()
            stages.provider(True)
            stages.provider(False)
        self.assertEqual(len(forwarded), len(responses))
        self.assertEqual(stages.snapshot(), "browser-send-observed:2+,host-bootstrap-200:1,"
                         "host-bootstrap-entered:1,host-send-403:1,host-send-entered:2+,"
                         "host-send-other:2+,provider-expected:1,provider-other:1")

    def test_in_flight_is_distinct_from_early_denial_and_exception_is_preserved(self):
        from same_title_turn_fixture import PhoneSubmitObservations
        from mobile_first_party_chat import SEND_ROUTE
        from types import SimpleNamespace
        stages = PhoneSubmitObservations()
        original_error = AssertionError("private fixture exception details")
        def reply(**kw):
            self.assertEqual(stages.snapshot(), "host-send-entered:1")
            raise original_error
        adapter = SimpleNamespace(reply=reply)
        with stages.observe(adapter), self.assertRaises(AssertionError) as caught:
            adapter.reply(raw_target=SEND_ROUTE)
        self.assertIs(caught.exception, original_error)
        self.assertIs(adapter.reply, reply)
        self.assertEqual(stages.snapshot(), "host-send-entered:1,host-send-raised:1")


class DesktopFirstPartyMobileTLS(unittest.TestCase):
    browser = phone_evidence.FirstPartyListenerTLS.browser
    pair = phone_evidence.FirstPartyListenerTLS.pair
    post = phone_evidence.FirstPartyListenerTLS.post
    send = phone_evidence.FirstPartyListenerTLS.send
    raw = phone_evidence.FirstPartyListenerTLS.raw
    port = staticmethod(phone_evidence.FirstPartyListenerTLS.port)

    def setUp(self):
        self._desktop_workers = []
        self.folder = Path(mkdtemp(prefix="dot-desktop-mobile-")).resolve(strict=True)
        self.addCleanup(self._cleanup_workspace)
        self.cert, self.key, self.pin = _make_tls_assets(self.folder)
        self.trust = ssl.create_default_context(cafile=str(self.cert))
        self.db = self.folder / "assistant.sqlite"
        # Create the real workspace through ordinary desktop HTTP, without
        # importing multiple Workbenches or working around the service lock.
        with self.running() as httpd:
            status, chosen = desktop(httpd.server_port, BASE, {"title": "选择继续的会话"})
            self.assertEqual(status, 200)
            self.shared = chosen["id"]
            status, other = desktop(httpd.server_port, BASE, {"title": "仅电脑可见的会话"})
            self.assertEqual(status, 200)
            self.other = other["id"]
            self.assertEqual(desktop(httpd.server_port, BASE + "/" + self.other, {"text": PRIVATE})[0], 200)
            self.assertEqual(desktop(httpd.server_port, "/mobile/chat/")[0], 404)
            self.assertEqual(desktop(httpd.server_port, BOOTSTRAP_ROUTE, {})[0], 404)
        self.assertEqual(list(self.folder.glob(".dot-mobile-*")), [])

    def _cleanup_workspace(self):
        # If OS I/O never unwinds, keep this synthetic directory for the
        # runner rather than unlinking SQLite under a still-owned service.
        if not any(thread.is_alive() for thread, _ in self._desktop_workers) and self.folder.exists():
            rmtree(self.folder)

    @contextmanager
    def running(self, model_port=None, config=None, *, startup_seconds=STARTUP_SECONDS):
        started, errors, cancelled, handoff = Queue(), [], Event(), Lock()
        model_url = f"http://127.0.0.1:{model_port or 11434}/v1/chat/completions"
        published = None
        deadline_sample = None

        def on_ready(httpd):
            nonlocal published
            with handoff:
                if cancelled.is_set():
                    # serve() calls us before serve_forever. Decline the late
                    # handoff here so its own finally can close each DB owner.
                    raise _AbandonedStartup
                published = httpd
                started.put(httpd)

        def service():
            try:
                serve(self.db, 0, "synthetic" if model_port else None, model_url,
                      on_ready=on_ready, mobile_loopback=config)
            except _AbandonedStartup:
                pass
            except BaseException as exc:
                errors.append(exc.with_traceback(None))
            finally:
                if published is None:
                    started.put(None)

        desktop_thread = Thread(target=service, name="fixture-desktop-service", daemon=True)
        self._desktop_workers.append((desktop_thread, cancelled))
        desktop_thread.start()
        try:
            try:
                httpd = started.get(timeout=startup_seconds)
            except Empty:
                deadline_sample = _fixture_stage(desktop_thread)
                raise AssertionError("ordinary desktop fixture did not announce readiness before deadline; "
                                     f"readiness_sample={deadline_sample}") from None
            if httpd is None:
                if errors:
                    raise errors[0]
                self.fail("ordinary desktop fixture exited before readiness")
            yield httpd
        finally:
            # Mutually exclusive outcomes: late callbacks decline before the
            # serve loop, or this teardown stops the exact published owner.
            with handoff:
                cancelled.set()
                owned = published
            stopper = None
            if owned is not None and desktop_thread.is_alive():
                stopper = Thread(target=owned.shutdown, name="fixture-desktop-shutdown", daemon=True)
                stopper.start()
            desktop_thread.join(EXIT_SECONDS)
            if desktop_thread.is_alive():
                self.fail("ordinary desktop service did not exit; SQLite fixture retained; "
                          f"readiness_sample={deadline_sample or 'not-timed-out'}; "
                          f"exit_sample={_fixture_stage(desktop_thread)}; "
                          f"published={'yes' if owned is not None else 'no'}")
            if stopper is not None:
                stopper.join(1)
                self.assertFalse(stopper.is_alive(), "ordinary desktop fixture shutdown was not acknowledged")
            if errors:
                raise errors[0]

    def config(self, owner_queue):
        return DesktopMobileLoopback(self.shared, self.cert, self.key, owner_queue.put,
                                     verify_private_directory=lambda _path: True)

    def thread_history(self, httpd, thread_id):
        code, v = desktop(httpd.server_port, BASE + "/" + thread_id)
        self.assertEqual(code, 200)
        return [(entry["role"], entry["text"]) for entry in v["messages"]]

    def make_attachment_task(self, port):
        code, result = desktop(port, "/api/tasks", {"expected": 1, "instruction": "查原文字段：编号"})
        self.assertEqual(code, 201)
        task = result["batch_id"]
        upload = {"event_id": "synthetic-desktop-composition", "filename": "case.txt",
                  "data": base64.b64encode("编号：J001\n".encode()).decode()}
        self.assertEqual(desktop(port, f"/api/tasks/{task}/files", upload)[0], 200)
        self.assertEqual(desktop(port, f"/api/tasks/{task}/start", {})[0], 200)
        status, finished = poll(lambda: desktop(port, f"/api/tasks/{task}"),
                                lambda pair: pair[1]["state"] in ("complete", "failed"))
        self.assertEqual((status, finished["state"]), (200, "complete"))
        return finished

    def assert_down(self, port):
        with socket.socket() as probe:
            probe.settimeout(2)
            self.assertNotEqual(probe.connect_ex(("127.0.0.1", port)), 0)

    def test_normal_workbench_and_phone_use_one_live_chat_and_restart_with_no_task_replay(self):
        with self.running() as baseline:
            task = self.make_attachment_task(baseline.server_port)
        key = task["batch_id"]
        with _synthetic_provider(lambda _request: 200) as (model_port, calls):
            owner = Queue()
            with self.running(model_port, self.config(owner)) as httpd:
                host = owner.get_nowait()
                self.assertEqual(host.origin.split("://")[0], "https")
                self.assertNotEqual(self.port(host), httpd.server_port)
                # Verify exact live owners by identity, not just DB filename.
                self.assertIs(host._workspace._workbench(), httpd.workbench)
                self.assertIs(host._server.chat._chat._assistant, httpd.assistant.store)
                with self.assertRaisesRegex(ValueError, "数据库正被另一服务占用"):
                    Workbench(self.db)
                self.assertEqual(desktop(httpd.server_port, f"/api/tasks/{key}"), (200, task))
                self.assertEqual(desktop(httpd.server_port, "/mobile/chat/")[0], 404)
                self.assertEqual(desktop(httpd.server_port, BOOTSTRAP_ROUTE, {})[0], 404)
                self.assertEqual(self.raw(host, "GET", BASE + "/" + self.shared)[0], 403)
                self.assertEqual(self.raw(host, "GET", f"/api/tasks/{key}")[0], 403)

                context, page = self.browser(host, 390)
                phone = self.pair(host, page, context)
                prior_cookie, = context.cookies([host.origin])
                self.send(page, PHONE)
                expect(page.locator("[data-el=reply]")).to_have_text(_ANSWER)
                self.assertEqual(self.thread_history(httpd, self.shared), [("user", PHONE), ("assistant", _ANSWER)])
                self.assertEqual(desktop(httpd.server_port, BASE + "/" + self.shared, {"text": LOCAL})[0], 200)
                self.assertEqual(self.thread_history(httpd, self.shared), [
                    ("user", PHONE), ("assistant", _ANSWER), ("user", LOCAL), ("assistant", _ANSWER)])
                self.assertEqual(self.thread_history(httpd, self.other), [("user", PRIVATE), ("assistant", OFFLINE)])
                self.assertTrue(host.owner_controls.revoke(phone, self.shared, confirmed=True))
                self.assertEqual(self.post(page, BOOTSTRAP_ROUTE, {}, {BOOTSTRAP_HEADER: "v1"}),
                                 (403, phone_evidence.DENIED))
            self.assert_down(httpd.server_port)
            self.assert_down(self.port(host))
            self.assertEqual(host.pairing.snapshot().phones, ())

            with self.running(model_port, self.config(owner)) as restarted:
                new_host = owner.get_nowait()
                context.add_cookies([dict(name=prior_cookie["name"], value=prior_cookie["value"],
                    url=new_host.origin + "/", httpOnly=True, secure=True, sameSite="Strict")])
                page.goto(new_host.origin + "/mobile/chat/", wait_until="domcontentloaded")
                self.assertEqual(self.post(page, BOOTSTRAP_ROUTE, {}, {BOOTSTRAP_HEADER: "v1"}),
                                 (403, phone_evidence.DENIED))
                self.assertEqual(new_host.pairing.snapshot().phones, ())
                self.assertEqual(desktop(restarted.server_port, f"/api/tasks/{key}"), (200, task))
                self.assertEqual(self.thread_history(restarted, self.shared), [
                    ("user", PHONE), ("assistant", _ANSWER), ("user", LOCAL), ("assistant", _ANSWER)])
            self.assertEqual(len(calls()), 2)  # one phone; one ordinary desktop; no task replay
            self.assertEqual(calls()[0][1]["messages"][1:], [{"role": "user", "content": PHONE}])
            self.assertEqual(calls()[1][1]["messages"][-1], {"role": "user", "content": LOCAL})
        with closing(sqlite3.connect(self.db)) as stored:
            self.assertEqual(stored.execute("SELECT count(*) FROM workbench_tasks").fetchone(), (1,))
            self.assertEqual(stored.execute("SELECT count(*) FROM assistant_task_alerts").fetchone(), (1,))


    def _phone_first_scope_browser(self, same_thread):
        from same_title_turn_fixture import exercise, LOCAL, LOCAL_REPLY, PHONE, PHONE_REPLY, PhoneSubmitObservations
        from mobile_first_party_chat import SEND_ROUTE
        stages = PhoneSubmitObservations()

        def interact(host, speak_from_desktop, is_same):
            context, page = self.browser(host, 390)
            self.pair(host, page, context)
            sent = []
            def on_request(req):
                if req.url == host.origin + SEND_ROUTE and req.method == "POST":
                    stages.browser_send()
                    sent.append(req.post_data_json)
            page.on("request", on_request)
            with stages.observe(host._server.chat), page.expect_response(lambda r: r.url == host.origin + SEND_ROUTE) as receipt:
                self.send(page, PHONE)
                speak_from_desktop()
            self.assertEqual(receipt.value.status, 403 if is_same else 200)
            if is_same:
                expect(page.locator("#connection-title")).to_have_text("续聊权限或回复未能确认")
                expect(page.locator("[data-el=reply]")).to_have_text("")
                self.assertNotIn(PHONE_REPLY, page.locator("body").inner_text())
            else:
                expect(page.locator("[data-el=reply]")).to_have_text(PHONE_REPLY)
            for hidden in (LOCAL, LOCAL_REPLY):
                self.assertNotIn(hidden, page.locator("body").inner_text())
            self.assertEqual([(p["thread_id"], p["prompt"]) for p in sent], [(self.shared, PHONE)])
            return sent[0]["operation_id"]
        exercise(self, desktop, BASE, same_thread=same_thread, interact=interact, stages=stages)

    def test_phone_first_late_answer_is_fenced_after_desktop_posts_to_original(self):
        self._phone_first_scope_browser(True)

    def test_phone_first_late_answer_survives_desktop_post_to_same_title_decoy(self):
        self._phone_first_scope_browser(False)

    def test_newer_phone_turn_fences_a_late_legacy_desktop_answer(self):
        started, release = Event(), Event()

        def model(request):
            if request["messages"][-1]["content"] == LOCAL:
                started.set()
                return 200 if release.wait(7) else 503
            return 200

        with _synthetic_provider(model) as (model_port, calls), ThreadPoolExecutor(max_workers=1) as pool:
            owner = Queue()
            with self.running(model_port, self.config(owner)) as httpd:
                host = owner.get_nowait()
                context, page = self.browser(host, 430)
                self.pair(host, page, context)
                desktop_result = pool.submit(desktop, httpd.server_port, BASE + "/" + self.shared,
                                             {"text": LOCAL})
                try:
                    self.assertTrue(started.wait(5))
                    self.send(page, PHONE)
                    expect(page.locator("[data-el=reply]")).to_have_text(_ANSWER)
                finally:
                    release.set()
                code, value = desktop_result.result(timeout=5)
                self.assertEqual((code, value.get("state")), (200, "superseded"))
                self.assertNotIn(PHONE, json.dumps(value, ensure_ascii=False))
                self.assertEqual(self.thread_history(httpd, self.shared), [
                    ("user", LOCAL), ("user", PHONE), ("assistant", _ANSWER)])
            self.assertEqual(len(calls()), 2)

    def test_stop_fences_phone_while_store_is_still_open_and_does_not_persist_late_reply(self):
        started, release = Event(), Event()

        def model(request):
            if request["messages"][-1]["content"] == STOPPED:
                started.set()
                return 200 if release.wait(7) else 503
            return 200

        with _synthetic_provider(model) as (model_port, calls), ThreadPoolExecutor(max_workers=1) as pool:
            owner = Queue()
            with self.running(model_port, self.config(owner)) as httpd:
                host = owner.get_nowait()
                context, page = self.browser(host, 320)
                self.pair(host, page, context)
                self.send(page, STOPPED)
                self.assertTrue(started.wait(5))
                stopped = pool.submit(httpd.shutdown)
                try:
                    poll(host._ready.is_set, lambda active: active is False, wait=2)
                    # This uses the actual owner's still-open app DB after the
                    # transport has latched shut but before its worker drains.
                    active_store = httpd.assistant.store
                    self.assertEqual([row["text"] for row in active_store.history(self.shared)], [STOPPED])
                finally:
                    release.set()
                stopped.result(timeout=5)
            self.assert_down(httpd.server_port)
            self.assert_down(self.port(host))
            self.assertEqual(host.pairing.snapshot().phones, ())
            self.assertEqual(len(calls()), 1)
        with closing(AssistantStore(self.db)) as reopened:
            self.assertEqual([(row["role"], row["text"]) for row in reopened.history(self.shared)],
                             [("user", STOPPED)])

    def test_timed_out_startup_exits_before_sqlite_cleanup_and_allows_real_restart(self):
        opened, release = Event(), Event()
        start_workbench = Workbench.__init__
        prior_runs = len(self._desktop_workers)

        def hold_after_open(workbench, *args, **kwargs):
            start_workbench(workbench, *args, **kwargs)
            opened.set()
            if not release.wait(10):
                workbench.close()
                self.fail("test did not release synthetic startup gate")

        def timed_out_start():
            with self.running(startup_seconds=.05):
                self.fail("a timed-out startup cannot hand ownership to the caller")

        # Pause the actual service after its real SQLite handles are open;
        # never approximate this with a fake ready callback or fake database.
        with patch.object(Workbench, "__init__", new=hold_after_open), ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(timed_out_start)
            try:
                self.assertTrue(opened.wait(STARTUP_SECONDS))
                self.assertEqual(len(self._desktop_workers), prior_runs + 1)
                worker, cancelled = self._desktop_workers[-1]
                self.assertTrue(cancelled.wait(5))
                self.assertTrue(worker.is_alive())
                self._cleanup_workspace()
                self.assertTrue(self.db.is_file(), "cleanup attempted while the SQLite owner was live")
            finally:
                release.set()
            with self.assertRaisesRegex(AssertionError, "readiness before deadline"):
                future.result(timeout=EXIT_SECONDS + 2)
            self.assertFalse(worker.is_alive())

        with self.running() as restarted:
            self.assertEqual(self.thread_history(restarted, self.other), [("user", PRIVATE), ("assistant", OFFLINE)])
            self.assertEqual(desktop(restarted.server_port, "/mobile/chat/")[0], 404)
        self.assert_down(restarted.server_port)
        self._cleanup_workspace()
        self.assertFalse(self.folder.exists(), "joined workers still held the temporary SQLite directory")

    def test_readiness_deadline_stops_a_just_published_real_owner(self):
        actual_queue = Queue
        seen = []

        class DeadlineAtHandoff(actual_queue):
            def get(self, *args, **kwargs):
                # Race the *observer*, not the service. The exact real server
                # has reached on_ready, but the caller has lost the deadline.
                ready = super().get(*args, **kwargs)
                self_test.assertIsNotNone(ready)
                seen.append(ready)
                raise Empty

        self_test = self
        with patch(f"{__name__}.Queue", new=DeadlineAtHandoff):
            with self.assertRaisesRegex(AssertionError, "readiness before deadline"):
                with self.running():
                    self.fail("published service must not escape a timed-out context")
        (owner,) = seen
        worker, cancelled = self._desktop_workers[-1]
        self.assertTrue(cancelled.is_set())
        self.assertFalse(worker.is_alive())
        self.assert_down(owner.server_port)
        with self.running() as restarted:
            self.assertEqual(desktop(restarted.server_port, BOOTSTRAP_ROUTE, {})[0], 404)

    def test_invalid_opt_in_fails_before_opening_workbench_or_mobile_owner(self):
        owner = Queue()
        valid = self.config(owner)
        missing = self.folder / "missing.sqlite"
        encrypted = self.folder / "password-protected.key"
        encrypted.write_bytes(_openssl("pkcs8", "-topk8", "-in", str(self.key), "-v2", "aes-256-cbc",
                                       "-passout", "pass:synthetic-disposable-fixture"))
        if os.name != "nt":
            encrypted.chmod(0o600)
        with patch("server.Workbench", side_effect=AssertionError("invalid mobile config cannot open Workbench")):
            for db, model, config in ((self.db, "synthetic", {"thread_id": self.shared}),
                                      (self.db, None, valid),
                                      (missing, "synthetic", valid),
                                      (self.db, "synthetic", replace(valid, thread_id="a" * 32)),
                                      (self.db, "synthetic", replace(valid, key_file=self.folder / "missing.key")),
                                      (self.db, "synthetic", replace(valid, key_file="relative.key")),
                                      (self.db, "synthetic", replace(valid, key_file=self.cert))):
                with self.subTest(config=type(config).__name__, existing=db.exists(), model=bool(model)):
                    with self.assertRaises(ValueError):
                        serve(db, 0, model, mobile_loopback=config)
            with self.assertRaisesRegex(ValueError, "不会询问 TLS 密钥口令"):
                serve(self.db, 0, "synthetic", mobile_loopback=replace(valid, key_file=encrypted))
            with self.assertRaises(ValueError):
                serve(self.db, 0, "synthetic", "http://example.invalid:11434/v1/chat/completions",
                      mobile_loopback=valid)
        self.assertFalse(missing.exists())
        self.assertTrue(owner.empty())
        self.assertEqual(list(self.folder.glob(".dot-mobile-*")), [])


    def test_local_callback_failure_revokes_phone_and_releases_desktop_owner(self):
        reached = []

        def reject(host):
            reached.append(host)
            # An invite issued by trusted startup still must vanish if the
            # callback cannot complete its handoff.
            self.assertIsNotNone(host.pairing.new_invitation(confirmed=True))
            raise RuntimeError("synthetic local startup callback failed")

        config = replace(self.config(Queue()), on_owner_ready=reject)
        with _synthetic_provider(lambda _request: 200) as (port, calls):
            with self.assertRaisesRegex(RuntimeError, "synthetic local startup callback failed"):
                with self.running(port, config):
                    self.fail("desktop readiness must not be emitted")
            host, = reached
            self.assert_down(self.port(host))
            self.assertEqual(host.pairing.snapshot().phones, ())
            self.assertIsNone(host.pairing.new_invitation(confirmed=True))
            self.assertEqual(calls(), ())
        with self.running() as restarted:
            self.assertEqual(self.thread_history(restarted, self.shared), [])


class FixtureDiagnosticTests(unittest.TestCase):
    def test_exit_failure_names_both_samples_without_disclosing_private_values(self):
        # No TLS, sockets, database, model, or long deadline for this control.
        entered, release = Event(), Event()
        fixture = DesktopFirstPartyMobileTLS()
        fixture._desktop_workers = []
        fixture.db = "PRIVATE synthetic workspace name"
        test = self

        class ExpireAfterEntry(Queue):
            def get(self, *args, **kwargs):
                test.assertTrue(entered.wait(5))
                raise Empty

        def hold(*args, **kwargs):
            entered.set()
            release.wait(5)

        try:
            with patch(f"{__name__}.serve", new=hold), patch(f"{__name__}.Queue", new=ExpireAfterEntry), \
                    patch(f"{__name__}.EXIT_SECONDS", new=0):
                with self.assertRaises(AssertionError) as caught, fixture.running():
                    self.fail("the blocked owner must not publish")
            self.assertEqual(str(caught.exception), "ordinary desktop service did not exit; SQLite fixture retained; "
                             "readiness_sample=unclassified; exit_sample=unclassified; published=no")
            self.assertIn("readiness before deadline", str(caught.exception.__context__))
        finally:
            release.set()
            for worker, _ in fixture._desktop_workers:
                worker.join(5)
                self.assertFalse(worker.is_alive())


if __name__ == "__main__":
    unittest.main()
