"""Read-only, exact-thread native attachment history and result presentation."""
from copy import deepcopy
import gc
from weakref import ref
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import Mock, patch

from assistant_desktop import (AssistantAPI, AssistantWindow, BASE, ChatAttachment,
                               ChatAttachmentBatch, ClientError, attachment_history_rows,
                               read_attachment_card, submit_chat_attachments, thread_path)
from test_task_alerts import running_service


def _retire_fixture_view(root, app):
    # Match the native launchers' owner-thread teardown. Destroying a Tcl
    # window alone does not drop Python callback cycles or StringVars.
    from windows_launcher import _clear_owned_timers, _release_tk_view
    _clear_owned_timers(root)
    root.destroy()
    if app is not None:
        app._detach_memory_search()
        _release_tk_view(app, {"api", "inbox"})


def _expect_owner_release(case, root, app):
    """Verify destroyed native fixtures cannot reach a later worker GC."""
    import tkinter as tk
    witnesses = [("root", ref(root)), *((name, ref(value)) for name, value in vars(app).items()
                                        if isinstance(value, tk.Variable))]
    def verify():
        retained = [name for name, witness in witnesses if witness() is not None]
        case.assertEqual(retained, [], "native Tk objects escaped their owner fixture")
    # Both run after the test body/frame and its disposal callback release
    # strong references, on the owner thread, before another service starts.
    case.addCleanup(verify)
    case.addCleanup(gc.collect)


