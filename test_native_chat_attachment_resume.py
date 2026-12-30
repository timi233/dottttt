"""Native Tk resume of an exact original attachment task after restart."""
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from unittest import TestCase
from unittest.mock import patch
from weakref import ref
import base64
import gc

from assistant_desktop import (AssistantAPI, BASE, ClientError, chat_attachment_resumes,
                               read_chat_attachments, resume_chat_attachments, row_id, thread_path)
from evidence.desktop.native_dialog_test_support import recorded_native_dialog, round_trip_thread_selection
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
    def test_resume_hint_does_not_guess_between_identical_originals(self):
        from types import SimpleNamespace
        from assistant_desktop import ChatAttachmentResume, verified_missing_prefix

        same = ("same.txt", sha256(b"one").hexdigest())
        needed = ("same.txt", sha256(b"two").hexdigest())
        batch = ChatAttachmentResume("a"*32, "b"*32, "c"*32, "compare", (same, needed, same), 1)
        choice = SimpleNamespace(filename=same[0], sha256=same[1])
        with self.assertRaises(ClientError) as rejected:
            verified_missing_prefix(batch, (), (choice,))
        self.assertIn("请从第 2 份重新选择", str(rejected.exception))
        self.assertNotIn("相符", str(rejected.exception))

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

    def test_last_upload_needs_unique_sealed_inline_link_and_exact_snapshot(self):
        owner = "a" * 32
        task = "b" * 32
        request = "e" * 32
        row = {"task_id": task, "request_id": request, "instruction": "compare", "received": 1,
               "files": manifest(b"first", b"last")}
        link = {"task_id": task, "state": "queued", "inline": True}
        first, last = [dict(item, status="ready", event_id=f"{request}:{i}")
                       for i, item in enumerate(row["files"])]
        receipt = {"batch_id": task, "instruction": "compare", "expected": 2, "ready": 2,
                   "files": [first, last], "state": "complete"}
        batch_path = thread_path(owner) + "/attachment-batches"
        links_path = thread_path(owner) + "/task-links"
        task_path = AssistantAPI.path(task)

        class Fake:
            path = staticmethod(AssistantAPI.path)

            def request(self, path, data=None, *, source_preview=False):
                self.calls.append((path, data is not None, source_preview))
                if data is not None or path == self.deny:
                    raise ClientError("missing reply")
                return {batch_path: {"batches": [row]}, links_path: {"tasks": self.links},
                        task_path: self.detail}[path]

        api = Fake()
        api.calls, api.links, api.detail, api.deny = [], [link], receipt, None
        candidate, = chat_attachment_resumes(api, owner)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "same.txt"
            path.write_bytes(b"last")
            chosen = read_chat_attachments((path,), ())
        calls = [(batch_path, False, False), (task_path + "/files", True, True), (links_path, False, False)]
        for links in (None, [], [link, link], [dict(link, task_id="c" * 32)], [dict(link, inline=1)],
                      [dict(link, state="collecting")], [dict(link, state="unknown")]):
            with self.subTest(links=links):
                api.calls, api.links = [], links
                with self.assertRaises(ClientError):
                    resume_chat_attachments(api, candidate, chosen)
                self.assertEqual(api.calls, calls)
        api.links = [dict(link, task_id="c" * 32), link]
        both = calls + [(task_path, False, False)]
        for denied in (links_path, task_path):
            api.calls, api.deny = [], denied
            with self.assertRaises(ClientError):
                resume_chat_attachments(api, candidate, chosen)
            self.assertEqual(api.calls, calls if denied == links_path else both)
        api.deny = None
        for bad in (None, {"source": "feishu"}, {"inline_collecting": True}, {"batch_id": "c" * 32},
                    {"ready": True}, {"expected": 1}, {"instruction": "other"}, {"state": "collecting"},
                    {"state": "unknown"}, {"files": [last, first]}, {"files": [first]},
                    {"files": [dict(first, sha256="0" * 64), last]}, {"files": [first, dict(last, event_id="other")]},
                    {"files": [first, dict(last, filename="other.txt")]}, {"files": [first, dict(last, status="new")]}):
            with self.subTest(bad=bad):
                api.calls, api.detail = [], (dict(receipt, **bad) if bad else None)
                with self.assertRaises(ClientError):
                    resume_chat_attachments(api, candidate, chosen)
                self.assertEqual(api.calls, both)
        api.calls, api.detail = [], receipt
        self.assertEqual(resume_chat_attachments(api, candidate, chosen), (task, "complete"))
        self.assertEqual(api.calls, both)


