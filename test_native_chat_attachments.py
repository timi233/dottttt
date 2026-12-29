"""Native chat attachments against isolated local service; fixture bytes only."""
import base64
import gc
import os
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch

from assistant_desktop import (AssistantAPI, BASE, ChatAttachment, ChatAttachmentBatch, ClientError,
                               read_chat_attachments, submit_chat_attachments, thread_path)
from evidence.desktop.native_dialog_test_support import recorded_native_dialog, round_trip_thread_selection
from test_task_alerts import running_service
from windows_launcher import InstalledWindow, _clear_owned_timers


class RecordingAPI(AssistantAPI):
    def __init__(self, port):
        super().__init__(port)
        self.writes = []
        self.lose_registration = False
        self.lose_file = None
        self.on_file = None
        self.old_snapshot = False

    def request(self, path, data=None, *, source_preview=False):
        if data is not None:
            self.writes.append((path, data, source_preview))
        result = super().request(path, data, source_preview=source_preview)
        if path == BASE and self.old_snapshot:
            result.pop("inline_attachments_enabled", None)
        if path.endswith("/attachment-batches") and self.lose_registration:
            self.lose_registration = False
            raise ClientError("合成故障：已登记但回执丢失")
        if data and path.endswith("/files"):
            if self.on_file:
                self.on_file(path, data)
            if self.lose_file == data["event_id"][-1]:
                self.lose_file = None
                raise ClientError("合成故障：已收件但回执丢失")
        return result


class TestNativeChatAttachmentRead(TestCase):
    def test_snapshot_dedups_only_same_selected_path_never_same_basename(self):
        with TemporaryDirectory() as directory:
            home = Path(directory)
            a = home / "same.txt"
            b = home / "other" / "same.txt"
            b.parent.mkdir()
            a.write_bytes(b"first")
            b.write_bytes(b"second")
            initial = read_chat_attachments([a, a], ())
            a.write_bytes(b"rewritten")
            final = read_chat_attachments([a, b, b], initial)
            self.assertEqual([(row.filename, row.data) for row in initial + final],
                             [("same.txt", b"first"), ("same.txt", b"second")])

    def test_read_accepts_limit_and_rejects_bad_files_without_path_leak(self):
        with TemporaryDirectory() as directory:
            home = Path(directory)
            original = home / "good.txt"
            original.write_bytes(b"a" * (256 * 1024))
            self.assertEqual(len(read_chat_attachments([original], ())[0].data), 256 * 1024)
            for name, data in (("too-large.txt", b"a" * (256 * 1024 + 1)), ("invalid.txt", b"\xff"),
                               ("binary.log", b"\x00"), ("macro.xlsm", b"fake"), ("book.xlsx", b"fake"),
                               ("no-extension", b"x")):
                source = home / name
                source.write_bytes(data)
                with self.subTest(name=name), self.assertRaises(ClientError) as error:
                    read_chat_attachments([original, source], ())
                self.assertNotIn(str(home), str(error.exception))
            with self.assertRaises(ClientError):
                read_chat_attachments([home / "missing.txt"], ())
            many = []
            for i in range(9):
                source = home / f"{i}.txt"
                source.write_text("synthetic", encoding="utf-8")
                many.append(source)
            self.assertEqual(len(read_chat_attachments(many[:8], ())), 8)
            with self.assertRaisesRegex(ClientError, "最多 8"):
                read_chat_attachments(many, ())


    def test_mismatched_task_context_or_first_receipt_stop_before_more_uploads(self):
        a = ChatAttachment("first", "a.txt", b"a", sha256(b"a").hexdigest())
        b = ChatAttachment("second", "b.txt", b"b", sha256(b"b").hexdigest())
        batch = ChatAttachmentBatch("a"*32, "question", "b"*32, (a, b))

        class Api:
            calls = []
            path = staticmethod(AssistantAPI.path)
            wrong_thread = True
            def request(self, path, body, **_):
                self.calls.append((path, body))
                if path.endswith("/attachment-batches"):
                    return {"batch_id": "c"*32, "request_id": batch.request_id,
                            "thread_id": "f"*32 if self.wrong_thread else batch.thread_id}
                return {"batch_id": "c"*32, "instruction": "question",
                        "expected": 2, "ready": 1, "files": []}

        api = Api()
        receipt = []
        with self.assertRaisesRegex(ClientError, "原会话"):
            submit_chat_attachments(api, batch, receipt)
        self.assertEqual(len(api.calls), 1)
        self.assertFalse(receipt)
        api.wrong_thread = False
        with self.assertRaisesRegex(ClientError, "接收回执"):
            submit_chat_attachments(api, batch, receipt)
        self.assertEqual(len(api.calls), 3)
        self.assertEqual(receipt, ["c"*32])
        self.assertEqual(api.calls[-1][1]["event_id"], "b"*32 + ":0")


    def test_mid_batch_receipt_loss_restart_skips_only_exact_committed_prefix(self):
        with TemporaryDirectory() as folder, patch("server.ask_model", side_effect=AssertionError) as model:
            raw = [f"类别：合成文档{i}\r\n负责人：标记{i}".encode() for i in range(3)]
            items = tuple(ChatAttachment(str(i), "same.txt", data, sha256(data).hexdigest())
                          for i, data in enumerate(raw))
            rid = "d" * 32
            db = Path(folder) / "retry.sqlite"
            with running_service(db) as port:
                api = RecordingAPI(port)
                other, owner = (api.request(BASE + "/threads", {"title": "同名会话"})["id"] for _ in range(2))
                batch = ChatAttachmentBatch(owner, "每份附件的负责人是谁？", rid, items)
                receipt = []
                api.lose_file = "1"
                with self.assertRaises(ClientError):
                    submit_chat_attachments(api, batch, receipt)
                task, = receipt
                self.assertEqual(api.task(task)["ready"], 2)
                sent = [doc["event_id"] for path, doc, _ in api.writes if path.endswith("/files")]
                self.assertEqual(sent, [rid + ":0", rid + ":1"])

            with running_service(db) as port:
                api = RecordingAPI(port)
                self.assertEqual(api.request(thread_path(other) + "/task-links")["tasks"], [])
                # Same title, instruction, slot count and filenames aren't ownership or file identity.
                for changed in (ChatAttachmentBatch(other, batch.instruction, rid, items),
                                ChatAttachmentBatch(owner, batch.instruction, rid, items[::-1]),
                                ChatAttachmentBatch(owner, batch.instruction, "b" * 32, items)):
                    with self.subTest(changed=changed.thread_id == owner), self.assertRaises(ClientError):
                        submit_chat_attachments(api, changed, receipt)
                self.assertEqual(api.writes, [])

                # Even matching recovery metadata is not proof a conflicting detail is current.
                original = api.task(task)
                for bad in (dict(original, ready=1), dict(original, files=original["files"][::-1]),
                            dict(original, inline_collecting=False), dict(original, source="other")):
                    with patch.object(api, "task", return_value=bad), self.assertRaises(ClientError):
                        submit_chat_attachments(api, batch, receipt)
                self.assertEqual(api.writes, [])
                self.assertEqual(submit_chat_attachments(api, batch, receipt)[0], task)
                self.assertEqual([(path, doc["event_id"]) for path, doc, _ in api.writes],
                                 [(api.path(task) + "/files", rid + ":2")])
                end = monotonic() + 5
                while monotonic() < end and api.task(task)["state"] in ("queued", "running"):
                    sleep(.01)
                result = api.task(task)["result"]
                self.assertEqual(result["files"], [item.manifest for item in items])
                for n, data in enumerate(raw, 1):
                    prefix, quote = data.split(b"\r\n")
                    self.assertIn(f"附件 {n} · same.txt · 第 2 行 · UTF-8 字节 [{len(prefix)+2},{len(data)})",
                                  result["text"])
                    self.assertIn("原文：" + quote.decode(), result["text"])
                    self.assertIn(sha256(data).hexdigest(), result["text"])

            with running_service(db) as port:
                api = RecordingAPI(port)
                self.assertEqual(submit_chat_attachments(api, batch, receipt), (task, "complete"))
                self.assertEqual(api.writes, [])
                self.assertEqual(len(api.tasks()), 1)
                self.assertEqual(api.task(task)["result"], result)
                sole, = api.request(thread_path(owner) + "/task-links")["tasks"]
                self.assertEqual(sole, {"task_id": task, "state": "complete", "inline": True})
            model.assert_not_called()


