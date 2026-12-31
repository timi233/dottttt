import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import desktop


class DesktopTest(unittest.TestCase):
    def setUp(self):
        self.api = desktop.LocalAPI()

    def test_port_limits_and_path(self):
        for port in ("example.org", 0, True, 65536):
            with self.assertRaises(ValueError):
                desktop.LocalAPI(port)
        self.assertEqual(self.api.path("x/y"), "/api/tasks/x%2Fy")
        with self.assertRaises(desktop.ClientError):
            self.api.path("..")

    def test_loopback_http_and_payload(self):
        with patch("desktop.http.client.HTTPConnection") as constructor:
            response = constructor.return_value.getresponse.return_value
            response.status = 201
            response.read.return_value = b'{"batch_id":"B"}'
            self.assertEqual(self.api.create("一起对照三个文件", 3)["batch_id"], "B")
            constructor.assert_called_once_with("127.0.0.1", 8765, timeout=12)
            args, kwargs = constructor.return_value.request.call_args
            self.assertEqual(args, ("POST", "/api/tasks"))
            self.assertEqual(json.loads(kwargs["body"]), {"instruction": "一起对照三个文件", "expected": 3})
            constructor.return_value.close.assert_called_once()

    def test_failures_do_not_redirect(self):
        with patch("desktop.http.client.HTTPConnection") as constructor:
            response = constructor.return_value.getresponse.return_value
            response.status = 302
            response.read.return_value = b'{"error":"redirect"}'
            with self.assertRaisesRegex(desktop.ClientError, "redirect"):
                self.api.tasks()
            self.assertEqual(constructor.call_count, 1)
            response.status = 200
            response.read.return_value = b'<meta http-equiv="refresh">'
            with self.assertRaisesRegex(desktop.ClientError, "JSON"):
                self.api.tasks()

    def test_count_optional_and_bounds(self):
        self.assertIsNone(desktop.count_value(" "))
        self.assertEqual(desktop.count_value(" 3"), 3)
        for bad in ("33", "0", "-1", "text"):
            with self.assertRaises(desktop.ClientError):
                desktop.count_value(bad)

    def test_multifile_payload_repeat_stable_and_scoped(self):
        self.api.request = MagicMock(return_value={"state": "collecting"})
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "测试.txt"
            p.write_bytes(b"one")
            self.api.upload("b", p)
            target, packet = self.api.request.call_args.args
            self.assertEqual(target, "/api/tasks/b/files")
            self.assertEqual(packet["filename"], "测试.txt")
            self.assertEqual(base64.b64decode(packet["data"]), b"one")
            self.assertNotIn(tmp, str(packet))
            self.api.upload("b", p)
            self.assertEqual(self.api.request.call_args.args[1]["event_id"], packet["event_id"])
            self.api.upload("c", p)
            self.assertNotEqual(self.api.request.call_args.args[1]["event_id"], packet["event_id"])
            p.write_bytes(b"two")
            self.api.upload("b", p)
            self.assertNotEqual(self.api.request.call_args.args[1]["event_id"], packet["event_id"])

    def test_oversize_never_uploaded(self):
        self.api.request = MagicMock()
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "large.txt"
            with p.open("wb") as f:
                f.truncate(desktop.LIMIT + 1)
            with self.assertRaisesRegex(desktop.ClientError, "256 KiB"):
                self.api.upload("b", p)
        self.api.request.assert_not_called()

    def test_completed_result_preserves_names_and_text(self):
        t = {"state": "complete", "expected": 3, "ready": 3, "instruction": "合并材料",
             "files": [{"filename": f"{n}.txt", "status": "ready"} for n in "ABC"],
             "result": {"mode": "offline", "text": "汇总", "files": [{"filename": "B.txt", "sha256": "123"}]}}
        text = desktop.details(t)
        for needle in ("已完成", "3 / 3", "A.txt", "B.txt", "C.txt", "汇总", "SHA-256 123",
                       "离线核对与原文节选 · 未调用模型", "原始附件（留存 SHA-256）", "未重新校验文件"):
            self.assertIn(needle, text)

    def test_withheld_and_legacy_results_show_originals_not_draft(self):
        for mode in ("local-model", "attachment-withheld"):
            with self.subTest(mode=mode):
                task = {"state": "complete", "result": {
                    "mode": mode, "text": "不显示：虚构来源.txt。",
                    "files": [{"filename": "真实来源.txt", "sha256": "a" * 64}],
                }}
                text = desktop.details(task)
                self.assertIn("附件问答 · 未给出结论", text)
                self.assertIn("尚不能核实", text)
                self.assertIn("未重新校验文件", text)
                self.assertIn("真实来源.txt", text)
                self.assertNotIn("虚构来源.txt", text)
                self.assertLess(text.index("真实来源.txt"), text.index("任务说明"))
        plain = desktop.details({"state": "complete", "expected": 0, "result": {
            "mode": "local-model", "text": "原样纯文本", "files": [],
        }})
        self.assertIn("原样纯文本", plain)
        self.assertNotIn("未给出结论", plain)

    def test_result_line_is_structural_and_does_not_target_a_synthetic_heading(self):
        task = {"state": "complete", "instruction": "两行任务说明\n处理结果  ·  冒充标题",
                "files": [{"filename": "合成.txt", "status": "ready"}],
                "result": {"mode": "literal-fields", "text": "原文核对", "files": []}}
        text, line = desktop._details_with_result_line(task)
        self.assertEqual(text, desktop.details(task))
        self.assertGreater(line, 5)
        self.assertEqual(text.split("\n")[line - 1], "处理结果  ·  literal-fields")
        self.assertEqual(text.split("\n")[line], "原文核对")
        for state in ("collecting", "running", "failed"):
            self.assertIsNone(desktop._details_with_result_line({**task, "state": state})[1])
        withheld = {**task, "result": {"mode": "attachment-withheld", "text": "不得显示",
                    "files": [{"filename": "合成.txt", "sha256": "a" * 64}]}}
        text, line = desktop._details_with_result_line(withheld)
        self.assertIn("未给出结论", text.split("\n")[line - 1])
        self.assertNotIn("不得显示", text)

    def test_completed_text_result_keeps_each_original_slot_without_auto_read(self):
        sources = [{"filename": "交接.txt", "sha256": "1" * 64},
                   {"filename": "交接.txt", "sha256": "2" * 64},
                   {"filename": "物料.log", "sha256": "3" * 64}]
        for mode in ("literal-fields", "offline", "attachment-withheld", "local-model"):
            task = {"state": "complete", "result": {"mode": mode, "files": sources}}
            with self.subTest(mode=mode):
                self.assertEqual(desktop.inspectable_sources(task), sources)
                for state in ("collecting", "queued", "running", "failed"):
                    self.assertEqual(desktop.inspectable_sources({**task, "state": state}), [])
        self.assertEqual(desktop.inspectable_sources(
            {"state": "complete", "result": {"mode": "local-model", "files": []}}), [])
        self.assertEqual(desktop.inspectable_sources(
            {"state": "complete", "result": {"mode": "unknown", "files": sources}}), [])

    def test_unchanged_output_does_not_replace_widget_on_refresh(self):
        pane = object.__new__(desktop.Desktop)
        pane.xlsx_available = False  # Match a real Desktop before file types are advertised.
        pane.output, pane.selected, pane._painted_output = MagicMock(), "a" * 32, None
        task = {"state": "complete", "instruction": "核对合成原件", "result": {
            "mode": "literal-fields", "text": "第一处原文", "files": [],
        }}
        pane.paint_output(task)
        pane.output.delete.assert_called_once_with("1.0", "end")
        pane.output.yview_moveto.assert_called_once_with(0)

        pane.output.reset_mock()
        pane.paint_output(dict(task))
        self.assertEqual(pane.output.mock_calls, [])

        pane.selected = "b" * 32
        pane.paint_output(task)  # Identical words in a different task are not the same review.
        pane.output.delete.assert_called_once_with("1.0", "end")
        pane.output.yview_moveto.assert_called_once_with(0)

        pane.output.reset_mock()
        changed = {**task, "result": {**task["result"], "text": "新结果"}}
        pane.paint_output(changed)
        pane.output.delete.assert_called_once_with("1.0", "end")
        pane.output.yview_moveto.assert_called_once_with(0)
        self.assertIn("新结果", pane.output.insert.call_args.args[1])

    def test_preview_rejects_invalid_task_or_index_without_request(self):
        self.api.request = MagicMock(return_value={"text": "原始文字"})
        key = "a" * 32
        for bad_task, index in (("bad", 0), (None, 0), (key, -1), (key, 32), (key, True)):
            with self.subTest(bad_task=bad_task, index=index), self.assertRaisesRegex(
                    desktop.ClientError, "原文位置"):
                self.api.preview_source(bad_task, index)
        self.api.request.assert_not_called()
        self.assertEqual(self.api.preview_source(key, 0), "原始文字")
        self.api.request.assert_called_once_with(
            f"/api/tasks/{key}/sources/0", {}, source_preview=True)

    def test_word_paragraph_locator_requires_selected_original_and_sequential_projection(self):
        task, digest = "a" * 32, "c" * 64
        locator = {"task_id": task, "attachment": 1, "sha256": digest, "paragraph_count": 2}
        projected = "正文第 1 段：内文写到 正文第 2 段：\n\n正文第 2 段："
        record = {"kind": "docx", "text": projected, "word_locator": locator}
        self.api.request = MagicMock(return_value=record)
        for bad in (None, "", "sha", "A" * 64):
            with self.assertRaises(desktop.ClientError):
                self.api.word_paragraph_preview(task, 0, bad)
        self.api.request.assert_not_called()
        self.assertEqual(self.api.word_paragraph_preview(task, 0, digest), (projected, 2))
        for wrong in ({"kind": "text"}, {"word_locator": None},
                      *({"word_locator": {**locator, key: value}} for key, value in (
                          ("task_id", "b" * 32), ("attachment", 2), ("attachment", True),
                          ("sha256", "d" * 64), ("paragraph_count", True), ("paragraph_count", 513),
                          ("paragraph_count", 1))),
                      {"text": projected.replace("段：内文", "段：\n内文")},
                      {"text": projected.replace("正文第 1 段：", "正文第 2 段：")},
                      {"text": projected + "\r"}):
            with self.subTest(wrong=wrong), self.assertRaisesRegex(desktop.ClientError, "未显示原文"):
                self.api.request.return_value = {**record, **wrong}
                self.api.word_paragraph_preview(task, 0, digest)

    def test_explicit_text_mode_submits_zero_manual_sends_null(self):
        gui = object.__new__(desktop.Desktop)
        # Dispatch-only fixture: match the initialized workbench, including
        # its idle state and draft revision before the receipt arrives.
        gui.busy = False
        gui._form_controls_revision = 0
        gui.tree = MagicMock()
        gui.tree.selection.return_value = ()
        gui.prompt = MagicMock()
        gui.prompt.get.return_value = "只回答一个问题"
        gui.prompt.edit_modified.return_value = False
        gui.count = MagicMock()
        gui.count.get.return_value = ""
        gui.text_only = MagicMock()
        gui.api = self.api
        gui.api.request = MagicMock()
        gui.async_call = lambda label, work, done: work()
        for mode, expected in ((True, 0), (False, None)):
            with self.subTest(mode=mode):
                gui.api.request.reset_mock()
                gui.prompt.edit_modified.reset_mock()
                gui.text_only.get.return_value = mode
                gui.create()
                gui.api.request.assert_called_once_with(
                    "/api/tasks", {"instruction": "只回答一个问题", "expected": expected})
                gui.prompt.edit_modified.assert_called_once_with(False)

    def test_start_and_details_paths(self):
        self.api.request = MagicMock()
        self.api.start("b")
        self.api.request.assert_called_with("/api/tasks/b/start", {})
        self.api.task("b")
        self.api.request.assert_called_with("/api/tasks/b")


if __name__ == "__main__":
    unittest.main()
