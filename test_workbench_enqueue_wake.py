"""A durable queue's wake must not be consumed by its own receipt lock."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest import TestCase
from unittest.mock import patch

from evidence.office.docx_fixture import QUERY, document
from server import Workbench
from test_docx_evidence import finish, item

DOCS = (
    document("编号：北", "负责人：北组"),
    document("编号：南", "", "负责人：南组"),
    document("编号：复核", "", "负责人：南组"),
)
MANIFEST = [{"filename": "交接.docx", "sha256": sha256(raw).hexdigest()} for raw in DOCS]


class EnqueueWakeTests(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "wake.sqlite"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no model")))
        self.addCleanup(model.assert_not_called)
        self.work = Workbench(self.path, _defer_worker=True)
        self.addCleanup(self.close_work)

    def close_work(self):
        if not self.work.stop.is_set():
            self.work.close()

    def collecting(self, expected=3, instruction=QUERY):
        key = self.work.new({"instruction": instruction, "expected": expected})["batch_id"]
        for index, raw in enumerate(DOCS[:2], 1):
            self.assertEqual(self.work.upload(key, item("交接.docx", raw, index))["state"], "collecting")
        return key

    def observe_worker(self):
        # A real Event.wait and real worker: no fabricated claim or override
        # of SQLite's lock acquisition, queue selection or settle result.
        work = self.work
        idle, settled, executions = Event(), Event(), []
        wait, process, settle = work.wake.wait, work._process, work._settle_terminal

        def waiting(timeout):
            idle.set()
            return wait(timeout)

        def processing(key, scope):
            executions.append(key)
            return process(key, scope)

        def settling(*args):
            result = settle(*args)
            settled.set()
            return result

        work.wake.wait, work._process, work._settle_terminal = waiting, processing, settling
        work.worker.start()
        self.assertTrue(idle.wait(5))
        return settled, executions

    def stored(self, key):
        with closing(sqlite3.connect(self.path)) as read:
            return (
                read.execute("SELECT b.state,w.outcome FROM batches b JOIN workbench_tasks w ON w.id=b.id "
                             "WHERE b.id=?", (key,)).fetchone(),
                read.execute("SELECT COUNT(*) FROM files WHERE batch_id=?", (key,)).fetchone()[0],
            )

    def hold_receipt(self, action, *, raises=False, after_commit=None, shutdown=False, wakes=1):
        work = self.work
        entered, release = Event(), Event()
        real_status, real_set = work.status, work.wake.set
        observed, signals = [], []

        def set_wake():
            signals.append(1)
            return real_set()

        def status(key):
            receipt = real_status(key)
            if not entered.is_set():
                observed.append(receipt)
                entered.set()
                if not release.wait(15):
                    raise AssertionError("fixture never released original receipt")
                if raises:
                    raise RuntimeError("synthetic receipt read failure")
            return receipt

        with (patch.object(work, "status", status), patch.object(work.wake, "set", set_wake),
              ThreadPoolExecutor(max_workers=1) as executor):
            pending = executor.submit(action)
            try:
                self.assertTrue(entered.wait(10))
                receipt, = observed
                # status() has actually returned a committed receipt but the
                # outer writer still owns the lock. Its signal must not yet
                # have been exposed to the worker.
                self.assertEqual(signals, [], "wake was signalled before receipt lock release")
                if after_commit is not None:
                    after_commit(receipt)
                if shutdown:
                    # close on the owning thread. Release the receipt only
                    # once stop is set, so the old worker cannot execute it.
                    release_on_stop = Thread(target=lambda: (work.stop.wait(10), release.set()))
                    release_on_stop.start()
                    try:
                        work.close()
                    finally:
                        release_on_stop.join(10)
            finally:
                release.set()
            if raises:
                with self.assertRaisesRegex(RuntimeError, "synthetic receipt read failure"):
                    pending.result(10)
            else:
                self.assertEqual(pending.result(10), receipt)
            self.assertEqual(len(signals), wakes + int(shutdown))  # stop wake is separate
        return receipt

    def assert_finished(self, key, settled, executions):
        self.assertTrue(settled.wait(8))
        result = self.work.status(key)
        self.assertEqual(result["state"], "complete")
        self.assertEqual(result["result"]["mode"], "literal-fields")
        self.assertEqual(result["result"]["files"], MANIFEST)
        self.assertEqual(executions, [key])
        with closing(sqlite3.connect(self.path)) as read:
            self.assertEqual(read.execute("SELECT outcome FROM assistant_task_alerts WHERE task_id=?",
                                          (key,)).fetchall(), [("complete",)])
        return result

    def test_same_name_word_final_upload_wakes_only_after_exact_receipt(self):
        key = self.collecting()
        settled, executions = self.observe_worker()

        def persisted(receipt):
            self.assertEqual(receipt["batch_id"], key)
            self.assertEqual(receipt["ready"], 3)
            self.assertEqual(self.stored(key), (("queued", None), 3))
            self.assertEqual(executions, [])

        self.hold_receipt(lambda: self.work.upload(key, item("交接.docx", DOCS[2], 3)), after_commit=persisted)
        result = self.assert_finished(key, settled, executions)
        self.assertEqual([(s["attachment"], s["paragraph"], s["quote"])
                          for s in result["result"]["word_citations"]["sources"]],
                         [(1, 2, "负责人：北组"), (2, 3, "负责人：南组"), (3, 3, "负责人：南组")])

    def test_manual_start_still_notifies_after_post_commit_receipt_error(self):
        key = self.collecting(expected=None)
        self.work.upload(key, item("交接.docx", DOCS[2], 3))
        settled, executions = self.observe_worker()
        self.hold_receipt(lambda: self.work.start(key), raises=True,
                          after_commit=lambda _: self.assertEqual(self.stored(key), (("queued", None), 3)))
        self.assert_finished(key, settled, executions)

    def test_collecting_and_text_creation_receipts_do_not_spend_wake_under_lock(self):
        self.work.model = "synthetic-unused"
        for expected in (None, 3, 0):
            with self.subTest(expected=expected):
                def persisted(receipt):
                    state = "queued" if expected == 0 else "collecting"
                    self.assertEqual(receipt["state"], state)
                    self.assertEqual(self.stored(receipt["batch_id"]), ((state, None), 0))

                # No worker is started for the model-requiring text task.
                payload = {"instruction": "Synthetic new task", "expected": expected}
                self.hold_receipt(lambda: self.work.new(payload), after_commit=persisted,
                                  wakes=int(expected == 0))

    def test_word_check_child_wakes_only_after_receipt(self):
        source = self.collecting(instruction="请总结这批 Word 文档，并推断交接风险")
        self.work.upload(source, item("交接.docx", DOCS[2], 3))
        settled, executions = self.observe_worker()
        self.assertTrue(settled.wait(8))
        self.assertTrue(finish(self.work, source)["word_check_available"])
        settled.clear()
        executions.clear()

        def persisted(receipt):
            self.assertEqual(receipt["word_check_source"], source)
            self.assertNotEqual(receipt["batch_id"], source)
            self.assertEqual(self.stored(receipt["batch_id"]), (("queued", None), 3))

        receipt = self.hold_receipt(lambda: self.work.word_check(source, {"field": "负责人", "files": MANIFEST}),
                                    after_commit=persisted)
        self.assert_finished(receipt["batch_id"], settled, executions)
        self.assertEqual(len(self.work.tasks()["tasks"]), 2)

    def test_shutdown_preserves_queued_batch_for_offline_restart_without_replay(self):
        key = self.collecting()
        _, executions = self.observe_worker()
        self.hold_receipt(lambda: self.work.upload(key, item("交接.docx", DOCS[2], 3)),
                          after_commit=lambda _: self.assertEqual(self.stored(key), (("queued", None), 3)),
                          shutdown=True)
        self.assertFalse(self.work.worker.is_alive())
        self.assertEqual(executions, [])
        self.assertEqual(self.stored(key), (("queued", None), 3))
        with closing(Workbench(self.path)) as reopened:
            self.assertEqual(finish(reopened, key)["result"]["files"], MANIFEST)
        with closing(sqlite3.connect(self.path)) as read:
            self.assertEqual(read.execute("SELECT outcome FROM assistant_task_alerts WHERE task_id=?",
                                          (key,)).fetchall(), [("complete",)])


class CollectingCreationHTTPTests(TestCase):
    def test_new_collectors_do_not_wake_workers_but_upload_and_start_still_run(self):
        from test_task_alerts import TaskAlertsTests, running_httpd

        db = Path(self.enterContext(TemporaryDirectory())) / "ordinary.sqlite"
        service = self.enterContext(running_httpd(db))
        port, api = service.server_port, TaskAlertsTests()
        work = service.workbench
        with patch.object(work.wake, "set", wraps=work.wake.set) as wake:
            # Different requests on the ordinary 5s HTTP path; the real queue
            # and scheduler continue running. Count signals, not wall time.
            with ThreadPoolExecutor(max_workers=2) as pool:
                manual, exact = list(pool.map(lambda n: api.new_task(port, expected=n), (None, 1)))
            self.assertEqual(wake.call_count, 0)
            with closing(sqlite3.connect(db)) as dbread:
                self.assertEqual(dict(dbread.execute("SELECT id,state FROM batches")),
                                 {manual: "collecting", exact: "collecting"})
                self.assertEqual(dbread.execute("SELECT COUNT(*) FROM outbox").fetchone(), (0,))
            self.assertEqual(api.upload(port, manual)["state"], "collecting")
            before = wake.call_count
            self.assertEqual(api.upload(port, exact)["state"], "queued")
            self.assertEqual(wake.call_count, before + 1)
            self.assertEqual(api.request(port, "/api/tasks/" + manual + "/start", {})["state"], "queued")
            self.assertEqual(wake.call_count, before + 2)
            for key in (exact, manual):
                self.assertEqual(api.outcome(port, key, "complete")["batch_id"], key)
            self.assertCountEqual([r["task_id"] for r in api.alerts(port)], [exact, manual])

    def test_same_name_partial_uploads_remain_collecting_without_consumer_signals(self):
        """Ordinary scheduler and HTTP server, including a dismissed task across exits."""
        from test_task_alerts import TaskAlertsTests, running_httpd

        db = Path(self.enterContext(TemporaryDirectory())) / "ordinary-word.sqlite"
        api = TaskAlertsTests()
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no model")))
        self.addCleanup(model.assert_not_called)

        with running_httpd(db) as first:
            port = first.server_port
            earlier = api.new_task(port, expected=1)
            api.upload(port, earlier)
            result = api.outcome(port, earlier, "complete")["result"]
            old_alert, = api.alerts(port)

        with running_httpd(db) as second:
            port = second.server_port
            self.assertEqual(api.alerts(port), [old_alert])
            api.request(port, "/api/assistant/alerts", {"id": old_alert["id"], "dismiss": True})
            self.assertEqual(api.alerts(port), [])

        with running_httpd(db) as service:
            port, work = service.server_port, service.workbench
            self.assertEqual(api.alerts(port), [])
            self.assertEqual(api.outcome(port, earlier, "complete")["result"], result)
            with (patch.object(work.wake, "set", wraps=work.wake.set) as wake,
                  patch.object(work, "_process", wraps=work._process) as process):
                for expected in (3, None):
                    with self.subTest(expected=expected):
                        before = wake.call_count
                        key = api.new_task(port, QUERY, expected)
                        path = "/api/tasks/" + key
                        self.assertEqual(wake.call_count, before)

                        for index, raw in enumerate(DOCS, 1):
                            body = item("交接.docx", raw, index)
                            row = api.request(port, path + "/files", body)
                            queued = expected is not None and index == expected
                            self.assertEqual((row["ready"], row["state"]),
                                             (index, "queued" if queued else "collecting"))
                            if not queued:
                                # Same duplicate/rejected conflicting original cannot
                                # enqueue or wake before the batch is complete.
                                self.assertEqual(api.request(port, path + "/files", body), row)
                                conflict = item("交接.docx", DOCS[(index + 1) % len(DOCS)], index)
                                api.request(port, path + "/files", conflict, 400)
                                with closing(sqlite3.connect(db)) as persisted:
                                    self.assertEqual(persisted.execute(
                                        "SELECT COUNT(*) FROM files WHERE batch_id=?", (key,)
                                    ).fetchone(), (index,))
                                    self.assertEqual(persisted.execute(
                                        "SELECT COUNT(*) FROM outbox WHERE batch_id=?", (key,)
                                    ).fetchone(), (0,))
                                self.assertEqual(wake.call_count, before, "collector signalled consumer")
                                self.assertFalse(any(a.args[0] == key for a in process.call_args_list))

                        if expected is None:
                            self.assertEqual(api.request(port, path + "/start", {})["state"], "queued")
                        self.assertEqual(wake.call_count, before + 1)
                        end = api.outcome(port, key, "complete")
                        self.assertEqual(end["result"]["mode"], "literal-fields")
                        self.assertEqual(end["result"]["files"], MANIFEST)
                        self.assertEqual([(s["attachment"], s["paragraph"], s["quote"])
                                          for s in end["result"]["word_citations"]["sources"]],
                                         [(1, 2, "负责人：北组"), (2, 3, "负责人：南组"),
                                          (3, 3, "负责人：南组")])
                        # Preserve the existing positive duplicate receipt/wake
                        # for an already queued/processed batch, without reprocessing.
                        self.assertEqual(api.request(port, path + "/files",
                                                     item("交接.docx", DOCS[2], 3)), end)
                        self.assertEqual(wake.call_count, before + 2)
                        self.assertEqual(api.outcome(port, key, "complete"), end)
                        self.assertEqual(sum(a.args[0] == key for a in process.call_args_list), 1)
                        self.assertEqual(sum(a["task_id"] == key for a in api.alerts(port)), 1)
                        with closing(sqlite3.connect(db)) as persisted:
                            self.assertEqual(persisted.execute(
                                "SELECT COUNT(*) FROM outbox WHERE batch_id=?", (key,)
                            ).fetchone(), (1,))
                self.assertFalse(any(a["task_id"] == earlier for a in api.alerts(port)))
