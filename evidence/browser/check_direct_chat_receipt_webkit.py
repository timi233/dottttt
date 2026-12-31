"""Real desktop WebKit/X11, local SQLite, exact editor edits during a POST.

Run under the existing private launcher: direct-chat-receipt.
"""
from ctypes import CDLL, c_int, c_char_p, c_uint, c_ulong, c_void_p
import json
from threading import Event
import unittest
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.measure_offline_first_turn_webkit import ctrl_enter, private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit
from evidence.mobile.run_webkit_relay_draft import bind
from server import Handler


def type_keys(symbols):
    # Only the isolated Browser display receives the key events. Unlike
    # value assignment, actual input after the POST preserves keyboard focus.
    private_display()
    x, xt = CDLL("libX11.so.6"), CDLL("libXtst.so.6")
    conn = bind(x, "XOpenDisplay", c_void_p, c_char_p)(None)
    if not conn:
        raise RuntimeError("private X11 keyboard unavailable")
    try:
        code = bind(x, "XKeysymToKeycode", c_uint, c_void_p, c_ulong)
        key = bind(xt, "XTestFakeKeyEvent", c_int, c_void_p, c_uint, c_int, c_ulong)
        for symbol in symbols:
            for down in (1, 0):
                if not key(conn, code(conn, symbol), down, 0):
                    raise RuntimeError("private X11 keyboard fixture failed")
        bind(x, "XSync", c_int, c_void_p, c_int)(conn, 0)
    finally:
        bind(x, "XCloseDisplay", c_int, c_void_p)(conn)


