"""First-page offline delivery through the native launcher, real loopback HTTP and SQLite."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase, main, skipUnless
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, brief, thread_path
from assistant_store import OFFLINE
from desktop import ClientError
from evidence.desktop import test_ordinary_memory_native as native

ROUTE = BASE + "/first-offline-turn"
RAW = "  合成桌面首条消息。\n原样保留未确认的输入。  "
TEXT = RAW.strip()
TITLE = brief(TEXT, 32)


def exercise(folder, mode):
    case = native.OrdinaryMemoryNative()
    real = AssistantAPI.request
    trace, exact_reads, confirmed = [], [], []
    unhold, held = Event(), Event()
    phase = 0
    permit_read = False
    neighbor = None
    source = RAW if mode != "review" else "  提醒我明天上午九点买牛奶  "

    def request(api, path, data=None, **kwargs):
        if data is not None:
            trace.append(path)
        result = real(api, path, data, **kwargs)
        if path.startswith(ROUTE + "/"):
            exact_reads.append(path)
            if not permit_read:
                return {**result, "thread":{**result["thread"],"id":neighbor}}
        if path == ROUTE and data is not None:
            confirmed.append(result)
            if mode in ("after-edit", "same-replacement", "navigate"):
                held.set()
                if not unhold.wait(4):
                    raise AssertionError("fixture release not received")
            if mode == "loss":
                raise ClientError("合成：故障发生在真实提交之后")
            if mode == "false-decline":
                return {"status":"not_eligible","no_write":True,"operation_id":data["operation_id"],
                        "thread_id":neighbor,"epoch":data["epoch"]}
            if mode == "mismatch":
                return {**result, "messages":list(reversed(result["messages"]))}
        return result

    def driver(app):
        nonlocal phase, permit_read, neighbor
        if not app.snapshot:
            return False
        if mode in ("after-edit", "same-replacement", "navigate") and phase == 2 and held.is_set() and not unhold.is_set():
            if mode == "after-edit":
                app.compose.insert("end-1c", "\n ")
                unhold.set()
            elif mode == "same-replacement":
                # The response is already committed but has not reached Tk.
                # Replace the whole input with the same clipboard body.
                e = app.compose
                e.focus_force()
                app.root.update()
                e.clipboard_clear()
                e.clipboard_append(RAW)
                e.event_generate("<Control-a>")
                e.event_generate("<Control-v>")
                case.assertEqual(e.get("1.0", "end-1c"), RAW)
                unhold.set()
            elif app.chat_id is None:
                app.threads.selection_set(0)
                app.threads.event_generate("<<ListboxSelect>>")
            elif app.chat_id == neighbor:
                app.compose.insert("end-1c", "另一个会话的未发送草稿")
                unhold.set()
            return False
        if app.active:
            return False
        if phase == 0:
            case.assertIsNone(app.chat_id)
            app.compose.insert("1.0", source)
            neighbor = real(app.api, BASE + "/threads", {"title": TITLE})["id"]
            app.refresh(explicit=True)
            phase = 1
            return False
        if phase == 1:
            case.assertIsNone(app.chat_id)
            case.assertEqual([i["id"] for i in app.thread_rows],[neighbor])
            # Completed HTTP/UI callbacks can precede Tk's pending geometry
            # idles. Measure the settled control, not the timer ordering.
            app.root.update_idletasks()
            case.assertTrue(app.first_offline_button.winfo_ismapped())
            if mode == "keyboard":
                app.compose.focus_force()
                app.root.update()
                def key(sequence):
                    app.root.focus_get().event_generate(sequence)
                    app.root.update()
                key("<Tab>")
                case.assertIs(app.root.focus_get().master, app.tz_row)
                key("<Tab>")
                case.assertIs(app.root.focus_get(), app.send_button)
                key("<Tab>")
                case.assertIs(app.root.focus_get(), app.chat_only_button)
                key("<Tab>")
                case.assertIs(app.root.focus_get(), app.first_offline_button)
                key("<Shift-Tab>")
                case.assertIs(app.root.focus_get(), app.chat_only_button)
                key("<Tab>")
                case.assertIs(app.root.focus_get(), app.first_offline_button)
                key("<KeyPress-space>")
                key("<KeyRelease-space>")
            else:
                app.first_offline_button.invoke()
            phase = 2
            return False

        case.assertEqual(len(confirmed), 1, "single atomic first send did not reach service")
        if mode == "review":
            case.assertEqual(confirmed[0]["status"], "not_eligible")
            case.assertIs(confirmed[0]["no_write"], True)
            case.assertEqual(trace, [ROUTE])
            case.assertEqual(exact_reads, [])
            case.assertEqual([i["id"] for i in real(app.api,BASE)["threads"]], [neighbor])
            case.assertEqual(app.compose.get("1.0","end-1c"),source)
            case.assertIsNone(app.chat_id)
            case.assertTrue(app.send_button.instate(["!disabled"]))
            case.assertIn("未创建会话",app.status.get())
            return True
        key, op, epoch = confirmed[0]["thread"]["id"], confirmed[0]["operation_id"], confirmed[0]["epoch"]
        compact = op.replace("-", "")
        case.assertEqual(key, compact[:12] + "8" + compact[13:])
        case.assertNotEqual(key, neighbor)
        case.assertEqual(trace, [ROUTE])
        case.assertEqual(real(app.api,thread_path(neighbor))["messages"],[])
        messages = real(app.api,thread_path(key))["messages"]
        case.assertEqual([(r["role"], r["text"]) for r in messages],[("user",TEXT),("assistant",OFFLINE)])
        case.assertEqual({i["id"] for i in real(app.api,BASE)["threads"]},{key,neighbor})
        if mode == "navigate":
            case.assertEqual(app.chat_id, neighbor)
            case.assertEqual(app.compose.get("1.0","end-1c"), "另一个会话的未发送草稿")
            case.assertNotIn(TEXT, app.history.get("1.0","end-1c"))
            return True
        if mode in ("loss","mismatch","false-decline") and phase in (2,3):
            case.assertIsNone(app.chat_id)
            case.assertEqual(app.compose.get("1.0","end-1c"), RAW)
            case.assertIn("核对",app.status.get())
            case.assertEqual(set(exact_reads), {ROUTE + "/" + epoch + "/" + op})
            if phase == 2:
                # Busy/shows-pending controls must not silently dispatch a new op,
                # create, preview, duplicate turn, or bind by the same title.
                app.send_key()
                case.assertTrue(app.new_button.instate(["disabled"]))
                case.assertTrue(app.send_button.instate(["disabled"]))
                case.assertTrue(app.attach_button.instate(["disabled"]))
                phase = 3
            else:
                permit_read = True
                case.assertTrue(app.turn_receipt_button.winfo_ismapped())
                app.turn_receipt_button.invoke()
                phase = 4
            return False
        case.assertEqual(app.chat_id, key)
        case.assertIn(TEXT,app.history.get("1.0","end-1c"))
        expected = RAW if mode == "same-replacement" else RAW + "\n " if mode == "after-edit" else ""
        case.assertEqual(app.compose.get("1.0","end-1c"), expected)
        if mode == "success":
            app.compose.focus_force()
            app.root.update()
            app.compose.event_generate("<<Undo>>")
            app.root.update()
            case.assertEqual(app.compose.get("1.0","end-1c"), "", "old sent text returned into the next draft")
            app.compose.insert("1.0", "新的未发内容")
            app.compose.event_generate("<<Undo>>")
            app.root.update()
            case.assertEqual(app.compose.get("1.0", "end-1c"), "")
            app.compose.event_generate("<<Redo>>")
            app.root.update()
            case.assertEqual(app.compose.get("1.0", "end-1c"), "新的未发内容")
            case.assertEqual(trace, [ROUTE])
            app.compose.delete("1.0", "end")
        return True

    try:
        with patch.object(AssistantAPI,"request",request):
            case.run_app(folder / "first.sqlite", driver, discard_verified_text=mode in ("after-edit","same-replacement","review","navigate"))
    finally:
        unhold.set()


def exercise_epoch_change(folder, mode):
    """Replace the actual service on the same loopback port and keep the Tk window."""
    from contextlib import ExitStack
    from time import monotonic, sleep
    import tkinter as tk
    from assistant_desktop import AssistantWindow
    from server import serve
    from test_task_alerts import running_httpd
    from test_native_attachment_history import _retire_fixture_view

    case = TestCase()
    real = AssistantAPI.request
    trace, reads, saved = [], [], []
    old_overview = None
    stale = False

    def request(api, path, data=None, **kwargs):
        if data is not None:
            trace.append(path)
        if path.startswith(ROUTE + "/"):
            reads.append(path)
            # The original service does commit and return the exact response;
            # discard that response just as we discard the POST receipt.
            real(api, path, data, **kwargs)
            raise ClientError("合成：核对回执丢失。")
        if path == BASE and data is None and stale:
            return old_overview
        reply = real(api, path, data, **kwargs)
        if path == ROUTE and data is not None:
            saved.append(reply)
            raise ClientError("合成：保存后回执丢失。")
        return reply

    with ExitStack() as services:
        db = folder / "epoch.sqlite"
        first = services.enter_context(running_httpd(db))
        port = first.server_port
        root = tk.Tk()
        app = None

        def wait(condition):
            deadline = monotonic() + 5
            while monotonic() < deadline:
                root.update()
                if condition():
                    return
                sleep(.025)
            case.fail("native epoch fixture did not settle")

        def decide(button):
            observed = []
            def click():
                name = ".__tk__messagebox"
                if not int(root.tk.call("winfo", "exists", name)):
                    root.after(10, click)
                    return
                observed.append(root.tk.call("wm", "title", name))
                root.tk.call(name + "." + button, "invoke")
            alarm = root.after(2500, lambda: root.tk.call("destroy", ".__tk__messagebox"))
            try:
                root.after(10, click)
                app.first_offline_abandon_button.invoke()
            finally:
                root.after_cancel(alarm)
            case.assertEqual(observed, ["放下离线首发核对"])

        try:
            with patch.object(AssistantAPI, "request", request):
                app = AssistantWindow(root, AssistantAPI(port))
                wait(lambda: app.snapshot and not app.active)
                app.compose.insert("1.0", RAW)
                neighbor = real(app.api, BASE + "/threads", {"title": "Existing ordinary chat"})["id"]
                old_overview = real(app.api, BASE)
                app.refresh(explicit=True)
                wait(lambda: not app.active)
                case.assertTrue(app.first_offline_button.winfo_ismapped())
                app.first_offline_button.invoke()
                wait(lambda: saved and reads and not app.active)
                original = saved[0]
                key, old_epoch = original["thread"]["id"], original["epoch"]
                case.assertEqual(app.compose.get("1.0", "end-1c"), RAW)
                case.assertFalse(app.first_offline_abandon_button.winfo_ismapped())
                before_reads = list(reads)

                # Close the service and storage on their own threads, then
                # start the genuine replacement on the same address and DB.
                services.close()
                first = None
                with patch("test_task_alerts.serve",
                           lambda path, _port, **kwargs: serve(path, port, **kwargs)):
                    second = services.enter_context(running_httpd(db))
                case.assertEqual(second.server_port, port)
                now = real(app.api, BASE)
                case.assertNotEqual(now["memory_create_epoch"], old_epoch)
                case.assertEqual(real(app.api, thread_path(key))["messages"], original["messages"])
                app.refresh(explicit=True)
                wait(lambda: not app.active)
                case.assertTrue(app._first_offline_epoch_retired)
                case.assertTrue(app.first_offline_expired_label.winfo_ismapped())
                case.assertTrue(app.first_offline_abandon_button.winfo_ismapped())
                case.assertFalse(app.turn_receipt_button.winfo_ismapped())
                case.assertFalse(app.first_offline_button.winfo_ismapped())

                # Even if a stale asynchronous overview looks like the
                # original epoch, it cannot revive the retired address.
                stale = True
                app.refresh(explicit=True)
                wait(lambda: not app.active)
                case.assertEqual(app.snapshot["memory_create_epoch"], old_epoch)
                case.assertTrue(app._first_offline_epoch_retired)
                app.check_turn_receipt()
                app.send_key()
                case.assertEqual(reads, before_reads)
                case.assertEqual(trace, [ROUTE])
                stale = False
                app.refresh(explicit=True)
                wait(lambda: not app.active)

                # Actual native modal: cancel must keep the hold; explicit
                # confirmation cannot send, delete or clear the editor.
                decide("no")
                case.assertIsNotNone(app._first_offline_pending)
                case.assertEqual(app.compose.get("1.0", "end-1c"), RAW)
                if mode == "epoch-edited":
                    app.compose.insert("end-1c", "\n ")
                retained = app.compose.get("1.0", "end-1c")
                decide("yes")
                case.assertIsNone(app._first_offline_pending)
                case.assertFalse(app.first_offline_abandon_button.winfo_ismapped())
                case.assertTrue(app._auto_create_unconfirmed)
                case.assertEqual(app.compose.get("1.0", "end-1c"), retained)
                app.send_key()
                case.assertIn("可能已保存", app.status.get())
                case.assertEqual(reads, before_reads)
                case.assertEqual(trace, [ROUTE])
                case.assertEqual(real(app.api, thread_path(key))["messages"], original["messages"])
                case.assertEqual(real(app.api, thread_path(neighbor))["messages"], [])
                # Explicitly select another conversation: it is still usable,
                # and no part of the old unbound draft moves into it.
                app.threads.selection_set(next(i for i, row in enumerate(app.thread_rows)
                                               if row["id"] == neighbor))
                app.threads.event_generate("<<ListboxSelect>>")
                wait(lambda: app.chat_id == neighbor and not app.active)
                case.assertEqual(app.compose.get("1.0", "end-1c"), "")
                case.assertEqual(app.typed[None], retained)
                case.assertTrue(app.send_button.instate(["!disabled"]))
                app.compose.insert("1.0", "Synthetic later conversation")
                app.send_button.invoke()
                wait(lambda: not app.active and app.compose.get("1.0", "end-1c") == "")
                case.assertEqual([r["text"] for r in real(app.api, thread_path(neighbor))["messages"]],
                                 ["Synthetic later conversation", OFFLINE])
                case.assertEqual(real(app.api, thread_path(key))["messages"], original["messages"])
        finally:
            _retire_fixture_view(root, app)


@skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
            "private loopback plus native X11 fixture required")
class NativeAtomicFirstOffline(TestCase):
    def scenario(self, mode):
        with TemporaryDirectory() as directory:
            out = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), "--fixture", directory, mode],
                                 capture_output=True, text=True, timeout=35)
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr[-3500:])

    def test_new_same_title_distinct_thread_one_post(self):
        self.scenario("success")

    def test_postcommit_loss_and_wrong_exact_read_preserve_then_verify(self):
        self.scenario("loss")

    def test_malformed_committed_pair_does_not_fall_back(self):
        self.scenario("mismatch")

    def test_false_no_write_wrong_address_never_opens_legacy_flow(self):
        self.scenario("false-decline")

    def test_explicit_offline_reminder_never_creates_chat_or_plan(self):
        self.scenario("review")

    def test_late_first_receipt_keeps_new_visit_and_its_draft(self):
        self.scenario("navigate")

    def test_epoch_change_explicit_abandon_retains_original(self):
        self.scenario("epoch-original")

    def test_epoch_change_explicit_abandon_retains_edit(self):
        self.scenario("epoch-edited")

    def test_keyboard_reaches_offline_button_after_original_controls(self):
        self.scenario("keyboard")

    def test_new_identical_clipboard_draft_survives_delayed_receipt(self):
        self.scenario("same-replacement")

    def test_edited_raw_draft_survives_success(self):
        self.scenario("after-edit")


if __name__ == "__main__":
    if len(sys.argv)==4 and sys.argv[1]=="--fixture":
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        if sys.argv[3].startswith("epoch-"):
            exercise_epoch_change(Path(sys.argv[2]), sys.argv[3])
        else:
            exercise(Path(sys.argv[2]), sys.argv[3])
    else:
        main()
