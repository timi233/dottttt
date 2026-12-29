"""Opt-in native desktop: long distinct basenames remain inspectable before removal."""
import gc
from pathlib import Path
from tempfile import TemporaryDirectory
from tkinter import font, ttk
import unittest
from unittest.mock import patch

import test_native_chat_attachments as fixture


class DraftNameOverflow(unittest.TestCase):
    def test_inspect_differing_tails_without_reopening_or_sending(self):
        ui = fixture.TestNativeChatAttachments()
        root, app = ui.root(), None
        try:
            with TemporaryDirectory() as folder, fixture.running_service(Path(folder) / "case.sqlite") as port:
                control, api = fixture.AssistantAPI(port), fixture.RecordingAPI(port)
                owner = control.request(fixture.BASE + "/threads", {"title":"三份待整理原件"})["id"]
                app = fixture.InstalledWindow(root, api)
                root.geometry("700x580")
                ui.pump(root, lambda: app.chat_id == owner and not app.active)
                app.compose.insert("1.0", "等我核对完，再一起整理")
                prefix = "Q" * 85
                files = [Path(folder) / (prefix + suffix) for suffix in ("-west.txt", "-east.txt")]
                files.append(Path(folder) / "keep.txt")
                for f, raw in zip(files, (b"111", b"222", b"333")):
                    f.write_bytes(raw)
                ui.pick(root, app, *files)
                root.update()
                box = app.attachment_list
                self.assertEqual(box.size(), 3)
                self.assertIn("3 /", app.attachment_summary.get())
                self.assertIsNotNone(box.bbox(1))
                self.assertGreater(font.Font(root=root, font=box.cget("font")).measure(prefix), box.winfo_width())
                self.assertEqual(box.xview()[0], 0)
                self.assertLess(box.xview()[1], 1)
                # A mouse user must have a discoverable way to inspect the clipped
                # suffixes; neither opening a source again nor changing its name is needed.
                bars = [w for w in app.attachment_list_row.winfo_children()
                        if isinstance(w, ttk.Scrollbar) and str(w.cget("orient")) == "horizontal"
                        and w.winfo_viewable()]
                self.assertEqual(len(bars), 1, "distinct filename endings are clipped without a visible horizontal reader")
                bar = bars[0]
                with patch("tkinter.filedialog.askopenfilenames", side_effect=AssertionError("unexpected file dialog")), \
                        patch("assistant_desktop.read_chat_attachments", side_effect=AssertionError("unexpected reread")):
                    y = bar.winfo_height() // 2
                    thumb = [x for x in range(bar.winfo_width()) if bar.identify(x,y).endswith(("thumb","grip"))]
                    self.assertTrue(thumb, "a visible draggable scrollbar thumb is required")
                    start, end = thumb[len(thumb)//2], bar.winfo_width()-1
                    bar.event_generate("<ButtonPress-1>", x=start, y=y)
                    bar.event_generate("<B1-Motion>", x=end, y=y)
                    bar.event_generate("<ButtonRelease-1>", x=end, y=y)
                    root.update()
                    self.assertEqual(box.xview()[1],1)
                    self.assertGreater(box.xview()[0],0)
                    self.assertEqual(box.curselection(), ())
                    def click_row(i):
                        _, y0, _, h = box.bbox(i)
                        for e in ("<ButtonPress-1>", "<ButtonRelease-1>"):
                            box.event_generate(e,x=8,y=y0+h//2)
                        root.update()
                        self.assertEqual(box.curselection(), (i,))
                        self.assertFalse(app.attachment_remove.instate(("disabled",)))
                        app.attachment_remove.invoke()
                        root.update()
                    click_row(1)
                    self.assertEqual([(f.filename,f.data) for f in app.attachment_drafts[owner]],
                                     [(files[0].name,b"111"),("keep.txt",b"333")])
                    self.assertIn("2 /", app.attachment_summary.get())
                    # Use an independent keyboard gesture for the next row.
                    box.focus_force()
                    root.update()
                    box.event_generate("<Control-Home>")
                    root.update()
                    self.assertEqual(box.curselection(), (0,))
                    box.event_generate("<Delete>")
                    root.update()
                    self.assertEqual(box.xview(),(0.,1.))
                    self.assertFalse(bar.winfo_viewable(), "short names should not cost another row")
                    self.assertEqual([(f.filename,f.data) for f in app.attachment_drafts[owner]], [("keep.txt",b"333")])
                    self.assertEqual(app.compose.get("1.0","end-1c"), "等我核对完，再一起整理")
                    self.assertEqual(api.writes, [])
                    self.assertEqual(control.tasks(), [])
        finally:
            ui.close(root, app)
            app = root = None
            gc.collect()