class TestNativeChatAttachments(TestCase):
    def root(self):
        import tkinter as tk
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("a native Tk display is required")
        root.update()
        return root

    def close(self, root, app):
        _clear_owned_timers(root)
        if app is not None:
            app._release_native_view()
        root.destroy()

    def pump(self, root, check):
        limit = monotonic() + 10
        while monotonic() < limit:
            root.update()
            if check():
                return
            sleep(.012)
        self.fail("native UI did not reach the expected local state")

    @staticmethod
    def files_in(directory):
        picks = []
        for i, text in enumerate(("负责人：甲\n", "负责人：乙\n", "负责人：丙\n", "负责人：跳过\n")):
            parent = directory / str(i)
            parent.mkdir()
            p = parent / "same.txt"
            p.write_text(text, encoding="utf-8")
            picks.append(p)
        return picks

    def pick(self, root, app, *paths):
        with patch("tkinter.filedialog.askopenfilenames", return_value=tuple(map(str, paths))) as selected:
            app.attach_button.invoke()
            self.assertEqual(selected.call_count, 1)
        self.pump(root, lambda: "attach-read" not in app.active)

    def test_failed_same_name_picker_identifies_exact_slot_before_explicit_reselection(self):
        root, app = self.root(), None
        try:
            with TemporaryDirectory() as directory, running_service(Path(directory) / "choice.sqlite") as port:
                api, control = RecordingAPI(port), AssistantAPI(port)
                other, owner = (control.request(BASE + "/threads", {"title": "同名会话"})["id"] for _ in range(2))
                a, b, c, old = self.files_in(Path(directory))
                b.unlink()  # The original disappeared after the system chooser enumerated it.
                old_key = os.path.normcase(os.path.abspath(old))
                app = InstalledWindow(root, api)
                self.pump(root, lambda: app.chat_id == owner and not app.active)
                self.pick(root, app, old)
                app.compose.insert("1.0", "请按顺序整理这批附件")
                self.pick(root, app, a, b, c)
                note = app.attachment_notice.get()
                self.assertIn("本次选择第 2 / 3 个", note)
                self.assertIn("same.txt", note)
                self.assertIn("重新选择本次整组文件", note)
                self.assertNotIn(directory, note)
                self.assertTrue(app.attachment_notice_label.winfo_ismapped())
                self.assertEqual([f.source_key for f in app.attachment_drafts[owner]], [old_key])
                self.assertEqual(app.compose.get("1.0", "end-1c"), "请按顺序整理这批附件")
                self.assertFalse(api.writes)
                # Correcting a source is not permission to read it again or send anything.
                b.write_bytes(b"corrected")
                self.pick(root, app)  # explicit cancel
                self.assertEqual(app.attachment_notice.get(), note)
                self.assertFalse(api.writes)
                app.activate(other)
                self.pump(root, lambda: not app.active)
                self.assertNotIn("same.txt", app.attachment_notice.get())
                app.activate(owner)
                self.pump(root, lambda: not app.active)
                self.assertEqual([f.source_key for f in app.attachment_drafts[owner]], [old_key])
                self.pick(root, app, a, b, c)
                self.assertNotIn("重新选择", app.attachment_notice.get())
                rows = app.attachment_drafts[owner]
                self.assertEqual([f.data for f in rows], [p.read_bytes() for p in (old, a, b, c)])
                self.assertFalse(api.writes)
                app.send_button.invoke()
                self.pump(root, lambda: "send" not in app.active and not app.attachment_drafts.get(owner))
                batch, = [body for path, body, _ in api.writes if path.endswith("/attachment-batches")]
                self.assertEqual(batch["files"], [f.manifest for f in rows])
                self.assertEqual([base64.b64decode(body["data"]) for path, body, _ in api.writes
                                  if path.endswith("/files")], [f.data for f in rows])
                self.assertNotIn(directory, str(api.writes))
        finally:
            self.close(root, app)
            app = root = None
            gc.collect()

    def test_late_picker_read_error_does_not_paint_a_new_visit(self):
        from threading import Event
        root, app = self.root(), None
        gate, started = Event(), Event()
        try:
            with TemporaryDirectory() as directory, running_service(Path(directory) / "late.sqlite") as port:
                api, control = RecordingAPI(port), AssistantAPI(port)
                other, owner = (control.request(BASE + "/threads", {"title": "同名"})["id"] for _ in range(2))
                paths = self.files_in(Path(directory))[:3]
                paths[1].unlink()
                app = InstalledWindow(root, api)
                self.pump(root, lambda: app.chat_id == owner and not app.active)

                def paused_reader(*args, **kwargs):
                    started.set()
                    if not gate.wait(8):
                        raise AssertionError("fixture never released reader")
                    return read_chat_attachments(*args, **kwargs)

                with patch("assistant_desktop.read_chat_attachments", side_effect=paused_reader), \
                        patch("tkinter.filedialog.askopenfilenames", return_value=tuple(map(str, paths))):
                    app.attach_button.invoke()
                    self.pump(root, started.is_set)
                    app.activate(other)
                    app.activate(owner)
                    gate.set()
                    self.pump(root, lambda: not app.active)
                self.assertNotIn("same.txt", app.attachment_notice.get())
                self.assertNotIn("same.txt", app.status.get())
                self.assertFalse(app.attachment_drafts)
                self.assertFalse(api.writes)
        finally:
            gate.set()
            self.close(root, app)
            app = root = None
            gc.collect()

    def test_after_add_keyboard_navigation_matches_preserved_selected_original(self):
        root, app = self.root(), None
        try:
            with TemporaryDirectory() as directory, running_service(Path(directory) / "keyboard.sqlite") as port:
                api, control = RecordingAPI(port), AssistantAPI(port)
                owner = control.request(BASE + "/threads", {"title": "同名合成批次"})["id"]
                sources = self.files_in(Path(directory))
                original = tuple(path.read_bytes() for path in sources)
                app = InstalledWindow(root, api)
                root.geometry("700x500")
                self.pump(root, lambda: app.chat_id == owner and not app.active)
                self.pick(root, app, *sources[:3])
                lb = app.attachment_list
                import sys
                physical = False
                if sys.platform == "linux":
                    from evidence.browser.measure_offline_first_turn_webkit import private_display
                    from evidence.desktop.check_native_long_proposal_layout import press
                    try:
                        private_display()
                        physical = True
                    except (RuntimeError, ValueError, OSError):
                        pass
                if physical:
                    # The private Xorg display has no window manager. Activate
                    # the mapped fixture, then use genuine navigation keys.
                    root.focus_force()
                    lb.focus_set()
                    root.update()
                    press(root, 0xff50)  # Home
                    press(root, 0xff54)  # Down
                else:
                    # Portable logical Tk selection, not physical keyboard
                    # evidence. Non-Linux still checks exact cursor and actual
                    # remove/upload controls rather than skipping the test.
                    lb.selection_clear(0, "end")
                    lb.selection_set(1)
                    lb.activate(1)
                    lb.selection_anchor(1)
                    lb.event_generate("<<ListboxSelect>>")
                    root.update()
                self.assertEqual(lb.curselection(), (1,))
                self.assertEqual(lb.index("active"), 1)
                self.pick(root, app, sources[3])
                if physical:
                    lb.focus_set()
                    root.update()
                self.assertEqual(lb.curselection(), (1,))
                self.assertEqual(app._selected_attachment_key(), app.attachment_drafts[owner][1].source_key)
                if physical:
                    press(root, 0xff54)  # Down
                else:
                    self.assertEqual((lb.index("active"), lb.index("anchor")), (1, 1))
                    index = lb.index("active") + 1
                    lb.selection_clear(0, "end")
                    lb.selection_set(index)
                    lb.activate(index)
                    lb.selection_anchor(index)
                    lb.event_generate("<<ListboxSelect>>")
                    root.update()
                # The user sees highlighted second row before Down. It must
                # move to the third original, not start over at the hidden active row.
                next_selection = lb.curselection()
                next_key = app._selected_attachment_key()
                intended = app.attachment_drafts[owner][2].source_key
                if physical:
                    press(root, 0xffff)  # Delete
                else:
                    app.attachment_remove.invoke()
                self.assertEqual(tuple(row.data for row in app.attachment_drafts[owner]), (original[0], original[1], original[3]))
                self.assertEqual(next_selection, (2,))
                self.assertEqual(next_key, intended)
                self.assertFalse(api.writes)
                app.compose.insert("1.0", "分别整理这一组合成原件")
                app.send_button.invoke()
                self.pump(root, lambda: "send" not in app.active and not app.attachment_drafts.get(owner))
                batch, = [doc for path, doc, _ in api.writes if path.endswith("/attachment-batches")]
                expected = (original[0], original[1], original[3])
                self.assertEqual(batch["files"], [{"filename": "same.txt", "sha256": sha256(raw).hexdigest()} for raw in expected])
                files = [doc for path, doc, _ in api.writes if path.endswith("/files")]
                self.assertEqual(tuple(base64.b64decode(f["data"]) for f in files), expected)
                self.assertEqual(len(control.tasks()), 1)
        finally:
            self.close(root, app)
            app = root = None
            gc.collect()

    def test_reorder_same_name_office_draft_before_explicit_send(self):
        from tkinter import ttk
        from test_attachment_typed_field import book, typed_row, word
        root, app = self.root(), None
        original_scale = root.tk.call("tk", "scaling")
        try:
            with TemporaryDirectory() as directory, running_service(Path(directory) / "order.sqlite") as port:
                api, control = RecordingAPI(port), AssistantAPI(port)
                other, owner = [control.request(BASE + "/threads", {"title": "原件顺序"})["id"] for _ in range(2)]
                source = (word("数量：17"), book(typed_row(2, "数量", "n", "42")), word("数量：23"))
                paths = []
                for i, (name, raw, _) in enumerate(source):
                    path = Path(directory) / str(i) / name
                    path.parent.mkdir()
                    path.write_bytes(raw)
                    paths.append(path)
                root.tk.call("tk", "scaling", 2.0)
                self.assertGreater(float(root.tk.call("tk", "scaling")), 1.9)
                app = InstalledWindow(root, api)
                root.geometry("700x500")
                self.pump(root, lambda: app.chat_id == owner and not app.active)
                draft = "按当前顺序整理三份原件"
                app.compose.insert("1.0", draft)
                self.pick(root, app, *paths)
                root.update()
                original = app.attachment_drafts[owner]
                box = app.attachment_list
                box.selection_set(2)
                box.event_generate("<<ListboxSelect>>")
                root.update()
                def buttons(widget):
                    for child in widget.winfo_children():
                        if isinstance(child, ttk.Button) and child.winfo_viewable():
                            yield child.cget("text"), child
                        yield from buttons(child)
                actions = dict(buttons(app.attachment_list_row))
                self.assertIn("上移", actions, "no visible way to correct the staged order without removing/re-reading files")
                up, down = actions["上移"], actions["下移"]
                self.assertTrue(down.instate(["disabled"]))
                for w in (up, down, app.attachment_remove):
                    self.assertGreaterEqual(w.winfo_width(), w.winfo_reqwidth())
                    self.assertLessEqual(w.winfo_rootx() + w.winfo_width(), root.winfo_rootx() + root.winfo_width())
                    self.assertLessEqual(w.winfo_rooty() + w.winfo_height(), root.winfo_rooty() + root.winfo_height())
                with patch("assistant_desktop.read_chat_attachments", side_effect=AssertionError("unexpected reread")), \
                        patch("tkinter.filedialog.askopenfilenames", side_effect=AssertionError("unexpected picker")), \
                        patch.object(api, "request", wraps=api.request) as requests:
                    for position, button in ((1, up), (0, up), (1, down)):
                        button.invoke()
                        root.update()
                        self.assertIs(app.attachment_drafts[owner][position], original[2])
                        self.assertEqual(box.curselection(), (position,))
                        self.assertEqual((box.index("active"), box.index("anchor")), (position, position))
                        self.assertIn(f"第 {position + 1} 份", box.get(position))
                        if position == 0:
                            self.assertTrue(up.instate(["disabled"]))
                    expected = (original[0], original[2], original[1])
                    self.assertTrue(all(a is b for a, b in zip(app.attachment_drafts[owner], expected)))
                    # The list can change before Tk delivers its thread-selection event.
                    other_row = next(i for i, t in enumerate(app.thread_rows) if t["id"] == other)
                    owner_row = next(i for i, t in enumerate(app.thread_rows) if t["id"] == owner)
                    app.threads.selection_clear(0, "end")
                    app.threads.selection_set(other_row)
                    up.invoke()
                    self.assertEqual(app.attachment_drafts[owner], expected)
                    app.threads.selection_clear(0, "end")
                    app.threads.selection_set(owner_row)
                    requests.assert_not_called()
                    self.assertEqual(app.compose.get("1.0", "end-1c"), draft)
                    self.assertEqual(api.writes, [])
                    self.assertEqual(control.tasks(), [])
                    app.send_button.invoke()
                    frozen = app.attachment_pending[owner][0].files
                    app._move_chat_attachment(-1)  # ignore even a stale gesture after freeze
                    self.assertIs(app.attachment_drafts[owner], frozen)
                    self.assertEqual(frozen, expected)
                    self.pump(root, lambda: "send" not in app.active and owner not in app.attachment_drafts)
                    self.assertEqual(len(api.writes), 4)
                    registration, = [body for path, body, _ in api.writes if path.endswith("/attachment-batches")]
                    self.assertEqual(registration["files"], [item.manifest for item in expected])
                    sent = [base64.b64decode(body["data"]) for path, body, _ in api.writes if path.endswith("/files")]
                    self.assertEqual(sent, [item.data for item in expected])
                    self.assertEqual(len(control.tasks()), 1)
        finally:
            # X11 keeps the screen scale after this root is destroyed. Leave
            # other native windows at the exact DPI they inherited on entry.
            try:
                root.tk.call("tk", "scaling", original_scale)
                self.assertEqual(root.tk.call("tk", "scaling"), original_scale)
            finally:
                self.close(root, app)
                app = root = None
                gc.collect()

    def test_pending_thread_row_selection_cannot_remove_another_chats_original(self):
        root, app = self.root(), None
        try:
            with TemporaryDirectory() as directory, running_service(Path(directory) / "pending-remove.sqlite") as port:
                api, control = RecordingAPI(port), AssistantAPI(port)
                other, owner = [control.request(BASE + "/threads", {"title": "同名合成会话"})["id"] for _ in range(2)]
                a, b, c, _ = self.files_in(Path(directory))
                app = InstalledWindow(root, api)
                self.pump(root, lambda: app.chat_id == owner and not app.active)
                self.pick(root, app, a, b)
                old = app.attachment_drafts[owner]
                app.attachment_list.selection_set(1)
                app.attachment_list.activate(1)
                app.attachment_list.event_generate("<<ListboxSelect>>")
                root.update()
                self.assertTrue(app.attachment_remove.instate(["!disabled"]))
                # Like the listbox's queued select event: physical thread row
                # already changes, old chat_id/attachment tray not yet painted.
                other_index, = [i for i, row in enumerate(app.thread_rows) if row["id"] == other]
                app.threads.selection_clear(0,"end")
                app.threads.selection_set(other_index)
                self.assertEqual(app.chat_id, owner)
                app.attachment_remove.invoke()
                self.assertEqual(app.attachment_drafts[owner], old)
                self.assertFalse(api.writes)
                app.threads.event_generate("<<ListboxSelect>>")
                self.pump(root, lambda: app.chat_id == other and not app.active)
                self.pick(root, app, c)
                self.assertEqual(tuple(f.data for f in app.attachment_drafts[other]), (c.read_bytes(),))
                app.activate(owner)
                self.pump(root, lambda: not app.active)
                self.assertEqual(app.attachment_drafts[owner], old)
                app.attachment_list.selection_set(1)
                app.attachment_list.event_generate("<<ListboxSelect>>")
                root.update()
                app.attachment_remove.invoke()
                self.assertEqual(tuple(f.data for f in app.attachment_drafts[owner]), (a.read_bytes(),))
                self.assertEqual(tuple(f.data for f in app.attachment_drafts[other]), (c.read_bytes(),))
                self.assertFalse(api.writes)
        finally:
            self.close(root, app)
            app = root = None
            gc.collect()

    def test_long_duplicate_staged_names_keep_exact_sizes_in_view_before_send(self):
        from tkinter import font
        root, app = self.root(), None
        try:
            with TemporaryDirectory() as directory, running_service(Path(directory) / "size.sqlite") as port:
                api, control = RecordingAPI(port), AssistantAPI(port)
                owner = control.request(BASE + "/threads", {"title": "同名原件核对"})["id"]
                name = "W" * 90 + ".txt"
                originals = (b"A" * 1541, b"B" * 7622)
                paths = []
                for branch, raw in zip(("local-A", "local-B"), originals):
                    path = Path(directory) / branch / "archive" / name
                    path.parent.mkdir(parents=True)
                    path.write_bytes(raw)
                    paths.append(path)
                app = InstalledWindow(root, api)
                self.pump(root, lambda: app.chat_id == owner and not app.active)
                self.pick(root, app, *paths)
                box = app.attachment_list
                face = font.Font(root=root, font=box.cget("font"))
                for width in (700, 1040):
                    root.geometry(f"{width}x700")
                    root.update()
                    self.assertTrue(box.winfo_viewable())
                    for i, raw in enumerate(originals):
                        label = box.get(i)
                        self.assertIn(name, label)
                        self.assertNotIn("archive", label)
                        self.assertNotIn("local-", label)
                        size = f"{len(raw):,} B"
                        end = label.index(size) + len(size)
                        left = box.bbox(i)[0]
                        self.assertLess(left + face.measure(label[:end]), box.winfo_width() - 3,
                                        f"slot {i + 1} size is clipped at {width}px")
                box.selection_set(1)
                box.event_generate("<<ListboxSelect>>")
                root.update()
                app.attachment_remove.invoke()
                self.assertEqual(tuple(item.data for item in app.attachment_drafts[owner]), originals[:1])
                self.assertEqual(api.writes, [])
                self.assertEqual(control.tasks(), [])
        finally:
            self.close(root, app)
            app = root = None
            gc.collect()

    def test_duplicate_originals_show_local_slot_and_remove_only_that_file(self):
        root, app = self.root(), None
        try:
            with TemporaryDirectory() as directory, running_service(Path(directory) / "test.sqlite") as port:
                api = RecordingAPI(port)
                control = AssistantAPI(port)
                other, owner = (control.request(BASE + "/threads", {"title": "同名"})["id"] for _ in range(2))
                sources = []
                for parent, content in zip(("北区", "南区", "西区"), (b"AAA", b"BBB", b"CCC")):
                    path = Path(directory) / "private-ancestor" / parent / "对账单.txt"
                    path.parent.mkdir(parents=True)
                    path.write_bytes(content)
                    sources.append(path)
                app = InstalledWindow(root, api)
                root.geometry("700x500")
                self.pump(root, lambda: app.chat_id == owner and not app.active)
                self.pick(root, app, *sources)
                labels = app.attachment_list.get(0, "end")
                self.assertEqual(labels, tuple(f"第 {n} 份 · 3 B · {name} · 对账单.txt"
                                               for n, name in enumerate(("北区", "南区", "西区"), 1)))
                app.attachment_list.focus_set()
                app.attachment_list.selection_set(1)
                app.attachment_list.event_generate("<<ListboxSelect>>")
                root.update()
                app._paint_chat_attachments()
                self.assertEqual(app.attachment_list.curselection(), (1,))
                self.assertIs(root.focus_lastfor(), app.attachment_list)
                app.attachment_remove.invoke()
                self.assertEqual([i.data for i in app.attachment_drafts[owner]], [b"AAA", b"CCC"])
                self.assertEqual(app.attachment_list.curselection(), ())
                remaining = app.attachment_list.get(0, "end")
                self.assertEqual(remaining, ("第 1 份 · 3 B · 北区 · 对账单.txt", "第 2 份 · 3 B · 西区 · 对账单.txt"))
                app.activate(other)
                self.pump(root, lambda: not app.active)
                self.assertEqual(app.attachment_list.get(0, "end"), ())
                app.activate(owner)
                self.pump(root, lambda: not app.active)
                self.assertEqual(app.attachment_list.get(0, "end"), remaining)
                self.assertFalse(api.writes)
                app.compose.insert("1.0", "分别整理这两份附件")
                app.send_button.invoke()
                self.pump(root, lambda: "send" not in app.active and not app.attachment_drafts.get(owner))
                batch, = [doc for path, doc, _ in api.writes if path.endswith("/attachment-batches")]
                self.assertEqual(batch["files"], [{"filename": "对账单.txt", "sha256": sha256(raw).hexdigest()}
                                                  for raw in (b"AAA", b"CCC")])
                files = [doc for path, doc, _ in api.writes if path.endswith("/files")]
                self.assertEqual([base64.b64decode(f["data"]) for f in files], [b"AAA", b"CCC"])
                self.assertTrue(all(set(f) == {"event_id", "filename", "data"} for f in files))
                for local_only in ("北区", "南区", "西区", "private-ancestor", directory):
                    self.assertNotIn(local_only, str(api.writes))

                # Source keys below are lexical fixtures, not filesystem reads. Do not show a
                # path fragment when its immediate parent collides, is unsafe, or is absent.
                app.attachment_drafts[owner] = tuple(
                    ChatAttachment(str(path / "同名.txt"), "同名.txt", b"X", sha256(b"X").hexdigest())
                    for path in (Path("private-A", "同目录"), Path("private-B", "同目录"),
                                 Path("a\tb"), Path("a\u202eb"), Path(".")))
                app._paint_chat_attachments()
                self.assertEqual(app.attachment_list.get(0, "end"),
                                 tuple(f"第 {n} 份 · 1 B · 同名.txt" for n in range(1, 6)))
        finally:
            self.close(root, app)
            app = root = None
            gc.collect()

    def test_two_picker_calls_remove_retry_and_cross_thread_native_round_trip(self):
        root, app = self.root(), None
        query = "每份附件的负责人是谁？"
        try:
            with TemporaryDirectory() as directory, running_service(Path(directory) / "test.sqlite") as port:
                api = RecordingAPI(port)
                control = AssistantAPI(port)
                other = control.request(BASE + "/threads", {"title": "同名"})["id"]
                owner = control.request(BASE + "/threads", {"title": "同名"})["id"]
                a, b, c, ignored = self.files_in(Path(directory))
                original = [p.read_bytes() for p in (a, b, c)]
                app = InstalledWindow(root, api)
                root.geometry("700x500")
                self.pump(root, lambda: app.chat_id == owner and not app.active)
                app.compose.insert("1.0", query)
                self.pick(root, app, a)
                self.pick(root, app, a, b, c, ignored)
                self.assertEqual(app.attachment_list.size(), 4)
                app.attachment_list.selection_set(3)
                app.attachment_list.event_generate("<<ListboxSelect>>")
                root.update()
                # An asynchronous repaint must not clear the selected file
                # or substitute another row with the same displayed name.
                app._paint_chat_attachments()
                self.assertEqual(app.attachment_list.curselection(), (3,))
                self.assertEqual(app._selected_attachment_key(), app.attachment_drafts[owner][3].source_key)
                app.attachment_remove.invoke()
                self.assertEqual(app.attachment_list.size(), 3)
                self.assertEqual(app.attachment_list.curselection(), ())
                self.assertGreater(root.winfo_rooty() + root.winfo_height(),
                                   app.send_button.winfo_rooty() + app.send_button.winfo_height() - 1)
                self.assertEqual(str(app.chat_only_button["state"]), "disabled")
                app.send(as_chat=True)
                self.assertEqual(api.writes, [])
                self.assertEqual(control.tasks(), [])
                self.assertEqual(control.request(thread_path(owner))["messages"], [])

                a.write_text("负责人：磁盘已修改\n", encoding="utf-8")
                api.lose_registration = True
                app.send_button.invoke()
                self.pump(root, lambda: "send" not in app.active and owner in app.attachment_pending)
                self.assertEqual(str(app.compose["state"]), "disabled")
                self.assertEqual(app.send_button["text"], "重试同一任务")
                self.assertEqual(app.attachment_list.size(), 3)
                self.assertFalse(any(path.endswith("/files") for path, _, _ in api.writes))
                links = control.request(thread_path(owner) + "/task-links")["tasks"]
                task, = links
                self.assertIs(task["inline"], True)
                task_id = task["task_id"]
                self.assertEqual(control.task(task_id)["ready"], 0)

                app.activate(other)
                self.pump(root, lambda: not app.active)
                self.assertEqual(app.attachment_list.size(), 0)
                self.assertFalse(app.attachment_link.winfo_manager())
                self.assertEqual(str(app.compose["state"]), "normal")
                app.compose.insert("1.0", "独立会话草稿")
                app.activate(owner)
                self.pump(root, lambda: not app.active)
                self.assertEqual(app.compose.get("1.0", "end-1c"), query)
                self.assertEqual(app.attachment_list.size(), 3)

                api.lose_file = "0"
                app.send_button.invoke()
                self.pump(root, lambda: "send" not in app.active)
                self.assertIn(owner, app.attachment_pending)
                self.assertEqual(control.task(task_id)["ready"], 1)
                self.assertIn("尚未确认", app.attachment_notice.get())
                self.assertFalse(app.attachment_link.winfo_manager())

                # A modal answer belongs to the specific visit that opened it.
                # Returning to the same ID must not turn a retry into a fresh batch.
                def older_unlock(*_args, **_kwargs):
                    round_trip_thread_selection(root, app, other, owner)
                    return True

                frozen = app.attachment_pending[owner]
                with recorded_native_dialog("tkinter.messagebox.askyesno",
                                            side_effect=older_unlock) as dialog:
                    app.attachment_edit.invoke()
                    dialog.assert_called_once()
                self.pump(root, lambda: not app.active)
                self.assertTrue(app.attachment_pending.get(owner) is frozen, "stale dialog unlocked the pending batch")
                self.assertEqual(app.send_button["text"], "重试同一任务")
                self.assertEqual(control.task(task_id)["ready"], 1)

                # The final receipt can arrive after the user has left the
                # conversation. It may not overwrite the other draft or link.
                app.send_button.invoke()
                app.activate(other)
                self.pump(root, lambda: not app.active)
                self.assertEqual(app.compose.get("1.0", "end-1c"), "独立会话草稿")
                self.assertFalse(app.attachment_link.winfo_manager())
                self.assertNotIn(owner, app.attachment_pending)
                self.assertEqual(control.request(thread_path(other) + "/task-links")["tasks"], [])
                writes = api.writes[:]
                registers = [(path, data) for path, data, origin in writes if path.endswith("/attachment-batches")]
                self.assertEqual(len(registers), 2)
                self.assertTrue(all(row == registers[0] for row in registers))
                self.assertEqual(registers[0][0], thread_path(owner) + "/attachment-batches")
                request = registers[0][1]
                self.assertEqual(request["expected"], 3)
                self.assertEqual([item["filename"] for item in request["files"]], ["same.txt"] * 3)
                self.assertTrue(all(origin is True for _, _, origin in writes))
                uploads = [data for path, data, _ in writes if path.endswith("/files")]
                self.assertEqual([row["event_id"] for row in uploads],
                                 [f"{request['request_id']}:{i}" for i in (0, 1, 2)])
                self.assertEqual([base64.b64decode(row["data"]) for row in uploads],
                                 original)
                self.assertTrue(all(set(row) == {"event_id", "filename", "data"} for row in uploads))
                self.pump(root, lambda: control.task(task_id)["state"] == "complete")
                task = control.task(task_id)
                self.assertEqual(task["ready"], 3)
                self.assertEqual(len(control.tasks()), 1)
                self.assertIn("甲", task["result"]["text"])
                self.assertIn("丙", task["result"]["text"])
                self.assertNotIn("磁盘已修改", task["result"]["text"])
                self.assertEqual(control.request(thread_path(owner))["messages"], [])

                app.activate(owner)
                self.pump(root, lambda: app.attachment_links.get(owner) == (task_id, "complete"))
                self.assertEqual(app.compose.get("1.0", "end-1c"), "")
                self.assertEqual(app.attachment_list.size(), 0)
                with patch("assistant_desktop.webbrowser.open", return_value=True) as browser:
                    app.attachment_link.invoke()
                    browser.assert_called_once_with(f"http://127.0.0.1:{port}/#task={task_id}", new=2)
                self.assertEqual(api.writes, writes)
        finally:
            self.close(root, app)
            app = root = None
            gc.collect()

    def test_fresh_unlock_after_ambiguous_upload_does_not_resubmit(self):
        root, app = self.root(), None
        try:
            with TemporaryDirectory() as directory, running_service(Path(directory) / "edit.sqlite") as port:
                api, control = RecordingAPI(port), AssistantAPI(port)
                owner = control.request(BASE + "/threads", {"title": "原会话"})["id"]
                app = InstalledWindow(root, api)
                self.pump(root, lambda: app.chat_id == owner and not app.active)
                self.pick(root, app, *self.files_in(Path(directory))[:2])
                app.compose.insert("1.0", "合成任务")
                api.lose_file = "0"
                app.send_button.invoke()
                self.pump(root, lambda: not app.active)
                task, = control.tasks()
                self.assertEqual(task["ready"], 1)
                self.assertIn(owner, app.attachment_pending)
                with recorded_native_dialog("tkinter.messagebox.askyesno", return_value=True) as confirmed:
                    app.attachment_edit.invoke()
                    confirmed.assert_called_once()
                self.assertNotIn(owner, app.attachment_pending)
                self.assertEqual(app.attachment_list.size(), 2)
                self.assertEqual(str(app.compose["state"]), "normal")
                self.assertEqual(app.send_button["text"], "发送附件任务")
                self.assertEqual(len(api.writes), 2)  # Original registration and first file only.
                self.assertEqual(control.task(task["batch_id"])["ready"], 1)
        finally:
            self.close(root, app)
            app = root = None
            gc.collect()

    def test_old_capability_off_never_registers_and_text_chat_unchanged(self):
        root, app = self.root(), None
        try:
            with TemporaryDirectory() as directory, running_service(Path(directory) / "test.sqlite") as port:
                api = RecordingAPI(port)
                api.old_snapshot = True
                owner = AssistantAPI(port).request(BASE + "/threads", {"title": "普通聊天"})["id"]
                app = InstalledWindow(root, api)
                self.pump(root, lambda: app.chat_id == owner and not app.active)
                self.assertEqual(str(app.attach_button["state"]), "disabled")
                app.compose.insert("1.0", "普通消息")
                app.chat_only_button.invoke()
                self.pump(root, lambda: not app.active)
                self.assertFalse(any(path.endswith("/attachment-batches") for path, _, _ in api.writes))
                doc = AssistantAPI(port).request(thread_path(owner))
                self.assertEqual([row["text"] for row in doc["messages"] if row["role"] == "user"], ["普通消息"])
        finally:
            self.close(root, app)
            app = root = None
            gc.collect()
