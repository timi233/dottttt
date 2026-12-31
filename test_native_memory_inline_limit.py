"""A known invalid memory input stays editable in the same native dialog."""
from pathlib import Path
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from evidence.desktop import test_ordinary_memory_native as native

MEMORY = BASE + "/memory"
ORIGINAL = "同名的旧记忆"
TOO_LONG = "合成的新记忆" + "长" * 2048
VALID = TOO_LONG[:2048]


def fixture(folder, mode):
    case = native.OrdinaryMemoryNative()
    real = AssistantAPI.request
    writes, checked = [], []
    stage = 0
    old = None
    draft = "不提交的对话草稿"

    def request(api, path, data=None, **kwargs):
        if path.startswith(MEMORY) and data is not None:
            writes.append((path, data))
        return real(api,path,data,**kwargs)

    def over_limit_dialog(app, *, creating, abandon):
        title = "新增记忆" if creating else "编辑记忆"
        closed = False
        failures = []

        def fill():
            if closed:
                return
            dialog = next((w for w in app.root.winfo_children()
                           if w.winfo_class() == "Toplevel" and w.title() == title), None)
            if dialog is None:
                app.root.after(15, fill)
                return
            try:
                case.assertEqual(dialog.entry.get(), "" if creating else ORIGINAL)
                dialog.entry.delete(0, "end")
                dialog.entry.insert(0, TOO_LONG)
                dialog.ok()
                # Neither a closed dialog nor a launched mutation can pass.
                case.assertTrue(dialog.winfo_exists(), "known invalid input closed its editor")
                case.assertEqual(dialog.entry.get(), TOO_LONG)
                case.assertIn("原输入未丢弃", dialog.feedback.cget("text"))
                case.assertIn("2048", dialog.feedback.cget("text"))
                case.assertEqual(writes, [])
                checked.append(True)
                if mode == "live":
                    # Editing one character must update the count before pressing Save.
                    # The editor must not keep describing an earlier rejected value.
                    dialog.entry.delete(len(TOO_LONG)-1, "end")
                    dialog.update()
                    case.assertIn(f"当前 {len(TOO_LONG)-1} 字", dialog.feedback.cget("text"))
                    dialog.entry.delete(2048, "end")
                    dialog.update()
                    case.assertIn("尚未保存", dialog.feedback.cget("text"))
                    case.assertNotIn("原输入未丢弃", dialog.feedback.cget("text"))
                    case.click(dialog, "多行编辑")
                    editor = dialog.entry
                    editor.insert("end-1c", "\n𠮷")
                    dialog.update()
                    case.assertIn("当前 2050 字", dialog.feedback.cget("text"))
                    editor.delete("1.end", "end-1c")
                    dialog.update()
                    case.assertIn("尚未保存", dialog.feedback.cget("text"))
                    case.assertEqual(writes, [])
                    dialog.ok()
                elif abandon:
                    dialog.cancel()
                else:
                    dialog.entry.delete(0, "end")
                    dialog.entry.insert(0, VALID)
                    dialog.ok()
            except Exception as err:
                failures.append(err)
                if dialog.winfo_exists():
                    dialog.cancel()

        alarm = app.root.after(3500, lambda: [w.destroy() for w in app.root.winfo_children()
                                                if w.winfo_class() == "Toplevel" and w.title() == title])
        try:
            app.root.after(15, fill)
            case.click(app.panels["memory"][0], "新增记忆" if creating else "编辑所选")
        finally:
            closed = True
            app.root.after_cancel(alarm)
        if failures:
            raise failures[0]

    def drive(app):
        nonlocal stage, old
        if not app.snapshot or app.active:
            return False
        if stage == 0:
            old = real(app.api, MEMORY, {"text": ORIGINAL})
            app.compose.insert("1.0", draft)
            app.refresh(explicit=True)
        elif stage == 1:
            case.open_panel(app)
            case.assertEqual(app.selected_record("memory"), old)
            over_limit_dialog(app, creating=mode == "create", abandon=mode == "cancel")
        else:
            case.assertEqual(checked, [True])
            case.assertEqual(app.compose.get("1.0","end-1c"), draft)
            case.assertEqual(app._unverified_memory_changes, {})
            case.assertIsNone(app._pending_memory_create)
            rows = real(app.api, BASE)["memory"]
            if mode == "cancel":
                case.assertEqual(writes, [])
                case.assertEqual(rows, [old])
            else:
                case.assertEqual(len(writes),1)
                path, sent = writes[0]
                case.assertEqual(sent["text"], VALID)
                if mode == "create":
                    case.assertEqual(path, MEMORY + "/once")
                    case.assertEqual(len(rows), 2)
                    case.assertIn(old, rows)
                    case.assertEqual(sum(row["text"] == VALID for row in rows), 1)
                else:
                    case.assertEqual(path,MEMORY)
                    case.assertEqual(sent["id"],old["id"])
                    case.assertEqual(rows,[{**old,"text":VALID}])
            return True
        stage += 1
        return False

    with patch.object(AssistantAPI,"request",request), patch("server.ask_model",side_effect=AssertionError):
        case.run_app(folder/"memory.sqlite",drive,discard_verified_text=True)


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "private non-root native display and loopback required")
class NativeMemoryInlineLimit(unittest.TestCase):
    def check(self,mode):
        with TemporaryDirectory() as folder:
            result=subprocess.run([sys.executable,"-B",__file__,"--fixture",folder,mode],
                                  capture_output=True,text=True,timeout=35)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr[-3000:])

    def test_invalid_create_can_correct_in_same_dialog(self):
        self.check("create")

    def test_invalid_edit_can_correct_without_uncertain_request(self):
        self.check("edit")

    def test_edit_feedback_follows_corrections_across_editor_switch(self):
        self.check("live")

    def test_invalid_edit_can_cancel_without_any_change(self):
        self.check("cancel")


if __name__ == "__main__":
    if len(sys.argv)==4 and sys.argv[1]=="--fixture":
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        fixture(Path(sys.argv[2]),sys.argv[3])
    else:
        unittest.main()
