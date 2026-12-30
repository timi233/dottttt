"""Native Tk hit-testing for first-use settings. No real model or user data."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from desktop_local_model_dialog import LocalModelDialog
from desktop_local_model_settings import DEFAULT_MODEL_URL, LocalModelPreferences, ModelLaunch


class ModelSetupViewport(TestCase):
    def test_compact_large_text_keeps_form_reachable_and_actions_clickable(self):
        self._exercise_form(active_parent=False)

    def test_active_window_keeps_focus_visible_through_reflow_and_respects_scroll(self):
        self._exercise_form(active_parent=True)

    def _exercise_form(self, *, active_parent):
        import tkinter as tk
        from tkinter import font
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("requires an actual Tk display")
        self.addCleanup(root.destroy)
        previous = root.tk.call("tk", "scaling")
        self.addCleanup(lambda: root.tk.call("tk", "scaling", previous))
        default_font = font.nametofont("TkDefaultFont", root=root)
        old_size = default_font.cget("size")
        self.addCleanup(lambda: default_font.configure(size=old_size))
        root.tk.call("tk", "scaling", 2.0)
        default_font.configure(size=18)
        root.geometry("600x400+0+0")
        root.update()
        if active_parent:
            root.focus_force()
            root.update()
        with TemporaryDirectory() as folder, \
                mock.patch("desktop_local_model_dialog.read_model_availability") as probe:
            prefs = LocalModelPreferences(Path(folder).resolve())
            with mock.patch.object(prefs, "save", side_effect=AssertionError("unexpected write")):
                dialog = LocalModelDialog(root, prefs, ModelLaunch(None, DEFAULT_MODEL_URL, "missing"), 8765)
                try:
                    w = dialog.window
                    w.geometry("600x400+0+0")
                    root.update()

                    def hit(wid):
                        self.assertTrue(wid.winfo_ismapped(), wid)
                        x = wid.winfo_rootx() + wid.winfo_width() // 2
                        y = wid.winfo_rooty() + wid.winfo_height() // 2
                        self.assertGreaterEqual(x, max(0, w.winfo_rootx()))
                        self.assertGreaterEqual(y, max(0, w.winfo_rooty()))
                        self.assertLessEqual(x, min(w.winfo_screenwidth(), w.winfo_rootx() + w.winfo_width()))
                        self.assertLessEqual(y, min(w.winfo_screenheight(), w.winfo_rooty() + w.winfo_height()))
                        self.assertIs(w.winfo_containing(x, y), wid)
                        return x - wid.winfo_rootx(), y - wid.winfo_rooty()

                    def click(wid):
                        x, y = hit(wid)
                        wid.event_generate("<ButtonPress-1>", x=x, y=y)
                        wid.event_generate("<ButtonRelease-1>", x=x, y=y)
                        root.update()

                    buttons = dialog.check_button.master.winfo_children()
                    self.assertTrue(dialog.save_button.instate(["disabled"]))
                    for button in buttons:
                        hit(button)
                    self.assertEqual(len(buttons), 4)
                    if active_parent:
                        # The open dialog chose its own initial control; don't
                        # manufacture another FocusIn to rescue its first layout.
                        self.assertIs(w.focus_get(), dialog.toggle)
                        hit(dialog.toggle)
                    else:
                        dialog.toggle.focus_force()
                        root.update()
                    if active_parent:
                        # Resize an *already focused* form in both directions.
                        # Rewrapping early labels changes the checkbox's position.
                        for width in (440, 600):
                            w.geometry(f"{width}x400+0+0")
                            root.update()
                            self.assertIs(w.focus_get(), dialog.toggle)
                            hit(dialog.toggle)
                            if width == 440:
                                # The user leaves the control at the top of the
                                # narrow pane. Widening unwraps the text above it.
                                body = dialog.layout.body
                                y = dialog.toggle.winfo_rooty() - body.winfo_rooty()
                                dialog.layout.canvas.yview_moveto(y / body.winfo_height())
                                root.update()
                                hit(dialog.toggle)
                    click(dialog.toggle)
                    self.assertTrue(dialog.enabled.get())
                    for field, value in ((dialog.name_field, "synthetic-local"), (dialog.port_field, "11434")):
                        if active_parent:
                            w.focus_get().event_generate("<Tab>")
                        else:
                            field.focus_force()
                        # A genuine focus transition reveals the field without a click.
                        root.update()
                        self.assertIs(w.focus_get(), field)
                        hit(field)
                        field.delete(0, "end")
                        field.insert(0, value)
                    if active_parent:
                        # Moving the scrollbar doesn't change focus and mustn't
                        # bounce back to the focused field on a Configure event.
                        canvas = dialog.layout.canvas
                        canvas.yview_moveto(1)
                        root.update()
                        self.assertAlmostEqual(canvas.yview()[1], 1)
                        self.assertIs(w.focus_get(), dialog.port_field)
                    click(dialog.check_button)
                    self.assertIn("格式正确", dialog.detail.get())
                    self.assertTrue(dialog.test_button.instate(["!disabled"]))
                    self.assertTrue(dialog.save_button.instate(["!disabled"]))
                    # Scrolling the contents never moves the action row or contacts the model.
                    for button in buttons:
                        hit(button)
                    self.assertEqual(prefs.load().status, "missing")
                    probe.assert_not_called()
                finally:
                    dialog.close()
                    root.update()

    def test_format_result_can_be_read_from_fixed_actions_in_short_window(self):
        import tkinter as tk
        from tkinter import font
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("requires an actual Tk display")
        self.addCleanup(root.destroy)
        prev = root.tk.call("tk", "scaling")
        self.addCleanup(lambda: root.tk.call("tk", "scaling", prev))
        root.tk.call("tk", "scaling", 2)
        default_font = font.nametofont("TkDefaultFont", root=root)
        old = default_font.cget("size")
        self.addCleanup(lambda: default_font.configure(size=old))
        default_font.configure(size=16)
        root.update()
        with TemporaryDirectory() as tmp, mock.patch("desktop_local_model_dialog.read_model_availability") as probe:
            prefs = LocalModelPreferences(Path(tmp).resolve())
            d = LocalModelDialog(root, prefs, ModelLaunch(None, DEFAULT_MODEL_URL, "missing"),
                                 8765, attachment_only=True)
            try:
                w = d.window
                w.geometry("520x380+0+0")
                w.update()
                d.toggle.invoke()
                d.name.set("fixture-local")
                d.port.set("8765")
                result = next(label for label in d.layout.labels
                              if str(label.cget("textvariable")) == str(d.detail))

                def activate_check():
                    d.check_button.focus_force()
                    d.layout.canvas.yview_moveto(0)
                    w.update()
                    d.check_button.event_generate("<Key-space>")
                    w.update()

                def result_visible():
                    x = result.winfo_rootx() + result.winfo_width() // 2
                    for y in (result.winfo_rooty() + 1,
                              result.winfo_rooty() + result.winfo_height() - 2):
                        self.assertIs(w.winfo_containing(x, y), result, d.detail.get())

                activate_check()
                self.assertIn("不能与当前助理端口相同", d.detail.get())
                result_visible()
                self.assertTrue(d.test_button.instate(["disabled"]))
                self.assertTrue(d.save_button.instate(["disabled"]))
                d.port.set("11435")
                activate_check()
                self.assertIn("格式正确", d.detail.get())
                result_visible()
                self.assertTrue(d.save_button.instate(["!disabled"]))
                self.assertEqual(prefs.load().status, "missing")
                # Checking the correction was not a write. An explicit later
                # save should visibly describe the required manual restart.
                d.save_button.focus_force()
                d.layout.canvas.yview_moveto(0)
                w.update()
                with mock.patch.object(d._messagebox, "askyesno", return_value=True):
                    d.save_button.event_generate("<Key-space>")
                    w.update()
                self.assertEqual(prefs.load().selection.port, 11435)
                self.assertIn("重新打开", d.detail.get())
                result_visible()
                probe.assert_not_called()
            finally:
                d.close()
                root.update()

    def test_large_text_review_choice_confirmation_reopen_and_endpoint_change(self):
        import tkinter as tk
        from tkinter import font, messagebox
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("requires an actual Tk display")
        self.addCleanup(root.destroy)
        prev = root.tk.call("tk", "scaling")
        self.addCleanup(lambda: root.tk.call("tk", "scaling", prev))
        root.tk.call("tk", "scaling", 2.0)
        default_font = font.nametofont("TkDefaultFont", root=root)
        old_size = default_font.cget("size")
        self.addCleanup(lambda: default_font.configure(size=old_size))
        default_font.configure(size=18)
        root.geometry("440x400+0+0")
        root.update()
        root.focus_force()
        with TemporaryDirectory() as tmp, mock.patch("desktop_local_model_dialog.read_model_availability") as probe:
            prefs = LocalModelPreferences(Path(tmp).resolve())
            from desktop_local_model_settings import choose_model_launch
            def open_dialog():
                d = LocalModelDialog(root, prefs, choose_model_launch(
                    prefs, assistant_port=8765, cli_model=None, cli_url=None), 8765)
                d.window.geometry("440x400+0+0")
                root.update()
                return d
            d = open_dialog()
            try:
                d.toggle.invoke()
                d.name.set("fixture-a")
                button = d.review_choices[2]
                button.focus_force()
                root.update()
                x, y = button.winfo_rootx() + button.winfo_width() // 2, button.winfo_rooty() + button.winfo_height() // 2
                self.assertIs(d.window.winfo_containing(x, y), button)
                self.assertLessEqual(button.winfo_rootx() + button.winfo_width(),
                                     d.window.winfo_rootx() + d.window.winfo_width())
                x -= button.winfo_rootx()
                y -= button.winfo_rooty()
                button.event_generate("<ButtonPress-1>", x=x, y=y)
                button.event_generate("<ButtonRelease-1>", x=x, y=y)
                root.update()
                self.assertEqual(d.review_mode.get(), "gbnf")
                self.assertEqual(prefs.load().status, "missing")
                d.check_button.invoke()
                with mock.patch.object(messagebox, "askyesno", return_value=False) as confirm:
                    d.save_button.invoke()
                self.assertIn("GBNF", confirm.call_args.args[1])
                self.assertIn("每批仍须单独允许", confirm.call_args.args[1])
                self.assertEqual(prefs.load().status, "missing")
                with mock.patch.object(messagebox, "askyesno", return_value=True):
                    d.save_button.invoke()
            finally:
                d.close()
            d = open_dialog()
            try:
                self.assertEqual(d.preview.launch.attachment_review_mode, "gbnf")
                self.assertEqual(d.review_mode.get(), "gbnf")
                d.name.set("fixture-b")
                self.assertEqual(d.review_mode.get(), "off")
                d.review_choices[1].invoke()
                d.port.set("31213")
                self.assertEqual(d.review_mode.get(), "off")
                d.review_choices[1].invoke()
                d.toggle.invoke()
                self.assertEqual(d.review_mode.get(), "off")
                self.assertTrue(all(b.instate(["disabled"]) for b in d.review_choices))
                self.assertEqual(prefs.load().selection.name, "fixture-a")
                probe.assert_not_called()
            finally:
                d.close()
