"""Real ordinary Tk attachment relation entry; sealed synthetic originals only."""
from contextlib import closing
from http.client import HTTPConnection
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, thread_path
from evidence.desktop import test_ordinary_memory_native as native
from test_attachment_typed_field import txt, book_xml, cols

EXAMPLE = "逐份核对这2份附件中「设备代码」为「X7」的「库位」原文值"
QUESTION = "逐份核对这2份附件中「设备代码」为「Frost-19」的「交接库位」原文值"
VALUE = "Maple-61"


def exercise(folder, mode):
    case = native.OrdinaryMemoryNative()
    original = AssistantAPI.request
    owners, writes, opened = [], [], []
    stage = 0
    task = None
    source_rows = (
        txt("设备代码\t交接库位\nHarbor-00\t" + VALUE + "\nFrost-19\t" + VALUE, "交接.txt"),
        book_xml(cols(1, "设备代码", "交接库位") + cols(4, "Harbor-00", VALUE) +
                 cols(7, "Frost-19", VALUE if mode == "complete" else "Wrong-72")),
    )
    paths = []
    for name, raw, _ in source_rows:
        p = folder / name
        p.write_bytes(raw)
        paths.append(str(p))

    def request(api, path, data=None, **kwargs):
        if data is not None:
            writes.append((path, kwargs.get("source_preview", False)))
        return original(api, path, data, **kwargs)

    def pick(app, ident):
        index = next(i for i, row in enumerate(app.thread_rows) if row["id"] == ident)
        app.threads.selection_clear(0, "end")
        app.threads.selection_set(index)
        app.threads.event_generate("<<ListboxSelect>>")

    def drive(app):
        nonlocal stage, task
        if not app.snapshot or app.active:
            return False
        if stage == 0:
            owners[:] = [original(app.api, BASE + "/threads", {"title": "同名交接"})["id"] for _ in range(2)]
            app.refresh(explicit=True)
        elif stage == 1:
            if app.chat_id != owners[0]:
                if any(row["id"] == owners[0] for row in app.thread_rows):
                    pick(app, owners[0])
                return False
            app.root.geometry("700x500")
            with patch("tkinter.filedialog.askopenfilenames", new=lambda *a, **kw: tuple(paths)):
                app.attach_button.invoke()
        elif stage == 2:
            case.assertEqual(app.attachment_list.size(), 2)
            case.assertEqual(app.compose.get("1.0", "end-1c"), "")
            case.assertEqual(writes, [])
            case.assertIn(EXAMPLE, app.attachment_notice.get(),
                          "支持 TSV/XLSX 关系的附件草稿没有具体、可辨认的问法示例")
            app.root.update_idletasks()
            label = app.attachment_notice_label
            case.assertTrue(label.winfo_viewable())
            case.assertGreaterEqual(label.winfo_width(), label.winfo_reqwidth(), "指导文字被水平裁剪")
            case.assertGreaterEqual(label.winfo_height(), label.winfo_reqheight(), "指导文字被垂直裁剪")
            case.assertLessEqual(label.winfo_rootx() + label.winfo_width(),
                                 app.root.winfo_rootx() + app.root.winfo_width())
            case.assertLessEqual(label.winfo_rooty() + label.winfo_height(),
                                 app.root.winfo_rooty() + app.root.winfo_height())
            case.assertIn("Tab", app.attachment_notice.get())
            case.assertTrue(app.attachment_field_example.winfo_viewable(), "既有字段核对示例必须保留")
            case.assertTrue(app.send_button.winfo_viewable())
            if mode == "guide_scope":
                old_text = "已写好的普通草稿"
                app.compose.insert("1.0", old_text)
                app.attachment_list.selection_clear(0, "end")
                app.attachment_list.selection_set(1)
                app.attachment_list.event_generate("<<ListboxSelect>>")
                app.attachment_remove.invoke()
                case.assertEqual(app.attachment_list.size(), 1)
                case.assertNotIn(EXAMPLE, app.attachment_notice.get())
                case.assertEqual(app.compose.get("1.0", "end-1c"), old_text)
                case.assertEqual(writes, [])
                app.attachment_list.selection_clear(0, "end")
                app.attachment_list.selection_set(0)
                app.attachment_list.event_generate("<<ListboxSelect>>")
                app.attachment_remove.invoke()
                case.assertEqual(app.attachment_list.size(), 0)
                app.compose.delete("1.0", "end")
                case.assertEqual(writes, [])
                case.assertEqual(original(app.api, thread_path(owners[0]) + "/task-links")["tasks"], [])
                return True
            app.compose.insert("1.0", QUESTION)
            case.assertEqual(writes, [])
            app.send_button.invoke()
        elif stage == 3:
            links = original(app.api, thread_path(owners[0]) + "/task-links")["tasks"]
            if not links or links[0]["state"] not in ("complete", "failed"):
                app.refresh(explicit=True)
                return False
            task = links[0]["task_id"]
            if app.attachment_history_rows != ((task, links[0]["state"]),):
                app.refresh(explicit=True)
                return False
            case.assertEqual([path for path, _ in writes],
                             [thread_path(owners[0]) + "/attachment-batches"]
                             + [f"/api/tasks/{task}/files"] * 2)
            app.attachment_history_button.invoke()
            if links[0]["state"] == "complete":
                app.attachment_read.invoke()
        elif stage == 4:
            card = app.attachment_card.get("1.0", "end-1c")
            result = original(app.api, f"/api/tasks/{task}")
            expected_files = [{"filename": n, "sha256": h} for n, _, h in source_rows]
            if mode == "complete":
                case.assertEqual(result["state"], "complete")
                case.assertEqual(result["result"]["mode"], "literal-fields")
                case.assertEqual(result["result"]["files"], expected_files)
                report = result["result"]["text"]
                case.assertIn("已核对原文关系 · 2 份附件", card)
                case.assertIn("Frost-19", card)
                case.assertIn(VALUE, card)
                case.assertIn("未调用模型", card)
                case.assertIn(report, card)
                case.assertNotIn("Wrong-72", card)
                case.assertFalse(app.attachment_table_actions.winfo_manager(),
                                 "没有本关系的专用源证明入口，不能借用其他类型的 source action")
                # The chat card's exact verified task link is the production
                # handoff to originals and export; don't launch a real browser.
                app.attachment_link.invoke()
            else:
                case.assertEqual(result["state"], "failed")
                case.assertIsNone(result["result"])
                case.assertIn("未给出部分值，未调用模型", result["error"])
                case.assertFalse(app.attachment_read.instate(["!disabled"]))
                case.assertIn("未完成", app.attachment_summary.get())
                for excluded in (VALUE, "Wrong-72", "已核对原文关系"):
                    case.assertNotIn(excluded, card)
                case.assertFalse(app.attachment_table_actions.winfo_manager())
                app.attachment_link.invoke()
        elif stage == 5:
            case.assertEqual(opened, [f"http://127.0.0.1:{app.api.port}/#task={task}"])
            if mode != "complete":
                with closing(HTTPConnection("127.0.0.1", app.api.port, timeout=5)) as conn:
                    conn.request("GET", f"/api/tasks/{task}/result.md")
                    failed = conn.getresponse()
                    case.assertEqual(failed.status, 409)
                    refused = failed.read().decode("utf-8")
                case.assertNotIn(VALUE, refused)
                case.assertNotIn("Wrong-72", refused)
                case.assertEqual(len(writes), 3)
                pick(app, owners[1])
                stage = 6
                return False
            # Exercise existing original and result transfer interfaces at
            # that exact selected task; no new source authority or route.
            data = app.api.preview_source(task, 0)
            case.assertIn("Frost-19\t" + VALUE, data)
            case.assertEqual(app.api.download_workbook(task, 1, source_rows[1][2]), source_rows[1][1])
            with closing(HTTPConnection("127.0.0.1", app.api.port, timeout=5)) as conn:
                conn.request("GET", f"/api/tasks/{task}/result.md")
                reply = conn.getresponse()
                case.assertEqual(reply.status, 200)
                exported = reply.read().decode("utf-8")
            report = original(app.api, f"/api/tasks/{task}")["result"]["text"]
            case.assertIn(report, exported)
            case.assertEqual(writes[-1], (f"/api/tasks/{task}/sources/0", True))
            pick(app, owners[1])
        elif stage == 6:
            case.assertEqual(app.chat_id, owners[1])
            case.assertNotIn(VALUE, app.attachment_card.get("1.0", "end-1c"))
            case.assertFalse(app.attachment_table_actions.winfo_manager())
            case.assertNotIn(EXAMPLE, app.attachment_notice.get())
            case.assertEqual(original(app.api, thread_path(owners[1]) + "/task-links")["tasks"], [])
            case.assertEqual(len(original(app.api, "/api/tasks")["tasks"]), 1)
            case.assertEqual(app.compose.get("1.0", "end-1c"), "")
            return True
        stage += 1
        return False

    with patch.object(AssistantAPI, "request", request), patch("server.ask_model", side_effect=AssertionError("offline only")), patch(
            "assistant_desktop.webbrowser.open", side_effect=lambda url, **kw: opened.append(url) or True):
        case.run_app(folder / "ordinary.sqlite", drive)


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "private native display and isolated loopback required")
class NativeRowRelation(unittest.TestCase):
    def check(self, mode):
        with TemporaryDirectory() as folder:
            result = subprocess.run([sys.executable, "-B", __file__, "--fixture", folder, mode],
                                    capture_output=True, text=True, timeout=35)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr[-3500:])

    def test_native_explicit_relation_to_exact_same_task_originals_and_export(self):
        self.check("complete")

    def test_native_conflict_does_not_display_partial_values_or_other_thread(self):
        self.check("conflict")

    def test_guidance_disappears_for_single_format_and_never_overwrites_or_submits(self):
        self.check("guide_scope")


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--fixture":
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        exercise(Path(sys.argv[2]), sys.argv[3])
    else:
        unittest.main()
