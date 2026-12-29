"""Read ordinary notebook labels and switch pages without touching a draft."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from test_task_alerts import running_service
import test_native_chat_attachments as native


@skipUnless(sys.platform == "linux" and os.environ.get("DISPLAY"), "requires native X11")
class ShellTabReading(TestCase):
    def test_large_font_visible_labels_and_keyboard_roundtrip(self):
        helper = native.TestNativeChatAttachments()
        root, app = helper.root(), None
        original = root.tk.call("tk", "scaling")
        try:
            root.tk.call("tk", "scaling", 2.0)
            self.assertGreater(float(root.tk.call("tk", "scaling")), 1.9)
            with TemporaryDirectory() as tmp, running_service(Path(tmp) / "shell.sqlite") as port:
                api = native.RecordingAPI(port)
                app = native.InstalledWindow(root, api)
                helper.pump(root, lambda: app.snapshot and not app.active)
                if not app._workspace_style:
                    self.skipTest("ordinary X11 light workspace style required")
                tabs, draft = app.tabs, app.compose
                draft.insert("1.0", "尚未发送的两行\n留在原对话中。")
                draft.mark_set("insert", "2.3")
                draft.tag_add("sel", "2.0", "2.3")
                saved = (draft.get("1.0", "end-1c"), draft.index("insert"), draft.tag_ranges("sel"))
                api.writes.clear()
                for width in (700, 1024, 700):
                    root.geometry(f"{width}x500")
                    root.update()
                    self.assertEqual(root.winfo_width(), width)
                    # Measure the actual label element drawn by ttk, not its
                    # outer clickable tab (which also includes style padding).
                    pixels = {}
                    for x in range(tabs.winfo_width()):
                        if tabs.identify(x, 10) == "label":
                            i = tabs.index(f"@{x},10")
                            pixels[i] = pixels.get(i, 0) + 1
                    self.assertEqual(set(pixels), set(range(len(tabs.tabs()))))
                    font = app.ttk.Style(tabs).lookup("Work.TNotebook.Tab", "font") or "TkDefaultFont"
                    for i, page in enumerate(tabs.tabs()):
                        text = tabs.tab(page, "text")
                        full = root.tk.getint(root.tk.call("font", "measure", font, text))
                        self.assertGreaterEqual(pixels[i], full, (width, text, pixels[i], full))
                    # Real keys from an editor and a child of the last page,
                    # not programmatic selection of a tab.
                    self.assertEqual(tabs.select(), str(app.chat_tab))
                    draft.focus_force()
                    root.update()
                    draft.event_generate("<Control-Prior>")
                    root.update()
                    self.assertEqual(tabs.select(), str(app.panels["drafts"][0]))
                    root.focus_get().event_generate("<Control-Next>")
                    root.update()
                    self.assertEqual(tabs.select(), str(app.chat_tab))
                    self.assertEqual((draft.get("1.0", "end-1c"), draft.index("insert"),
                                      draft.tag_ranges("sel")), saved)
                    self.assertEqual(api.writes, [])
        finally:
            try:
                root.tk.call("tk", "scaling", original)
                self.assertEqual(root.tk.call("tk", "scaling"), original)
            finally:
                helper.close(root, app)
