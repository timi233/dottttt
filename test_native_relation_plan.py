"""Ordinary Tk's local relation preview, adoption and separate attachment send."""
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

NATURAL = "帮我查一下「设备号」是「Aster-71」的「分拣区」原文是什么？"
AMBIGUOUS = "请查看设备所在分拣区，也比较版本日期"
CANONICAL = "逐份核对这2份附件中「设备号」为「Aster-72」的「分拣区」原文值"
FIELDS = ("设备号", "Aster-72", "分拣区")
VALUE = "Lilac-28"


def exercise(folder, mode):
    case = native.OrdinaryMemoryNative()
    real = AssistantAPI.request
    writes, owners = [], []
    stage = 0
    paths = []
    for name, raw, _ in (
            txt(f"设备号\t分拣区\nOther-16\t{VALUE}\nAster-72\t{VALUE}", "一号.txt"),
            book_xml(cols(1, "设备号", "分拣区") + cols(5, "Other-16", VALUE) + cols(9, "Aster-72", VALUE))):
        p = folder / name
        p.write_bytes(raw)
        paths.append(str(p))

    def request(api, path, data=None, **kw):
        if data is not None:
            writes.append(path)
        return real(api, path, data, **kw)

    def walk(w):
        yield w
        for child in w.winfo_children():
            yield from walk(child)

    def draft(app):
        return app.compose.get("1.0", "end-1c")

    def open_review(app):
        button = getattr(app, "attachment_relation_plan", None)
        case.assertIsNotNone(button, "可核对的 TXT+XLSX 草稿没有可编辑的本地问法入口")
        case.assertTrue(button.winfo_viewable())
        with patch("assistant_desktop.read_chat_attachments",
                   side_effect=AssertionError("opening a text-only plan must not reread originals")):
            button.invoke()
        app.root.update_idletasks()
        win = app._relation_plan_window
        case.assertIsNotNone(win)
        case.assertTrue(win.winfo_viewable())
        controls = list(walk(win))
        edits = [w for w in controls if w.winfo_class() == "TEntry"]
        adopt = next(w for w in controls if w.winfo_class() == "TButton" and w.cget("text") == "采用此问法")
        texts = lambda: [w.cget("text") for w in controls if w.winfo_class() == "TLabel"]
        case.assertEqual(len(edits), 3)
        case.assertEqual(writes, [])
        return win, edits, adopt, texts

    def fill(edit, text):
        edit.delete(0, "end")
        edit.insert(0, text)

    def pick(app, ident):
        ix = next(i for i, row in enumerate(app.thread_rows) if row["id"] == ident)
        app.threads.selection_clear(0, "end")
        app.threads.selection_set(ix)
        app.threads.event_generate("<<ListboxSelect>>")

    def remove(app, ix):
        app.attachment_list.selection_clear(0, "end")
        app.attachment_list.selection_set(ix)
        app.attachment_list.event_generate("<<ListboxSelect>>")
        app.attachment_remove.invoke()

    def drive(app):
        nonlocal stage
        if not app.snapshot or app.active:
            return False
        if stage == 0:
            owners[:] = [real(app.api, BASE + "/threads", {"title":"同名分拣"})["id"] for _ in range(2)]
            app.refresh(explicit=True)
        elif stage == 1:
            if app.chat_id != owners[0]:
                if any(row["id"] == owners[0] for row in app.thread_rows):
                    pick(app, owners[0])
                return False
            app.root.geometry("700x500")
            with patch("tkinter.filedialog.askopenfilenames", new=lambda *a, **kw:tuple(paths)):
                app.attach_button.invoke()
        elif stage == 2:
            case.assertEqual(app.attachment_list.size(), 2)
            app.root.update_idletasks()
            for button in (app.attachment_field_example, app.attachment_relation_plan):
                case.assertTrue(button.winfo_viewable())
                case.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth())
                case.assertGreaterEqual(button.winfo_height(), button.winfo_reqheight())
                case.assertLessEqual(button.winfo_rootx() + button.winfo_width(),
                                     app.attachment_examples.winfo_rootx() + app.attachment_examples.winfo_width())
            raw = NATURAL if mode == "natural" else AMBIGUOUS
            app.compose.insert("1.0", raw)
            app.compose.event_generate("<KeyRelease>", keysym="a")
            app.root.update_idletasks()
            win, edits, adopt, texts = open_review(app)
            case.assertEqual([e.get() for e in edits], ["设备号","Aster-71","分拣区"] if mode == "natural" else ["","",""])
            if mode != "natural":
                case.assertTrue(adopt.instate(["disabled"]))
            for edit, text in zip(edits, FIELDS):
                fill(edit, text)
            case.assertIn(CANONICAL, texts())
            app.root.update_idletasks()
            for control in walk(win):
                if control.winfo_class() in ("TLabel", "TButton"):
                    case.assertTrue(control.winfo_viewable())
                    case.assertGreaterEqual(control.winfo_width(), control.winfo_reqwidth())
                    case.assertGreaterEqual(control.winfo_height(), control.winfo_reqheight())
                    case.assertLessEqual(control.winfo_rootx() + control.winfo_width(),
                                         win.winfo_rootx() + win.winfo_width())
                    case.assertLessEqual(control.winfo_rooty() + control.winfo_height(),
                                         win.winfo_rooty() + win.winfo_height())
            case.assertTrue(adopt.instate(["!disabled"]))
            fill(edits[2], "设备号")
            case.assertTrue(adopt.instate(["disabled"]))
            fill(edits[2], "分拣区")
            case.assertEqual(draft(app), raw)
            case.assertEqual(writes, [])
            if mode == "guard":
                # An edit and immediate undo can restore identical bytes
                # without a Tk KeyRelease. The old preview must retire now.
                app.compose.edit_separator()
                app.compose.insert("end-1c", "晚到输入")
                app.compose.edit_separator()
                app.compose.edit_undo()
                case.assertEqual(draft(app), raw)
                case.assertFalse(win.winfo_exists())
                case.assertIsNone(app._relation_plan_window)
                case.assertEqual(writes, [])
                win2, edits2, _, _ = open_review(app)
                for edit, text in zip(edits2, FIELDS):
                    fill(edit, text)
                pick(app, owners[1])
                case.assertFalse(win2.winfo_exists())
                stage = 5
                return False
            with patch("assistant_desktop.read_chat_attachments",
                       side_effect=AssertionError("adopting a text-only plan must not reread originals")):
                adopt.invoke()
            case.assertFalse(win.winfo_exists())
            case.assertEqual(draft(app), CANONICAL)
            case.assertEqual(writes, [])
            case.assertEqual(real(app.api, thread_path(owners[0]) + "/task-links")["tasks"], [])
            app.send_button.invoke()
            case.assertFalse(app.attachment_relation_plan.winfo_manager(),
                             "frozen attachment task must not accept a new local plan")
        elif stage == 3:
            links = real(app.api, thread_path(owners[0]) + "/task-links")["tasks"]
            if not links or links[0]["state"] != "complete":
                if links:
                    case.assertNotEqual(links[0]["state"], "failed")
                app.refresh(explicit=True)
                return False
            task = links[0]["task_id"]
            if app.attachment_history_rows != ((task, "complete"),):
                app.refresh(explicit=True)
                return False
            case.assertEqual(writes, [thread_path(owners[0]) + "/attachment-batches"]
                             + [f"/api/tasks/{task}/files"] * 2)
            result = real(app.api, f"/api/tasks/{task}")
            case.assertEqual(result["instruction"], CANONICAL)
            app.attachment_history_button.invoke()
            app.attachment_read.invoke()
        elif stage == 4:
            card = app.attachment_card.get("1.0", "end-1c")
            case.assertIn("已核对原文关系 · 2 份附件", card)
            case.assertIn(VALUE, card)
            case.assertIn("未调用模型", card)
            case.assertEqual(draft(app), "")
            case.assertEqual(real(app.api, thread_path(owners[1]) + "/task-links")["tasks"], [])
            return True
        elif stage == 5:
            case.assertEqual(app.chat_id, owners[1])
            case.assertFalse(app.attachment_relation_plan.winfo_manager())
            pick(app, owners[0])
        elif stage == 6:
            case.assertEqual(app.chat_id, owners[0])
            case.assertEqual(draft(app), AMBIGUOUS)
            win, edits, _, _ = open_review(app)
            for edit, text in zip(edits, FIELDS):
                fill(edit, text)
            other_tab = next(t for t in app.tabs.tabs() if t != str(app.chat_tab))
            app.tabs.select(other_tab)
            app.tabs.select(app.chat_tab)
            app.root.update()
            case.assertFalse(win.winfo_exists(), "queued tab A→B→A must retire earlier review")
            stage = 7
            return False
        elif stage == 7:
            win, edits, _, _ = open_review(app)
            for edit, text in zip(edits, FIELDS):
                fill(edit, text)
            remove(app, 1)
            case.assertFalse(win.winfo_exists())
            case.assertFalse(app.attachment_relation_plan.winfo_manager())
            case.assertEqual(draft(app), AMBIGUOUS)
            case.assertEqual(writes, [])
            remove(app, 0)
            app.compose.delete("1.0", "end")
            case.assertEqual(real(app.api, thread_path(owners[0]) + "/task-links")["tasks"], [])
            return True
        stage += 1
        return False

    with patch.object(AssistantAPI, "request", request), patch("server.ask_model", side_effect=AssertionError("offline only")):
        case.run_app(folder / "ordinary.sqlite", drive)


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "private native display and isolated loopback required")
class NativeRelationPlan(unittest.TestCase):
    def check(self, mode):
        with TemporaryDirectory() as folder:
            result = subprocess.run([sys.executable, "-B", __file__, "--fixture", folder, mode],
                                    capture_output=True, text=True, timeout=35)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr[-3500:])

    def test_natural_literal_fields_edit_adopt_then_explicit_real_offline_send(self):
        self.check("natural")

    def test_unrecognized_sentence_starts_blank_and_requires_explicit_three_slots(self):
        self.check("manual")

    def test_edit_undo_same_name_visit_and_file_change_retire_old_local_review(self):
        self.check("guard")


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--fixture":
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        exercise(Path(sys.argv[2]), sys.argv[3])
    else:
        unittest.main()