class AttachmentHistory(TestCase):
    def test_registration_only_bounded_unique_task_ids(self):
        task = "0" * 32
        row = {"task_id": task, "state": "complete", "inline": True}
        self.assertEqual(attachment_history_rows({"tasks": [dict(row, inline=False),]}), ())
        self.assertEqual(attachment_history_rows({"tasks": [row]}), ((task, "complete"),))
        for bad in [None, {}, {"tasks": [row] * 21}, {"tasks": [row, row]}, {"tasks": [dict(row, state=[]) ]}]:
            with self.subTest(bad=str(bad)[:50]), self.assertRaises(ClientError):
                attachment_history_rows(bad)

    def test_exact_manifest_order_and_task_binding(self):
        task, owner = "1" * 32, "2" * 32
        files = [{"filename": "同名.txt", "sha256": i * 64} for i in "ab"]
        doc = {"batch_id": task, "state": "complete", "ready": 2, "expected": 2,
               "files": [dict(f, status="ready") for f in files],
               "result": {"files": files, "mode": "literal-fields", "text": "可靠原文字段"}}
        api = Mock()
        api.request.return_value = {"tasks": [{"task_id": task, "state": "complete", "inline": True}]}
        api.task.return_value = doc
        self.assertIn("附件 2 · 同名.txt · bbbbbbbbbbbb", read_attachment_card(api, owner, task))
        api.request.assert_called_once_with(thread_path(owner) + "/task-links")
        changed = deepcopy(doc)
        changed["result"]["files"].reverse()
        for bad in [changed, dict(doc, batch_id=owner), dict(doc, ready=True), dict(doc, source="other"),
                    dict(doc, result=dict(doc["result"], text="untrusted\u202ereversed"))]:
            api.task.return_value = bad
            with self.assertRaises(ClientError):
                read_attachment_card(api, owner, task)
        api.task.reset_mock()
        api.request.return_value = {"tasks": [{"task_id": task, "state": "complete"}]}
        with self.assertRaises(ClientError):
            read_attachment_card(api, owner, task)
        api.task.assert_not_called()

    def test_withheld_status_appears_before_all_three_sources_without_fetching_originals(self):
        from openqa_publication import withhold_attachment_draft
        task, owner = "5"*32, "6"*32
        files = [{"filename": "同名.txt", "sha256": c*64} for c in "abc"]
        api = Mock()
        api.request.return_value = {"tasks": [{"task_id": task, "state":"complete","inline":True}]}
        api.task.return_value = {"batch_id": task, "state":"complete", "ready":3, "expected":3,
                                 "files":[dict(f,status="ready") for f in files],
                                 "result":withhold_attachment_draft(files)}
        card = read_attachment_card(api, owner, task)
        self.assertTrue(card.startswith("未给出结论 · 3 份附件\n这次没有给出结论"))
        sources = card.split("原件清单（3 份）\n",1)[1].splitlines()
        self.assertEqual(sources, [f"附件 {i} · 同名.txt · {c*12}" for i,c in enumerate("abc",1)])
        api.request.assert_called_once_with(thread_path(owner) + "/task-links")
        api.task.assert_called_once_with(task)

    def test_card_normalizes_only_crlf_not_controls_and_keeps_receipt_exact(self):
        task, owner = "3"*32, "4"*32
        files = [{"filename": "同名.txt", "sha256": c*64} for c in "abc"]
        api = Mock()
        api.request.return_value = {"tasks": [{"task_id": task, "state": "complete", "inline": True}]}
        text = "甲\r\n\r\n乙\n丙\r\n"
        doc = {"batch_id": task, "state":"complete", "ready":3, "expected":3,
               "files":[dict(f,status="ready") for f in files],
               "result":{"files": files, "mode":"offline", "text":text}}
        api.task.return_value = doc
        before = deepcopy(doc)
        self.assertIn("离线核对 · 3 份附件\n甲\n\n乙\n丙\n\n\n原件清单（3 份）",
                      read_attachment_card(api, owner, task))
        self.assertEqual(doc, before)
        for bad in ("\r", "\r\r\n", "\x00", "\x1b", "\u202e", "\u2028", "\u2029", "\x85", "\b"):
            doc["result"]["text"] = "开头\r\n正文" + bad + "结尾"
            with self.subTest(control=repr(bad)), self.assertRaises(ClientError):
                read_attachment_card(api, owner, task)
        doc["result"]["text"] = "a" + "\r\n"*32000
        with self.assertRaises(ClientError):
            read_attachment_card(api, owner, task)

    def test_selected_older_same_name_batch_opens_its_own_workbench_receipt(self):
        import tkinter as tk
        from uuid import uuid4
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("native Tk display required")
        app = None
        try:
            with TemporaryDirectory() as td, running_service(Path(td, "handoff.sqlite")) as port, \
                    patch("server.ask_model", side_effect=AssertionError) as model, \
                    patch("assistant_desktop.webbrowser.open", return_value=True) as opened:
                api = AssistantAPI(port)
                other, owner = [api.request(BASE + "/threads", {"title": "同名合成会话"})["id"] for _ in range(2)]
                def seed(thread, tag, *, collecting=False):
                    items = tuple(ChatAttachment(str(i), "同名.txt", raw, sha256(raw).hexdigest())
                                  for i, raw in enumerate((f"负责人：{tag}甲".encode(), f"负责人：{tag}乙".encode()), 1))
                    batch = ChatAttachmentBatch(thread, "每份附件的负责人是谁？", uuid4().hex, items)
                    if collecting:
                        return api.request(thread_path(thread) + "/attachment-batches", {
                            "request_id": batch.request_id, "instruction": batch.instruction,
                            "files": [f.manifest for f in items], "expected": len(items)}, source_preview=True)["batch_id"]
                    return submit_chat_attachments(api, batch, [])[0]
                old, recent, foreign = seed(owner, "旧批"), seed(owner, "新批"), seed(other, "外批")
                def wait(predicate):
                    deadline = monotonic() + 8
                    while monotonic() < deadline:
                        root.update()
                        if predicate(): return
                        sleep(.015)
                    self.fail("native receipt handoff did not settle")
                wait(lambda: all(api.task(t)["state"] == "complete" for t in (old, recent, foreign)))
                app = AssistantWindow(root, api)
                _expect_owner_release(self, root, app)
                wait(lambda: app.chat_id == owner and len(app.attachment_history_rows) == 2 and not app.active)
                app.compose.insert("1.0", "保留的新草稿")
                app.attachment_history_button.invoke()
                app.attachment_choice.current(1)
                app.attachment_choice.event_generate("<<ComboboxSelected>>")
                root.update()
                app.attachment_read.invoke()
                wait(lambda: "旧批甲" in app.attachment_card.get("1.0", "end-1c"))
                self.assertNotIn("新批甲", app.attachment_card.get("1.0", "end-1c"))
                self.assertEqual(app.attachment_history_rows[app.attachment_choice.current()], (old, "complete"))
                self.assertTrue(app.attachment_link.winfo_viewable())
                self.assertEqual(app.attachment_link.cget("text"), "查看所选任务 ↗")
                self.assertIn("所选批次", app.attachment_summary.get())
                # Linux-only physical keyboard evidence needs /proc and an
                # authenticated isolated X11 display. Other platforms still
                # run every actual Tk/HTTP logical receipt assertion below.
                import sys
                keyboard = False
                if sys.platform == "linux":
                    from evidence.browser.measure_offline_first_turn_webkit import private_display
                    from evidence.desktop.check_native_long_proposal_layout import press, pump
                    try:
                        private_display()
                        keyboard = True
                    except (RuntimeError, ValueError, OSError):
                        pass
                if keyboard:
                    # Only on the authenticated no-WM fixture: activate the
                    # visible window, then use a genuine keyboard button press.
                    root.focus_force()
                    app.attachment_link.focus_set()
                    pump(root)
                    self.assertIs(root.focus_get(), app.attachment_link)
                    press(root, ord(" "))
                else:
                    app.attachment_link.invoke()
                wait(lambda: opened.call_count == 1 and not app.active)
                opened.assert_called_once_with(f"http://127.0.0.1:{port}/#task={old}", new=2)
                if keyboard:
                    self.assertIs(root.focus_get(), app.attachment_link)

                def select(task, *, emit=True):
                    index, = [i for i, row in enumerate(app.attachment_history_rows) if row[0] == task]
                    app.attachment_choice.current(index)
                    if emit:
                        app.attachment_choice.event_generate("<<ComboboxSelected>>")
                        root.update()

                def invoke_expect(task):
                    opened.reset_mock()
                    self.assertTrue(app.attachment_link.winfo_viewable())
                    app.attachment_link.invoke()
                    wait(lambda: opened.call_count == 1 and not app.active)
                    opened.assert_called_once_with(f"http://127.0.0.1:{port}/#task={task}", new=2)

                # click BEFORE virtual selection callback; neither old nor new
                # receipt is silently opened when the painted binding differs.
                opened.reset_mock()
                select(recent, emit=False)
                app.attachment_link.invoke()
                root.update()
                opened.assert_not_called()
                select(recent)
                invoke_expect(recent)
                select(old)

                # Check the exact scoped GET on this actual task route. A
                # mismatching response must not redirect to another real task.
                path = thread_path(owner) + "/task-links"
                route_key = ("attachment-task-open", owner, old)
                actual_request = api.request
                wrong = Event()
                def missing(path_arg, data=None, **kw):
                    result = actual_request(path_arg, data, **kw)
                    if path_arg == path and data is None and route_key in app.active and not wrong.is_set():
                        wrong.set()
                        return {"tasks": [r for r in result["tasks"] if r["task_id"] != old]}
                    return result
                opened.reset_mock()
                with patch.object(api, "request", side_effect=missing):
                    app.attachment_link.invoke()
                    wait(lambda: wrong.is_set() and route_key not in app.active)
                    self.assertIn("没有打开其他批次", app.status.get())
                    opened.assert_not_called()

                # The selected ID may return after A -> B -> A; a delayed
                # older click is still retired even though its ID is visible.
                entered, release = Event(), Event()
                def late(path_arg, data=None, **kw):
                    result = actual_request(path_arg, data, **kw)
                    if path_arg == path and data is None and route_key in app.active and not entered.is_set():
                        entered.set()
                        if not release.wait(5):
                            raise AssertionError("delayed route fixture did not release")
                    return result
                try:
                    with patch.object(api, "request", side_effect=late):
                        app.attachment_link.invoke()
                        wait(entered.is_set)
                        select(recent)
                        select(old)
                        release.set()
                        wait(lambda: route_key not in app.active)
                        opened.assert_not_called()
                finally:
                    release.set()
                invoke_expect(old)

                # A more recent collecting batch cannot hide the selected
                # ready receipt, and selecting collecting opens nothing.
                pending = seed(owner, "待续传", collecting=True)
                app.load_chat_attachment_links(owner)
                wait(lambda: app.attachment_links.get(owner) == (pending, "collecting") and not app.active)
                self.assertEqual(app.attachment_history_rows[app.attachment_choice.current()], (old, "complete"))
                invoke_expect(old)
                select(pending)
                opened.reset_mock()
                self.assertFalse(app.attachment_link.winfo_manager())
                app.attachment_link.invoke()
                opened.assert_not_called()
                select(old)

                # A live, queued thread-list change is equally important; no
                # old scoped URL can escape while chat_id is still the old one.
                target_index, = [i for i, row in enumerate(app.thread_rows) if row["id"] == other]
                app.threads.selection_clear(0, "end")
                app.threads.selection_set(target_index)
                app.attachment_link.invoke()
                opened.assert_not_called()
                app.threads.event_generate("<<ListboxSelect>>")
                wait(lambda: app.chat_id == other and app.attachment_history_rows == ((foreign, "complete"),)
                     and not app.active)
                self.assertFalse(app.attachment_history_open)
                invoke_expect(foreign)  # ordinary collapsed receipt remains unchanged
                app.activate(owner)
                wait(lambda: app.chat_id == owner and len(app.attachment_history_rows) == 3 and not app.active)
                self.assertEqual(app.compose.get("1.0", "end-1c"), "保留的新草稿")
                self.assertFalse(app.attachment_link.winfo_manager())  # latest collecting, history closed
                self.assertEqual(len(api.tasks()), 4)
                self.assertEqual(api.task(pending)["state"], "collecting")
                self.assertEqual(api.task(old)["state"], "complete")
                self.assertEqual(api.task(recent)["state"], "complete")
                self.assertEqual(api.task(foreign)["state"], "complete")
                model.assert_not_called()
        finally:
            _retire_fixture_view(root, app)
            app = root = None

    def test_two_batches_exact_same_title_right_result_and_stale_read_cannot_paint(self):
        import tkinter as tk
        from uuid import uuid4
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("native Tk display required")
        app = None
        try:
            with TemporaryDirectory() as td, running_service(Path(td, "test.sqlite")) as port, \
                    patch("server.ask_model", side_effect=AssertionError) as model:
                api = AssistantAPI(port)
                other, owner = [api.request(BASE + "/threads", {"title":"同名对话"})["id"] for _ in range(2)]

                def seed(thread, label):
                    items = []
                    for i in (1, 2):
                        raw = f"负责人：{label}{i}".encode()
                        items.append(ChatAttachment(str(i), "同名.txt", raw, sha256(raw).hexdigest()))
                    batch = ChatAttachmentBatch(thread, "每份附件的负责人是谁？", uuid4().hex, tuple(items))
                    return submit_chat_attachments(api, batch, [])[0]
                old, new, foreign = seed(owner, "甲"), seed(owner, "乙"), seed(other, "丙")
                def wait(test):
                    stop = monotonic() + 8
                    while monotonic() < stop:
                        root.update()
                        if test():
                            return
                        sleep(.015)
                    self.fail("native history state did not settle")
                wait(lambda: all(api.task(t).get("state") == "complete" for t in [old,new,foreign]))
                app = AssistantWindow(root, api)
                _expect_owner_release(self, root, app)
                wait(lambda: app.chat_id == owner and len(app.attachment_history_rows) == 2)
                self.assertEqual(app.attachment_history_rows, ((new, "complete"), (old, "complete")))
                app.compose.insert("1.0", "不应丢失的草稿")
                app.compose.focus_force()
                root.update()
                app.attachment_history_button.invoke()
                self.assertTrue(app.attachment_history_open)
                app.attachment_choice.current(1)
                app.attachment_choice.event_generate("<<ComboboxSelected>>")
                root.update()
                def card():
                    return app.attachment_card.get("1.0","end-1c")
                app.attachment_read.invoke()
                wait(lambda: "甲1" in card())
                self.assertTrue(card().startswith("原文核对 · 2 份附件\n"))
                self.assertLess(card().index("甲1"), card().index("原件清单（2 份）"))
                self.assertNotIn("乙1", card())
                self.assertLess(card().index("甲1"), card().index("甲2"))
                self.assertIs(root.focus_get(), app.compose)
                self.assertEqual(app.compose.get("1.0","end-1c"), "不应丢失的草稿")

                begin, release = Event(), Event()
                true_task = api.task
                def delayed(task):
                    begin.set()
                    if not release.wait(6):
                        raise AssertionError("timed out awaiting switch")
                    return true_task(task)
                with patch.object(api, "task", side_effect=delayed):
                    app.attachment_choice.current(0)
                    app.attachment_choice.event_generate("<<ComboboxSelected>>")
                    root.update()
                    app.attachment_read.invoke()
                    try:
                        wait(begin.is_set)
                        app.activate(other)
                        wait(lambda: app.attachment_history_rows == ((foreign, "complete"),))
                    finally:
                        release.set()
                    wait(lambda: not app.active)
                self.assertNotIn("乙1", card())
                self.assertFalse(app.attachment_history_open)
                app.attachment_history_button.invoke()
                app.attachment_read.invoke()
                wait(lambda: "丙1" in card())
                app.activate(owner)
                wait(lambda: len(app.attachment_history_rows) == 2)
                self.assertEqual(app.compose.get("1.0", "end-1c"), "不应丢失的草稿")
                self.assertEqual(len(api.tasks()), 3)
                model.assert_not_called()
        finally:
            _retire_fixture_view(root, app)
            app = root = None

