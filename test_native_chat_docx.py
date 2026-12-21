"""Stock native chat attachment picker, real local manifest, receipt and Word source."""
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch
from weakref import ref

from assistant_desktop import AssistantAPI, AssistantWindow, BASE, ClientError, read_chat_attachments, thread_path
from evidence.desktop.native_dialog_test_support import recorded_native_dialog
from mobile_first_party_attachments import _safe_file
from test_docx_evidence import QUERY, document, para
from test_task_alerts import running_service


class TraceAPI(AssistantAPI):
    def __init__(self, port):
        super().__init__(port)
        self.receipts = []

    def request(self, path, data=None, *, source_preview=False):
        result = super().request(path, data, source_preview=source_preview)
        if data is not None and path.endswith(("/attachment-batches", "/files")):
            self.receipts.append((path, result.get("ready"), result.get("state")))
        return result


class TestNativeChatDocx(TestCase):
    @contextmanager
    def visible_app(self, port):
        import tkinter as tk
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("a native Tk display is required")
        try:
            root.geometry("840x680")
            api = TraceAPI(port)
            app = AssistantWindow(root, api)
            root.update()
            self.assertTrue(root.winfo_viewable())
            yield root, app, api
        finally:
            for timer in root.tk.splitlist(root.tk.call("after", "info")):
                root.after_cancel(timer)
            root.destroy()

    def wait(self, root, predicate, description):
        deadline = monotonic() + 12
        while monotonic() < deadline:
            root.update()
            if predicate():
                return
            sleep(.014)
        self.fail(f"native Word attachment flow did not reach: {description}")

    def test_native_snapshot_refuses_unsupported_and_keeps_phone_policy(self):
        with TemporaryDirectory() as folder:
            path = Path(folder, "记录.docx")
            good = document("标题", "负责人：青竹")
            path.write_bytes(good)
            row, = read_chat_attachments([path], ())
            self.assertEqual(row.manifest, {"filename": "记录.docx", "sha256": sha256(good).hexdigest()})
            self.assertEqual(row.data, good)
            self.assertFalse(_safe_file(path.name, good))
            self.assertFalse(_safe_file("改名.txt", good))
            unsupported = Path(folder, "含表格.docx")
            unsupported.write_bytes(document(body="<w:tbl><w:tr><w:tc>" + para("负责人：匿名")
                                                       + "</w:tc></w:tr></w:tbl>"))
            with self.assertRaisesRegex(ClientError, "Word"):
                read_chat_attachments([path, unsupported], ())

    def test_desktop_window_three_word_files_one_task_and_original_after_restart(self):
        with TemporaryDirectory() as folder, patch("server.ask_model", side_effect=AssertionError) as provider:
            root = Path(folder)
            db = root / "local.sqlite"
            blobs = tuple(document("审批记录", f"负责人：合成人员{i}") for i in (1, 2, 3))
            sources = []
            for i, blob in enumerate(blobs, 1):
                path = root / str(i) / "同名.docx"
                path.parent.mkdir()
                path.write_bytes(blob)
                sources.append(path)
            for fresh in (True, False):
                with running_service(db) as port:
                    control = AssistantAPI(port)
                    if fresh:
                        other = control.request(BASE + "/threads", {"title": "无关会话"})["id"]
                        owner = control.request(BASE + "/threads", {"title": "安装态 Word 合成验收"})["id"]
                    with self.visible_app(port) as (tk, app, api):
                        native_parent = ref(tk)
                        self.wait(tk, lambda: app.chat_id == owner and not app.active, "原会话可交互")
                        if fresh:
                            with recorded_native_dialog("tkinter.filedialog.askopenfilenames",
                                                        return_value=tuple(map(str, sources))) as chooser:
                                app.attach_button.invoke()
                                self.assertEqual(chooser.call_count, 1)
                                self.assertIn("*.docx", chooser.call_args.kwargs["filetypes"][0][1])
                            self.wait(tk, lambda: "attach-read" not in app.active, "文件选择已完成")
                            self.assertEqual(app.attachment_list.size(), 3, app.status.get())
                            self.assertIn("尚未提交", app.status.get())
                            self.assertEqual(control.tasks(), [])
                            self.assertEqual(str(app.chat_only_button["state"]), "disabled")
                            app.compose.insert("1.0", QUERY)
                            app.send_button.invoke()
                            self.wait(tk, lambda: app.attachment_links.get(owner, ("", ""))[1] == "complete",
                                      "三份 Word 的同一个回执已完成")
                            task, _ = app.attachment_links[owner]
                            self.assertEqual(len(api.receipts), 4)
                            self.assertTrue(api.receipts[0][0].endswith("/attachment-batches"))
                            self.assertEqual(api.receipts[1:3], [(f"/api/tasks/{task}/files", n, "collecting")
                                                                  for n in (1, 2)])
                            self.assertEqual(api.receipts[-1][:2], (f"/api/tasks/{task}/files", 3))
                        else:
                            self.wait(tk, lambda: app.attachment_links.get(owner) == (task, "complete"),
                                      "重启后找到旧 Word 任务")
                            self.assertFalse(api.receipts)
                        self.assertTrue(app.attachment_link.winfo_viewable())
                        with patch("assistant_desktop.webbrowser.open", return_value=True) as opened:
                            app.attachment_link.invoke()
                        opened.assert_called_once_with(f"http://127.0.0.1:{port}/#task={task}", new=2)
                        result = control.task(task)["result"]
                        self.assertEqual(result["mode"], "literal-fields")
                        self.assertEqual([row["sha256"] for row in result["files"]],
                                         [sha256(blob).hexdigest() for blob in blobs])
                        for i in range(1, 4):
                            self.assertIn(f"附件 {i} · 同名.docx · word/document.xml · 正文第 2 段", result["text"])
                            original = control.preview_source(task, i - 1)
                            self.assertIn(f"正文第 2 段：负责人：合成人员{i}", original)
                        self.assertEqual(len(control.tasks()), 1)
                        self.assertEqual(control.request(thread_path(other) + "/task-links")["tasks"], [])
                        self.assertEqual(control.request(thread_path(owner))["messages"], [])
                        if fresh:
                            saved = result
                        else:
                            self.assertEqual(result, saved)
                del tk, app
                self.assertIsNone(native_parent(), "Word fixture retained its destroyed Tk parent")
            provider.assert_not_called()
