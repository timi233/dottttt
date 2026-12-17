"""Windows-only source acceptance: Tk, native custody and real no-socket commands.

No install, device, usual workspace or saved locator. Use a disposable RUNNER_TEMP
profile selector. The platform, file identity, ACL, SQLite and commands are real.
"""
from contextlib import closing
import gc
import io
import os
from pathlib import Path
import socket
import sqlite3
import ssl
from tempfile import TemporaryDirectory
from threading import current_thread, main_thread
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import unquote

from evidence.desktop.windows_private_offline_command_trial import CommandTrial
import mobile_windows_private_workspace as creation
import private_offline_session as commands
import server
from test_windows_private_first_open_storage import NativeSameCallStorage


class NativeWindowsDirectTk(TestCase):
    _no_delete = NativeSameCallStorage._no_delete
    _lease_busy = NativeSameCallStorage._lease_busy

    def setUp(self):
        # This explicitly named suite never skips. Missing headful Windows
        # Tk must make the evidence job fail, not swap in a double/display.
        self.assertEqual(os.name, "nt", "this evidence requires native Windows")
        self.assertIs(current_thread(), main_thread())
        supplied = os.environ.get("RUNNER_TEMP")
        self.assertTrue(supplied, "disposable RUNNER_TEMP is required")
        sandbox = Path(supplied)
        self.assertTrue(sandbox.is_absolute() and sandbox.is_dir(), "RUNNER_TEMP must be an absolute local directory")
        sandbox = sandbox.resolve(strict=True)
        self.api = creation._NativeCreation()
        drive, _ = creation._local_shape(str(sandbox))
        self.assertTrue(self.api.fixed_ntfs(drive), "RUNNER_TEMP must be on fixed NTFS")
        scratch = Path(self.enterContext(TemporaryDirectory(prefix="cmd-tk-", dir=sandbox))).resolve(strict=True)
        self.assertEqual(scratch.parent, sandbox)
        self.profile = scratch / "profile"
        self.api.create_directory(str(self.profile), self.api.user_sid())
        self.vendor = self.profile / "Dottttt"
        self.vendor.mkdir()
        self.old = self.vendor / "data"
        self.old.mkdir()
        canaries = {creation._APP: b"ordinary fixture, never opened", "config": b"ordinary fixture model settings"}
        for name, value in canaries.items():
            (self.old / name).write_bytes(value)
        self.addCleanup(lambda: self.assertEqual(
            {item.name: item.read_bytes() for item in self.old.iterdir()}, canaries))
        self.slot = self.vendor / creation._SLOT
        self.app, self.lease = self.slot / creation._APP, self.slot / creation._LEASE

        # Override *only* account root resolution; actual same-call custody,
        # lease, publish, command session and all native APIs remain intact.
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.profile)}))
        self.enterContext(patch.object(creation, "_known_local_data", return_value=str(self.profile)))
        self.effects = []
        self.addCleanup(lambda: self.assertEqual(self.effects, []))

        def deny(*_args, **_kwargs):
            self.effects.append("attempted out-of-scope access")
            raise AssertionError("no old workspace, URL, server, model or phone route")

        old = self.old.as_posix().casefold()

        def outside_original(real):
            def check(value, *args, **kwargs):
                if isinstance(value, (str, os.PathLike)):
                    name = unquote(os.fspath(value)).replace(chr(92), "/").casefold()
                    if old in name:
                        deny()
                return real(value, *args, **kwargs)
            return check

        # The released native API chooses the exact reviewed private slot.
        # This additional test fence forbids ordinary SQLite/file access
        # regardless of whether any read changed the directory's hashes.
        self.enterContext(patch.object(sqlite3, "connect", new=outside_original(sqlite3.connect)))
        self.enterContext(patch.object(io, "open", new=outside_original(io.open)))
        self.enterContext(patch.object(os, "open", new=outside_original(os.open)))
        for target, member in ((socket, "socket"), (socket, "getaddrinfo"), (socket, "create_connection"),
                               (ssl, "SSLContext"), (server, "serve"), (server, "ask_model"),
                               (server, "ThreadingHTTPServer"), (server, "MarkdownActions")):
            self.enterContext(patch.object(target, member, new=deny))
        for target in ("windows_launcher.Backend", "webbrowser.open",
                       "mobile_pairing_owner.OwnerMobilePairing.new_invitation"):
            self.enterContext(patch(target, new=deny))

        import tkinter as tk
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.fail("Native Windows Tk cannot open a headful desktop")
        self.gui_error = []
        self.root.report_callback_exception = lambda _type, error, _tb: self.gui_error.append(error)
        self.trial = None
        self.addCleanup(self._close_tk)
        self.assertEqual(self.root.tk.call("tk", "windowingsystem"), "win32")
        self.root.title("Original synthetic desktop")
        self.prior_draft = tk.Text(self.root, height=2, width=30)
        self.prior_draft.insert("1.0", "原窗口草稿，不能迁移")
        self.prior_draft.pack()
        self.root.update()
        self.assertTrue(self.root.winfo_ismapped(), "requires native mapped Windows window")
        self.trial = CommandTrial(self.root, commands=commands)
        self.root.update()
        self.trial.window.focus_force()
        self.trial.back.focus_set()
        self._pump(lambda: self.root.focus_get() is self.trial.back and self.trial.window.winfo_ismapped())

    def _close_tk(self):
        try:
            if self.trial is not None and self.trial.session is not None:
                session = self.trial.session
                session.close()
                session._thread.join(8)
                self.assertFalse(session._thread.is_alive(), "native owner did not retire")
        finally:
            self.root.destroy()
            del self.root.report_callback_exception
            self.trial = self.root = self.prior_draft = None
            gc.collect()
        self.assertEqual(self.gui_error, [])

    def _pump(self, condition):
        until = monotonic() + 12
        while monotonic() < until:
            self.root.update()
            if self.gui_error:
                self.fail("native Tk callback failed")
            if condition():
                return
            sleep(.01)
        self.fail(f"Windows native interaction did not reach expected state: {self.trial.phase}")

    def _original_draft(self):
        self.assertEqual(self.root.title(), "Original synthetic desktop")
        self.assertTrue(self.root.winfo_ismapped())
        self.assertEqual(self.prior_draft.get("1.0", "end-1c"), "原窗口草稿，不能迁移")

    def test_native_default_enter_cancels_without_claim_or_slot(self):
        self.assertEqual(self.trial.phase, "review")
        self.assertEqual(str(self.trial.back["default"]), "active")
        self.assertIs(self.root.focus_get(), self.trial.back)
        # Use the genuine Tk keyboard binding, then prove even a delayed
        # callback for this retired review cannot call the real factory.
        self.trial.back.event_generate("<Return>", when="tail")
        self._pump(lambda: self.trial.phase == "closed")
        self.trial._begin()
        self.assertIsNone(self.trial.session)
        self.assertFalse(self.slot.exists())
        self.assertEqual({item.name for item in self.vendor.iterdir()}, {"data"})
        self._original_draft()

    def test_native_exact_save_read_only_recap_and_guarded_retirement(self):
        trial = self.trial
        self.assertFalse(self.slot.exists())
        trial.accept.invoke()
        self.assertEqual(trial.phase, "starting")
        self.assertIn("还不能操作", trial.notice["text"])
        self.assertFalse(trial.body.winfo_ismapped())
        self._pump(lambda: trial.phase == "open" and trial.body.winfo_ismapped())
        self.assertIs(trial.session.status(), commands.SessionState.READY)
        self._no_delete(True)
        self.assertTrue(self._lease_busy())

        trial.title.insert(0, "Windows 原生空会话")
        trial.create.invoke()
        self._pump(lambda: trial.editor.winfo_ismapped())
        self.assertEqual(trial.draft.get("1.0", "end-1c"), "")
        raw = "  合成首行\t尾随空格  \r\n    次行  "
        second = "草稿二：仍留在编辑框"
        trial.draft.insert("1.0", raw)
        self.assertEqual(trial.draft.get("1.0", "end-1c"), raw)
        trial.save.invoke()
        self.assertIsNotNone(trial.pending)
        # Before the Tk presentation has consumed the first receipt, replace
        # the editor with a newer draft. Raw text just queued must not change.
        trial.draft.delete("1.0", "end")
        trial.draft.insert("1.0", second)
        self._pump(lambda: trial.pending is None)
        self.assertEqual(trial.heading["text"], "本机记录已保存")
        self.assertEqual(trial.draft.get("1.0", "end-1c"), second)
        trial.read.invoke()
        self._pump(lambda: trial.recap_frame.winfo_ismapped())
        self.assertEqual(trial.recap["state"], "disabled")
        self.assertEqual(trial.recap.get("1.0", "end-1c"), raw)
        self.assertEqual(trial.draft.get("1.0", "end-1c"), second)
        self._original_draft()

        trial.back.invoke()
        self.assertEqual(trial.back["text"], "保留草稿")
        trial.back.event_generate("<Return>", when="tail")
        self._pump(lambda: not trial._close_confirm)
        self.assertIs(trial.session.status(), commands.SessionState.READY)
        self.assertEqual(trial.draft.get("1.0", "end-1c"), second)
        trial.back.invoke()
        trial.discard.invoke()
        self.assertEqual(trial.phase, "closing")
        self.assertIn("尚未确认", trial.heading["text"])
        self._pump(lambda: trial.phase == "finished")
        self.assertIs(trial.session.status(), commands.SessionState.CLOSED)
        self.assertEqual(trial.heading["text"], "本机离线会话已退出")
        self.assertEqual(trial.draft.get("1.0", "end-1c"), "")
        self._no_delete(False)
        self.assertFalse(self._lease_busy())
        self._original_draft()

        with closing(sqlite3.connect(self.app.as_uri() + "?mode=ro", uri=True, timeout=0)) as audit:
            self.assertEqual(audit.execute("SELECT id,title FROM assistant_threads").fetchall(),
                             [(trial.conversation, "Windows 原生空会话")])
            self.assertEqual(audit.execute("SELECT thread_id,role,text FROM assistant_messages").fetchall(),
                             [(trial.conversation, "user", raw)])