class AttachmentHistoryControls(TestCase):
    """Exercise the actual tray at the widths available on a dragged split pane."""

    def setUp(self):
        import tkinter as tk
        from tkinter import ttk
        try:
            root = self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("native Tk display required")
        self.app = None
        self.addCleanup(self._retire_if_setup_failed)
        self.app = a = AssistantWindow.__new__(AssistantWindow)
        a.tk, a.ttk, a.root = tk, ttk, root
        a.chat_id, a.active = "2" * 32, set()
        a.snapshot, a.api = {"inline_attachments_enabled": True}, Mock()
        a.load_chat_attachment_resumes = Mock()
        root.geometry("480x400")
        a._init_chat_attachments(root)
        _expect_owner_release(self, root, a)
        self.addCleanup(self._retire_controls)
        a.compose = tk.Text(root, height=2, width=1)
        a.compose.bind("<Shift-Tab>", lambda event: a.traverse_composer(event, reverse=True))
        if root.tk.call("tk", "windowingsystem") == "x11":
            a.compose.bind("<ISO_Left_Tab>", lambda event: a.traverse_composer(event, reverse=True))
        a.compose.pack(fill="x")
        a.compose.insert("1.0", "保留的草稿")
        root.update()
        a.compose.focus_force()
        root.update()

    def _retire_controls(self):
        _retire_fixture_view(self.root, self.app)
        self.root = self.app = None

    def _retire_if_setup_failed(self):
        if self.root is not None:
            self._retire_controls()
            gc.collect()

    def test_empty_loading_and_failure_are_distinct_and_never_read_a_result(self):
        a = self.app
        reads = []
        a.run = lambda key, work, done, **kw: reads.append((done, kw["on_error"]))
        a.load_chat_attachment_links(a.chat_id)
        done, failed = reads.pop()
        a.attachment_history_button.invoke()
        self.root.update()
        card = lambda: a.attachment_card.get("1.0", "end-1c")
        self.assertIn("正在读取", card())
        self.assertNotIn("0 批", a.attachment_history_button["text"])
        failed("synthetic error")
        self.assertIn("未能读取", card())
        self.assertNotIn("0 批", a.attachment_history_button["text"])
        a.load_chat_attachment_links(a.chat_id)
        reads.pop()[0](())
        self.assertIn("没有查到", card())
        self.assertIn("0 批", a.attachment_history_button["text"])
        self.assertFalse(a.attachment_picker_bar.winfo_manager())
        for state, marker in (("collecting","没有收齐"), ("queued","已排队"), ("running","正在处理"),
                              ("failed","未处理完成")):
            a._paint_attachment_history((("a"*32, state),))
            self.assertIn(marker, card())
            self.assertTrue(a.attachment_read.instate(["disabled"]))
            a.attachment_read.invoke()
        self.assertTrue(a.attachment_history_open)
        self.assertIs(self.root.focus_get(), a.compose)
        self.assertEqual(a.compose.get("1.0", "end-1c"), "保留的草稿")
        a.snapshot = {}
        a.load_chat_attachment_links(a.chat_id)
        self.assertFalse(a.attachment_history_button.winfo_manager())
        self.assertFalse(a.attachment_history_open)
        self.assertFalse(reads)
        self.assertEqual(a.api.mock_calls, [])

    def test_readable_order_exact_identity_narrow_layout_and_keyboard_exit(self):
        a, root = self.app, self.root
        recent, earlier = ("a"*31 + suffix for suffix in "12")
        rows = ((recent,"complete"), (earlier,"complete"))
        a._paint_attachment_history(rows)
        a.attachment_history_button.invoke()
        root.update()
        self.assertEqual(tuple(a.attachment_choice["values"]), ("最新一批 · 已有结果", "从新到旧第 2 批 · 已有结果"))
        a.attachment_choice.current(1)
        a.attachment_choice.event_generate("<<ComboboxSelected>>")
        root.update()
        a._paint_attachment_history((("b"*32,"queued"),) + rows)
        self.assertEqual(a.attachment_history_rows[a.attachment_choice.current()][0], earlier)
        self.assertEqual(a.attachment_choice.get(), "从新到旧第 3 批 · 已有结果")
        for width, stacked in ((480, False), (160, True), (480, False)):
            root.geometry(f"{width}x400")
            root.update()
            bar, choose, button = a.attachment_picker_bar, a.attachment_choice, a.attachment_read
            self.assertEqual(bar.winfo_width(), width)
            for widget in (choose, button):
                self.assertTrue(widget.winfo_viewable())
                self.assertLessEqual(widget.winfo_x() + widget.winfo_width(), width)
            if stacked:
                self.assertGreaterEqual(button.winfo_y(), choose.winfo_y() + choose.winfo_height())
            else:
                self.assertGreaterEqual(button.winfo_x(), choose.winfo_x() + choose.winfo_width())
        self.assertIs(root.focus_get(), a.compose)
        a.attachment_read.focus_set()
        root.update()
        a.attachment_read.event_generate("<Tab>")
        root.update()
        self.assertIs(root.focus_get(), a.attachment_card)
        a.attachment_card.event_generate("<Tab>")
        root.update()
        self.assertIs(root.focus_get(), a.compose)
        a.compose.event_generate("<Shift-Tab>")
        root.update()
        self.assertIs(root.focus_get(), a.attachment_card)
        a.attachment_card.event_generate("<Shift-Tab>")
        root.update()
        self.assertIs(root.focus_get(), a.attachment_read)
        self.assertEqual(a.compose.get("1.0","end-1c"), "保留的草稿")
        self.assertEqual(a.api.mock_calls, [])
