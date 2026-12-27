"""Ordinary real Tk/HTTP/SQLite continuation after another client receives a batch."""
from contextlib import contextmanager
from hashlib import sha256
import base64
import gc
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from assistant_desktop import AssistantAPI, BASE, thread_path, read_chat_attachments
from evidence.office.docx_fixture import document
from test_attachment_typed_field import book, cols
import test_native_chat_attachments as native_fixture
from test_native_chat_attachments import RecordingAPI
from test_task_alerts import running_service
from windows_launcher import InstalledWindow


class NativeResumeCurrentVisit(TestCase):
    root = native_fixture.TestNativeChatAttachments.root
    pump = native_fixture.TestNativeChatAttachments.pump
    close = native_fixture.TestNativeChatAttachments.close

    @staticmethod
    def originals(home):
        # Fresh mixed-format originals, never documents obtained from a person.
        names = ("台账.txt", "交接.docx", "清单.xlsx")
        data = ("负责人：合成值甲\r\n".encode(), document("记录", "负责人：合成值乙"),
                book(cols(2, "负责人", "合成值丙"))[1])
        paths = []
        for name, raw in zip(names, data):
            path = home / name
            path.write_bytes(raw)
            paths.append(path)
        items = read_chat_attachments(paths, ())
        return tuple(paths), items

    @staticmethod
    def upload(control, task, request, index, item):
        return control.request(control.path(task) + "/files", {
            "event_id": f"{request}:{index}", "filename": item.filename,
            "data": base64.b64encode(item.data).decode("ascii")}, source_preview=True)

    @contextmanager
    def delayed_resume(self, root, app, api, owner):
        """Delay the delivery of exactly one real stale metadata GET, not DB state."""
        entered, release, one = Event(), Event(), Lock()
        calls, results = [], []
        path = thread_path(owner) + "/attachment-batches"
        original = api.request

        def read(route, data=None, *, source_preview=False):
            result = original(route, data, source_preview=source_preview)
            if data is None and route == path:
                calls.append(route)
                if one.acquire(blocking=False):
                    results.append(result)
                    entered.set()
                    if not release.wait(25):
                        raise AssertionError("real resume reply not released")
            return result

        with patch.object(api, "request", new=read):
            try:
                app.load_chat_attachment_links(owner)
                self.pump(root, entered.is_set)
                yield release, calls, results
            finally:
                release.set()
                self.pump(root, lambda: not app.active)

    def run_completed_elsewhere(self, *, switch, partial=False):
        root, app = self.root(), None
        try:
            with TemporaryDirectory() as folder, patch("server.ask_model", side_effect=AssertionError) as model:
                home = Path(folder)
                db, request = home / "resume.sqlite", uuid4().hex
                paths, items = self.originals(home)
                with running_service(db) as port:
                    control = AssistantAPI(port)
                    foreign, owner = (control.request(BASE + "/threads", {"title": "同名混合任务"})["id"]
                                      for _ in range(2))
                    task = control.request(thread_path(owner) + "/attachment-batches", {
                        "request_id": request, "instruction": "这三份附件的负责人都是谁？",
                        "expected": 3, "files": [item.manifest for item in items]},
                        source_preview=True)["batch_id"]
                    self.assertEqual(self.upload(control, task, request, 0, items[0])["ready"], 1)

                # Cold service restart preserves the real unfinished mixed task.
                with running_service(db) as port:
                    api, control = RecordingAPI(port), AssistantAPI(port)
                    app = InstalledWindow(root, api)
                    self.pump(root, lambda: app.chat_id == owner and not app.active and
                              app.attachment_resume.winfo_viewable())
                    self.assertEqual(app.attachment_resume_rows[owner][0].received, 1)
                    app.compose.insert("1.0", "不要丢失的另一件事草稿")
                    with self.delayed_resume(root, app, api, owner) as (release, calls, snapshots):
                        old, = snapshots[0]["batches"]
                        self.assertEqual((old["task_id"], old["received"]), (task, 1))
                        self.pump(root, lambda: ("attachment-links", owner) not in app.active)
                        # An independent client finishes the exact existing task.
                        for i in ((1,) if partial else (1, 2)):
                            self.upload(control, task, request, i, items[i])
                        expected = "collecting" if partial else "complete"
                        end = monotonic() + 8
                        while monotonic() < end and control.task(task)["state"] != expected:
                            sleep(.01)
                        complete = control.task(task)
                        self.assertEqual((complete["ready"], complete["state"]), (2 if partial else 3, expected))
                        if switch:
                            app.activate(foreign)
                            self.pump(root, lambda: app.chat_id == foreign and
                                      not any(key != ("attachment-resumes", owner) for key in app.active))
                            self.assertFalse(app.attachment_resume.winfo_viewable())
                            app.compose.insert("1.0", "不相关同名会话的草稿")
                            app.activate(owner)
                        else:
                            app.load_chat_attachment_links(owner)
                        self.pump(root, lambda: app.attachment_history_rows == ((task, expected),)
                                  and ("attachment-links", owner) not in app.active)
                        release.set()
                        self.pump(root, lambda: not app.active)
                        # No extra manual refresh/tick or file selection after
                        # receiving a newer exact mixed-task receipt from service.
                        if partial:
                            self.assertGreaterEqual(len(calls), 2, "coalesced progress must obtain a replacement receipt")
                            current, = app.attachment_resume_rows[owner]
                            self.assertEqual(current.received, 2)
                            self.assertEqual(current.missing, ((items[2].filename, items[2].sha256),))
                            self.assertTrue(app.attachment_resume.winfo_viewable())
                        else:
                            self.assertFalse(app.attachment_resume.winfo_viewable(),
                                "completed mixed task resurrected stale native resume action")
                            self.assertNotIn(owner, app.attachment_resume_rows)
                        self.assertEqual(app.compose.get("1.0","end-1c"), "不要丢失的另一件事草稿")
                        if switch:
                            self.assertGreaterEqual(len(calls), 2,
                                "a new visit coalesced its exact resume read with the old visit")
                    if partial:
                        # The actual ordinary resume chooser offers only the
                        # one remaining XLSX original. Never ask the person to
                        # select the DOCX already received by the other client.
                        with patch("tkinter.filedialog.askopenfilenames", return_value=(str(paths[2]),)) as chooser,                              patch("tkinter.messagebox.askyesno", return_value=True) as review:
                            app.attachment_resume.invoke()
                            self.pump(root, lambda: not app.active and
                                      app.attachment_history_rows == ((task, "complete"),))
                            chooser.assert_called_once()
                            self.assertIn(items[2].filename, chooser.call_args.kwargs["title"])
                            review.assert_called_once()
                            self.assertIn(items[2].filename, review.call_args.args[1])
                            self.assertNotIn(items[1].filename, review.call_args.args[1])
                        self.assertEqual([(route, data["event_id"]) for route, data, _ in api.writes],
                                         [(api.path(task) + "/files", request + ":2")])
                        complete = control.task(task)
                        self.assertEqual((complete["state"], complete["ready"]), ("complete", 3))
                        self.assertEqual(app.compose.get("1.0", "end-1c"), "不要丢失的另一件事草稿")
                    app.attachment_history_button.invoke()
                    app.attachment_read.invoke()
                    self.pump(root, lambda: not app.active)
                    card = app.attachment_card.get("1.0","end-1c")
                    self.assertIn("原件清单（3 份）", card)
                    for i, item in enumerate(items, 1):
                        self.assertIn(f"附件 {i} · {item.filename} · {item.sha256[:12]}", card)
                    self.assertEqual(complete["result"]["files"], [item.manifest for item in items])
                    self.assertEqual(len(control.tasks()), 1)
                    self.assertEqual(control.request(thread_path(foreign) + "/task-links")["tasks"], [])
                    if not partial:
                        self.assertEqual(api.writes, [], "passive native status correction must not upload or create")
                    if switch:
                        app.activate(foreign)
                        self.pump(root, lambda: not app.active)
                        self.assertEqual(app.compose.get("1.0","end-1c"), "不相关同名会话的草稿")
                    self.assertEqual(control.request(thread_path(owner))["messages"], [])
                    model.assert_not_called()
        finally:
            self.close(root, app)
            root = app = None
            gc.collect()

    def test_stale_old_visit_read_cannot_revive_completed_task(self):
        self.run_completed_elsewhere(switch=True)

    def test_same_visit_delayed_read_does_not_offer_completed_task(self):
        self.run_completed_elsewhere(switch=False)

    def test_coalesced_same_visit_progress_only_asks_for_still_missing_xlsx(self):
        self.run_completed_elsewhere(switch=False, partial=True)
