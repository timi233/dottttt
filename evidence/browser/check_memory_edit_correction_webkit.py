"""Use the native WebKit script-dialog signal on an ordinary memory card."""
from contextlib import ExitStack, contextmanager
from ctypes import CDLL, CFUNCTYPE, c_char_p, c_int, c_ulong, c_void_p
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE, AssistantAPI as LocalClient
from assistant_store import memory_match
from evidence.browser import test_ordinary_memory_filter_webkit as fx
from evidence.browser.check_task_link_receipt_webkit import press_return
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import Browser, bind
from test_task_alerts import running_httpd


@contextmanager
def prompt_responses(browser, responses):
    """Respond to actual JS prompts through WebKit, not patched window.prompt."""
    wk = CDLL("libwebkit2gtk-4.1.so.0")
    obj = CDLL("libgobject-2.0.so.0")
    ptr = c_void_p
    seen = []
    answers = iter(responses)
    @CFUNCTYPE(c_int, ptr, ptr, ptr)
    def dialog(view, handle, data):
        kind = bind(wk, "webkit_script_dialog_get_dialog_type", c_int, ptr)(handle)
        if kind != 2:
            message = bind(wk, "webkit_script_dialog_get_message", c_char_p, ptr)(handle)
            seen.append((kind, message.decode(), ""))
            return 1
        message = bind(wk, "webkit_script_dialog_get_message", c_char_p, ptr)(handle)
        body = bind(wk, "webkit_script_dialog_prompt_get_default_text", c_char_p, ptr)(handle)
        seen.append((kind, message.decode(), body.decode()))
        answer = next(answers, None)
        if answer is not None:
            bind(wk, "webkit_script_dialog_prompt_set_text", None, ptr, c_char_p)(handle, answer.encode())
        return 1

    handler = bind(obj, "g_signal_connect_data", c_ulong, ptr, c_char_p, ptr, ptr, ptr, c_int)(
        browser.view, b"script-dialog", dialog, None, None, 0)
    try:
        yield seen
    finally:
        bind(obj, "g_signal_handler_disconnect", None, ptr, c_ulong)(browser.view, handler)


class EditCorrection(unittest.TestCase):
    open = fx.OrdinaryMemoryFilter.open

    def setUp(self):
        private_display()
        root = Path(self.enterContext(TemporaryDirectory()))
        self.db = root / "ordinary.sqlite"
        cert = root / "leaf.pem"
        subprocess.run(["openssl", "req", "-new", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=Disposable WebKit test", "-keyout", str(root / "key"), "-out", str(cert)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        self.b = Browser(self.enterContext(ExitStack()), cert)
        self.first = self.enterContext(ExitStack())
        self.srv = self.first.enter_context(running_httpd(self.db))
        self.api = LocalClient(self.srv.server_port)

    def test_invalid_edit_stays_editable_cancel_zero_and_correct_once(self):
        original = "合成记忆：下周先核对北馆"
        note = self.api.request(fx.ROUTE, {"text": original})
        sibling = self.api.request(fx.ROUTE, {"text": original})
        self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant")
        self.b.expect("state.ready && state.memory.length===2", "ordinary page reads both records")
        self.open()
        target = "document.querySelector('#memory [data-memory-id=\""+note["id"]+"\"] button')"
        oversized = "原输入" + "甲" * 2046
        # Python API limits by Unicode code points; non-BMP text must not
        # be rejected merely because its UTF-16 representation is longer.
        corrected = "合" + "🐸" * 2047
        writes = []
        handle = AssistantAPI.handle
        def observe(service, method, path, payload=None):
            if method == "POST":
                writes.append((path, payload))
            return handle(service, method, path, payload)
        with patch.object(AssistantAPI, "handle", observe):
            self.b.act("$('prompt').value='未发送的聊天草稿';$('memText').value='未新增的草稿'")
            invisible = " \u200b\u200d\ufe0f "
            with prompt_responses(self.b, [invisible, oversized, None]) as dialogs:
                self.b.act(target+".click();window.answered=(window.answered||0)+1")
                self.b.expect("window.answered===1", "dialog sequence returned")
            self.b.spin(.15)
            self.assertEqual(len(writes), 0, "an invalid edit sent a guaranteed-to-fail write")
            self.assertEqual([d[2] for d in dialogs], [original, invisible, oversized])
            self.assertIn("可见", dialogs[1][1])
            self.assertIn("2048", dialogs[-1][1])
            self.assertEqual(self.api.request(BASE)["memory"], [sibling, note])
            with prompt_responses(self.b, ["  ", oversized, corrected]) as dialogs:
                self.b.act(target+".focus()")
                self.b.expect("document.activeElement==="+target, "keyboard target selected")
                press_return(self.b.view)
                self.b.expect("$('notice').textContent.includes('记忆已更新')", "Enter activated corrected edit")
            self.assertEqual([d[2] for d in dialogs], [original, "  ", oversized])
            self.b.expect("$('prompt').value==='未发送的聊天草稿' && $('memText').value==='未新增的草稿'",
                          "unrelated unsaved inputs retained")
            self.assertEqual(writes, [(fx.ROUTE, {"id":note["id"],"text":corrected,
                "if_match":memory_match(note["id"], original), "epoch":self.srv.assistant._memory_create_epoch})])
            # Close the actual first HTTP service and SQLite handle; the new
            # instance must preserve the explicitly corrected target and unchanged sibling.
            self.first.close()
            reopened = self.enterContext(running_httpd(self.db))
            self.b.navigate(f"http://127.0.0.1:{reopened.server_port}/assistant")
            self.b.expect("state.ready && state.memory.length===2", "read after actual service restart")
            self.open()
            self.b.expect(target+".closest('li').querySelector('p').textContent==="+json.dumps(corrected),
                          "saved only the corrected selected row")
            self.assertEqual(LocalClient(reopened.server_port).request(BASE)["memory"], [sibling, {**note,"text":corrected}])
            self.assertEqual(len(writes), 1)


if __name__ == "__main__":
    unittest.main()
