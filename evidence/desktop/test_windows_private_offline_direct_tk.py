"""Private exercise of the real direct command engine with real Tk and SQLite.

On POSIX the first-open custody is a bounded temporary fixture, not NTFS.
No profile discovery on any platform. This is not an installed acceptance.
"""
from contextlib import closing, contextmanager
import gc
import io
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import current_thread, main_thread, Event
from time import monotonic, sleep
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from evidence.desktop.windows_private_offline_command_trial import CommandTrial
from mobile_windows_private_workspace import _PrivateWorkspaceFirstOpen


class RealCommandsOnTk(TestCase):
    def test_direct_owner_sqlite_commands_and_draft_readback_without_any_service(self):
        import tkinter as tk
        import private_offline_session as api

        scratch = Path(self.enterContext(TemporaryDirectory(prefix="actual-command-ui-"))).resolve(strict=True)
        # No native profile, never use any application path.
        prior_folder = scratch / "Dottttt" / "data"
        prior_folder.mkdir(parents=True)
        prior_bytes = b"original profile canary"
        prior_app = prior_folder / "assistant.sqlite"
        prior_app.write_bytes(prior_bytes)
        new = scratch / "fresh-case"
        new.mkdir(mode=0o700)
        app = new / "assistant.sqlite"
        entered, allow, released = Event(), Event(), Event()
        flags, unexpected = [], []
        real_sql = sqlite3.connect

        def deny(*args, **kwargs):
            unexpected.append("unexpected access")
            raise AssertionError("no network or legacy runtime")

        def no_original(real):
            def checked(value, *args, **kwargs):
                if isinstance(value, (str, os.PathLike)):
                    raw = os.fspath(value).replace("\\", "/").casefold()
                    if prior_folder.as_posix().casefold() in raw:
                        return deny()
                return real(value, *args, **kwargs)
            return checked

        @contextmanager
        def owner(*, confirmed=False):
            self.assertIs(confirmed, True)
            own = current_thread()
            self.assertIsNot(own, main_thread())
            entered.set()
            if not allow.wait(4):
                raise TimeoutError

            def verify():
                self.assertIs(current_thread(), own)
                self.assertFalse(released.is_set())

            try:
                yield _PrivateWorkspaceFirstOpen(app, verify, verify)
            finally:
                # Real Workbench/AssistantStore are closed by this time.
                lease = new / "assistant.sqlite.service-lock"
                with closing(real_sql(lease, isolation_level=None, timeout=0)) as rival:
                    rival.execute("BEGIN IMMEDIATE")
                    rival.rollback()
                flags.append("cleanup complete")
                released.set()

        self.enterContext(patch.multiple(
            api, _new_private_workspace_owner=owner,
            os=SimpleNamespace(name="nt", getpid=os.getpid)
        ))
        # Only the tightly scoped fixture is Windows-shaped on POSIX. The
        # native profile-discovery function must never be called.
        self.enterContext(patch.dict(os.environ, {"HOME": str(scratch), "LOCALAPPDATA": str(scratch)}))
        self.enterContext(patch("sqlite3.connect", new=no_original(real_sql)))
        self.enterContext(patch("io.open", new=no_original(io.open)))
        for event in ("windows_launcher.Backend", "mobile_windows_private_workspace._local_vendor",
                      "socket.socket", "socket.getaddrinfo", "socket.create_connection", "ssl.SSLContext",
                      "webbrowser.open", "server.serve", "server.ask_model",
                      "mobile_pairing_owner.OwnerMobilePairing.new_invitation"):
            self.enterContext(patch(event, new=deny))
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("Native Tk required")
        prior = tk.Text(root, height=2)
        prior.insert("1.0", "普通窗口的未发送草稿")
        prior.pack()
        trial = CommandTrial(root, commands=api)
        errors = []
        root.report_callback_exception = lambda _, err, _trace: errors.append(err)

        def pending(predicate):
            until = monotonic() + 4
            while monotonic() < until:
                root.update()
                if errors:
                    raise errors[0]
                if predicate():
                    return
                sleep(.005)
            self.fail("real direct command did not reach expected Tk state")

        try:
            root.update()
            self.assertFalse(entered.is_set())
            trial.accept.invoke()
            pending(entered.is_set)
            self.assertEqual(trial.phase, "starting")
            self.assertIn("还不能操作", trial.notice["text"])
            allow.set()
            pending(lambda: trial.phase == "open")
            trial.title.insert(0, "独立离线合成会话")
            trial.create.invoke()
            pending(lambda: trial.conversation is not None)
            exact = "  保留缩进\t和换行\n末尾空格  "
            trial.draft.insert("1.0", exact)
            trial.save.invoke()
            pending(lambda: trial.pending is None)
            self.assertEqual(trial.heading["text"], "本机记录已保存")
            self.assertEqual(trial.draft.get("1.0", "end-1c"), "")
            trial.draft.insert("1.0", "继续写，不会进回顾")
            trial.read.invoke()
            pending(lambda: trial.recap_frame.winfo_ismapped())
            self.assertEqual(trial.recap.get("1.0", "end-1c"), exact)
            self.assertEqual(trial.draft.get("1.0", "end-1c"), "继续写，不会进回顾")
            self.assertEqual(prior.get("1.0", "end-1c"), "普通窗口的未发送草稿")

            trial.back.invoke()
            trial.discard.invoke()
            pending(lambda: trial.phase == "finished")
            self.assertEqual(trial.heading["text"], "本机离线会话已退出")
            self.assertEqual(trial.draft.get("1.0", "end-1c"), "")
            self.assertTrue(released.is_set())
            self.assertEqual(flags, ["cleanup complete"])
            with closing(real_sql(app.as_uri() + "?mode=ro", uri=True)) as db:
                rows = db.execute("SELECT role,text FROM assistant_messages").fetchall()
            self.assertEqual(rows, [("user", exact)])
        finally:
            allow.set()
            if trial.session is not None:
                session = trial.session
                session.close()
                session._thread.join(5)
                self.assertFalse(session._thread.is_alive())
            root.destroy()
            del root.report_callback_exception
            trial = prior = root = None
            gc.collect()
        self.assertEqual(unexpected, [])
        # Read via a pre-existing function after all scoped actions, not the
        # intercepted command path. This is fixture integrity verification.
        with io.FileIO(prior_app, "r") as file:
            self.assertEqual(file.read(), prior_bytes)
