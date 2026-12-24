"""Actual native pending/terminal long proposal at supported desktop sizes.

Run only in the existing private X11 + loopback fixture:
    bash evidence/mobile/run_webkit_relay_draft.sh native-long-proposal
No user desktop, synthetic proposed follow-up only, no model or file actions.
"""
from ctypes import CDLL, c_char_p, c_int, c_uint, c_ulong, c_void_p
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import tkinter as tk
import unittest

from assistant_desktop import AssistantAPI, AssistantWindow, BASE, thread_path
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind
from test_task_alerts import running_httpd


MARKER = "请确认末尾合成测试标记"
STEP = "逐份核对合成附件和原始记录。" * 90 + MARKER


def pump(root, seconds=.10):
    deadline = monotonic() + seconds
    while monotonic() < deadline:
        root.update()
        sleep(.008)


def wait(root, predicate):
    deadline = monotonic() + 8
    while monotonic() < deadline:
        root.update()
        if predicate():
            return
        sleep(.01)
    raise AssertionError("actual native fixture did not reach expected state")


def press(root, *symbols):
    # Genuine XTest events on this fixture's private X display only.
    x, xt = CDLL("libX11.so.6"), CDLL("libXtst.so.6")
    conn = bind(x, "XOpenDisplay", c_void_p, c_char_p)(None)
    if not conn:
        raise AssertionError("private keyboard display unavailable")
    try:
        keycode = bind(x, "XKeysymToKeycode", c_uint, c_void_p, c_ulong)
        event = bind(xt, "XTestFakeKeyEvent", c_int, c_void_p, c_uint, c_int, c_ulong)
        for symbol, down in [(item, 1) for item in symbols] + [(item, 0) for item in reversed(symbols)]:
            if not event(conn, keycode(conn, symbol), down, 0):
                raise AssertionError("private key event failed")
        bind(x, "XSync", c_int, c_void_p, c_int)(conn, 0)
    finally:
        bind(x, "XCloseDisplay", c_int, c_void_p)(conn)
    pump(root, .035)


def fully_visible(widget):
    if (not widget.winfo_viewable() or widget.winfo_width() < widget.winfo_reqwidth()
            or widget.winfo_height() < widget.winfo_reqheight()):
        return False
    left, top = widget.winfo_rootx(), widget.winfo_rooty()
    right, bottom = left + widget.winfo_width(), top + widget.winfo_height()
    parent = widget.master
    while parent is not None:
        px, py = parent.winfo_rootx(), parent.winfo_rooty()
        if not (px <= left < right <= px + parent.winfo_width()
                and py <= top < bottom <= py + parent.winfo_height()):
            return False
        parent = parent.master
    return True


class NativeLongProposalLayout(unittest.TestCase):
    def test_long_pending_and_terminal_proposals_remain_readable_and_reachable(self):
        private_display()
        with TemporaryDirectory() as tmp, running_httpd(Path(tmp) / "fixture.sqlite") as service:
            api = AssistantAPI(service.server_port)
            thread = api.request(BASE + "/threads", {"title": "长跟进审核测试"})["id"]
            path = thread_path(thread) + "/proposals"
            original = api.request(path, {"text": "帮我记个跟进：核对合成事项；下一步" + STEP,
                                          "timezone": "UTC"})["proposal"]
            self.assertEqual(original["state"], "pending")
            self.assertEqual(original["payload"]["next_step"], STEP)
            root = tk.Tk()
            try:
                app = AssistantWindow(root, api)
                wait(root, lambda: app.snapshot and app.chat_id == thread and app.chat_proposals and not app.active)
                body = app.proposal_body

                def text_at_end():
                    self.assertEqual(body.get("1.0", "end-1c"), app.proposal_text.get())
                    self.assertIn(STEP, body.get("1.0", "end-1c"))
                    self.assertEqual(body.cget("state"), "disabled")
                    body.yview_moveto(0)
                    root.focus_force()
                    body.focus_set()
                    pump(root)
                    self.assertIs(root.focus_get(), body)
                    self.assertLess(body.yview()[1], 1)
                    # PageDown on actual Tk must make even the exact final
                    # marker reachable without writing anything to the text.
                    for _ in range(50):
                        if body.yview()[1] >= .999:
                            break
                        press(root, 0xff56)  # Next / PageDown
                    self.assertGreaterEqual(body.yview()[1], .999)
                    self.assertIsNotNone(body.bbox(body.search(MARKER, "1.0")))
                    before = body.get("1.0", "end-1c")
                    press(root, ord("x"))
                    self.assertEqual(body.get("1.0", "end-1c"), before)
                    # Re-rendering the exact same pending/terminal row must
                    # not reset the person's reading position.
                    position = body.yview()
                    app.render_chat_proposal()
                    pump(root)
                    self.assertEqual(body.yview(), position)

                for width, height in ((1280, 800), (768, 600), (700, 500)):
                    with self.subTest(size=(width, height), state="pending"):
                        root.geometry(f"{width}x{height}+0+0")
                        pump(root, .3)
                        self.assertEqual((root.winfo_width(), root.winfo_height()), (width, height))
                        self.assertTrue(fully_visible(app.proposal_approve))
                        self.assertTrue(fully_visible(app.proposal_reject))
                        self.assertTrue(fully_visible(app.send_button))
                        self.assertFalse(app.proposal_approve.instate(["disabled"]))
                        self.assertFalse(app.proposal_reject.instate(["disabled"]))
                        text_at_end()
                        app.compose.focus_set()
                        pump(root)
                        reached = set()
                        for _ in range(50):
                            press(root, 0xff09)  # actual Tab
                            reached.add(root.focus_get())
                            if {body, app.proposal_approve, app.proposal_reject} <= reached:
                                break
                        self.assertTrue({body, app.proposal_approve, app.proposal_reject} <= reached)
                        self.assertEqual(api.request(path + "/" + original["id"])["proposal"], original)

                # Only a deliberate keypress on Reject, not focusing, Tab,
                # scrolling or resizing the panel, can decide this proposal.
                app.proposal_reject.focus_set()
                pump(root)
                self.assertIs(root.focus_get(), app.proposal_reject)
                press(root, 0x20)
                wait(root, lambda: not app.active and app.chat_proposals
                     and app.chat_proposals[0]["state"] == "rejected")
                terminal = api.request(path + "/" + original["id"])["proposal"]
                self.assertEqual(terminal["state"], "rejected")
                self.assertEqual(terminal["id"], original["id"])
                self.assertEqual(terminal["payload"], original["payload"])
                self.assertEqual(api.request(BASE)["followups"], [])
                for width, height in ((1280, 800), (768, 600), (700, 500)):
                    with self.subTest(size=(width, height), state="rejected"):
                        root.geometry(f"{width}x{height}+0+0")
                        pump(root, .2)
                        self.assertTrue(fully_visible(app.proposal_approve))
                        self.assertTrue(fully_visible(app.proposal_reject))
                        self.assertTrue(app.proposal_approve.instate(["disabled"]))
                        self.assertTrue(app.proposal_reject.instate(["disabled"]))
                        self.assertIn("已拒绝，没有创建事项。", app.proposal_text.get())
                        text_at_end()
                self.assertEqual(api.request(path + "/" + original["id"])["proposal"], terminal)
                self.assertEqual(api.request(BASE)["followups"], [])
            finally:
                root.destroy()


if __name__ == "__main__":
    private_display()
    suite = unittest.TestSuite([NativeLongProposalLayout("test_long_pending_and_terminal_proposals_remain_readable_and_reachable")])
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
