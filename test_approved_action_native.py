"""Native Tk file approval at the real loopback HTTP and filesystem boundary."""
from contextlib import ExitStack
import gc
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
import tkinter as tk
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import assistant_desktop as desktop
from test_task_alerts import running_service


ACTIONS = desktop.BASE + "/actions"
DRAFTS = desktop.BASE + "/drafts"
TITLE = "隔离测试中的同名预览"
OLD = "# 合成旧预览\n旧正文不应在新确认中写入。"
NEW = "# 合成新预览\n只批准这一份完整正文。  \n\t内部空格和制表符保留。"
OTHER = "# 合成其他预览\n它的出现不能改变正在确认的目标。"


class DelayedPreviewAPI(desktop.AssistantAPI):
    def __init__(self, port):
        super().__init__(port)
        self.saved_new = Event()
        self.deliver_new = Event()
        self.decisions = []
        self.creates = []
        self.draft_decisions = []
        self.exact_reads = []
        self.create_fault = None
        self.read_fault = None

    @staticmethod
    def corrupt(result, fault):
        if fault == "id":
            return {**result, "id": "f"*32 if result["id"] != "f"*32 else "e"*32}
        if fault == "binding":
            return {**result, "binding": "0"*64 if result["binding"] != "0"*64 else "1"*64}
        return result

    def request(self, path, data=None):
        if path == DRAFTS and data is not None and "approve" in data:
            self.draft_decisions.append(data.copy())
        if path == ACTIONS and data is not None and "approve" in data:
            self.decisions.append(data.copy())
        creation = path == ACTIONS and data is not None and "title" in data
        if creation:
            self.creates.append(data.copy())
            if (set(data) != {"title", "text", "request_id", "epoch"} or data["title"] != TITLE
                    or data["text"] != NEW or data["epoch"] != self.epoch or not isinstance(data["request_id"], str)
                    or not re.fullmatch(r"[0-9a-f]{32}", data["request_id"])):
                raise AssertionError("preview request lost its exact body or durable ID")
        exact_read = path.startswith(ACTIONS + "/") and data is None
        if exact_read:
            self.exact_reads.append(path)
        result = super().request(path, data)
        if creation:
            self.saved_new.set()
            if not self.deliver_new.wait(6):
                raise AssertionError("synthetic preview reply did not get released")
            if self.create_fault == "lost":
                raise desktop.ClientError("合成已保存但未收到创建回执")
            return self.corrupt(result, self.create_fault)
        if exact_read:
            return self.corrupt(result, self.read_fault)
        return result