class NativeChatResume(TestCase):
    # Reuse fixture-only Tk entry/wait/release functions, not its TestCase tests.
    root = existing_tk.TestNativeChatAttachments.root
    pump = existing_tk.TestNativeChatAttachments.pump
    close = existing_tk.TestNativeChatAttachments.close
    pick = existing_tk.TestNativeChatAttachments.pick

    def test_no_local_field_entry_rejects_table_in_picker_and_missing_file_picker(self):
        from test_word_table_offline_field import DOCX_AVAILABLE, stock_table
        if not DOCX_AVAILABLE:
            self.skipTest("pinned python-docx writer unavailable")
        root, app = self.root(), None
        try:
            with TemporaryDirectory() as directory:
                folder = Path(directory)
                value = stock_table((("字段","值"),("班组","一组")))
                target = folder/"记录.docx"
                target.write_bytes(value)
                with running_service(folder/"resume.sqlite") as port:
                    control = AssistantAPI(port)
                    owner = control.request(BASE+"/threads", {"title":"收件"})["id"]
                    names = (("先收.txt",b"known"),(target.name,value))
                    registration = {"request_id":"d"*32,"instruction":"核对附件","expected":2,
                        "files":[{"filename":n,"sha256":sha256(raw).hexdigest()} for n,raw in names]}
                    task = control.request(thread_path(owner)+"/attachment-batches",registration,source_preview=True)["batch_id"]
                    control.request(control.path(task)+"/files",{"event_id":"d"*32+":0","filename":names[0][0],
                                            "data":base64.b64encode(names[0][1]).decode()},source_preview=True)
                    api = RecordingAPI(port)
                    # The actual installed Windows window class, not a mocked OS;
                    # Linux Tk display here does not attest native Windows custody.
                    app = InstalledWindow(root,api)
                    self.pump(root,lambda:app.chat_id == owner and not app.active
                                         and app.attachment_resume.winfo_manager())
                    self.assertFalse(app._field_table_picker_ready())
                    with patch("attachment_typed_field.is_field_table",side_effect=AssertionError) as read:
                        with self.assertRaisesRegex(ClientError,"当前客户端支持的普通 Word 正文"):
                            read_chat_attachments((target,),())
                        self.pick(root,app,target)
                        self.assertIn("当前客户端支持的普通 Word 正文",app.status.get())
                        self.assertEqual(app.attachment_list.size(),0)
                        with recorded_native_dialog("tkinter.filedialog.askopenfilenames",return_value=(str(target),)), \
                             recorded_native_dialog("tkinter.messagebox.askyesno") as consent:
                            app.attachment_resume.invoke()
                            self.pump(root,lambda:not app.active)
                            consent.assert_not_called()
                        self.assertIn("当前客户端支持的普通 Word 正文",app.status.get())
                        self.assertEqual(api.writes,[])
                        self.assertEqual(control.task(task)["ready"],1)
                        read.assert_not_called()
        finally:
            self.close(root,app)

    def test_native_reopen_exact_thread_confirm_only_remaining_after_wrong_and_declined(self):
        root, app = self.root(), None
        native_parent = ref(root)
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

                    # A cold receipt knows which same-named originals arrived, not their
                    # paths. Tell the person which choice to change, retaining the new draft.
                    for positions, cue in (((0,), "与已收到的第 1 份相符"),
                                           ((2,), "与第 3 份相符"),
                                           ((1, 0), "与已收到的第 1 份相符"),
                                           ((3,), "第 2 份")):
                        with self.subTest(positions=positions), recorded_native_dialog(
                                "tkinter.filedialog.askopenfilenames",
                                return_value=tuple(str(paths[i]) for i in positions)), recorded_native_dialog(
                                "tkinter.messagebox.askyesno") as consent:
                            app.attachment_resume.invoke()
                            self.pump(root, lambda: not app.active)
                            consent.assert_not_called()
                            notice = app.status.get()
                            self.assertIn(cue, notice)
                            self.assertIn("请从第 2 份重新选择", notice)
                            self.assertIn("没有上传文件", notice)
                            self.assertNotIn(str(home), notice)
                            self.assertEqual(api.writes, [])
                            self.assertEqual(control.task(task_id)["ready"], 1)
                            self.assertEqual(app.compose.get("1.0", "end-1c"), "这一条新草稿不要清除")

                    for wrong in ((paths[3], paths[2]), (paths[2], paths[1])):
                        with recorded_native_dialog("tkinter.filedialog.askopenfilenames", return_value=tuple(map(str, wrong))) as picker, \
                                recorded_native_dialog("tkinter.messagebox.askyesno") as confirm:
                            app.attachment_resume.invoke()
                            self.pump(root, lambda: not app.active)
                            picker.assert_called_once()
                            confirm.assert_not_called()
                        self.assertIn("不符", app.status.get())
                        self.assertEqual(api.writes, [])
                        self.assertEqual(control.task(task_id)["ready"], 1)

                    missing = tuple(map(str, paths[1:3]))
                    def older_reply(result):
                        def answer(*_args, **_kwargs):
                            round_trip_thread_selection(root, app, other, owner)
                            return result
                        return answer

                    def different_visible_row(*_args, **_kwargs):
                        row = next(i for i, doc in enumerate(app.thread_rows) if row_id(doc) == other)
                        app.threads.selection_clear(0, "end")
                        app.threads.selection_set(row)
                        self.assertEqual(app.chat_id, owner)
                        return True

                    # A pre-navigation file chooser cannot read a selection into the
                    # new visit; a late final confirmation cannot upload those bytes.
                    for stale_stage in ("file-picker", "final-confirmation", "live-row"):
                        final_answer = {"final-confirmation": older_reply(True),
                                        "live-row": different_visible_row}.get(stale_stage)
                        with self.subTest(stale_stage=stale_stage), \
                             patch("assistant_desktop.read_chat_attachments", wraps=read_chat_attachments) as read, \
                             recorded_native_dialog("tkinter.filedialog.askopenfilenames", return_value=missing,
                                 side_effect=older_reply(missing) if stale_stage == "file-picker" else None), \
                             recorded_native_dialog("tkinter.messagebox.askyesno", return_value=False,
                                 side_effect=final_answer) as confirm:
                            app.attachment_resume.invoke()
                            self.pump(root, lambda: not app.active)
                            self.assertEqual(read.call_count, int(stale_stage != "file-picker"))
                            self.assertEqual(confirm.call_count, int(stale_stage != "file-picker"))
                            self.assertEqual(len(api.writes), 0, "retired dialog sent original files")
                            self.assertEqual(control.task(task_id)["ready"], 1)
                            self.assertEqual(control.request(thread_path(other) + "/task-links")["tasks"], [])
                            if stale_stage == "live-row":
                                app.threads.event_generate("<<ListboxSelect>>")
                                self.assertEqual(app.chat_id, other)
                                app.activate(owner)
                                self.pump(root, lambda: not app.active)

                    with recorded_native_dialog("tkinter.filedialog.askopenfilenames", return_value=missing), \
                            recorded_native_dialog("tkinter.messagebox.askyesno", return_value=False) as declined:
                        app.attachment_resume.invoke()
                        self.pump(root, lambda: not app.active)
                        declined.assert_called_once()
                    self.assertEqual(api.writes, [])
                    self.assertEqual(control.task(task_id)["ready"], 1)

                    with recorded_native_dialog("tkinter.filedialog.askopenfilenames", side_effect=[missing[:1], missing[1:]]) as picker, \
                            recorded_native_dialog("tkinter.messagebox.askyesno", side_effect=[True, True]) as accepted:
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
        self.assertIsNone(native_parent(), "resume fixture retained its destroyed Tk parent")

    def test_recovery_chooser_returning_after_native_close_reads_and_writes_nothing(self):
        root, app, closed = self.root(), None, False
        try:
            with TemporaryDirectory() as directory, running_service(Path(directory) / "close.sqlite") as port:
                api, control = RecordingAPI(port), AssistantAPI(port)
                owner = control.request(BASE + "/threads", {"title": "同名"})["id"]
                task = register(control, owner, (b"first", b"missing"), "compare")
                self.assertEqual(upload(control, task, 0, b"first")["ready"], 1)
                path = Path(directory) / "same.txt"
                path.write_bytes(b"missing")
                app = InstalledWindow(root, api)
                self.pump(root, lambda: app.chat_id == owner and not app.active and app.attachment_resume.winfo_manager())

                def close_chooser(**_kwargs):
                    nonlocal closed
                    self.close(root, app)
                    closed = True
                    return (str(path),)

                with recorded_native_dialog("tkinter.filedialog.askopenfilenames", side_effect=close_chooser) as picker, \
                     patch("assistant_desktop.read_chat_attachments", wraps=read_chat_attachments) as read:
                    app.attachment_resume.invoke()
                    picker.assert_called_once()
                    read.assert_not_called()
                self.assertEqual(len(api.writes), 0)
                self.assertEqual(control.task(task)["ready"], 1)
        finally:
            if not closed:
                self.close(root, app)
            root = app = None
            gc.collect()

    def test_last_reply_lost_after_commit_never_resends_or_freezes_draft(self):
        for resume in (False, True):
            with self.subTest(resume=resume):
                self._drop_last_reply(resume)

    @contextmanager
    def slow_prior_link_read(self, root, app, api, owner):
        # Delay only delivery of one real passive GET, outside the listener.
        # Receipt recovery's subsequent GETs and all POSTs remain unmodified.
        entered, release, one = Event(), Event(), Lock()
        original = api.request
        links = thread_path(owner) + "/task-links"

        def read(path, data=None, *, source_preview=False):
            result = original(path, data, source_preview=source_preview)
            if data is None and path == links and one.acquire(blocking=False):
                entered.set()
                if not release.wait(30):
                    raise AssertionError("passive read gate was not released")
            return result

        with patch.object(api, "request", new=read):
            try:
                app.load_chat_attachment_links(owner)
                self.pump(root, entered.is_set)
                yield
                self.assertFalse(release.is_set())
                self.assertIn(("attachment-links", owner), app.active)
            finally:
                release.set()
                # Teardown is a separate check; do not abandon a live worker.
                self.pump(root, lambda: not app.active)

    def wait_for_received_batch(self, root, app, api, owner):
        # A successful foreground receipt starts new passive reads. Waiting
        # for global idleness can fail after the draft and controls are ready.
        try:
            self.pump(root, lambda: api.lose_file is None and not {"send", "attach-read"} & app.active
                      and owner not in app.attachment_pending and owner not in app.attachment_notices
                      and app.attachment_link.winfo_manager())
        except AssertionError:
            # Never log a thread/task ID, path, filename, instruction or byte.
            self.fail("lost reply check: injected=%s writes=%d send_busy=%s read_busy=%s "
                      "pending=%s notice=%s linked=%s" %
                      (api.lose_file is None, len(api.writes), "send" in app.active,
                       "attach-read" in app.active, owner in app.attachment_pending,
                       owner in app.attachment_notices, bool(app.attachment_link.winfo_manager())))

    def _drop_last_reply(self, resume):
        root, app = self.root(), None
        try:
            with TemporaryDirectory() as directory, running_service(Path(directory) / "lost.sqlite") as port:
                api = RecordingAPI(port)
                control = AssistantAPI(port)
                owner = control.request(BASE + "/threads", {"title": "收件确认"})["id"]
                a, b, c, _ = existing_tk.TestNativeChatAttachments.files_in(Path(directory))
                values = [p.read_bytes() for p in (a, b, c)]
                instruction = "每份附件的负责人是谁？"
                if resume:
                    task_id = register(control, owner, values, instruction)
                    for i in (0, 1):
                        upload(control, task_id, i, values[i])
                app = InstalledWindow(root, api)
                self.pump(root, lambda: app.chat_id == owner and not app.active)
                api.lose_file = "2"
                if resume:
                    app.compose.insert("1.0", "另一条草稿")
                    with patch("tkinter.filedialog.askopenfilenames", return_value=(str(c),)), \
                            patch("tkinter.messagebox.askyesno", return_value=True):
                        app.attachment_resume.invoke()
                        self.wait_for_received_batch(root, app, api, owner)
                else:
                    app.compose.insert("1.0", instruction)
                    self.pick(root, app, a, b, c)
                    with self.slow_prior_link_read(root, app, api, owner):
                        app.send_button.invoke()
                        self.wait_for_received_batch(root, app, api, owner)
                        self.assertTrue(app.send_button.instate(["!disabled"]))
                        self.assertEqual(str(app.compose.cget("state")), "normal")
                self.assertTrue(app.send_button.instate(["!disabled"]))
                self.assertEqual(str(app.compose.cget("state")), "normal")
                self.assertIsNone(api.lose_file)
                task, = control.tasks()
                self.assertEqual(task["ready"], 3)
                self.assertNotIn(owner, app.attachment_notices)
                self.assertNotIn(owner, app.attachment_pending)
                self.assertFalse(app.attachment_resume.winfo_manager())
                self.assertEqual(app.attachment_links[owner][0], task["batch_id"])
                self.assertTrue(app.attachment_link.winfo_manager())
                self.assertEqual(app.compose.get("1.0", "end-1c"), "另一条草稿" if resume else "")
                self.assertEqual(app.attachment_list.size(), 0)
                self.assertEqual(len(api.writes), 1 if resume else 4)
                request = "e" * 32 if resume else api.writes[0][1]["request_id"]
                self.assertEqual([payload["event_id"] for path, payload, _ in api.writes if path.endswith("/files")],
                                 [f"{request}:{i}" for i in range(2 if resume else 0, 3)])
                self.assertTrue(all(preview is True for _, _, preview in api.writes))
                if resume:
                    self.pump(root, lambda: not app.active)
        finally:
            self.close(root, app)
            app = root = None
            gc.collect()
