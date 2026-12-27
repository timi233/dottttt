"""Ordinary first auto-create receipt must not route an unbound draft to another thread.

Native Tk via the existing private loopback launcher; faults occur only after a
real HTTP create has committed. No providers or source data.
"""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, main, skipUnless
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, brief, thread_path
from desktop import ClientError
from evidence.desktop import test_ordinary_memory_native as native

RAW = "  合成首条未绑定草稿\n保留原稿空格。  "
TEXT = RAW.strip()
TITLE = brief(TEXT, 32)
RECOVERED_TITLE = "明确新建的恢复会话"


def exercise(folder, mode):
    case = native.OrdinaryMemoryNative()
    real = AssistantAPI.request
    real_turn = AssistantAPI.chat_post
    posts, created, recovered = [], [], []
    known = None
    phase = 0
    broken_overview = False
    requested_focus = set()
    key_events = []

    def keyboard(app, step):
        # X11 focus_force is not proof that a subsequent generated key has
        # reached a mapped widget (notably while the window is first mapped).
        # Wait in the existing polling deadline, then dispatch exactly once.
        if step not in requested_focus:
            if not app.compose.winfo_viewable():
                return False
            app.compose.focus_force()
            requested_focus.add(step)
            return False
        if not app.compose.winfo_viewable() or app.root.focus_get() is not app.compose:
            return False
        n = len(key_events)
        app.compose.event_generate("<Control-Return>")
        case.assertEqual(key_events[n:], [True], "one key must reach the visible focused editor")
        return True

    def request(api, path, data=None, **kwargs):
        if path == BASE and data is None and broken_overview:
            raise ClientError("合成会话列表断开。")
        if data is not None:
            posts.append((path, data.copy()))
        reply = real(api, path, data, **kwargs)
        if path == BASE + "/threads" and data == {"title": TITLE}:
            created.append(reply)
            if mode == "known-id":
                # Both IDs are real and their titles are identical. The wrong
                # receipt cannot be dismissed simply because the title differs.
                return known
            if mode == "wrong-title":
                return {**reply, "title": "不相关合成会话"}
            if mode == "wrong-time":
                return {**reply, "created_at": "malformed"}
            if mode in ("lost", "lost-recover"):
                raise ClientError("合成：新建会话回执丢失。")
        if path == BASE + "/threads" and data == {"title": RECOVERED_TITLE}:
            recovered.append(reply)
        return reply

    def turn(api, path, data):
        posts.append((path, data.copy()))
        return real_turn(api, path, data)

    def driver(app):
        nonlocal known, phase, broken_overview
        if not app.snapshot or app.active:
            return False
        case.assertFalse(app.snapshot["model_enabled"])
        if phase == 0:
            case.assertIsNone(app.chat_id)
            case.assertEqual(app.thread_rows, [])
            # A preceding binding observes the real Tk event before the
            # production keyboard handler returns "break". Never resend it.
            tag = "FirstAutoCreateFixtureKey"
            app.root.bind_class(tag, "<Control-Return>",
                                 lambda event: key_events.append(event.widget.focus_get() is event.widget))
            app.compose.bindtags((tag, *app.compose.bindtags()))
            app.compose.insert("1.0", RAW)
            if mode == "unknown-list":
                broken_overview = True
                app.refresh(explicit=True)
            else:
                # A second client creates an actual same-title conversation
                # while the editor remains deliberately unbound.
                known = real(app.api, BASE + "/threads", {"title": TITLE})
                app.refresh()
            phase = 1
            return False
        if phase == 1:
            case.assertIsNone(app.chat_id)
            case.assertEqual(app.compose.get("1.0", "end-1c"), RAW)
            if mode == "unknown-list":
                case.assertFalse(app._intro_snapshot_ok)
                if not keyboard(app, "initial"):
                    return False
                phase = 2
                return False
            case.assertEqual([r["id"] for r in app.thread_rows], [known["id"]])
            if not keyboard(app, "initial"):
                return False
            phase = 2
            return False
        if phase == 2 and mode == "unknown-list":
            case.assertEqual(posts, [])
            case.assertEqual(created, [])
            case.assertIsNone(app.chat_id)
            case.assertEqual(app.compose.get("1.0", "end-1c"), RAW)
            case.assertIn("尚未核对会话列表", app.status.get())
            broken_overview = False
            app.refresh(explicit=True)
            phase = 3
            return False
        if phase == 3 and mode == "unknown-list":
            case.assertTrue(app._intro_snapshot_ok)
            app.send_button.invoke()
            phase = 4
            return False

        if phase >= 4 and mode == "lost-recover":
            case.assertEqual(len(recovered), 1)
            key = recovered[0]["id"]
            case.assertEqual(app.chat_id, key)
            case.assertNotEqual(key, created[0]["id"])
            case.assertNotEqual(key, known["id"])
            if phase == 4:
                # Deliberate native new-chat choice carries the original
                # unsent draft only after its verified creation receipt.
                case.assertEqual(app.compose.get("1.0", "end-1c"), RAW)
                case.assertEqual(posts, [(BASE + "/threads", {"title": TITLE}),
                                         (BASE + "/threads", {"title": RECOVERED_TITLE})])
                case.assertEqual(real(app.api, thread_path(key))["messages"], [])
                app.send_button.invoke()
                phase = 5
                return False
            case.assertEqual(app.compose.get("1.0", "end-1c"), "")
            rows = real(app.api, thread_path(key))["messages"]
            case.assertEqual([r["text"] for r in rows if r["role"] == "user"], [TEXT])
            case.assertEqual(len([p for p, _ in posts if p.endswith("/turns")]), 1)
            for other in (known["id"], created[0]["id"]):
                case.assertEqual(real(app.api, thread_path(other))["messages"], [])
            return True

        # Every valid create receipt yields a real saved offline turn. Every
        # wrong or missing receipt must leave both physical chats empty.
        case.assertEqual(len(created), 1)
        created_id = created[0]["id"]
        expected_ids = {created_id} | ({known["id"]} if known else set())
        case.assertEqual({r["id"] for r in real(app.api, BASE)["threads"]}, expected_ids)
        if mode in ("normal", "unknown-list"):
            case.assertEqual(app.chat_id, created_id)
            case.assertEqual(app.compose.get("1.0", "end-1c"), "")
            case.assertIn(TEXT, app.history.get("1.0", "end-1c"))
            messages = real(app.api, thread_path(created_id))["messages"]
            case.assertEqual([row["text"] for row in messages if row["role"] == "user"], [TEXT])
            case.assertEqual(len([p for p, _ in posts if p.endswith("/turns")]), 1)
        else:
            for key in expected_ids:
                case.assertEqual(real(app.api, thread_path(key))["messages"], [],
                                 "unverified create sent text to a physical chat")
            case.assertEqual(posts, [(BASE + "/threads", {"title": TITLE})],
                             "unverified creation was followed by a conversation write")
            case.assertIsNone(app.chat_id)
            case.assertEqual(app.compose.get("1.0", "end-1c"), RAW)
            case.assertIn("消息没有发送", app.status.get())
            # The next keyboard command isn't a safe way to guess or recreate
            # the destination. The owner retains the original visible text.
            if phase == 2:
                if not keyboard(app, "guard"):
                    return False
                phase = 3
                return False
            if mode == "lost-recover":
                with patch("tkinter.simpledialog.askstring", return_value=RECOVERED_TITLE):
                    app.new_button.invoke()
                phase = 4
                return False
        if known:
            case.assertEqual(real(app.api, thread_path(known["id"]))["messages"], [])
        return True

    with patch.object(AssistantAPI, "request", request), patch.object(AssistantAPI, "chat_post", turn):
        case.run_app(folder / "fixture.sqlite", driver,
                     discard_verified_text=mode not in ("normal", "unknown-list", "lost-recover"))


@skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
            "private Linux loopback and native X11 fixture required")
class NativeFirstAutoCreateReceipt(TestCase):
    def run_scenario(self, mode):
        with TemporaryDirectory() as folder:
            child = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()),
                                    "--fixture", folder, mode], capture_output=True, text=True, timeout=40)
            self.assertEqual(child.returncode, 0, child.stdout + child.stderr[-4000:])

    def test_same_title_known_id_does_not_receive_initial_draft(self):
        self.run_scenario("known-id")

    def test_wrong_title_does_not_confirm_destination(self):
        self.run_scenario("wrong-title")

    def test_wrong_time_does_not_confirm_destination(self):
        self.run_scenario("wrong-time")

    def test_lost_create_receipt_never_auto_recreates_or_sends(self):
        self.run_scenario("lost")

    def test_lost_receipt_allows_explicit_verified_new_chat_without_implicit_send(self):
        self.run_scenario("lost-recover")

    def test_first_send_waits_for_verified_list_then_uses_exact_real_create(self):
        self.run_scenario("unknown-list")

    def test_real_create_receipt_sends_to_exact_new_id_only(self):
        self.run_scenario("normal")


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--fixture":
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        exercise(Path(sys.argv[2]), sys.argv[3])
    else:
        main(verbosity=2)
