"""Actual keyboard route through stock Workbench; only synthetic documents.

Run: bash evidence/mobile/run_webkit_relay_draft.sh result-keyboard
Private Linux WebKitGTK and X11, not acceptance on actual target devices.
"""
from contextlib import ExitStack
from ctypes import CDLL, c_char_p, c_int, c_uint, c_ulong, c_void_p
from pathlib import Path
import json
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from desktop import LocalAPI
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import Browser, bind
from test_server import live
from test_word_check_reuse import wait_complete


def keypress(browser, symbol, *, modifier=None):
    gtk, gdk = CDLL("libgtk-3.so.0"), CDLL("libgdk-3.so.0")
    x, xt = CDLL("libX11.so.6"), CDLL("libXtst.so.6")
    conn = bind(x, "XOpenDisplay", c_void_p, c_char_p)(None)
    if not conn:
        raise RuntimeError("private keyboard display unavailable")
    try:
        window = bind(gtk, "gtk_widget_get_toplevel", c_void_p, c_void_p)(browser.view)
        surface = bind(gtk, "gtk_widget_get_window", c_void_p, c_void_p)(window)
        xid = bind(gdk, "gdk_x11_window_get_xid", c_ulong, c_void_p)(surface)
        bind(x, "XSetInputFocus", c_int, c_void_p, c_ulong, c_int, c_ulong)(conn, xid, 2, 0)
        # Preserve current DOM focus while the X11 window has keyboard focus.
        keycode = bind(x, "XKeysymToKeycode", c_uint, c_void_p, c_ulong)
        key = bind(xt, "XTestFakeKeyEvent", c_int, c_void_p, c_uint, c_int, c_ulong)
        if modifier is not None:
            assert key(conn, keycode(conn, modifier), 1, 0)
        assert key(conn, keycode(conn, symbol), 1, 0)
        assert key(conn, keycode(conn, symbol), 0, 0)
        if modifier is not None:
            assert key(conn, keycode(conn, modifier), 0, 0)
        bind(x, "XSync", c_int, c_void_p, c_int)(conn, 0)
    finally:
        bind(x, "XCloseDisplay", c_int, c_void_p)(conn)
    browser.spin(.15)


class WorkbenchResultKeyboard(TestCase):
    def test_overflow_result_keyboard_access(self):
        with ExitStack() as stack:
            folder = Path(stack.enter_context(TemporaryDirectory()))
            cert = folder / "leaf.pem"
            subprocess.run(["openssl", "req", "-new", "-x509", "-newkey", "rsa:2048", "-nodes",
                            "-days", "1", "-subj", "/CN=Disposable local fixture", "-keyout", str(folder / "leaf.key"),
                            "-out", str(cert)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=15)
            model = stack.enter_context(patch("server.ask_model", side_effect=AssertionError("no inference")))
            port = stack.enter_context(live(folder / "task.sqlite"))
            api = LocalAPI(port)
            key = api.create("每份附件的「项目名称」是什么？", 3)["batch_id"]
            for n in range(3):
                path = folder / f"test-{n}.txt"
                path.write_text(f"项目名称：合成说明{n} " + (f"备注{n} " * 100), encoding="utf-8")
                api.upload(key, path)
            row = wait_complete(api, key)
            self.assertEqual((row["state"], row["result"]["mode"]), ("complete", "literal-fields"))
            b = Browser(stack, cert)
            b.navigate(f"http://127.0.0.1:{port}/#task={key}")
            b.expect("document.querySelector('#result').textContent===" + json.dumps(row["result"]["text"]) +
                     "&&document.querySelector('#result').scrollHeight>document.querySelector('#result').clientHeight",
                     "stock complete long result overflowing")
            b.act("document.querySelector('#downloadResult').focus();document.querySelector('#result').scrollTop=0")
            b.spin(.1)
            b.expect("document.activeElement.id==='downloadResult'", "start keyboard on Markdown link")
            keypress(b, 0xff09)
            # The next keyboard stop must expose the clipped result, not skip
            # to the closed source manifest; then PageDown scrolls the result.
            b.expect("document.activeElement.id==='result'", "clipped result not keyboard-reachable")
            keypress(b, 0xff56)
            b.expect("document.querySelector('#result').scrollTop>0", "PageDown did not scroll the focused result")
            # Passive unchanged task polls must not destroy the read position.
            b.spin(2.6)
            b.expect("document.activeElement.id==='result'&&document.querySelector('#result').scrollTop>0"
                     "&&document.querySelector('#result').textContent===" + json.dumps(row["result"]["text"]),
                     "unchanged poll lost result focus or scrolled position")
            keypress(b, 0xff09)
            b.expect("document.activeElement.id==='sourceHeading'", "cannot tab out of result to original sources")
            self.assertEqual(len(api.tasks()), 1)
            model.assert_not_called()


if __name__=="__main__":
    private_display()
    main(verbosity=2)
