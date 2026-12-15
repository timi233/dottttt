"""Native Tk resume of an exact original attachment task after restart."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import base64
import gc

from assistant_desktop import (AssistantAPI, BASE, ClientError, chat_attachment_resumes,
                               read_chat_attachments, resume_chat_attachments, thread_path)
from test_native_chat_attachments import RecordingAPI
import test_native_chat_attachments as existing_tk
from test_task_alerts import running_service
from windows_launcher import InstalledWindow


def manifest(*values):
    return [{"filename": "same.txt", "sha256": sha256(value).hexdigest()} for value in values]


def register(api, thread, values, instruction):
    request = {"request_id": "e" * 32, "instruction": instruction, "expected": len(values),
               "files": manifest(*values)}
    return api.request(thread_path(thread) + "/attachment-batches", request, source_preview=True)["batch_id"]


def upload(api, task_id, i, value):
    return api.request(api.path(task_id) + "/files", {
        "event_id": "e" * 32 + f":{i}", "filename": "same.txt",
        "data": base64.b64encode(value).decode("ascii"),
    }, source_preview=True)


class ResumeSchema(TestCase):
    def test_rejects_invalid_or_ambiguous_recovery_metadata(self):
        valid = {"task_id": "b" * 32, "request_id": "e" * 32, "files": manifest(b"data", b"more"),
                 "instruction": "compare", "received": 1}

        class Fake:
            rows = [valid]
            def request(self, path):
                if not path.endswith("/attachment-batches"):
                    raise AssertionError(path)
                return {"batches": self.rows}

        api = Fake()
        self.assertEqual(chat_attachment_resumes(api, "a" * 32)[0].missing,
                         (("same.txt", sha256(b"more").hexdigest()),))
        for invalid in (None, [valid] * 2, [dict(valid, received=True)], [dict(valid, received=2)],
                        [dict(valid, files=manifest(b"data") * 9)], [dict(valid, records=[])],
                        [dict(valid, files=[{"filename": "../a.txt", "sha256": "0" * 64}])],
                        [dict(valid, files=[{"filename": "same.txt", "sha256": "x" * 64}])]):
            with self.subTest(invalid=invalid), self.assertRaises(ClientError):
                api.rows = invalid
                chat_attachment_resumes(api, "a" * 32)

    def test_progress_changed_since_confirmation_does_not_upload(self):
        class Fake:
            records = []
            def request(self, path, data=None):
                self.records.append((path, data))
                if data is not None:
                    raise AssertionError("unexpected upload")
                return {"batches": self.rows}

        a, b, c = b"one", b"two", b"three"
        api = Fake()
        api.rows = [{"task_id": "b" * 32, "request_id": "e" * 32, "files": manifest(a, b, c),
                     "instruction": "compare", "received": 1}]
        candidate, = chat_attachment_resumes(api, "a" * 32)
        api.rows[0]["received"] = 2
        with TemporaryDirectory() as directory:
            home = Path(directory)
            p = home / "b"
            q = home / "c"
            for path, value in ((p, b), (q, c)):
                path.mkdir()
                (path / "same.txt").write_bytes(value)
            chosen = read_chat_attachments((p / "same.txt", q / "same.txt"), ())
            with self.assertRaisesRegex(ClientError, "进度已变化"):
                resume_chat_attachments(api, candidate, chosen)
        self.assertEqual(len(api.records), 2)
        self.assertTrue(all(payload is None for _, payload in api.records))


class NativeChatResume(TestCase):
    # Reuse fixture-only Tk entry/wait/release functions, not its TestCase tests.
    root = existing_tk.TestNativeChatAttachments.root
    pump = existing_tk.TestNativeChatAttachments.pump
    close = existing_tk.TestNativeChatAttachments.close
    pick = existing_tk.TestNativeChatAttachments.pick

    def test_native_reopen_exact_thread_confirm_only_remaining_after_wrong_and_declined(self):
        root, app = self.root(), None
        try:
            with TemporaryDirectory() as directory:
                home = Path(directory)
                db = home / "resume.sqlite"
                names = ("甲", "乙", "丙")
                values = tuple(f"负责人：{name}\n".encode() for name in names)
                paths = []
                for i, value in enumerate((*values, b"changed by accident")):
                    folder = home / str(i)
                    folder.mkdir()
                    path = folder / "same.txt"
                    path.write_bytes(value)
                    paths.append(path)
                unrelated = home / "new.txt"
                unrelated.write_text("这是一条新草稿", encoding="utf-8")
                instruction = "每份附件的负责人是谁？"
                with running_service(db) as port:
                    control = AssistantAPI(port)
                    other = control.request(BASE + "/threads", {"title": "同名"})["id"]
                    owner = control.request(BASE + "/threads", {"title": "同名"})["id"]
                    task_id = register(control, owner, values, instruction)
                    self.assertEqual(upload(control, task_id, 0, values[0])["ready"], 1)

                with running_service(db) as port:
                    api = RecordingAPI(port)
                    control = AssistantAPI(port)
                    app = InstalledWindow(root, api)
                    root.geometry("700x500")
                    self.pump(root, lambda: app.chat_id == owner and not app.active
                              and app.attachment_resume.winfo_manager())
                    self.assertEqual(app.attachment_resume_rows[owner][0].task_id, task_id)
                    self.assertEqual(app.attachment_resume_rows[owner][0].received, 1)
                    self.assertEqual(api.writes, [])
                    self.assertFalse(app.attachment_link.winfo_manager())

                    app.activate(other)
                    self.pump(root, lambda: not app.active)
                    self.assertFalse(app.attachment_resume.winfo_manager())
                    app.compose.insert("1.0", "不相关会话")
                    app.activate(owner)
                    self.pump(root, lambda: not app.active)
                    app.compose.insert("1.0", "这一条新草稿不要清除")
                    self.pick(root, app, unrelated)

                    for wrong in ((paths[3], paths[2]), (paths[2], paths[1])):
                        with patch("tkinter.filedialog.askopenfilenames", return_value=tuple(map(str, wrong))) as picker, \
                                patch("tkinter.messagebox.askyesno") as confirm:
                            app.attachment_resume.invoke()
                            self.pump(root, lambda: not app.active)
                            picker.assert_called_once()
                            confirm.assert_not_called()
                        self.assertIn("不符", app.status.get())
                        self.assertEqual(api.writes, [])
                        self.assertEqual(control.task(task_id)["ready"], 1)

                    missing = tuple(map(str, paths[1:3]))
                    with patch("tkinter.filedialog.askopenfilenames", return_value=missing), \
                            patch("tkinter.messagebox.askyesno", return_value=False) as declined:
                        app.attachment_resume.invoke()
                        self.pump(root, lambda: not app.active)
                        declined.assert_called_once()
                    self.assertEqual(api.writes, [])
                    self.assertEqual(control.task(task_id)["ready"], 1)

                    with patch("tkinter.filedialog.askopenfilenames", side_effect=[missing[:1], missing[1:]]) as picker, \
                            patch("tkinter.messagebox.askyesno", side_effect=[True, True]) as accepted:
                        app.attachment_resume.invoke()
                        self.pump(root, lambda: not app.active and not app.attachment_resume_rows.get(owner))
                        self.assertEqual(picker.call_count, 2)
                        self.assertEqual(accepted.call_count, 2)
                    self.pump(root, lambda: control.task(task_id)["state"] == "complete")
                    files = control.task(task_id)["files"]
                    self.assertEqual([row["sha256"] for row in files], [row["sha256"] for row in manifest(*values)])
                    self.assertEqual([payload["event_id"] for _, payload, _ in api.writes],
                                     ["e" * 32 + ":1", "e" * 32 + ":2"])
                    self.assertEqual([base64.b64decode(payload["data"]) for _, payload, _ in api.writes],
                                     list(values[1:]))
                    self.assertTrue(all(path == control.path(task_id) + "/files" and origin is True
                                        for path, _, origin in api.writes))
                    self.assertEqual(len(control.tasks()), 1)
                    self.assertEqual(control.request(thread_path(other) + "/task-links")["tasks"], [])
                    self.assertEqual(app.compose.get("1.0", "end-1c"), "这一条新草稿不要清除")
                    self.assertEqual(app.attachment_list.size(), 1)
                    self.assertTrue(app.attachment_link.winfo_manager())
                    app.activate(other)
                    self.pump(root, lambda: not app.active)
                    self.assertEqual(app.compose.get("1.0", "end-1c"), "不相关会话")
                    self.assertFalse(app.attachment_link.winfo_manager())
        finally:
            self.close(root, app)
            app = root = None
            gc.collect()
