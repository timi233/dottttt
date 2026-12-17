"""Real Tk/SQLite current-only display checks; no launcher or personal data."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir
from threading import current_thread, main_thread, Event
from time import monotonic, sleep
import gc
import os
import sqlite3
import unittest
from unittest.mock import patch

from evidence.desktop import windows_current_private_review_tk as ui
import test_windows_current_private_inspection as inspections
from test_windows_current_private_inspection import _manifest
import windows_current_private_inspection as reader


class ReviewWindowFixture:
    def _window(self):
        import tkinter as tk
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.fail("real Tk required for named current review suite")
        self.root.title("Original synthetic editor")
        self.old_editor = tk.Text(self.root, height=2, width=30)
        self.old_editor.insert("1.0", "原窗口草稿，别碰")
        self.old_editor.pack()
        self.root.update()
        self.trial = ui.CurrentReviewTrial(self.root)
        self.errors = []
        self.root.report_callback_exception = lambda _, error, _tb: self.errors.append(error)
        self.addCleanup(self._finish_tk)
        self.root.update()
        self.trial.window.focus_force()
        self.trial.back.focus_set()
        self._pump(lambda: self.root.focus_get() is self.trial.back and self.trial.window.winfo_ismapped())

    def _finish_tk(self):
        try:
            self.assertEqual(self.old_editor.get("1.0", "end-1c"), "原窗口草稿，别碰")
            if self.trial.window.winfo_exists():
                self.trial.window.destroy()
            worker = self.trial._worker
            if worker is not None and worker.ident is not None:
                worker.join(4)
                self.assertFalse(worker.is_alive())
        finally:
            self.root.destroy()
            del self.root.report_callback_exception
            self.trial = self.root = self.old_editor = None
            gc.collect()
        self.assertEqual(self.errors, [])

    def _pump(self, condition):
        until = monotonic() + 5
        while monotonic() < until:
            self.root.update()
            if self.errors:
                self.fail("native Tk callback failed")
            if condition():
                return
            sleep(.005)
        self.fail(f"native review did not reach expected state: {self.trial.stage}")

    def _catalog(self):
        self.assertEqual(self.trial.stage, "ask_catalog")
        self.trial.go.invoke()
        self._pump(lambda: self.trial.stage == "catalog")

    def _choose(self, conversation_id):
        index, = (i for i, row in enumerate(self.trial._rows) if row.id == conversation_id)
        self.trial.catalog.selection_set(str(index))
        self.trial.go.invoke()
        self.assertEqual(self.trial.stage, "ask_thread")
        self.assertEqual(str(self.trial.back["default"]), "active")
        self.assertIn(f"第 {index + 1} 条", self.trial.note["text"])
        self.assertIn("不代表是以前", self.trial.note["text"])
        self.assertFalse(self.trial.result.winfo_ismapped())


    def _keyboard_journey(self, exact):
        trial = self.trial

        def key(sequence):
            target = self.root.focus_get()
            self.assertIsNotNone(target, "lost keyboard focus")
            target.event_generate(sequence, when="tail")
            self.root.update()

        def to(widget):
            for _ in range(10):
                if self.root.focus_get() is widget:
                    return
                key("<Tab>")
            self.fail("cannot reach native control with Tab")

        # Only activate the Toplevel, as a window manager would. All
        # controls are subsequently reached/operated by real Tk key events.
        trial.window.focus_force()
        self.root.update()
        to(trial.go)
        key("<Return>")
        self._pump(lambda: trial.stage == "catalog")
        self.assertEqual(trial.catalog.focus(), "0")
        self.assertEqual(trial.catalog.selection(), ())
        to(trial.catalog)
        key("<space>")
        self.assertEqual(trial.catalog.selection(), ("0",))
        self.assertEqual(trial.stage, "catalog")  # selection is not consent
        self.assertFalse(trial.result.winfo_ismapped())
        to(trial.go)
        key("<Return>")
        self.assertEqual(trial.stage, "ask_thread")
        self.assertFalse(trial.result.winfo_ismapped())
        to(trial.go)
        key("<Return>")
        self._pump(lambda: trial.stage == "shown" and trial.text.winfo_ismapped())
        self.assertEqual(trial.text.get("1.0", "end-1c"), exact)
        self.assertEqual(trial.text["state"], "disabled")
        self.assertTrue(trial.back.winfo_ismapped())
        self.assertLessEqual(trial.back.winfo_rooty() + trial.back.winfo_height(), self.root.winfo_screenheight())
        to(trial.text)
        before = trial.text.yview()
        key("<Next>")
        self.assertGreater(trial.text.yview()[0], before[0])
        key("<Control-Home>")
        key("<Shift-Down>")
        picked = trial.text.tag_ranges("sel")
        self.assertTrue(picked, "native Shift+Down didn't select")
        selected_text = trial.text.get(*picked)
        key("<Control-c>")
        # The operating system may normalize clipboard line endings.
        self.assertEqual(trial.text.clipboard_get().replace("\r\n", "\n"),
                         selected_text.replace("\r\n", "\n"))
        key("<KeyPress-x>")
        self.assertEqual(trial.text.get("1.0", "end-1c"), exact)
        key("<Escape>")
        self.assertEqual(trial.stage, "ask_catalog")
        self.assertEqual(trial.text.get("1.0", "end-1c"), "")
        key("<Escape>")
        self.assertEqual(trial.stage, "closed")
        self.assertFalse(trial.window.winfo_exists())


class PortableKeyboardReview(ReviewWindowFixture, unittest.TestCase):
    def test_keyboard_scroll_copy_and_cancel_on_a_true_display(self):
        exact = "  首行\t保留空格  \n" + "".join(f"   合成行 {i:02d}\t\n" for i in range(48)) + "末行  "
        item = reader.CurrentThread("a" * 32, "合成只读目录")
        calls = []

        def inspect(*, confirmed, conversation_id):
            self.assertTrue(confirmed is True)
            self.assertIsNot(current_thread(), main_thread())
            calls.append(conversation_id)
            if conversation_id is None:
                return reader.CurrentCatalog((item,))
            self.assertEqual(conversation_id, item.id)
            return reader.CurrentConversation(item, (reader.CurrentMessage("b" * 32, exact),))

        self.enterContext(patch.object(reader, "inspect_current_windows_private_workspace", inspect))
        self._window()
        self._keyboard_journey(exact)
        self.assertEqual(calls, [None, item.id])



class PortableReview(ReviewWindowFixture, unittest.TestCase):
    def setUp(self):
        inspections.PortableInspection.setUp(self)
        self.calls = []
        self.effects = []
        before = _manifest(self.home)
        old = Path(self.enterContext(TemporaryDirectory(prefix="prior-review-fixture-"))).resolve()
        old_app = old / "Dottttt" / "data" / "assistant.sqlite"
        old_app.parent.mkdir(parents=True)
        prior = b"old-profile-canary"
        old_app.write_bytes(prior)
        self.enterContext(patch.dict(os.environ, {"HOME": str(old), "LOCALAPPDATA": str(old)}))
        self.addCleanup(lambda: self.assertEqual(old_app.read_bytes(), prior))
        self.addCleanup(lambda: self.assertEqual(_manifest(self.home), before))

        def unused(*_args, **_kwargs):
            self.effects.append("possibly reached tool outside the read-only projection")
            raise AssertionError("not a private fixture read")

        self.addCleanup(lambda: self.assertEqual(self.effects, []))
        for name in ("windows_launcher.Backend", "webbrowser.open", "socket.getaddrinfo",
                     "mobile_pairing_owner.OwnerMobilePairing.new_invitation"):
            self.enterContext(patch(name, new=unused))
        connect = sqlite3.connect

        def only_app(db, **kwargs):
            self.assertIsNot(current_thread(), main_thread())
            self.assertEqual(db, self.app.as_uri() + "?mode=ro")
            self.assertIs(kwargs["uri"], True)
            return connect(db, **kwargs)

        self.enterContext(patch.object(sqlite3, "connect", only_app))

        def inspect(*, confirmed=False, conversation_id=None):
            self.assertIs(confirmed, True)
            self.assertIsNot(current_thread(), main_thread())
            self.calls.append(conversation_id)
            return inspections.PortableInspection._read(self, conversation_id)

        self.inspect = inspect
        self.enterContext(patch.object(reader, "inspect_current_windows_private_workspace", inspect))
        self._window()

    def _enter(self):
        self.trial.window.focus_force()
        self.trial.back.focus_set()
        self.trial.back.event_generate("<Return>", when="tail")

    def test_cancel_default_and_stale_ui_request_never_call_reader(self):
        self._enter()
        self._pump(lambda: self.trial.stage == "closed")
        self.trial._advance()
        self.assertEqual(self.calls, [])

    def test_two_consents_duplicate_titles_and_exact_sqlite_current_projection(self):
        self._catalog()
        self.assertEqual(self.calls, [None])
        items = self.trial.catalog.get_children()
        self.assertEqual(len(items), 2)
        first, second = (self.trial.catalog.item(item, "values") for item in items)
        self.assertNotEqual(first[0], second[0])
        self.assertEqual(first[1], second[1])
        self._choose(self.selected)
        self._enter()  # Return only backs out, it cannot read the record
        self._pump(lambda: self.trial.stage == "catalog")
        self.assertEqual(self.calls, [None])
        self._choose(self.selected)
        self.trial.go.invoke()
        self._pump(lambda: self.trial.stage == "shown")
        self.assertEqual(self.calls, [None, self.selected])
        self.assertEqual(self.trial.text.get("1.0", "end-1c"), self.note["text"])
        self.assertEqual(self.trial.text["state"], "disabled")
        self.assertIn("不证明", self.trial.note["text"])
        self.assertFalse(self.trial._rows)
        self.assertIsNone(self.trial._choice)
        self.trial.back.invoke()
        self.assertEqual(self.trial.stage, "ask_catalog")
        self.assertEqual(self.trial.text.get("1.0", "end-1c"), "")

    def test_current_title_changed_never_display_content(self):
        self._catalog()
        self._choose(self.selected)
        leaked = []

        def changed(*, confirmed, conversation_id):
            leaked.append(conversation_id)
            return reader.CurrentConversation(reader.CurrentThread(conversation_id, "已改名"),
                                              (reader.CurrentMessage("1" * 32, "do not display"),))

        with patch.object(reader, "inspect_current_windows_private_workspace", changed):
            self.trial.go.invoke()
            self._pump(lambda: self.trial.stage == "unavailable")
        self.assertEqual(leaked, [self.selected])
        self.assertEqual(self.trial.text.get("1.0", "end-1c"), "")
        self.assertFalse(self.trial.result.winfo_ismapped())
        self.assertNotIn("do not display", self.trial.note["text"])
        self.assertIsNone(self.trial._choice)

    def test_cancel_in_flight_and_timeout_discard_late_snapshots(self):
        self._catalog()
        self._choose(self.selected)
        dispatched, allow = Event(), Event()

        def wait(*, confirmed, conversation_id):
            dispatched.set()
            if not allow.wait(3):
                raise TimeoutError
            return self.inspect(confirmed=confirmed, conversation_id=conversation_id)

        with patch.object(reader, "inspect_current_windows_private_workspace", wait):
            self.trial.go.invoke()
            self._pump(dispatched.is_set)
            receipt = self.trial._request
            self.trial.window.tk.call(self.trial.window.protocol("WM_DELETE_WINDOW"))
            self.assertEqual(self.trial.stage, "closed")
            allow.set()
            self.trial._worker.join(4)
        self.assertFalse(self.trial._worker.is_alive())
        self.assertIs(receipt.take(), ui._CLOSED)
        self.assertEqual(self.calls, [None, self.selected])

    def test_old_catalog_requires_new_consent_and_timed_out_read_does_not_show(self):
        self._catalog()
        self._choose(self.selected)
        self.trial._catalog_deadline = monotonic() - 1
        self.trial.go.invoke()
        self.assertEqual(self.trial.stage, "ask_catalog")
        self.assertEqual(self.calls, [None])
        self._catalog()
        self._choose(self.selected)
        with patch.object(ui, "_READ_SECONDS", 0):
            self.trial.go.invoke()
            self._pump(lambda: self.trial.stage == "unavailable")
            self.trial._worker.join(4)
        self.assertFalse(self.trial.result.winfo_ismapped())
        self.assertEqual(self.trial.text.get("1.0", "end-1c"), "")


    def test_raw_error_never_surfaces_path_or_old_result(self):
        self._catalog()
        self._choose(self.selected)

        def refuse(**_kwargs):
            raise OSError("C:/synthetic-path-canary or older-recipient-secret")

        with patch.object(reader, "inspect_current_windows_private_workspace", refuse):
            self.trial.go.invoke()
            self._pump(lambda: self.trial.stage == "unavailable")
        self.assertNotIn("synthetic-path-canary", self.trial.note["text"])
        self.assertNotIn("older-recipient-secret", self.trial.heading["text"])
        self.assertEqual(self.trial.text.get("1.0", "end-1c"), "")


    def test_other_identity_even_with_same_title_is_not_displayed(self):
        self._catalog()
        self._choose(self.selected)

        # Freeze the title outside the worker; a real read must never pull
        # data from the Tk controls on the worker thread.
        title = self.trial._choice.title

        def other(*, confirmed, conversation_id):
            return reader.CurrentConversation(reader.CurrentThread(self.other, title),
                                              (reader.CurrentMessage("1" * 32, "wrong conversation canary"),))

        with patch.object(reader, "inspect_current_windows_private_workspace", other):
            self.trial.go.invoke()
            self._pump(lambda: self.trial.stage == "unavailable")
        self.assertEqual(self.trial.text.get("1.0", "end-1c"), "")


class NativeCurrentReviewTk(ReviewWindowFixture, unittest.TestCase):
    def setUp(self):
        self.assertEqual(os.name, "nt", "native Windows only; no skipped or synthetic pass")
        supplied = os.environ.get("RUNNER_TEMP")
        self.assertTrue(supplied, "the runner temp directory is mandatory")
        runner = Path(supplied).resolve(strict=True)
        self.assertEqual(Path(gettempdir()).resolve(strict=True), runner)
        # The existing native fixture's only substitution is synthetic
        # KnownFolder in the runner temp. Real FILE_SHARE_READ + SQLITE ro.
        inspections.NativeCurrentInspection.setUp(self)
        self.assertEqual(self.home.parent, runner)
        self.catalog_reads = []
        self.native_sql = sqlite3.connect

        def observed(db, *args, **kwargs):
            self.assertIsNot(current_thread(), main_thread())
            self.assertEqual(db, self.app.as_uri() + "?mode=ro")
            self.assertIs(kwargs["uri"], True)
            self.catalog_reads.append(db)
            return self.native_sql(db, *args, **kwargs)

        self.enterContext(patch.object(sqlite3, "connect", observed))
        self._window()
        self.assertEqual(self.root.tk.call("tk", "windowingsystem"), "win32")

    def test_native_current_duplicate_names_exact_read_and_cancel_without_sql(self):
        before = _manifest(self.slot)
        self.assertEqual(self.catalog_reads, [])
        self._catalog()
        self._choose(self.selected)
        self.trial.window.focus_force()
        self.trial.back.focus_set()
        self.trial.back.event_generate("<Return>", when="tail")
        self._pump(lambda: self.trial.stage == "catalog")
        self.assertEqual(len(self.catalog_reads), 1)
        self._choose(self.selected)
        self.trial.go.invoke()
        self._pump(lambda: self.trial.stage == "shown")
        self.assertEqual(len(self.catalog_reads), 2)
        self.assertEqual(self.trial.text.get("1.0", "end-1c"), self.note["text"])
        self.assertEqual(self.trial.text["state"], "disabled")
        self.assertIn("不证明", self.trial.note["text"])
        self.assertEqual(_manifest(self.slot), before)

    def test_native_synthetic_rename_between_consents_is_not_disclosed(self):
        self._catalog()
        self._choose(self.selected)
        # Only this test fixture mutates the synthetic App between two
        # reads. The UI itself can only call the read-only native reader.
        with closing(self.native_sql(self.app, isolation_level=None, timeout=0)) as db:
            db.execute("UPDATE assistant_threads SET title=? WHERE id=?", ("合成目录已改名", self.selected))
        changed = _manifest(self.slot)
        self.trial.go.invoke()
        self._pump(lambda: self.trial.stage == "unavailable")
        self.assertEqual(len(self.catalog_reads), 2)
        self.assertEqual(self.trial.text.get("1.0", "end-1c"), "")
        self.assertFalse(self.trial.result.winfo_ismapped())
        self.assertEqual(_manifest(self.slot), changed)

    def test_native_keyboard_only_independent_view_scroll_select_and_copy(self):
        exact = "  首行\t保留空格  \r\n" + "".join(f"   合成行 {i:02d}\t\n" for i in range(48)) + "末行  "
        with closing(self.native_sql(self.app, isolation_level=None, timeout=0)) as db:
            db.execute("INSERT INTO assistant_messages(id,thread_id,role,text,created_at) VALUES(?,?,?,?,?)",
                       ("f" * 32, self.selected, "user", exact, "2026-12-17T00:00:00Z"))
        physical = _manifest(self.slot)
        self._keyboard_journey(self.note["text"] + "\n\n" + exact)
        self.assertEqual(len(self.catalog_reads), 2)
        self.assertEqual(_manifest(self.slot), physical)
