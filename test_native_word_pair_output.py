"""Explicit two-Word native save using real Tk and a synthetic loopback workbench."""
import gc
import sys
from collections import Counter
from email.message import Message
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch
from uuid import uuid4

from assistant_desktop import (AssistantAPI, AssistantWindow, BASE, ChatAttachment, ChatAttachmentBatch,
                               ClientError, _save_word_without_replacing, submit_chat_attachments)
from docx_evidence import read_docx
from paired_docx import WordSection, render_word_pair
from record_word_pair import WORD_PAIR_EXAMPLE, WORD_PAIR_TITLES
from test_task_alerts import running_httpd


class _BeforeWordUI:
    """Categorize only fixture write attempts; never keep expanded SQL or IDs."""

    PHASES = ("not-entered", "entered", "begin", "transition", "pair", "commit")
    RESULTS = ("confirmed", "not-confirmed", "declined", "raised")

    def __init__(self):
        self.states = ("not-observed", "not-observed")
        self.attempts = Counter()
        self._phase = None

    def trace(self, sql):
        if self._phase is None:
            return
        # SQLite expands data into this string; examine only static prefixes.
        first = sql.lstrip()
        for prefix, phase in (("BEGIN IMMEDIATE", "begin"),
                              ("UPDATE workbench_tasks", "transition"),
                              ("INSERT INTO workbench_word_pairs", "pair"),
                              ("COMMIT", "commit")):
            if first.startswith(prefix):
                self._phase = phase
                return

    def watch(self, run, invoke):
        last = "not-entered"

        def observed(db):
            nonlocal last
            self._phase = "entered"
            try:
                return run(db)
            finally:
                last = self._phase
                self._phase = None

        outcome = "raised"
        try:
            result = invoke(observed)
            outcome = "confirmed" if result is True else "not-confirmed" if result is None else "declined"
            return result
        finally:
            self.attempts[(last, outcome)] += 1

    def describe(self):
        counts = ",".join(f"{phase}/{result}={self.attempts[(phase, result)]}"
                          for phase in self.PHASES for result in self.RESULTS
                          if self.attempts[(phase, result)]) or "none"
        return f"owner={self.states[0]}, other={self.states[1]}, terminal SQL attempts={counts}"


