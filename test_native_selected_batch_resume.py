"""Resume the selected original batch after an ordinary service restart."""
import base64
import gc
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, thread_path
from evidence.desktop.native_dialog_test_support import recorded_native_dialog
from evidence.office.docx_fixture import document
from test_native_chat_attachments import RecordingAPI
import test_native_chat_attachments as native
from test_task_alerts import running_service
from test_xlsx_intake import packed, parts, sheet
from windows_launcher import InstalledWindow


class SelectedBatchResume(TestCase):
    root = native.TestNativeChatAttachments.root
    pump = native.TestNativeChatAttachments.pump
    close = native.TestNativeChatAttachments.close

    def test_cold_same_thread_same_labels_only_selected_pending_batch_can_resume(self):
        with TemporaryDirectory() as tmp, patch("server.ask_model", side_effect=AssertionError) as model:
            home, db = Path(tmp), Path(tmp) / "jobs.sqlite"
            names = ("纪要.txt", "纪要.docx", "纪要.xlsx")
            def originals(marker):
                return ((marker + "会议").encode(), document(marker + "记录"),
                        packed(parts(sheet('<row r="1"><c r="A1" t="inlineStr"><is><t>' +
                                           marker + "记录</t></is></c></row>"))))
            def manifest(data):
                return [{"filename": k, "sha256": sha256(v).hexdigest()} for k, v in zip(names, data)]
            with running_service(db) as port:
                api = AssistantAPI(port)
                thread = api.request(BASE + "/threads", {"title": "同名任务"})["id"]
                def seed(letter, marker, count):
                    data, rid = originals(marker), letter * 32
                    task = api.request(thread_path(thread) + "/attachment-batches",
                        dict(request_id=rid, instruction="核对三份资料", expected=3,
                             files=manifest(data)), source_preview=True)["batch_id"]
                    for i in range(count):
                        api.request(api.path(task) + "/files",
                            dict(event_id=rid + ":" + str(i), filename=names[i],
                                 data=base64.b64encode(data[i]).decode()), source_preview=True)
                    return task, data
                old, data = seed("a", "甲", 1)
                done, _ = seed("b", "乙", 3)
                other, _ = seed("c", "丙", 1)
                paths = []
                for name, raw in zip(names[1:], data[1:]):
                    f = home / name
                    f.write_bytes(raw)
                    paths.append(str(f))

            with running_service(db) as port:
                root, app = self.root(), None
                try:
                    ctl, observed = AssistantAPI(port), RecordingAPI(port)
                    app = InstalledWindow(root, observed)
                    root.geometry("900x660")
                    wait = lambda ok: self.pump(root, ok)
                    wait(lambda: app.chat_id == thread and not app.active and
                         (done, "complete") in app.attachment_history_rows and
                         len(app.attachment_resume_rows.get(thread, ())) == 2)
                    app.compose.insert("1.0", "保留草稿")
                    app.attachment_history_button.invoke()
                    def select(task):
                        idx, = [i for i, row in enumerate(app.attachment_history_rows) if row[0] == task]
                        app.attachment_choice.current(idx)
                        app.attachment_choice.event_generate("<<ComboboxSelected>>")
                        root.update_idletasks()
                    select(done)
                    with recorded_native_dialog("tkinter.simpledialog.askinteger", return_value=None) as which, \
                         recorded_native_dialog("tkinter.filedialog.askopenfilenames", return_value=()) as picker:
                        app.attachment_resume.invoke()
                        which.assert_not_called()
                        picker.assert_not_called()
                    self.assertFalse(app.attachment_resume.winfo_manager())
                    self.assertFalse(observed.writes)

                    # A stale click between updating the combobox and its
                    # selection event must not open the newly pointed-to batch.
                    select(other)
                    app.attachment_choice.current(next(i for i, r in enumerate(app.attachment_history_rows)
                                                       if r[0] == old))
                    with recorded_native_dialog("tkinter.filedialog.askopenfilenames", return_value=()) as picker:
                        app.attachment_resume.invoke()
                        picker.assert_not_called()
                    select(old)
                    # Selecting another history row and coming back while the
                    # nested confirmation is open cannot resurrect the old intent.
                    def changed(*_a, **_kw):
                        select(other)
                        select(old)
                        return True

                    for answer in (False, changed, True):
                        self.assertTrue(app.attachment_resume.winfo_manager())
                        opts = ({"side_effect": answer} if callable(answer) else {"return_value": answer})
                        with recorded_native_dialog("tkinter.simpledialog.askinteger", return_value=None) as which, \
                                recorded_native_dialog("tkinter.filedialog.askopenfilenames", return_value=paths) as picker, \
                                recorded_native_dialog("tkinter.messagebox.askyesno", **opts) as consent:
                            app.attachment_resume.invoke()
                            wait(lambda: not app.active)
                            which.assert_not_called()
                            picker.assert_called_once()
                            consent.assert_called_once()
                        if answer is False:
                            self.assertIn("已取消本次续传，没有上传文件", app.status.get())
                        if answer is not True:
                            self.assertEqual(observed.writes, [])
                            self.assertEqual(ctl.task(old)["ready"], 1)

                    self.assertEqual([(path, doc["event_id"]) for path, doc, _ in observed.writes],
                                     [(ctl.path(old) + "/files", "a"*32 + ":" + str(i)) for i in (1, 2)])
                    wait(lambda: ctl.task(old)["state"] == "complete")
                    result = ctl.task(old)["result"]
                    self.assertEqual(result["files"], manifest(data))
                    app.load_chat_attachment_links(thread)
                    wait(lambda: not app.active and (old, "complete") in app.attachment_history_rows)
                    select(old)
                    app.attachment_read.invoke()
                    wait(lambda: not app.active)
                    card = app.attachment_card.get("1.0", "end-1c")
                    self.assertIn(result["text"].replace("\r\n", "\n"), card)
                    self.assertEqual(card.split("原件清单（3 份）\n")[-1].splitlines(),
                                     [f"附件 {i} · {r['filename']} · {r['sha256'][:12]}"
                                      for i, r in enumerate(manifest(data), 1)])
                    self.assertEqual(len(observed.writes), 2)
                    self.assertEqual((ctl.task(other)["state"], ctl.task(other)["ready"]), ("collecting", 1))
                    self.assertEqual(app.compose.get("1.0", "end-1c"), "保留草稿")
                finally:
                    self.close(root, app)
                    app = root = None
                    gc.collect()

            with running_service(db) as port:
                api = RecordingAPI(port)
                self.assertEqual(api.task(old)["result"]["files"], manifest(data))
                self.assertEqual([(r["task_id"], r["received"]) for r in
                                 api.request(thread_path(thread) + "/attachment-batches")["batches"]], [(other, 1)])
                self.assertEqual(len(api.tasks()), 3)
                self.assertFalse(api.writes)
                model.assert_not_called()
