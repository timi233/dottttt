"""Independent ordinary desktop attachment input; synthetic local data only.

This baseline is NOT evidence of an opted-in model, a transport call or a
published answer. It witnesses the default-off receipt and restart/export.
No fixture, expected value or callback belongs in a packaged runtime module.
"""
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from weakref import ref
from unittest.mock import patch

from assistant_desktop import row_id, thread_path
from evidence.desktop import test_ordinary_memory_native as native


NAME = "归档回执.txt"
QUESTION = "请在这三份演练材料中核实「归档柜位」：只有原文完全一致时才告诉我该值，并把三处原句给我。"
# Three individually authored documents, not generated from provider output
# or SQLite. Same title, distinct ordered bytes and physical line positions.
ORIGINALS = (
    "交接区：北侧\r\n归档柜位：白榆 B-27\r\n签收条：松果九号\r\n".encode("utf-8"),
    "交接区：南侧\n签收条：红穗五号\n\n归档柜位：白榆 B-27\n".encode("utf-8"),
    "交接区：西侧\r\n签收条：青瓦七号\r\n归档柜位：白榆 B-27\r\n".encode("utf-8"),
)
MANIFEST = tuple((NAME, sha256(body).hexdigest()) for body in ORIGINALS)
CITATIONS = ((1, 2), (2, 4), (3, 3))
QUOTE = "归档柜位：白榆 B-27"


def make_originals(root):
    paths = []
    for i, body in enumerate(ORIGINALS, 1):
        base = root / str(i)
        base.mkdir(mode=0o700)
        path = base / NAME
        path.write_bytes(body)
        paths.append(str(path))
    return tuple(paths)


def run_releasing_window(test, harness, database, driver):
    """An ended ordinary launcher must not hand its Tcl owner to the next HTTP worker."""
    # GUI dialog replacements must not record their parent (MagicMock.call_args).
    owners = []
    def observe(app):
        if not owners:
            owners.append(ref(app.root))
        return driver(app)
    harness.run_app(database, observe)
    test.assertEqual(len(owners), 1)
    # No forced collection: this must hold before the next service thread starts.
    test.assertIsNone(owners[0](), "destroyed ordinary Tk window retained after launcher exit")


def receipt_and_export(test, app, thread, task):
    links = app.api.request(thread_path(thread) + "/task-links")["tasks"]
    test.assertEqual([(r["task_id"], r["state"], r.get("inline")) for r in links], [(task, "complete", True)])
    saved = app.api.task(task)["result"]
    test.assertEqual(tuple((r["filename"], r["sha256"]) for r in saved["files"]), MANIFEST)
    with closing(HTTPConnection("127.0.0.1", app.api.port, timeout=4)) as client:
        client.request("GET", f"/api/tasks/{task}/result.md")
        with client.getresponse() as response:
            test.assertEqual(response.status, 200)
            content = response.read(131073)
    test.assertLessEqual(len(content), 131072)
    text = content.decode("utf-8")
    for name, digest in MANIFEST:
        test.assertIn(name, text)
        test.assertIn(digest, text)
    return saved, content


@unittest.skipUnless(sys.platform == "linux" and os.environ.get("DISPLAY"), "isolated Linux X11")
class OrdinaryIndependentReceipt(unittest.TestCase):
    def test_default_off_one_native_submission_then_same_receipt_after_restart(self):
        harness = native.OrdinaryMemoryNative()
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = make_originals(root)
            db = root / "owned.sqlite"
            thread = task = first = None
            seen = set()
            def drive(app, *, repeat):
                nonlocal thread, task, first
                if not app.snapshot or app.active:
                    return False
                self.assertFalse(app.snapshot["model_enabled"])
                if not thread:
                    if not app.chat_id:
                        with patch("tkinter.simpledialog.askstring", lambda *a, **kw: "独立合成归档验收"):
                            app.new_button.invoke()
                        return False
                    thread = app.chat_id
                if app.chat_id != thread:
                    rows = [i for i,r in enumerate(app.thread_rows) if row_id(r)==thread]
                    if rows:
                        app.threads.selection_clear(0, "end")
                        app.threads.selection_set(rows[0])
                        app.threads.event_generate("<<ListboxSelect>>")
                    return False
                if task is None and not repeat:
                    pick = app.attachment_links.get(thread)
                    if not pick:
                        if app.attachment_list.size()==0:
                            self.assertEqual(app.api.tasks(), [])
                            with patch("tkinter.filedialog.askopenfilenames", lambda **kw: paths):
                                app.attach_button.invoke()
                        else:
                            self.assertEqual(app.attachment_list.size(), 3)
                            app.compose.insert("1.0", QUESTION)
                            app.send_button.invoke()
                        return False
                    if pick[1] != "complete":
                        return False
                    task = pick[0]
                self.assertEqual([r["batch_id"] for r in app.api.tasks()], [task])
                if app.attachment_history_rows != ((task, "complete"),):
                    return False
                if not app.attachment_history_open:
                    app.attachment_history_button.invoke()
                    return False
                if repeat not in seen:
                    self.assertFalse(app.attachment_read.instate(["disabled"]))
                    app.attachment_read.invoke()
                    seen.add(repeat)
                    return False
                card = app.attachment_card.get("1.0", "end")
                self.assertIn(MANIFEST[0][1][:12], card)
                found=receipt_and_export(self, app, thread, task)
                self.assertEqual(found[0]["mode"], "offline")
                self.assertIn("不是对任务指令的推理回答", card)
                self.assertNotIn("\r", card)
                self.assertIn(QUOTE.encode(), found[1])
                self.assertIn(b"\r\n", found[1])
                if repeat:
                    self.assertEqual(found, first)
                else:
                    first = found
                return True
            with patch("server.ask_model", side_effect=AssertionError("must not infer")) as backend, \
                    patch("assistant_api.AssistantAPI._model_response", side_effect=AssertionError("must not chat")) as chat:
                run_releasing_window(self, harness, db, lambda app:drive(app, repeat=False))
                run_releasing_window(self, harness, db, lambda app:drive(app, repeat=True))
                backend.assert_not_called()
                chat.assert_not_called()