class DirectChatReceipt(DashboardPollWebKit):
    def exercise(self, *, proposal=False, edited=True, other_editor=False, button=False, same_again=False, read_confirm=False):
        thread = self.api.request(BASE + "/threads", {"title": "Synthetic active chat"})["id"]
        sibling = self.api.request(BASE + "/threads", {"title": "Synthetic other chat"})["id"]
        path = BASE + "/threads/" + thread
        b = self.b
        b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant")
        select = f'document.querySelector(\'#threads button[data-thread-id="{thread}"]\')'
        other = f'document.querySelector(\'#threads button[data-thread-id="{sibling}"]\')'
        b.expect(select, "synthetic thread appears")
        b.act(select + ".click()")
        b.expect(f"active==={json.dumps(thread)}&&!document.querySelector('#send').disabled", "active synthetic chat")
        raw = "  记个跟进：合成记录；下一步：整理笔记  " if proposal else "  Synthetic ordinary draft  "
        text, revised = raw.strip(), raw + "\n  "
        if same_again:
            revised = raw
        held, release = Event(), Event()
        proposals, reads = [], []
        original_reply = Handler.reply

        def reply(handler, status, body, html=False):
            if handler.server is self.srv:
                if handler.command == "POST" and handler.path == path + "/proposals":
                    proposals.append((status, body.get("status")))
                    if proposal:
                        # Actual pending record has committed; hold precisely
                        # its successful POST response while editor changes.
                        held.set()
                        if not release.wait(15):
                            raise AssertionError("held proposal not released")
                if handler.command == "GET" and handler.path.startswith(path + "/turns/"):
                    reads.append(handler.path)
            return original_reply(handler, status, body, html)

        with patch.object(Handler, "reply", reply):
            try:
                b.act(f"const p=document.querySelector('#prompt');p.value={json.dumps(raw)};"
                      "p.dispatchEvent(new Event('input',{bubbles:true}));p.focus();"
                      "p.setSelectionRange(p.value.length,p.value.length)")
                b.expect("document.activeElement.id==='prompt'", "initial focus")
                if button:
                    # Explicit send control (rather than implicit Ctrl+Enter).
                    b.act("const submit=document.querySelector('#send');submit.focus();submit.click()")
                else:
                    ctrl_enter(b.view)
                self.held(held if proposal else self.turn_held)
                pending_focus = "true" if button else "document.activeElement.id==='prompt'"
                b.expect(f"{pending_focus}&&"
                         f"document.querySelector('#prompt').value==={json.dumps(raw)}&&"
                         f"document.querySelector('#send').disabled&&{other}.disabled",
                         "exact pending turn and editor remain available while navigation disabled")
                if edited:
                    b.act("const e=document.querySelector('#prompt');e.setSelectionRange(e.value.length,e.value.length)")
                    b.expect("document.querySelector('#prompt').selectionStart===document.querySelector('#prompt').value.length", "caret at end")
                    if same_again:
                        type_keys((0x78,))
                        b.expect("document.getElementById('prompt').value===" + json.dumps(raw + 'x'),
                                 "actual next edit entered before returning to identical text")
                        type_keys((0xff08,))
                    else:
                        type_keys((0xff0d, 0x20, 0x20))
                    b.expect(f"document.activeElement.id==='prompt'&&"
                             f"document.querySelector('#prompt').value==={json.dumps(revised)}",
                             "typed newline and indentation while valid reply held")
                if other_editor:
                    b.act("document.querySelector('#memPanel').open=true;"
                          "document.querySelector('#memText').focus()")
                    b.expect("document.activeElement.id==='memText'", "other editor deliberately focused")
                    type_keys((0x61,))
                    b.expect("document.querySelector('#memText').value==='a'", "other editor accepts typing")
                if read_confirm:
                    b.expect("!$('checkTurnReceiptRow').hidden&&!$('checkTurnReceipt').disabled", "read-only check offered")
                    b.act("$('checkTurnReceipt').click()")
                    b.expect("!checkingTurnReceipt&&!unacknowledgedTurns.has(active)", "read-only receipt confirmed")
                release.set()
                self.release.set()
                b.expect(f"document.querySelector('#messages').textContent.includes({json.dumps(text)})&&"
                         f"document.querySelector('#prompt').value==={json.dumps(revised if edited else '')}&&"
                         "!document.querySelector('#send').disabled",
                         "valid POST should preserve exact later edits or clear unchanged input")
                if same_again:
                    b.expect("$('notice').textContent.includes('同文草稿')&&$('notice').textContent.includes('尚未再次发送')",
                             "distinct saved receipt and still-unsent draft are explained")
                if proposal:
                    b.expect("!document.querySelector('#proposalTray').hidden&&"
                             "!!document.querySelector('#proposalList button')",
                             "exact pending proposal rendered with decision available")
                b.expect("document.activeElement.id===" + json.dumps(
                    "memText" if other_editor else "proposalTitle" if proposal and not edited else "prompt"),
                    "late proposal receipt moved focus away from the active draft")
                if edited:
                    # The next actual keystroke must still reach the editor.
                    type_keys((0x78,))
                    b.expect(f"document.querySelector('#prompt').value==={json.dumps(revised + 'x')}",
                             "next keystroke lost after receipt")
                if other_editor:
                    type_keys((0x62,))
                    b.expect("document.querySelector('#memText').value==='ab'", "next keystroke lost from other editor")
            finally:
                release.set()
                self.release.set()

        self.assertEqual(proposals, [(200, "proposal" if proposal else "abstain")])
        self.assertEqual(self.turns, [] if proposal else [(path + "/turns", 200)])
        self.assertEqual(len(reads), int(read_confirm))
        if reads:
            self.assertTrue(reads[0].startswith(path + "/turns/"))
        self.assertEqual([m["text"] for m in self.api.request(path)["messages"]
                          if m["role"] == "user"], [text])
        self.assertEqual(self.api.request(BASE + "/threads/" + sibling)["messages"], [])
        if proposal:
            self.assertEqual([item["state"] for item in self.api.request(path + "/proposals")["proposals"]],
                             ["pending"])
            self.assertEqual(self.api.request(BASE)["followups"], [])

    def test_direct_turn_same_value_new_draft(self):
        self.exercise(same_again=True)

    def test_check_turn_same_value_new_draft(self):
        self.exercise(same_again=True, read_confirm=True)

    def test_pending_proposal_same_value_new_draft(self):
        self.exercise(same_again=True, proposal=True)

    def test_direct_turn_edited_whitespace(self):
        self.exercise()

    def test_direct_turn_unedited(self):
        self.exercise(edited=False)

    def test_direct_proposal_edited_whitespace_keeps_focus(self):
        self.exercise(proposal=True)

    def test_direct_proposal_does_not_move_other_editor(self):
        self.exercise(proposal=True, edited=False, other_editor=True)

    def test_direct_proposal_send_button_focuses_review(self):
        self.exercise(proposal=True, edited=False, button=True)

    def test_direct_proposal_unedited_focuses_review(self):
        self.exercise(proposal=True, edited=False)


if __name__ == "__main__":
    private_display()
    suite = unittest.TestSuite(DirectChatReceipt(name) for name in (
        "test_direct_turn_same_value_new_draft", "test_check_turn_same_value_new_draft", "test_pending_proposal_same_value_new_draft",
        "test_direct_turn_edited_whitespace", "test_direct_turn_unedited",
        "test_direct_proposal_edited_whitespace_keeps_focus", "test_direct_proposal_unedited_focuses_review",
        "test_direct_proposal_does_not_move_other_editor", "test_direct_proposal_send_button_focuses_review"))
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
