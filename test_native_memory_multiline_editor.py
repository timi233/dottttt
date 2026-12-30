"""A deliberately multiline local memory remains a document while editing it."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, thread_path
from evidence.desktop import test_ordinary_memory_native as native

NOTE = BASE + "/memory"
OLD = "合成行程\n第一段：济南\n第二段：青岛"
OTHER = "合成行程\n第一段：北京\n第二段：上海"
NEW = "合成行程\n第一段：济南\n第三站\n第二段：青岛"
DRAFT = "这两行留在原会话。\n没有发送。"


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "requires a fresh, isolated Linux display and loopback")
class MultilineMemory(unittest.TestCase):
    def test_edit_middle_line_cancel_then_save_same_note_return_to_draft(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        ui = native.OrdinaryMemoryNative()
        phase, writes = 0, []
        real = AssistantAPI.request
        original = neighbor = chat = None

        def observe(api, path, data=None, **kwargs):
            if data is not None:
                writes.append((path, data.copy()))
            return real(api, path, data, **kwargs)

        def edit(app, *, save):
            done, errors = [], []
            def interact():
                dlg = next((w for w in app.root.winfo_children() if w.winfo_class() == "Toplevel"
                            and w.title() == "编辑记忆" and w.winfo_viewable() and w.grab_current() is w), None)
                if dlg is None:
                    app.root.after(15, interact)
                    return
                try:
                    editor = dlg.entry
                    self.assertEqual(editor.winfo_class(), "Text",
                                     "saved line breaks cannot be navigated in a single-line field")
                    self.assertEqual(editor.get("1.0", "end-1c"), OLD)
                    dlg.update_idletasks()
                    lines = [editor.dlineinfo(i) for i in ("1.0","2.0","3.0")]
                    self.assertTrue(all(lines), (lines, editor.winfo_geometry(), dlg.winfo_geometry(), editor.yview()))
                    editor.focus_force()
                    editor.mark_set("insert", "2.end")
                    editor.event_generate("<KeyPress-Return>")
                    self.assertTrue(dlg.winfo_exists())
                    self.assertEqual(editor.index("insert"), "3.0")
                    editor.insert("insert", "第三站")
                    self.assertEqual(editor.get("1.0","end-1c"), NEW)
                    self.assertEqual(writes, [], "editing the body must not submit it")
                    done.append(True)
                    ui.click(dlg, "保存" if save else "取消")
                except Exception as exc:
                    errors.append(exc)
                    if dlg.winfo_exists():
                        dlg.cancel()
            def timeout():
                errors.append(AssertionError("multiline editor did not settle"))
                for w in app.root.winfo_children():
                    if w.winfo_class() == "Toplevel":
                        w.cancel()
            alarm = app.root.after(2500, timeout)
            try:
                app.root.after(10, interact)
                ui.click(app.panels["memory"][0], "编辑所选")
            finally:
                app.root.after_cancel(alarm)
            if errors:
                raise errors[0]
            self.assertEqual(done, [True])

        def visit(app):
            nonlocal phase, original, neighbor, chat
            if not app.snapshot or app.active:
                return False
            if phase == 0:
                original = real(app.api, NOTE, {"text": OLD})
                neighbor = real(app.api, NOTE, {"text": OTHER})
                with patch("tkinter.simpledialog.askstring", return_value="已有的合成会话"):
                    app.new_button.invoke()
            elif phase == 1:
                if not app.chat_id or len(app.snapshot["memory"]) != 2:
                    return False
                chat = app.chat_id
                app.compose.insert("1.0", DRAFT)
                _, box, detail = ui.open_panel(app)
                app.root.update()
                pos = [r["id"] for r in app._memory_rows].index(original["id"])
                box.selection_clear(0, "end")
                box.selection_set(pos)
                box.event_generate("<<ListboxSelect>>")
                app.root.update_idletasks()
                self.assertEqual(app.selected_record("memory"), original)
                self.assertEqual(detail.get("1.0", "end-1c"), OLD)
                writes.clear()  # the preceding deliberate creation of the synthetic conversation
                edit(app, save=False)
            elif phase == 2:
                self.assertEqual(writes, [])
                self.assertEqual(app.selected_record("memory"), original)
                self.assertCountEqual(real(app.api, BASE)["memory"], [original,neighbor])
                edit(app, save=True)
            else:
                self.assertEqual(len(writes), 1)
                self.assertEqual((writes[0][0], writes[0][1]["id"], writes[0][1]["text"]),
                                 (NOTE, original["id"], NEW))
                updated = {**original, "text": NEW}
                self.assertCountEqual(real(app.api, BASE)["memory"], [updated, neighbor])
                self.assertEqual(app.selected_record("memory"), updated)
                self.assertEqual(app.panels["memory"][3].get("1.0","end-1c"), NEW)
                app.tabs.select(app.chat_tab)
                self.assertEqual(app.chat_id, chat)
                self.assertEqual(app.compose.get("1.0","end-1c"), DRAFT)
                self.assertEqual(real(app.api, thread_path(chat))["messages"], [])
                return True
            phase += 1
            return False
        with TemporaryDirectory() as tmp, patch.object(AssistantAPI, "request", observe), patch(
                "server.ask_model", side_effect=AssertionError("no inference")):
            ui.run_app(Path(tmp)/"synthetic.sqlite", visit, discard_verified_text=True)

    def test_expand_first_entry_retain_cursor_and_explicit_save(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        ui = native.OrdinaryMemoryNative()
        real = AssistantAPI.request
        writes, done = [], []

        def record(api, path, data=None, **kwargs):
            if data is not None:
                writes.append((path, data.copy()))
            return real(api, path, data, **kwargs)

        def visit(app):
            if not app.snapshot or app.active:
                return False
            if done:
                rows = real(app.api, BASE)["memory"]
                self.assertEqual([row["text"] for row in rows], ["甲段\n乙段"])
                self.assertEqual([(path, data["text"]) for path, data in writes], [(NOTE + "/once", "甲段\n乙段")])
                self.assertEqual(real(app.api, BASE)["threads"], [])
                return True
            ui.open_panel(app)
            app.root.update()
            errors = []
            def expand():
                dlg = next((w for w in app.root.winfo_children() if w.winfo_class() == "Toplevel"
                            and w.title() == "新增记忆" and w.winfo_viewable() and w.grab_current() is w), None)
                if not dlg:
                    app.root.after(15, expand)
                    return
                try:
                    dlg.entry.insert(0, "甲段乙段")
                    dlg.entry.icursor(2)
                    ui.click(dlg, "多行编辑")
                    dlg.update_idletasks()
                    editor = dlg.entry
                    self.assertEqual(editor.get("1.0","end-1c"), "甲段乙段")
                    self.assertEqual(editor.index("insert"), "1.2")
                    editor.focus_force()
                    editor.event_generate("<KeyPress-Return>")
                    self.assertEqual(editor.get("1.0","end-1c"), "甲段\n乙段")
                    self.assertEqual(writes, [])
                    editor.event_generate("<KeyPress-Tab>")
                    self.assertIsNot(dlg.focus_get(), editor)
                    self.assertEqual(editor.get("1.0","end-1c"), "甲段\n乙段")
                    ui.click(dlg, "保存")
                    done.append(True)
                except Exception as e:
                    errors.append(e)
                    if dlg.winfo_exists():
                        dlg.cancel()
            def timeout():
                errors.append(AssertionError("no active create dialog"))
                for child in app.root.winfo_children():
                    if child.winfo_class() == "Toplevel":
                        child.cancel()
            alarm = app.root.after(2500, timeout)
            try:
                app.root.after(15, expand)
                ui.click(app.panels["memory"][0], "新增记忆")
            finally:
                app.root.after_cancel(alarm)
            if errors:
                raise errors[0]
            return False

        with TemporaryDirectory() as tmp, patch.object(AssistantAPI, "request", record), patch(
                "server.ask_model", side_effect=AssertionError("no inference")):
            ui.run_app(Path(tmp)/"synthetic.sqlite", visit)

    def test_expand_selected_range_keeps_reverse_anchor_and_exact_edit(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        ui = native.OrdinaryMemoryNative()
        original, neighbor = "🐸下次复核东库时间", "🐸下次复核西库时间"
        writes, ids = [], []
        real = AssistantAPI.request
        phase = 0

        def observe(api, path, data=None, **kw):
            if data is not None:
                writes.append((path, dict(data)))
            return real(api, path, data, **kw)

        def visit(app):
            nonlocal phase
            if not app.snapshot or app.active:
                return False
            if phase == 0:
                ids.extend(real(app.api, NOTE, {"text": s})["id"] for s in (original, neighbor))
                app.refresh()
            elif phase == 1:
                if len(app.snapshot["memory"]) != 2:
                    return False
                _, box, _ = ui.open_panel(app)
                idx = [r["id"] for r in app._memory_rows].index(ids[0])
                box.selection_clear(0, "end")
                box.selection_set(idx)
                box.event_generate("<<ListboxSelect>>")
                app.root.update_idletasks()
                errors = []

                def interact():
                    dlg = next((w for w in app.root.winfo_children() if w.winfo_class() == "Toplevel"
                                and w.title() == "编辑记忆" and w.winfo_viewable() and w.grab_current() is w), None)
                    if not dlg:
                        app.root.after(10, interact)
                        return
                    try:
                        entry = dlg.entry
                        entry.focus_force()
                        dlg.update()
                        entry.selection_clear()
                        # Pasted text can contain a line break even in a ttk.Entry.
                        entry.insert(0, "备注\n")
                        column = int(entry.tk.call("string", "length", "🐸下次复核"))
                        first = len("备注\n") + column
                        last = first + 2
                        entry.icursor(last)
                        entry.event_generate("<Shift-Left>")
                        entry.event_generate("<Shift-Left>")
                        self.assertEqual((entry.index("sel.first"), entry.index("sel.last"), entry.index("insert")),
                                         (first, last, first))
                        ui.click(dlg, "多行编辑")
                        editor = dlg.entry
                        self.assertEqual(tuple(map(str, editor.tag_ranges("sel"))), (f"2.{column}", f"2.{column + 2}"))
                        self.assertEqual(editor.index("insert"), f"2.{column}")
                        dlg.update()
                        editor.event_generate("<Shift-Right>")
                        self.assertEqual(editor.get("sel.first", "sel.last"), "库")
                        editor.event_generate("<KeyPress-A>")
                        self.assertEqual(editor.get("1.0", "end-1c"), "备注\n🐸下次复核东A时间")
                        self.assertFalse(writes, "switching editors or replacing a selection must not submit")
                        ui.click(dlg, "保存")
                    except Exception as exc:
                        errors.append(exc)
                        dlg.cancel()
                def timeout():
                    errors.append(AssertionError("missing active edit-memory dialog"))
                    for child in app.root.winfo_children():
                        if child.winfo_class() == "Toplevel":
                            child.cancel()
                alarm = app.root.after(2500, timeout)
                try:
                    app.root.after(10, interact)
                    ui.click(app.panels["memory"][0], "编辑所选")
                finally:
                    app.root.after_cancel(alarm)
                if errors:
                    raise errors[0]
            else:
                self.assertEqual([(p, d["id"], d["text"]) for p, d in writes], [(NOTE, ids[0], "备注\n🐸下次复核东A时间")])
                self.assertEqual({r["id"]: r["text"] for r in real(app.api, BASE)["memory"]},
                                 {ids[0]: "备注\n🐸下次复核东A时间", ids[1]: neighbor})
                return True
            phase += 1
            return False

        with TemporaryDirectory() as tmp, patch.object(AssistantAPI, "request", observe), patch(
                "server.ask_model", side_effect=AssertionError("no inference")):
            ui.run_app(Path(tmp) / "synthetic.sqlite", visit)
