"""Actual private HTTP diagnostics, no Edge/product acceptance substituted."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stdout
from io import StringIO
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch
from threading import Event

from evidence.browser.manual_create_fault import hold_create_reply, observe_manual_create
from server import Handler
from test_proposal_http import request
from test_task_alerts import running_httpd


class ManualCreateFaultTraceTests(TestCase):
    def fixture(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "private.sqlite"
        return path, self.enterContext(running_httpd(path))

    def test_real_existing_same_title_fault_is_unchanged_and_silent_on_success(self):
        _, service = self.fixture()
        store, title = service.assistant.store, "Private synthetic same name"
        old = store.new_thread(title)
        with redirect_stdout(StringIO()) as output, observe_manual_create(service) as trace, \
                hold_create_reply(service, title, old["id"], "old_row") as (release, phases):
            release.set()
            self.assertEqual(request(service.server_port, "/api/assistant/threads", {"title": title}),
                             (200, {"id": old["id"], "title": title}))
            self.assertEqual(phases, ["committed", "old_row"])
            self.assertRegex(trace.commit.snapshot(), r"^commit returned, commit_ms=\d+$")
            # Response can cross the socket before handler's finally;
            # the earlier dispatch and store phases must already be exact.
            self.assertEqual([n for n, _ in trace.events][:5],
                             ["handler-enter", "assistant-dispatch-enter", "store-create-enter",
                              "store-create-exit", "assistant-dispatch-exit"])
        self.assertEqual(output.getvalue(), "")
        self.assertEqual(len(store.threads()), 2)

    def test_admitted_create_keeps_503_if_commit_outlives_fault_scope(self):
        path, service = self.fixture()
        store, title = service.assistant.store, "Synthetic duplicate"
        old = store.new_thread(title)
        # A real independent reader holds COMMIT. This is a control, not
        # evidence that the Windows incident involved a SQLite reader.
        with closing(sqlite3.connect(path)) as reader, ThreadPoolExecutor(max_workers=1) as pool:
            reader.execute("BEGIN")
            reader.execute("SELECT id FROM assistant_threads").fetchall()
            try:
                with observe_manual_create(service) as trace, hold_create_reply(
                        service, title, old["id"], "unavailable") as (_, phases):
                    create = pool.submit(request, service.server_port, "/api/assistant/threads",
                                         {"title": title})
                    until = monotonic() + 2
                    while not trace.commit.snapshot().startswith("inside commit;") and monotonic() < until:
                        sleep(.005)
                    self.assertTrue(trace.commit.snapshot().startswith("inside commit;"))
                    self.assertFalse(create.done())
                    self.assertEqual(phases, [])
                # In the browser test a failing UI assertion unwinds both
                # scopes without waiting for this worker or repeating its POST.
            finally:
                reader.rollback()
            self.assertEqual(create.result(3), (503, {"error": "Synthetic late 503"}))
            self.assertEqual(phases, ["committed", "unavailable"])
        rows = store.threads()
        self.assertEqual(len(rows), 2)
        self.assertEqual([r["title"] for r in rows], [title, title])
        self.assertEqual(len({r["id"] for r in rows}), 2)
        # A *separate* explicit request after scope exit has no injected fault.
        self.assertEqual(request(service.server_port, "/api/assistant/threads", {"title": title})[0], 200)
        self.assertEqual(phases, ["committed", "unavailable"])

    def test_unobserved_dispatch_never_claims_a_store_or_lock_cause(self):
        _, service = self.fixture()
        entered, release, original = Event(), Event(), Handler.parse_request
        def hold(handler):
            entered.set()
            if not release.wait(5):
                raise AssertionError("fixture did not release parse")
            return original(handler)
        with ThreadPoolExecutor(max_workers=1) as pool, patch.object(Handler, "parse_request", hold), \
                observe_manual_create(service) as trace:
            future = pool.submit(request, service.server_port, "/api/assistant/threads", {"title": "Private"})
            try:
                self.assertTrue(entered.wait(2))
                note = trace.failure_note(["requested"])
                self.assertIn("browser phases: requested", note)
                self.assertIn("server phases: not observed", note)
                self.assertIn("handler not observed", note)
                self.assertIn("operation not entered", note)
                self.assertIn("not lock ownership", note)
                self.assertFalse(future.done())
            finally:
                release.set()
            self.assertEqual(future.result(3)[0], 200)
        self.assertEqual(len(service.assistant.store.threads()), 1)

    def test_real_same_service_read_snapshot_keeps_one_create_inside_commit(self):
        path, service = self.fixture()
        other_path, foreign = self.fixture()
        own_entered, own_release = Event(), Event()
        frem, frel = Event(), Event()
        def held_tasks(workbench, ready, release):
            with workbench.lock:
                workbench.db.execute("BEGIN")
                try:
                    workbench.db.execute("SELECT id FROM workbench_tasks").fetchall()
                    ready.set()
                    if not release.wait(6):
                        raise AssertionError("fixture failed to release read")
                    return {"tasks": []}
                finally:
                    workbench.db.rollback()
        store, title = service.assistant.store, "Private synthetic same name"
        old = store.new_thread(title)
        with ThreadPoolExecutor(max_workers=3) as pool, \
                patch.object(service.workbench, "tasks", side_effect=lambda:held_tasks(service.workbench,own_entered,own_release)), \
                patch.object(foreign.workbench, "tasks", side_effect=lambda:held_tasks(foreign.workbench,frem,frel)), \
                observe_manual_create(service) as trace, \
                hold_create_reply(service,title,old["id"],"old_row") as (reply_release,phases):
            local_read=pool.submit(request,service.server_port,"/api/tasks")
            foreign_read=pool.submit(request,foreign.server_port,"/api/tasks")
            try:
                self.assertTrue(own_entered.wait(2))
                self.assertTrue(frem.wait(2))
                create=pool.submit(request,service.server_port,"/api/assistant/threads",{"title":title})
                deadline=monotonic()+2
                while not trace.commit.snapshot().startswith("inside commit;") and monotonic()<deadline:
                    sleep(.005)
                note=trace.failure_note(["requested"])
                self.assertIn("inside commit; cause unknown",note)
                self.assertIn("handler-enter=",note)
                self.assertIn("assistant-dispatch-enter=",note)
                self.assertIn("store-create-enter=",note)
                self.assertEqual(note.count("GET:tasks"),1)
                self.assertIn("not lock ownership",note)
                for sensitive in (str(path),str(other_path),title,str(service.server_port),str(foreign.server_port),"/api/tasks"):
                    self.assertNotIn(sensitive,note)
                self.assertEqual(phases,[])
                self.assertFalse(create.done())
                own_release.set();reply_release.set()
                self.assertEqual(local_read.result(3),(200,{"tasks":[]}))
                self.assertEqual(create.result(3),(200,{"id":old["id"],"title":title}))
                self.assertEqual(phases,["committed","old_row"])
                self.assertFalse(foreign_read.done())
            finally:
                own_release.set();reply_release.set();frel.set()
            self.assertEqual(foreign_read.result(3),(200,{"tasks":[]}))
        self.assertEqual(len(store.threads()),2)
        self.assertEqual(foreign.assistant.store.threads(),[])
