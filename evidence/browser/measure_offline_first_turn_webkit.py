"""Opt-in synthetic slow-commit comparison; never the Windows/Edge acceptance.

Run: bash evidence/mobile/run_webkit_relay_draft.sh offline-first-turn
Only the existing isolated loopback/X11 fixture may receive keyboard events.
"""
from contextlib import contextmanager
from ctypes import CDLL, c_char_p, c_int, c_uint, c_ulong, c_void_p
import os
from threading import local
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_store import AssistantStore
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit
from evidence.desktop.frozen_unix_acceptance import loopback_only_linux, verified_unix_display
from evidence.mobile.run_webkit_relay_draft import bind


def private_display():
    # The runner launches Xorg on TCP loopback in a distinct network namespace,
    # or Xvfb on its own UNIX socket in the dedicated /tmp tmpfs.
    loopback_only_linux()
    if (os.environ.get("HOME") != "/tmp/home" or os.environ.get("XAUTHORITY") != "/tmp/xauth"
            or os.environ.get("DOT_TEST_PARENT_MNTNS") == os.readlink("/proc/self/ns/mnt")
            or not os.environ.get("DOT_TEST_PARENT_MNTNS")):
        raise RuntimeError("use the private display launcher")
    if os.environ.get("DISPLAY") == ":321":
        verified_unix_display("321", os.environ)
    elif os.environ.get("DISPLAY") != "127.0.0.1:321":
        raise RuntimeError("use the private authenticated X11 display")


def ctrl_enter(view):
    gtk, gdk = CDLL("libgtk-3.so.0"), CDLL("libgdk-3.so.0")
    x, xt = CDLL("libX11.so.6"), CDLL("libXtst.so.6")
    conn = bind(x, "XOpenDisplay", c_void_p, c_char_p)(None)
    if not conn:
        raise RuntimeError("cannot use the isolated keyboard display")
    try:
        window = bind(gtk, "gtk_widget_get_toplevel", c_void_p, c_void_p)(view)
        surface = bind(gtk, "gtk_widget_get_window", c_void_p, c_void_p)(window)
        xid = bind(gdk, "gdk_x11_window_get_xid", c_ulong, c_void_p)(surface)
        bind(x, "XSetInputFocus", c_int, c_void_p, c_ulong, c_int, c_ulong)(conn, xid, 2, 0)
        bind(gtk, "gtk_widget_grab_focus", None, c_void_p)(view)
        keycode = bind(x, "XKeysymToKeycode", c_uint, c_void_p, c_ulong)
        key = bind(xt, "XTestFakeKeyEvent", c_int, c_void_p, c_uint, c_int, c_ulong)
        for symbol, down in ((0xffe3, 1), (0xff0d, 1), (0xff0d, 0), (0xffe3, 0)):
            if not key(conn, keycode(conn, symbol), down, 0):
                raise RuntimeError("private keyboard fixture failed")
        bind(x, "XSync", c_int, c_void_p, c_int)(conn, 0)
    finally:
        bind(x, "XCloseDisplay", c_int, c_void_p)(conn)


class OfflineFirstTurn(DashboardPollWebKit):
    def test_slow_commit(self):
        self.release.set()  # Allow actual committed POST replies, not the list.
        self.pause_list.set()
        self.b.act("window.testPoll()")
        self.held(self.list_held)
        original_handle, original_tx = AssistantAPI.handle, AssistantStore._tx
        wire, commits = local(), []

        def handle(api, method, path, *args, **kwargs):
            wire.first = method == "POST" and (path == "/api/assistant/threads" or path.endswith("/turns"))
            try:
                return original_handle(api, method, path, *args, **kwargs)
            finally:
                wire.first = False

        @contextmanager
        def delayed(store, write=False):
            with original_tx(store, write):
                yield
                if write and getattr(wire, "first", False):
                    commits.append(1)
                    sleep(1.5)  # Immediately before the real disk-backed transaction's COMMIT.

        with patch.object(AssistantAPI, "handle", handle), patch.object(AssistantStore, "_tx", delayed):
            self.b.act("const p=document.querySelector('#prompt');p.value='Synthetic held-list first';p.focus()")
            self.b.expect("document.activeElement.id==='prompt'", "stock composer not focused")
            start = monotonic()
            ctrl_enter(self.b.view)
            self.b.expect("document.querySelector('#messages .human p')?.textContent==='Synthetic held-list first'"
                          " && document.querySelector('#prompt').value==='' && !document.querySelector('#send').disabled",
                          "no durable user-visible first turn")
            elapsed = monotonic() - start
        self.assertFalse(self.release_list.is_set())
        self.assertEqual(len(self.turns), 1)
        path, status = self.turns[0]
        self.assertEqual(status, 200)
        rows = self.api.request(path.removesuffix("/turns"))["messages"]
        self.assertEqual([r["role"] for r in rows], ["user", "assistant"])
        self.assertEqual(rows[0]["text"], "Synthetic held-list first")
        print(f"Linux WebKitGTK, list held, +1.5s/write COMMIT: commits={len(commits)}, receipt={elapsed:.2f}s")
        self.assertLess(elapsed, 5)
        self.assertEqual(len(commits), 2)  # One create + one atomic turn. No replay.


if __name__ == "__main__":
    private_display()
    suite = unittest.TestSuite([OfflineFirstTurn("test_slow_commit")])
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
