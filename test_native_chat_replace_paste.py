"""Replacing a selected chat instruction must not leave the old command in it."""
from http.client import HTTPConnection
from pathlib import Path
import os
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "requires real X11 in private loopback")
class ChatReplacePaste(unittest.TestCase):
    def test_reverse_selection_and_select_all_replace_without_sending_old_instruction(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        driver = native.OrdinaryMemoryNative()
        original = "计划：发送文件\n给旧收件人。"
        revised = "计划：仅在本机整理\n不发送。"
        final = "只做本地汇总\n保留𠮷字"
        writes = []
        real = HTTPConnection.request

        def observe(conn, method, path, *args, **kwargs):
            if method == "POST":
                writes.append(path)
            return real(conn, method, path, *args, **kwargs)

        sent = False
        def drive(app):
            nonlocal sent
            if not app.snapshot or app.active:
                return False
            entry = app.compose
            if not sent:
                entry.focus_force()
                entry.update()
                value = lambda: entry.get("1.0", "end-1c")
                def paste(text):
                    entry.clipboard_clear()
                    entry.clipboard_append(text)
                    entry.event_generate("<Control-v>")
                    entry.update()
                paste(original)  # No selection: ordinary insertion unchanged.
                entry.edit_separator()
                entry.mark_set("insert", "1.3")
                end = entry.index("end-2c")
                entry.tag_add("sel", "insert", end)  # insertion cursor at leading edge
                entry.clipboard_clear()
                entry.event_generate("<Control-v>")
                entry.update()
                self.assertEqual(value(), original)
                self.assertTrue(entry.tag_ranges("sel"), "missing clipboard changed draft selection")
                # A real Tcl selection supplier runs while clipboard_get is waiting.
                # If the edit target moves then, a stale replacement must be ignored.
                supplier = app.tk.Label(app.root)
                offered = []
                def supply(offset, length):
                    offered.append(True)
                    entry.mark_set("insert", "end-1c")
                    return "stale"[int(offset):int(offset)+int(length)]
                supplier.selection_handle(supply, selection="CLIPBOARD", type="UTF8_STRING")
                supplier.selection_own(selection="CLIPBOARD")
                entry.event_generate("<Control-v>")
                entry.update()
                self.assertTrue(offered)
                self.assertEqual(value(), original)
                self.assertEqual(entry.index("insert"), entry.index("end-1c"))
                supplier.destroy()
                entry.mark_set("insert", "1.3")
                paste("仅在本机整理\n不发送")
                self.assertEqual(value(), revised, "stale instruction still present after replacing selection")
                self.assertFalse(entry.tag_ranges("sel"))
                self.assertEqual(entry.get("insert", "end-1c"), "。")
                entry.event_generate("<<Undo>>")
                entry.update()
                self.assertEqual(value(), original)
                entry.event_generate("<<Redo>>")
                entry.update()
                self.assertEqual(value(), revised)
                entry.event_generate("<Control-a>")
                paste(final)
                self.assertEqual(value(), final)
                self.assertEqual(writes, [])
                self.assertEqual(app.api.request(BASE)["threads"], [])
                entry.event_generate("<Control-Return>")
                sent = True
                return False
            if app.chat_id is None:
                return False
            doc = app.api.request(BASE + "/threads/" + app.chat_id)
            self.assertEqual([m["text"] for m in doc["messages"] if m["role"] == "user"], [final])
            self.assertEqual(len(app.api.request(BASE)["threads"]), 1)
            self.assertTrue(writes)
            self.assertEqual(entry.get("1.0", "end-1c"), "")
            return True

        with TemporaryDirectory() as tmp, patch.object(HTTPConnection, "request", observe), patch(
                "server.ask_model", side_effect=AssertionError("offline only")) as model:
            driver.run_app(Path(tmp) / "synthetic.sqlite", drive)
            model.assert_not_called()