class NativeApprovalSelection(TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("a native Tk display is required")
        resources = self.enterContext(ExitStack())
        self._workers = []
        self.app = self.api = None
        self.addCleanup(self._clean_desktop)
        resources.enter_context(patch.object(desktop, "threading", SimpleNamespace(Thread=self._thread)))
        directory = Path(resources.enter_context(TemporaryDirectory(prefix="dot-native-approval-"))).resolve()
        self.db = directory / "fixture.sqlite"
        self.port = resources.enter_context(running_service(self.db))
        self.api = DelayedPreviewAPI(self.port)
        self.local = desktop.AssistantAPI(self.port)
        self.old = self.local.request(ACTIONS, {"title": TITLE, "text": OLD})
        self.local.request(DRAFTS, {"text": NEW})
        self.root.geometry("960x660")
        self.app = desktop.AssistantWindow(self.root, self.api)
        self.pump(lambda: not self.app.active and self.app.selected_record("actions") is not None)
        self.epoch = self.api.epoch = self.app.snapshot["memory_create_epoch"]

    def _thread(self, *args, **kwargs):
        worker = Thread(*args, **kwargs)
        self._workers.append(worker)
        return worker

    def _clean_desktop(self):
        root, app = self.root, self.app
        if self.api is not None:
            self.api.deliver_new.set()
        try:
            for task in root.tk.splitlist(root.tk.call("after", "info")):
                root.after_cancel(task)
            for worker in self._workers:
                worker.join(5)
            self.assertFalse(any(worker.is_alive() for worker in self._workers), "native fixture worker still active")
        finally:
            root.destroy()
            self.root = self.app = root = app = None
            gc.collect()

    def pump(self, check):
        until = monotonic() + 5
        while monotonic() < until:
            self.root.update()
            if check():
                return
            sleep(.005)
        self.fail("expected native preview or receipt was not rendered")

    def panel(self, key):
        frame = self.app.panels[key][0]
        self.app.tabs.select(frame)
        self.root.update()
        return frame

    def button(self, key, name):
        frame = self.app.panels[key][0]
        pairs = [widget for child in frame.winfo_children() for widget in child.winfo_children()
                 if widget.winfo_class() == "TButton" and widget.cget("text") == name]
        widget, = pairs
        return widget

    def records(self):
        return {row["text"]: row for row in self.local.request(desktop.BASE)["actions"]}

    def displayed(self):
        return self.app.panels["actions"][3].get("1.0", "end-1c")

    def start_new_preview(self):
        self.panel("drafts")
        with patch.object(self.app, "prompt_preview_title", return_value=TITLE):
            self.button("drafts", "生成写入预览").invoke()
        self.assertTrue(self.api.saved_new.wait(4), "did not reach the real API before holding the preview response")
        new = self.records()[NEW]
        self.assertNotEqual(new["destination"], self.old["destination"])
        self.assertEqual(self.api.creates, [{"title":TITLE, "text":NEW, "request_id":new["id"], "epoch":self.epoch}])
        return new

    def select_action(self, identifier):
        self.panel("actions")
        box = self.app.panels["actions"][2]
        index, = [i for i, row in enumerate(self.app.snapshot["actions"]) if row["id"] == identifier]
        box.see(index)
        self.root.update_idletasks()
        self.assertTrue(box.winfo_viewable())
        _, y, _, height = box.bbox(index)
        # Exercise the real Listbox mouse bindings, instead of replacing its
        # selected_record(), focus ID, detail text, or modal state.
        box.event_generate("<ButtonPress-1>", x=6, y=y+height//2)
        box.event_generate("<ButtonRelease-1>", x=6, y=y+height//2)
        self.root.update()
        self.assertEqual(self.app.selected_record("actions")["id"], identifier)

    def test_review_lists_keep_keyboard_row_and_browsing_position_on_refresh(self):
        # These are only pending previews/drafts in a temporary ordinary
        # database. Space selects a row; it must never decide or write it.
        for key, route, payload in (("drafts", DRAFTS, {"text": NEW}),
                                    ("actions", ACTIONS, {"title": TITLE, "text": OTHER})):
            with self.subTest(panel=key):
                for _ in range(12):
                    self.local.request(route, payload)
                self.app.refresh()
                self.pump(lambda: not self.app.active and len(self.app.snapshot[key]) >= 13)
                self.panel(key)
                box = self.app.panels[key][2]
                rows = self.app.snapshot[key]
                index = len(rows) - 3
                target, following = rows[index]["id"], rows[index + 1]["id"]
                box.see(index)
                self.root.update_idletasks()
                _, y, _, h = box.bbox(index)
                box.focus_force()
                box.event_generate("<ButtonPress-1>", x=6, y=y+h//2)
                box.event_generate("<ButtonRelease-1>", x=6, y=y+h//2)
                self.root.update()
                self.assertEqual(self.app.selected_record(key)["id"], target)
                incoming = self.local.request(route, payload)["id"]
                self.app.refresh()
                self.pump(lambda: not self.app.active and self.app.snapshot[key][0]["id"] == incoming)
                self.assertEqual(self.app.selected_record(key)["id"], target)
                box.event_generate("<KeyPress-space>")
                self.root.update()
                self.assertEqual(self.app.selected_record(key)["id"], target, "Space changed reviewed identity after poll")
                self.assertEqual(box.index("anchor"), box.index("active"))
                box.event_generate("<KeyPress-Down>")
                self.root.update()
                self.assertEqual(self.app.selected_record(key)["id"], following)
                self.assertIsNotNone(box.bbox(box.curselection()[0]))
                # Scroll away without selecting: a subsequent refresh must
                # not pull the viewport back to the still-selected record.
                box.yview(2)
                self.root.update_idletasks()
                top = self.app.snapshot[key][box.nearest(0)]["id"]
                self.assertIsNone(box.bbox(box.curselection()[0]))
                self.app.refresh()
                self.pump(lambda: not self.app.active)
                self.assertEqual(self.app.snapshot[key][box.nearest(0)]["id"], top)
                self.assertEqual(self.app.selected_record(key)["id"], following)
                self.assertIs(self.root.focus_get(), box)
                self.assertEqual(self.api.decisions, [])
                self.assertEqual(self.api.draft_decisions, [])
                self.assertEqual(self.api.creates, [])
                self.assertEqual(self.api.exact_reads, [])
                self.assertFalse(Path(self.old["destination"]).parent.exists())

    def control_rows(self):
        return {row["id"]:row for row in self.app.snapshot.get("actions", [])}

    def assert_no_unreviewed_create(self, new):
        self.assertEqual(len(self.api.creates), 1)
        self.assertEqual(self.api.decisions, [])
        self.assertFalse(Path(new["destination"]).parent.exists())
        self.assertNotIn(new["id"], self.control_rows())
        self.assertIn(self.old["id"], self.control_rows())
        self.assertEqual(self.app._preview_create_button.cget("text"), "查看并核对写入预览…")

    def pending_dialog(self, new, button_name="仅核对预览状态"):
        # Drive the actual modal in Tk's nested event loop, not the internal
        # recovery method. Inspect the visible original title/body/ID and
        # read-only text before explicitly pressing its control.
        self.panel("drafts")
        deadline = monotonic() + 4
        done, errors = [], []
        timer = None

        def descendants(widget):
            for child in widget.winfo_children():
                yield child
                yield from descendants(child)

        def drive():
            nonlocal timer
            timer = None
            windows = [w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel)]
            dialog = next((w for w in windows if w.title() == "未确认的写入预览"), None)
            if dialog is None or not dialog.winfo_viewable():
                if monotonic() < deadline:
                    timer = self.root.after(15, drive)
                    return
                errors.append(AssertionError("没有出现实际待核对预览窗口"))
                for w in windows:
                    w.destroy()
                return
            try:
                widgets = list(descendants(dialog))
                labels = [w.cget("text") for w in widgets if w.winfo_class() in ("TLabel", "Label")]
                texts = [w.get("1.0", "end-1c") for w in widgets if w.winfo_class() == "Text"]
                self.assertIn(new["id"], "\n".join(labels + texts))
                self.assertIn(TITLE, "\n".join(labels + texts))
                self.assertIn(NEW, "\n".join(texts))
                self.assertTrue(all(w.cget("state") == "disabled" for w in widgets if w.winfo_class() == "Text"))
                button, = [w for w in widgets if w.winfo_class() == "TButton" and w.cget("text") == button_name]
                done.append(button_name)
                button.invoke()
            except BaseException as exc:
                errors.append(exc)
                dialog.destroy()

        timer = self.root.after(15, drive)
        try:
            self.app._preview_create_button.invoke()
        finally:
            if timer is not None:
                self.root.after_cancel(timer)
        if errors:
            raise errors[0]
        self.assertEqual(done, [button_name])
        self.pump(lambda: not self.app.active)


    def test_draft_review_changed_in_confirmation_never_decides_old_row(self):
        self.panel("drafts")
        first = self.app.selected_record("drafts")
        other = self.local.request(DRAFTS, {"text": first["text"]})
        self.app.refresh()
        self.pump(lambda: len(self.app.snapshot["drafts"]) == 2 and not self.app.active)
        box = self.app.panels["drafts"][2]
        def select(ident):
            i, = [i for i, row in enumerate(self.app.snapshot["drafts"]) if row["id"] == ident]
            box.see(i)
            self.root.update_idletasks()
            _, y, _, height = box.bbox(i)
            for event in ("<ButtonPress-1>", "<ButtonRelease-1>"):
                box.event_generate(event, x=5, y=y + height // 2)
            self.root.update()
            self.assertEqual(self.app.selected_record("drafts")["id"], ident)
        yes = self.button("drafts", "批准所选")
        no = self.button("drafts", "拒绝所选")
        def choose_other_then_back(*args, **kwargs):
            select(other["id"])
            select(first["id"])  # equal text + same final selection is not uninterrupted review
            return True
        with patch("tkinter.messagebox.askyesno", side_effect=choose_other_then_back) as dialog:
            yes.invoke()
        dialog.assert_called_once()
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.api.draft_decisions, [])
        self.assertTrue(all(r["state"] == "pending" for r in self.local.request(desktop.BASE)["drafts"]))
        # A real unchanged refresh is not a change in what was reviewed.
        def poll_within_modal(*args, **kwargs):
            self.app.refresh()
            self.pump(lambda: not self.app.active)
            return True
        with patch("tkinter.messagebox.askyesno", side_effect=poll_within_modal):
            no.invoke()
        self.pump(lambda: not self.app.active and self.app.selected_record("drafts")["state"] == "rejected")
        self.assertEqual(self.api.draft_decisions, [{"id": first["id"], "approve": False,
                                                    "epoch": self.app.snapshot["memory_create_epoch"]}])
        self.assertEqual(self.local.request(DRAFTS + "/" + other["id"])["state"], "pending")
        self.assertTrue(yes.instate(["disabled"]) and no.instate(["disabled"]))
        with patch("tkinter.messagebox.askyesno", side_effect=AssertionError("already decided")):
            yes.invoke()
            no.invoke()
        self.assertEqual(len(self.api.draft_decisions), 1)

    def test_unchanged_draft_overview_preserves_reader_scroll_and_highlight(self):
        self.panel("drafts")
        text = "\n".join("正文第 %d 行" % i for i in range(120))
        row = self.local.request(DRAFTS, {"text": text})
        self.app.refresh()
        self.pump(lambda: any(x["id"] == row["id"] for x in self.app.snapshot["drafts"]) and not self.app.active)
        box, detail = self.app.panels["drafts"][2:]
        index, = [i for i, value in enumerate(self.app.snapshot["drafts"]) if value["id"] == row["id"]]
        box.selection_clear(0, "end")
        box.selection_set(index)
        box.event_generate("<<ListboxSelect>>")
        self.root.update()
        self.assertIn(text, detail.get("1.0", "end-1c"))
        detail.yview("62.0")
        detail.tag_add("sel", "62.0", "62.end")
        self.root.update_idletasks()
        before = detail.index("@0,0")
        self.assertGreater(int(before.split(".")[0]), 40)
        self.app.refresh()
        self.pump(lambda: not self.app.active)
        self.assertEqual(detail.index("@0,0"), before)
        self.assertEqual(tuple(map(str, detail.tag_ranges("sel"))), ("62.0", detail.index("62.end")))

    def test_late_preview_changes_visible_selection_during_confirmation(self):
        new = self.start_new_preview()
        self.panel("actions")
        self.assertIn(OLD, self.displayed())
        self.assertNotIn(NEW, self.displayed())

        def release_in_modal(_title, prompt, *, parent):
            self.assertIs(parent, self.root)
            self.assertIn(self.old["destination"], prompt)
            self.assertNotIn(new["destination"], prompt)
            # An earlier preview finishes while the native confirmation's
            # nested event loop is active. Only emulate the Yes response; all
            # list/detail changes are the real desktop/HTTP callbacks.
            self.api.deliver_new.set()
            self.pump(lambda: new["id"] in self.control_rows())
            self.assertIn(OLD, self.displayed())
            self.assertNotIn(NEW, self.displayed())
            # The late response must not steal an unrelated selection.
            # A real change of selection in the nested confirmation still
            # invalidates the old confirmation, even with identical titles.
            self.select_action(new["id"])
            self.assertIn(new["destination"], self.displayed())
            self.assertIn(NEW, self.displayed())
            self.assertNotIn(OLD, self.displayed())
            return True

        with patch("tkinter.messagebox.askyesno", side_effect=release_in_modal) as confirmation:
            self.button("actions", "批准并写入 / 重试").invoke()
        confirmation.assert_called_once()
        self.pump(lambda: not self.app.active)
        result = self.records()
        exports = self.db.parent / (self.db.name + ".artifacts")
        self.assertEqual((len(self.api.decisions), result[OLD]["state"], result[NEW]["state"],
                          Path(self.old["destination"]).exists(), exports.exists()),
                         (0, "pending", "pending", False, False),
                         "a modal approved a no-longer-visible preview")
        self.assertIn("文件预览已变更，未提交决定", self.app.status.get())

        def reorder_without_selection_change(_title, prompt, **_options):
            self.assertIn(new["destination"], prompt)
            self.local.request(ACTIONS, {"title": TITLE, "text": OTHER})
            self.app.refresh()
            self.pump(lambda: len(self.app.snapshot.get("actions", [])) == 3 and not self.app.active)
            self.assertIn(new["destination"], self.displayed())
            self.assertIn(NEW, self.displayed())
            return True

        with patch("tkinter.messagebox.askyesno", side_effect=reorder_without_selection_change):
            self.button("actions", "批准并写入 / 重试").invoke()
        self.pump(lambda: self.records()[NEW]["state"] == "written" and not self.app.active)
        self.assertEqual(self.api.decisions, [{"id": new["id"], "binding": new["binding"], "approve": True,
                                               "epoch": self.epoch}])
        self.assertEqual({name: item["state"] for name, item in self.records().items()},
                         {OLD: "pending", NEW: "written", OTHER: "pending"})
        artifact = Path(new["destination"])
        self.assertEqual(set(exports.iterdir()), {artifact})
        self.assertEqual(artifact.read_bytes(), NEW.encode("utf-8"))

    def test_late_preview_during_unrelated_panel_never_switches_focus_or_writes(self):
        new = self.start_new_preview()
        other = self.panel("memory")
        self.api.deliver_new.set()
        self.pump(lambda: new["id"] in self.control_rows() and not self.app.active)
        self.assertEqual(self.app.tabs.select(), str(other))
        self.assertEqual(self.app.selected_record("actions"), self.old)
        self.assertEqual(self.api.exact_reads, [])
        self.assertEqual(self.api.decisions, [])
        self.assertFalse(Path(new["destination"]).parent.exists())

    def test_unchanged_old_confirmation_remains_bound_despite_late_new_preview(self):
        new = self.start_new_preview()
        self.panel("actions")
        def confirm(_title, prompt, **_options):
            self.assertIn(self.old["destination"], prompt)
            self.assertNotIn(new["destination"], prompt)
            self.api.deliver_new.set()
            self.pump(lambda: new["id"] in self.control_rows())
            self.assertIn(OLD, self.displayed())
            self.assertNotIn(NEW, self.displayed())
            return True
        with patch("tkinter.messagebox.askyesno", side_effect=confirm):
            self.button("actions", "批准并写入 / 重试").invoke()
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.api.decisions, [{"id":self.old["id"], "binding":self.old["binding"], "approve":True,
                                               "epoch":self.epoch}])
        self.assertEqual(Path(self.old["destination"]).read_bytes(), OLD.encode("utf-8"))
        self.assertFalse(Path(new["destination"]).exists())

    def test_lost_preview_reply_requires_exact_manual_check_and_preserves_terminal_state(self):
        self.api.create_fault = "lost"
        new = self.start_new_preview()
        self.api.deliver_new.set()
        self.pump(lambda: not self.app.active)
        self.assert_no_unreviewed_create(new)
        self.assertEqual(self.api.exact_reads, [])
        # Closing the real modal is not a GET, POST, or discard of authority.
        self.pending_dialog(new, "关闭")
        self.assert_no_unreviewed_create(new)
        self.assertEqual(self.api.exact_reads, [])

        for count, fault in enumerate(("id", "binding"), 1):
            self.api.read_fault = fault
            self.pending_dialog(new)
            self.assertEqual(self.api.exact_reads, [ACTIONS + "/" + new["id"] + "/epoch/" + self.epoch] * count)
            self.assert_no_unreviewed_create(new)

        # A separate genuine explicit rejection may occur before recovery.
        # The manual exact GET must report it faithfully, not create a new
        # pending proposal or automatically submit a decision.
        terminal = self.local.request(ACTIONS, {"id":new["id"],"binding":new["binding"],"approve":False})
        self.assertEqual(terminal["state"], "rejected")
        self.api.read_fault = None
        self.pending_dialog(new)
        self.assertEqual(self.api.exact_reads, [ACTIONS + "/" + new["id"] + "/epoch/" + self.epoch] * 3)
        self.assertEqual(self.control_rows()[new["id"]], terminal)
        self.select_action(new["id"])
        self.assertIn("状态：已拒绝", self.displayed())
        self.assertTrue(self.button("actions", "拒绝写入").instate(["disabled"]))
        self.assertTrue(self.button("actions", "批准并写入 / 重试").instate(["disabled"]))
        self.assertEqual(len(self.api.creates), 1)
        self.assertEqual(self.api.decisions, [])
        self.assertEqual(len(self.records()), 2)
        self.assertFalse(Path(new["destination"]).parent.exists())

    def recover_corrupt_initial(self, fault):
        self.api.create_fault = fault
        new = self.start_new_preview()
        self.api.deliver_new.set()
        self.pump(lambda: not self.app.active)
        self.assert_no_unreviewed_create(new)
        self.assertEqual(self.api.exact_reads, [])
        self.pending_dialog(new)
        self.assertEqual(self.api.exact_reads,[ACTIONS + "/" + new["id"] + "/epoch/" + self.epoch])
        self.assertEqual(self.control_rows()[new["id"]],new)
        self.select_action(new["id"])
        self.assertIn(new["destination"],self.displayed())
        self.assertIn(NEW,self.displayed())
        self.assertEqual(self.api.decisions,[])
        self.assertEqual(len(self.api.creates),1)
        self.assertFalse(Path(new["destination"]).parent.exists())

    def test_wrong_initial_preview_id_never_authorizes_another_record(self):
        self.recover_corrupt_initial("id")

    def test_wrong_initial_preview_binding_never_authorizes_another_record(self):
        self.recover_corrupt_initial("binding")

    def test_confirmed_receipt_survives_stale_snapshot_without_another_read(self):
        self.panel("actions")
        captured = Event()
        original = self.api.request

        def delayed(path, data=None):
            if path != desktop.BASE:
                return original(path, data)
            if captured.is_set():
                raise desktop.ClientError("合成断线")
            before = original(path)
            captured.set()
            self.assertTrue(self.api.deliver_new.wait(5))
            return before

        with patch.object(self.api, "request", side_effect=delayed), \
                patch("tkinter.messagebox.askyesno", return_value=True):
            self.app.refresh()
            self.assertTrue(captured.wait(4))
            approve = self.button("actions", "批准并写入 / 重试")
            refuse = self.button("actions", "拒绝写入")
            approve.invoke()
            self.pump(lambda: "change-actions" not in self.app.active)
            self.assertIn("状态：已写入", self.displayed())
            self.assertIn("写入时间：", self.displayed())
            self.api.deliver_new.set()
            self.pump(lambda: not self.app.active)
            self.assertEqual(self.app.selected_record("actions"), self.records()[OLD])
            self.assertTrue(approve.instate(["disabled"]) and refuse.instate(["disabled"]))
            refuse.invoke()
            self.assertEqual(len(self.api.decisions), 1)
            self.assertEqual(Path(self.old["destination"]).read_bytes(), OLD.encode())

    def test_lost_refusal_only_allows_matching_read_until_reconciled(self):
        self.panel("actions")
        original = self.api.request

        def disconnected(path, data=None):
            if path == ACTIONS:
                original(path, data)
            raise desktop.ClientError("合成断线")

        approve = self.button("actions", "批准并写入 / 重试")
        refuse = self.button("actions", "拒绝写入")
        with patch.object(self.api, "request", side_effect=disconnected), \
                patch("tkinter.messagebox.askyesno", return_value=True) as confirm:
            refuse.invoke()
            self.pump(lambda: not self.app.active)
            self.assertIn("状态：回执待核对", self.displayed())
            self.assertNotIn("状态：已拒绝", self.displayed())
            self.assertTrue(approve.instate(["disabled"]) and refuse.instate(["disabled"]))
            self.app.decide_write(True)
            self.assertEqual(confirm.call_count, 1)
        refused = self.records()[OLD]
        self.assertEqual(refused["state"], "rejected")
        check = self.button("actions", "核对本机记录")
        for incorrect in ({"binding": "0" * 64}, {"text": OTHER}, {"decided_at": None},
                          {"state": "written", "written_at": "invalid"}):
            with patch.object(self.api, "request", return_value={"actions": [{**refused, **incorrect}]}):
                check.invoke()
                self.pump(lambda: not self.app.active)
                self.assertIn("状态：回执待核对", self.displayed())
                self.assertIn(OLD, self.displayed())
                self.assertTrue(approve.instate(["disabled"]) and refuse.instate(["disabled"]))
        check.invoke()
        self.pump(lambda: not self.app.active)
        self.assertIn("状态：已拒绝", self.displayed())
        self.assertEqual(self.app.selected_record("actions"), refused)
        self.assertTrue(approve.instate(["disabled"]) and refuse.instate(["disabled"]))
        self.assertEqual(len(self.api.decisions), 1)
        self.assertFalse(Path(self.old["destination"]).exists())

    def test_pre_dispatch_loss_and_no_overwrite_are_not_write_receipts(self):
        self.panel("actions")
        original = self.api.request
        attempted = []

        def interrupted(path, data=None):
            if path == ACTIONS:
                attempted.append(data)
                raise desktop.ClientError("合成发送失败")
            return original(path, data)

        approve = self.button("actions", "批准并写入 / 重试")
        refuse = self.button("actions", "拒绝写入")
        with patch("tkinter.messagebox.askyesno", return_value=True) as confirm:
            with patch.object(self.api, "request", side_effect=interrupted):
                approve.invoke()
                self.pump(lambda: not self.app.active)
            self.assertEqual(len(attempted), 1)
            self.assertIn("状态：待核对", self.displayed())
            self.assertNotIn("写入时间：", self.displayed())
            self.assertTrue(approve.instate(["!disabled"]) and refuse.instate(["!disabled"]))
            target = Path(self.old["destination"])
            target.parent.mkdir()
            target.write_bytes(b"synthetic owner file")
            approve.invoke()
            self.pump(lambda: not self.app.active)
            self.assertEqual(confirm.call_count, 2)
            self.assertIn("已批准，等待写入回执", self.displayed())
            self.assertNotIn("写入时间：", self.displayed())
            self.assertTrue(approve.instate(["!disabled"]) and refuse.instate(["disabled"]))
            self.assertEqual(len(self.api.decisions), 1)
            self.assertEqual(target.read_bytes(), b"synthetic owner file")