class SaveWordSafety(TestCase):
    def test_pre_ui_diagnostic_uses_only_attempt_phases(self):
        diagnostic = _BeforeWordUI()

        def settle(_db):
            diagnostic.trace("\n UPDATE workbench_tasks SET result='synthetic private contents'")
            diagnostic.trace("INSERT INTO workbench_word_pairs VALUES ('synthetic private contents')")
            diagnostic.trace("COMMIT")
            diagnostic.trace("ROLLBACK")  # do not erase the last attempted stage

        self.assertIsNone(diagnostic.watch(settle, lambda action: action(None)))
        self.assertIsNone(diagnostic.watch(settle, lambda _action: None))
        diagnostic.trace("BEGIN IMMEDIATE")  # a readiness probe outside settlement is not counted
        self.assertEqual(diagnostic.describe(), "owner=not-observed, other=not-observed, terminal SQL "
                         "attempts=not-entered/not-confirmed=1,commit/not-confirmed=1")

    def test_no_overwrite_or_partial_named_document_on_error(self):
        with TemporaryDirectory() as td:
            directory = Path(td)
            target = directory / "已存在.docx"
            target.write_bytes(b"existing")
            with self.assertRaisesRegex(ClientError, "没有覆盖"):
                _save_word_without_replacing(target, b"new")
            self.assertEqual(target.read_bytes(), b"existing")
            desired = directory / "新名字.docx"
            with patch("assistant_desktop.os.link", side_effect=OSError("unsupported")):
                with self.assertRaisesRegex(ClientError, "未能安全保存"):
                    _save_word_without_replacing(desired, b"new")
            with patch("assistant_desktop.os.fsync", side_effect=OSError("write failed")):
                with self.assertRaisesRegex(ClientError, "未能安全保存"):
                    _save_word_without_replacing(desired, b"new")
            self.assertFalse(desired.exists())
            self.assertEqual(set(directory.iterdir()), {target})
            with self.assertRaises(ClientError):
                _save_word_without_replacing(directory / "report.docx.exe", b"new")
            self.assertFalse(_save_word_without_replacing(desired, b"new"))
            self.assertEqual(desired.read_bytes(), b"new")

    def test_save_race_never_replaces_file_created_after_chooser(self):
        from os import link
        with TemporaryDirectory() as td:
            target = Path(td) / "新名字.docx"
            def race(src, dst, **options):
                target.write_bytes(b"race winner")
                return link(src, dst, **options)
            with patch("assistant_desktop.os.link", side_effect=race), self.assertRaisesRegex(ClientError, "没有覆盖"):
                _save_word_without_replacing(target, b"Word")
            self.assertEqual(target.read_bytes(), b"race winner")
            self.assertEqual(list(Path(td).iterdir()), [target])

    def test_wrong_response_headings_lengths_and_redirects_are_not_followed(self):
        a = "a" * 32
        b = "b" * 32
        docs = render_word_pair(b, tuple(WordSection(b, t, (str(i),)) for i, t in enumerate(WORD_PAIR_TITLES)))

        def response(content, status=200, **overrides):
            headers = Message()
            for key, value in ({"Content-Type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                                "Content-Disposition": "attachment; filename=document-1.docx",
                                "Content-Length": str(len(content)), **overrides}).items():
                headers[key] = value
            return Mock(headers=headers, status=status, read=Mock(return_value=content))

        bad = (response(docs[1].content), response(docs[0].content, status=302, Location="https://invalid.test/"),
               response(b"not word"), response(docs[0].content, **{"Content-Length": "999999"}),
               response(docs[0].content, **{"Content-Length": "42"}))
        for fake in (*bad, response(docs[0].content)):
            with self.subTest(status=fake.status), patch("assistant_desktop.http.client.HTTPConnection") as connect:
                conn = connect.return_value
                conn.getresponse.return_value = fake
                api = AssistantAPI(22345)
                if fake in bad:
                    with self.assertRaises(ClientError):
                        api.get_chat_word(a, b, 1)
                else:
                    self.assertEqual(api.get_chat_word(a, b, 1), docs[0].content)
                connect.assert_called_once_with("127.0.0.1", 22345, timeout=12)
                conn.request.assert_called_once_with(
                    "GET", f"/api/assistant/threads/{a}/tasks/{b}/word-results/1.docx",
                    headers={"Accept": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"})
                conn.close.assert_called_once()


class NativePairedWord(TestCase):
    def wait_for(self, root, test, *, describe=None):
        deadline = monotonic() + 10
        while monotonic() < deadline:
            root.update()
            if test():
                return
            sleep(.02)
        detail = f"; {describe()}" if describe is not None else ""
        self.fail("native attachment Word controls did not settle" + detail)

    def test_x11_stock_theme_switch_restores_original_native_options(self):
        import tkinter as tk
        from tkinter import ttk
        from assistant_desktop import _style_native_workspace

        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("native Tk display required")

        def dispose():
            for token in root.tk.splitlist(root.tk.call("after", "info")):
                root.after_cancel(token)
            root.destroy()
            gc.collect()

        self.addCleanup(dispose)
        if root.tk.call("tk", "windowingsystem") != "x11":
            self.skipTest("stock X11 workspace theme only")
        # Use a disposable stock-light shell, not the runner's selected theme.
        style = ttk.Style(root)
        style.theme_use("default")
        style.configure("TFrame", background="#d9d9d9")
        style.configure("TLabel", foreground="#000000")
        root.configure(background="#d9d9d9")
        root.report_callback_exception = Mock()
        directory = Path(self.enterContext(TemporaryDirectory()))
        before = None
        read_options = None

        def observe_style(app, outer, top, side, conv, connection, status):
            nonlocal before, read_options
            widgets = ((root, ("background",)),
                       (outer, ("padding", "style")),
                       (top, ("padding", "style")),
                       (side, ("padding", "style")),
                       (conv, ("padding", "style")),
                       (connection, ("textvariable", "style")),
                       (status, ("style", "foreground")),
                       (app.tabs, ("style",)),
                       (app.new_button, ("style",)),
                       (app.threads, ("width", "background")),
                       (app.send_button, ("style",)),
                       (app.compose, ("font", "padx", "background")),
                       (app.history, ("font", "background")),
                       *((button, ("style",)) for button in app.attachment_word_buttons))

            def snapshot():
                # The raw Tcl result strings, independent of the production
                # conversion, round-trip lists and distance units on Tk 8/9.
                return (tuple(widget.tk.eval(f"{widget._w} cget -{key}")
                              for widget, keys in widgets for key in keys),
                        side.master.pane(side, "weight"),
                        tuple(top.winfo_children()), tuple(side.winfo_children()),
                        app.history.tag_cget("speaker", "foreground"))

            read_options = snapshot
            before = snapshot()
            return _style_native_workspace(app, outer, top, side, conv, connection, status)

        with running_httpd(directory / "theme.sqlite") as httpd, \
                patch("server.ask_model", side_effect=AssertionError("no model")):
            api = AssistantAPI(httpd.server_port)
            thread = api.request(BASE + "/threads", {"title": "主题切换"})["id"]
            with patch.dict("os.environ", {"GTK_THEME": ""}), \
                    patch("assistant_desktop._style_native_workspace", side_effect=observe_style):
                app = AssistantWindow(root, api)
            self.wait_for(root, lambda: app.chat_id == thread and not app.active)
            self.assertTrue(app._workspace_style)
            self.assertNotEqual(read_options(), before)
            app.compose.insert("1.0", "尚未发送的草稿")
            app.compose.focus_force()
            root.update()
            self.assertIs(root.focus_get(), app.compose)
            style.theme_use("clam")
            root.update()
            # A thrown ThemeChanged callback must fail the test, not merely
            # print a traceback while the app remains half-styled.
            root.report_callback_exception.assert_not_called()
            self.assertFalse(app._workspace_style)
            self.assertEqual(read_options(), before)
            self.assertEqual(style.theme_use(), "clam")
            self.assertIs(root.focus_get(), app.compose)
            self.assertEqual(app.compose.get("1.0", "end-1c"), "尚未发送的草稿")
            self.assertEqual(app.chat_id, thread)

    def test_save_dialog_identifies_selected_batch_and_confirms_chosen_basename(self):
        import tkinter as tk
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("native Tk display required")
        def dispose():
            for token in root.tk.splitlist(root.tk.call("after", "info")):
                root.after_cancel(token)
            root.destroy()
            gc.collect()
        self.addCleanup(dispose)
        directory = Path(self.enterContext(TemporaryDirectory()))
        with running_httpd(directory / "fixture.sqlite") as httpd, \
                patch("server.ask_model", side_effect=AssertionError("no model")):
            api = AssistantAPI(httpd.server_port)
            thread = api.request(BASE + "/threads", {"title": "交接"})["id"]
            tasks = {}
            for batch in ("东区", "西区"):
                items = []
                for pos in (1, 2):
                    body = f"负责人：{batch}{pos}".encode()
                    items.append(ChatAttachment(str(pos), f"{batch}{pos}.txt", body, sha256(body).hexdigest()))
                task, _ = submit_chat_attachments(api, ChatAttachmentBatch(
                    thread, WORD_PAIR_EXAMPLE, uuid4().hex, tuple(items)), [])
                self.wait_for(root, lambda: api.task(task)["state"] == "complete")
                tasks[task] = batch
            app = AssistantWindow(root, api)
            self.wait_for(root, lambda: app.chat_id == thread and len(app.attachment_history_rows) == 2)
            app.compose.insert("1.0", "未发的草稿")
            app.attachment_history_button.invoke()
            with patch.object(api, "get_chat_word", wraps=api.get_chat_word) as get:
                for index, (task, _) in enumerate(app.attachment_history_rows):
                    app.attachment_choice.current(index)
                    app.attachment_choice.event_generate("<<ComboboxSelected>>")
                    root.update()
                    app.attachment_read.invoke()
                    self.wait_for(root, lambda: app.attachment_word_actions.winfo_viewable())
                    choice = app.attachment_choice.get()
                    slot = index + 1
                    title = WORD_PAIR_TITLES[slot - 1]
                    basename = f"{tasks[task]}-业务交接-{slot}.docx"
                    path = directory / basename
                    self.assertEqual(get.call_count, index)
                    button = app.attachment_word_buttons[slot - 1]
                    if index == 0:
                        wrong = directory / "未覆盖.pdf"
                        wrong.write_bytes(b"existing pdf")
                        with patch("tkinter.filedialog.asksaveasfilename", return_value=str(wrong)):
                            button.invoke()
                        self.wait_for(root, lambda: button.instate(["!disabled"]))
                        self.assertEqual(get.call_count, 0, "invalid extension fetched the original")
                        self.assertIn(".docx", app.status.get())
                        self.assertIn("结尾", app.status.get())
                        self.assertNotIn(str(directory), app.status.get())
                        self.assertEqual(wrong.read_bytes(), b"existing pdf")
                        self.assertEqual(list(directory.glob(".dot-word-*")), [])
                        self.assertEqual(app.attachment_choice.get(), choice)
                        self.assertEqual(app.compose.get("1.0", "end-1c"), "未发的草稿")
                    # Correction is a separate explicit save on the same card.
                    with patch("tkinter.filedialog.asksaveasfilename", return_value=str(path)) as choose:
                        button.invoke()
                    self.wait_for(root, lambda: path.exists() and button.instate(["!disabled"]))
                    self.assertIn(title, choose.call_args.kwargs["title"])
                    self.assertIn(choice, choose.call_args.kwargs["title"])
                    digest = sha256(b"workbench-word-pair:v1:" + task.encode("ascii")).hexdigest()
                    self.assertEqual(choose.call_args.kwargs["initialfile"],
                                     f"{title}-{digest[:8]}-{digest[8:16]}.docx")
                    self.assertIn(basename, app.status.get())
                    self.assertNotIn(str(directory), app.status.get())
                    self.assertEqual(read_docx(path.read_bytes())[0], title)
                    self.assertEqual(get.call_args.args, (thread, task, slot))
                    self.assertEqual(get.call_count, index + 1)
                    self.assertEqual(app.compose.get("1.0", "end-1c"), "未发的草稿")
                    if index == 1:
                        # A cancelled (or unavailable) chooser for the OTHER slot
                        # must not leave this successful save receipt on screen.
                        other = app.attachment_word_buttons[2 - slot]
                        other_title = WORD_PAIR_TITLES[2 - slot]
                        original = path.read_bytes()
                        app.root.report_callback_exception = Mock()
                        with patch("assistant_desktop._save_word_without_replacing") as write:
                            for outcome in ("cancel", "unavailable"):
                                options = ({"return_value": ""} if outcome == "cancel" else
                                           {"side_effect": tk.TclError("private/chooser/detail")})
                                with patch("tkinter.filedialog.asksaveasfilename", **options):
                                    other.invoke()
                                    root.update()
                                app.root.report_callback_exception.assert_not_called()
                                self.assertIn(other_title, app.status.get())
                                self.assertIn("未写入", app.status.get())
                                self.assertIn("取消" if outcome == "cancel" else "重试", app.status.get())
                                self.assertNotIn(basename, app.status.get())
                                self.assertNotIn("private", app.status.get())
                                self.assertEqual(get.call_count, index + 1)
                                write.assert_not_called()
                                self.assertTrue(all(b.instate(["!disabled"]) for b in app.attachment_word_buttons))
                                self.assertEqual(app.attachment_choice.get(), choice)
                                self.assertEqual(app.compose.get("1.0", "end-1c"), "未发的草稿")
                                self.assertEqual(path.read_bytes(), original)
                    # Neither switching cards nor dismissing the last one should
                    # leave an adopted local filename in the global status.
                    if index == 0:
                        app.attachment_choice.current(1)
                        app.attachment_choice.event_generate("<<ComboboxSelected>>")
                    else:
                        # A native chooser can pump Tk events. If the result
                        # is dismissed meanwhile, neither cancellation nor
                        # the preceding chooser error belongs to the new view.
                        after_dismiss = []
                        def dismiss(**_opts):
                            app.attachment_history_button.invoke()
                            root.update()
                            after_dismiss.append(app.status.get())
                            return ""
                        with patch("tkinter.filedialog.asksaveasfilename", side_effect=dismiss):
                            button.invoke()
                        self.assertEqual(after_dismiss, [app.status.get()])
                        self.assertNotIn("Word 未保存：", app.status.get())
                        self.assertEqual(get.call_count, index + 1)
                    root.update()
                    self.assertNotIn(basename, app.status.get())

    def test_cold_originals_from_two_batches_save_together_using_default_names(self):
        import tkinter as tk
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("native Tk display required")

        def dispose():
            for timer in root.tk.splitlist(root.tk.call("after", "info")):
                root.after_cancel(timer)
            root.destroy()
            gc.collect()
        self.addCleanup(dispose)
        directory = Path(self.enterContext(TemporaryDirectory()))
        saved_dir = directory / "exports"
        saved_dir.mkdir()
        db = directory / "source.sqlite"
        # Different tasks deliberately use identical thread, source names,
        # field values and instruction. A displayed name is not an identity.
        original = ["负责人：合成甲".encode(), "备注：合成乙".encode()]
        files = tuple(ChatAttachment(str(i), "同名.txt", raw, sha256(raw).hexdigest())
                      for i, raw in enumerate(original))
        outputs = {}
        provider = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no model")))
        with running_httpd(db) as httpd:
            api = AssistantAPI(httpd.server_port)
            thread = api.request(BASE + "/threads", {"title": "合成同名核对"})["id"]
            for _ in range(2):
                task, _receipt = submit_chat_attachments(api, ChatAttachmentBatch(
                    thread, WORD_PAIR_EXAMPLE, uuid4().hex, files), [])
                self.wait_for(root, lambda: api.task(task)["state"] == "complete")
                for slot in (1, 2):
                    outputs[task, slot] = api.get_chat_word(thread, task, slot)
        with running_httpd(db) as httpd:
            api = AssistantAPI(httpd.server_port)
            app = AssistantWindow(root, api)
            self.wait_for(root, lambda: app.chat_id == thread and len(app.attachment_history_rows) == 2)
            app.compose.insert("1.0", "保留草稿")
            app.attachment_history_button.invoke()
            names = {}
            for i, (task, _) in enumerate(app.attachment_history_rows):
                app.attachment_choice.current(i)
                app.attachment_choice.event_generate("<<ComboboxSelected>>")
                root.update()
                app.attachment_read.invoke()
                self.wait_for(root, lambda: app.attachment_word_actions.winfo_viewable())
                for slot in (1, 2):
                    def accept(**opts):
                        title = opts["initialfile"]
                        names[task, slot] = title
                        return str(saved_dir / title)
                    with patch("tkinter.filedialog.asksaveasfilename", side_effect=accept):
                        button = app.attachment_word_buttons[slot - 1]
                        button.invoke()
                        self.wait_for(root, lambda: button.instate(["!disabled"]))
                    self.assertEqual((saved_dir / names[task, slot]).read_bytes(), outputs[task, slot],
                                     "accepting the default selected another batch's existing file")
            self.assertEqual(len(set(names.values())), 4)
            for (task, slot), name in names.items():
                body = read_docx(outputs[task, slot])
                code = body[1].split("文档配对码：", 1)[1].split()
                self.assertEqual(name, f"{body[0]}-{code[0]}-{code[1]}.docx")
                self.assertNotIn(task, name)
                self.assertNotIn(thread, name)
                self.assertNotIn("同名", name)
            # Refuse an already occupied destination before downloading or staging.
            # The second slot is a separate document even if the user chooses a
            # name previously used for the first slot.
            chosen = saved_dir / names[task, 1]
            with patch.object(api, "get_chat_word", wraps=api.get_chat_word) as get, patch(
                    "assistant_desktop._save_word_without_replacing", wraps=_save_word_without_replacing) as write:
                for occupied in (saved_dir / names[task, slot], chosen):
                    with patch("tkinter.filedialog.asksaveasfilename", return_value=str(occupied)):
                        button.invoke()
                        self.wait_for(root, lambda: button.instate(["!disabled"]))
                    self.assertIn("没有覆盖", app.status.get())
                    self.assertNotIn(str(saved_dir), app.status.get())
                    get.assert_not_called()
                    write.assert_not_called()
                # A new explicit click with a free name retrieves precisely the
                # still-selected slot, never the document at the colliding name.
                corrected = saved_dir / "人工复核的新名称.docx"
                with patch("tkinter.filedialog.asksaveasfilename", return_value=str(corrected)):
                    button.invoke()
                    self.wait_for(root, lambda: button.instate(["!disabled"]))
                get.assert_called_once_with(thread, task, slot)
                write.assert_called_once_with(corrected, outputs[task, slot])
                self.assertEqual(corrected.read_bytes(), outputs[task, slot])
                # Dismissing the selected card during the filesystem check
                # must not allow the subsequent background GET to start.
                entered, proceed = Event(), Event()
                def slow_check(path):
                    self.assertEqual(path, saved_dir / "已取消.docx")
                    entered.set()
                    if not proceed.wait(8):
                        raise AssertionError("test did not release the preflight")
                with patch("assistant_desktop._check_new_word_name", side_effect=slow_check), patch(
                        "tkinter.filedialog.asksaveasfilename", return_value=str(saved_dir / "已取消.docx")):
                    button.invoke()
                    try:
                        self.wait_for(root, entered.is_set)
                        app.attachment_history_button.invoke()
                        root.update()
                    finally:
                        proceed.set()
                    self.wait_for(root, lambda: not app.active)
                get.assert_called_once_with(thread, task, slot)
                write.assert_called_once_with(corrected, outputs[task, slot])
            self.assertEqual({p.name: p.read_bytes() for p in saved_dir.iterdir()},
                             {**{name: outputs[key] for key, name in names.items()}, corrected.name: outputs[task, slot]})
            self.assertEqual(app.compose.get("1.0", "end-1c"), "保留草稿")
        provider.assert_not_called()

    @skipUnless(sys.platform == "win32", "Win32 fresh-root placement only")
    def test_fresh_windows_root_initial_placement_and_focus_target(self):
        # No prior mapped empty root, forced activation, sizing, sleeps or polling.
        # This is source Tk, not evidence about an installed binary or Windows 11.
        import tkinter as tk
        from evidence.desktop.windows_tk_workarea_gate import WindowsGate

        self.addCleanup(gc.collect)
        root = tk.Tk()  # absence of a native desktop here is a gate failure
        try:
            self.assertFalse(root.winfo_ismapped())
            # The independent cold-map case exercises product construction and
            # the real OS compositor, not the service refresh tested below.
            with patch.object(AssistantWindow, "refresh", autospec=True):
                app = AssistantWindow(root, Mock(port=1))
                root.update()
                self.assertTrue(root.winfo_viewable())
                gate = WindowsGate(root)
                self.assertIs(root.focus_lastfor(), app.compose)
                for widget in (app.compose, app.send_button):
                    self.assertTrue(widget.winfo_viewable())
                    x, y = widget.winfo_rootx(), widget.winfo_rooty()
                    w, h = widget.winfo_width(), widget.winfo_height()
                    self.assertGreaterEqual(min(w, h), 4)
                    for px, py in ((x+1, y+1), (x+w//2, y+h//2), (x+w-2, y+h-2)):
                        self.assertIs(root.winfo_containing(px, py), widget)
                        gate.owned_hit((px, py))
        finally:
            for token in root.tk.splitlist(root.tk.call("after", "info")):
                root.after_cancel(token)
            root.destroy()

    def test_native_exact_slot_save_cancel_and_context_switch(self):
        import tkinter as tk
        from tkinter import font
        try:
            root = tk.Tk()
        except tk.TclError:
            if sys.platform == "win32":
                self.fail("Windows native Tk display required for Word layout acceptance")
            self.skipTest("native Tk display required")

        def dispose():
            for timer in root.tk.splitlist(root.tk.call("after", "info")):
                root.after_cancel(timer)
            root.destroy()
            gc.collect()

        self.addCleanup(dispose)
        directory = Path(self.enterContext(TemporaryDirectory()))
        trace = _BeforeWordUI()
        with running_httpd(directory / "test.sqlite") as httpd, \
                patch("server.ask_model", side_effect=AssertionError("no model")) as model:
            wb = httpd.workbench
            original = wb._short_worker_db_access

            def observe(run, deadline=None):
                if deadline is None:
                    return original(run, deadline)
                return trace.watch(run, lambda observed: original(observed, deadline))

            with wb.lock:
                wb.db.set_trace_callback(trace.trace)
            api = AssistantAPI(httpd.server_port)
            foreign, owner = [api.request(BASE + "/threads", {"title":"同名会话"})["id"] for _ in range(2)]
            items = []
            for i, sentence in enumerate(("负责人：合成甲", "状态：合成缺字", "负责人：合成丙"), 1):
                body = sentence.encode()
                items.append(ChatAttachment(str(i), "同名.txt", body, sha256(body).hexdigest()))
            with patch.object(wb, "_short_worker_db_access", new=observe):
                try:
                    task, _ = submit_chat_attachments(
                        api, ChatAttachmentBatch(owner, WORD_PAIR_EXAMPLE, uuid4().hex, tuple(items)), [])
                    other, _ = submit_chat_attachments(api, ChatAttachmentBatch(
                        foreign, "每份附件的负责人是谁？", uuid4().hex, tuple(items)), [])

                    def tasks_complete():
                        # Keep the original short-circuit polling order. Knowing
                        # the other status never warrants a new diagnostic GET.
                        for index, task_key in enumerate((task, other)):
                            state = api.task(task_key)["state"]
                            allowed = ("open", "queued", "running", "complete", "failed", "cancelled")
                            safe = state if state in allowed else "unknown"
                            previous = trace.states
                            trace.states = (safe, previous[1]) if index == 0 else (previous[0], safe)
                            if state != "complete":
                                return False
                        return True

                    self.wait_for(root, tasks_complete, describe=trace.describe)
                finally:
                    with wb.lock:
                        wb.db.set_trace_callback(None)
            app = AssistantWindow(root, api)
            self.wait_for(root, lambda: app.chat_id == owner and app.attachment_history_rows == ((task, "complete"),))
            win_gate = None
            if sys.platform == "win32":
                from evidence.desktop.windows_tk_workarea_gate import WindowsGate

                self.assertEqual(root.tk.call("tk", "windowingsystem"), "win32")
                win_gate = WindowsGate(root)  # inspect product placement, never change it
                self.assertIs(root.focus_lastfor(), app.compose)
            app.attachment_history_button.invoke()
            first, second = app.attachment_word_buttons
            self.assertFalse(app.attachment_word_actions.winfo_manager())
            with patch.object(api, "get_chat_word", wraps=api.get_chat_word) as read, \
                    patch("assistant_desktop.webbrowser.open", side_effect=AssertionError("never open")) as launch:
                app.attachment_read.invoke()
                self.wait_for(root, lambda: bool(app.attachment_word_actions.winfo_ismapped()))
                self.assertTrue(app.attachment_card.get("1.0", "end-1c").startswith("两份 Word 已就绪。"))
                self.assertIn(WORD_PAIR_TITLES[0], first["text"])
                self.assertIn(WORD_PAIR_TITLES[1], second["text"])
                read.assert_not_called()  # simply opening the card does not fetch documents

                # At the default size the old layout hid Send. At 800x600 and
                # 700x500 it also clipped one or both Word actions.
                app.compose.insert("1.0", "尚未发送的草稿")
                windowing = root.tk.call("tk", "windowingsystem")
                x11 = windowing == "x11"
                if x11:
                    # Bare X keeps the pointer in the screen center by default.
                    # Keep it within the smallest test window across resizes.
                    root.event_generate("<Motion>", x=10, y=10, warp=True)
                    self.wait_for(root, lambda: root.winfo_pointerxy() ==
                                  (root.winfo_rootx() + 10, root.winfo_rooty() + 10))

                def fully_visible(widget):
                    self.assertTrue(widget.winfo_viewable(), widget.winfo_name())
                    self.assertGreaterEqual(widget.winfo_height(), widget.winfo_reqheight())
                    self.assertGreaterEqual(widget.winfo_width(), widget.winfo_reqwidth())
                    x, y = widget.winfo_rootx(), widget.winfo_rooty()
                    width, height = widget.winfo_width(), widget.winfo_height()
                    # A Tk child can report its full requested geometry even
                    # while a pack-managed ancestor clips most of the widget.
                    parent = widget.master
                    while parent is not None:
                        px, py = parent.winfo_rootx(), parent.winfo_rooty()
                        rect = (x, y, width, height)
                        self.assertTrue(px <= x and py <= y and x + width <= px + parent.winfo_width()
                                        and y + height <= py + parent.winfo_height(),
                                        (widget, rect, parent,
                                         (px, py, parent.winfo_width(), parent.winfo_height()),
                                         tuple((w.winfo_class(), w.winfo_width(), w.winfo_height(),
                                                w.winfo_reqwidth(), w.winfo_reqheight())
                                               for w in (app.attachment_area, app.attachment_tray,
                                                         app.attachment_picker_bar, app.attachment_card.frame,
                                                         app.attachment_word_actions))))
                        parent = parent.master
                    for dx, dy in ((1, 1), (width // 2, height // 2), (width - 2, height - 2)):
                        point = (x + dx, y + dy)
                        hit = root.winfo_containing(*point)
                        if hit is not widget:
                            from evidence.desktop.windows_tk_hit_diagnostic import describe_windows_tk_hit

                            self.fail(f"{widget.winfo_class()} hit test at {point}: "
                                      f"hit={None if hit is None else hit.winfo_class()}, "
                                      f"widget={(x, y, width, height)}, "
                                      f"client={(root.winfo_rootx(), root.winfo_rooty(), root.winfo_width(), root.winfo_height())}, "
                                      f"screen={(root.winfo_screenwidth(), root.winfo_screenheight())}, "
                                      f"window_state={root.state()}, {describe_windows_tk_hit(root, *point)}")

                        if win_gate is not None:
                            win_gate.owned_hit(point)

                controls = (app.attachment_history_button, app.attachment_read, app.attachment_card,
                            first, second, app.compose, app.send_button)
                if win_gate is not None:
                    # Actual default after opening Word, not a layout fixture: no move,
                    # resize, focus-forcing or retry may make the controls reachable.
                    win_gate.require((990, 710))
                    for widget in controls:
                        fully_visible(widget)
                app.compose.focus_force()
                self.wait_for(root, lambda: root.focus_get() is app.compose)

                def check_sizes():
                    for size in ("990x710", "800x600", "700x500", "990x710"):
                        nominal = tuple(map(int, size.split("x")))
                        if win_gate is not None:
                            w, h = win_gate.initial.expected(nominal)
                            root.geometry(f"{w}x{h}")  # no movement; small viewports must be exact
                        else:
                            root.geometry(size)
                        root.update()
                        viewport = (root.winfo_width(), root.winfo_height())
                        with self.subTest(requested=size, actual=viewport):
                            if win_gate is not None:
                                win_gate.require(nominal)
                            elif windowing == "aqua" and size == "990x710":
                                # Aqua reserves room for the menu bar and Dock
                                # on small hosted screens; the client area is
                                # what matters. The two smaller sizes below
                                # still have to be tested at their exact size.
                                self.assertEqual(viewport[0], 990)
                                self.assertGreaterEqual(viewport[1], 600)
                                self.assertLessEqual(viewport[1], 710)
                            else:
                                self.assertEqual(viewport, tuple(map(int, size.split("x"))))
                            for widget in controls:
                                fully_visible(widget)
                            for multiline in (app.attachment_card, app.compose):
                                linespace = font.Font(root, font=multiline["font"]).metrics("linespace")
                                padding = sum(multiline.winfo_pixels(multiline[key])
                                              for key in ("borderwidth", "highlightthickness", "pady"))
                                self.assertGreaterEqual(multiline.winfo_height() - 2 * padding,
                                                        2 * linespace)
                            self.assertIs(root.focus_get(), app.compose)
                            self.assertEqual(app.compose.get("1.0", "end-1c"), "尚未发送的草稿")

                check_sizes()
                if x11:
                    # Use both a larger ttk chrome font and larger text lines
                    # to cover Tk 8.6 font/theme metrics that clipped buttons.
                    from tkinter import ttk
                    fonts = [font.nametofont(name, root=root) for name in ("TkDefaultFont", "TkFixedFont")]
                    sizes = [face.cget("size") for face in fonts]
                    families = [face.cget("family") for face in fonts]
                    style = ttk.Style(root)
                    theme = style.theme_use()
                    scaling = float(root.tk.call("tk", "scaling"))
                    try:
                        # 144 DPI (2 px/pt) squeezed the second save action
                        # below the 700x500 clam viewport on a real CJK Tk.
                        for scale in dict.fromkeys((scaling, max(1.7, scaling), max(2.0, scaling))):
                            root.tk.call("tk", "scaling", scale)
                            for face, original_size in zip(fonts, sizes):
                                face.configure(size=original_size)
                                face.configure(size=14)
                            for variant in dict.fromkeys((theme, "clam")):
                                style.theme_use(variant)
                                with self.subTest(font_pt=14, theme=variant, scaling=scale):
                                    check_sizes()
                        # A CJK family may request substantially taller native
                        # text rows than a Latin primary with CJK fallback at
                        # the same point size. No download or substitute fonts.
                        installed = set(font.families(root))
                        root.tk.call("tk", "scaling", 2.0)
                        style.theme_use("clam")
                        for family in ("DejaVu Sans", "Noto Sans CJK SC", "Noto Serif CJK SC"):
                            if family in installed:
                                with self.subTest(family=family, theme="clam", scaling=2.0):
                                    for face in fonts:
                                        face.configure(family=family, size=14)
                                    check_sizes()
                                    if family == "Noto Sans CJK SC":
                                        # A long real heading/status cannot claim another
                                        # row at the expense of either document action.
                                        old_title, old_status = app.chat_title.get(), app.status.get()
                                        try:
                                            app.chat_title.set("合成长会话标题" * 3)
                                            app.status.set("正在核对本地任务中的三份证据附件")
                                            root.geometry("700x500")
                                            root.update()
                                            for widget in controls:
                                                fully_visible(widget)
                                            reader, = (w for w in app.attachment_history_button.master.winfo_children()
                                                       if w.winfo_class() == "TEntry" and w.winfo_viewable())
                                            fully_visible(reader)
                                            self.assertEqual(str(reader["state"]), "readonly")
                                            self.assertEqual(reader.get(), app.status.get())
                                            self.assertIs(root.focus_get(), app.compose)
                                        finally:
                                            app.status.set(old_status)
                                            app.chat_title.set(old_title)
                    finally:
                        style.theme_use(theme)
                        root.tk.call("tk", "scaling", scaling)
                        for face, size, family in zip(fonts, sizes, families):
                            face.configure(size=size, family=family)
                        root.update()

                    # A tall native toolbar simulates an accessibility theme
                    # without depending on the runner's installed font family.
                    # At the actual minimum window, Return to attachments must
                    # be a single keyboard action, with no lost draft or focus.
                    chrome = ttk.Frame(app.attachment_bar, height=260, width=1)
                    chrome.pack(side="right")
                    root.geometry("700x500")
                    self.wait_for(root, lambda: not app.attachment_bar.winfo_manager())
                    self.assertEqual(app.attachment_history_button["text"], "返回附件")
                    self.assertIs(root.focus_get(), app.compose)
                    for widget in (first, second, app.compose, app.send_button):
                        fully_visible(widget)
                    return_button = app.attachment_history_button
                    return_button.focus_set()
                    self.wait_for(root, lambda: root.focus_get() is return_button)
                    return_button.event_generate("<KeyPress-space>")
                    return_button.event_generate("<KeyRelease-space>")
                    self.wait_for(root, lambda: app.attach_button.winfo_viewable()
                                  and not app.attachment_word_actions.winfo_manager())
                    self.assertIs(root.focus_get(), return_button)
                    self.assertEqual(app.compose.get("1.0", "end-1c"), "尚未发送的草稿")
                    fully_visible(app.attach_button)
                    chrome.destroy()
                    root.geometry("990x710")
                    return_button.invoke()
                    app.attachment_read.invoke()
                    self.wait_for(root, lambda: app.attachment_word_actions.winfo_viewable())
                    self.assertTrue(app.attach_button.winfo_viewable())
                    self.assertIs(root.focus_get(), return_button)
                    read.assert_not_called()

                # When the user widens the sidebar, retain both actions as a
                # stack rather than cutting the second label off horizontally.
                pane = app.compose.master.master
                sash = pane.sashpos(0)
                row = app.attachment_word_actions
                narrow = max(b.winfo_reqwidth() for b in (first, second)) + 12
                pane.sashpos(0, sash + row.winfo_width() - narrow)
                root.update()
                self.assertGreaterEqual(second.winfo_y(), first.winfo_y() + first.winfo_height())
                for widget in (first, second):
                    fully_visible(widget)
                pane.sashpos(0, sash)
                root.update()
                self.assertEqual(first.winfo_y(), second.winfo_y())
                app.attachment_card.focus_set()
                root.update()
                for target in (first, second, app.compose):
                    root.focus_get().event_generate("<Tab>")
                    root.update()
                    self.assertIs(root.focus_get(), target)
                self.assertEqual(app.compose.get("1.0", "end-1c"), "尚未发送的草稿")
                read.assert_not_called()

                with patch("tkinter.filedialog.asksaveasfilename", return_value=""):
                    first.invoke()
                read.assert_not_called()

                report, issues = directory / "报告.docx", directory / "清单.docx"
                with patch("tkinter.filedialog.asksaveasfilename", side_effect=[str(report), str(issues)]) as choose:
                    first.invoke()
                    self.wait_for(root, lambda: report.exists() and first.instate(["!disabled"]))
                    second.invoke()
                    self.wait_for(root, lambda: issues.exists() and second.instate(["!disabled"]))
                    digest = sha256(b"workbench-word-pair:v1:" + task.encode("ascii")).hexdigest()
                    self.assertEqual([x.kwargs["initialfile"] for x in choose.call_args_list],
                                     [f"{t}-{digest[:8]}-{digest[8:16]}.docx"
                                      for t in WORD_PAIR_TITLES])
                self.assertEqual([call.args for call in read.call_args_list], [(owner, task, 1), (owner, task, 2)])
                original, followup = report.read_bytes(), issues.read_bytes()
                self.assertNotEqual(original, followup)
                self.assertEqual(read_docx(original)[0], WORD_PAIR_TITLES[0])
                self.assertEqual(read_docx(followup)[0], WORD_PAIR_TITLES[1])
                self.assertTrue(any("合成甲" in line for line in read_docx(original)))
                self.assertFalse(any("合成甲" in line for line in read_docx(followup)))
                with patch("tkinter.filedialog.asksaveasfilename", return_value=str(report)):
                    second.invoke()
                    self.wait_for(root, lambda: "没有覆盖" in app.status.get())
                self.assertEqual(report.read_bytes(), original)
                launch.assert_not_called()

            started, release = Event(), Event()
            late = directory / "晚到不写.docx"
            get = api.get_chat_word

            def delayed(*args):
                content = get(*args)
                started.set()
                if not release.wait(8):
                    raise AssertionError("late receipt fixture did not release")
                return content

            with patch.object(api, "get_chat_word", side_effect=delayed), \
                    patch("tkinter.filedialog.asksaveasfilename", return_value=str(late)):
                first.invoke()
                try:
                    self.wait_for(root, started.is_set)
                    app.activate(foreign)
                    self.wait_for(root, lambda: app.attachment_history_rows == ((other, "complete"),))
                finally:
                    release.set()
                self.wait_for(root, lambda: not app.active)
                self.assertFalse(late.exists())
                self.assertFalse(app.attachment_word_actions.winfo_manager())
                app.attachment_history_button.invoke()
                app.attachment_read.invoke()
                self.wait_for(root, lambda: app.attachment_card.get("1.0", "end-1c").startswith("原文核对 · 3 份附件\n")
                              and "合成丙" in app.attachment_card.get("1.0", "end-1c"))
                self.assertFalse(app.attachment_word_actions.winfo_manager())
            self.assertEqual(sorted(path.name for path in directory.glob("*.docx")), ["报告.docx", "清单.docx"])
            model.assert_not_called()
