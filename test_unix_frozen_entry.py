"""Packaged launcher filesystem, local collision and windowed-mode tests."""
from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import socket
import sqlite3
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch

import unix_frozen_entry as entry


@skipUnless(sys.platform in ("darwin", "linux"), "requires POSIX directory and mode semantics")
class FrozenUnixEntryTests(TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.home = self.tmp / "home"
        self.home.mkdir(mode=0o700)
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home)}))
        self.confirm = self.enterContext(patch.object(entry, "confirm_new_workspace", return_value=False))
        self.alert = self.enterContext(patch.object(entry, "show_startup_error", return_value=True))

    def expected(self, platform):
        parts = "Library/Application Support/Dottttt" if platform == "darwin" else ".local/share/dottttt"
        return self.home / parts / "assistant.sqlite"

    @staticmethod
    def make_db(db):
        db.touch(mode=0o600, exist_ok=False)
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("CREATE TABLE synthetic_fixture(value TEXT)")
            conn.execute("INSERT INTO synthetic_fixture VALUES('only this file')")

    @skipUnless(sys.platform == "linux", "requires Linux no-display startup")
    def test_no_display_first_run_is_not_a_cancel_and_existing_workspace_is_not_reset(self):
        # Run the packaged entry module with its actual Tk, no display, no other
        # profiles, and no redirected mocks inherited by the child.
        env = {"HOME": str(self.home), "PATH": os.defpath, "LC_ALL": "C.UTF-8"}
        db = self.expected("linux")

        def start():
            proc = subprocess.run([sys.executable, "-B", entry.__file__], cwd=self.home,
                                  env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(proc.returncode, 1)
            self.assertIn(entry._NOTES["display"], proc.stderr)
            self.assertNotIn(entry._NOTES["startup"], proc.stderr)
            self.assertNotIn(str(self.home), proc.stderr + proc.stdout)
            self.assertEqual(proc.stdout, "")

        start()
        self.assertEqual(list(self.home.iterdir()), [])
        db.parent.mkdir(parents=True, mode=0o700)
        self.make_db(db)
        before = db.read_bytes()
        start()
        self.assertEqual(db.read_bytes(), before)
        self.assertEqual(list(db.parent.iterdir()), [db])

    @skipUnless(sys.platform == "linux", "portable real-Tk test of the Darwin launcher layout")
    def test_darwin_layout_unavailable_display_is_failure_not_user_cancel(self):
        # Dispatch only the Python launcher's Darwin default/decision branch.
        # The child still uses the actual installed Linux Tcl/Tk with no X
        # display; this is not an Aqua or installed macOS result.
        env = {"HOME": str(self.home), "PATH": os.defpath, "LC_ALL": "C.UTF-8",
               "PYTHONPATH": str(Path(entry.__file__).resolve().parent)}
        db = self.expected("darwin")
        code = """
import sys, tkinter
from tkinter import font, ttk
import unix_frozen_entry as entry
real_tk = tkinter.Tk
attempts = []
def observed(*args, **kwargs):
    attempts.append(None)
    return real_tk(*args, **kwargs)
tkinter.Tk = observed
sys.platform = "darwin"
result = entry.main([])
if len(attempts) != 1:
    print("unexpected number of native Tk construction attempts", file=sys.stderr)
    raise SystemExit(98)
raise SystemExit(result)
"""

        def start():
            proc = subprocess.run([sys.executable, "-B", "-c", code], cwd=self.home,
                                  env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(proc.returncode, 1)
            self.assertIn(entry._NOTES["display"], proc.stderr)
            self.assertNotIn(entry._NOTES["startup"], proc.stderr)
            self.assertNotIn(str(self.home), proc.stderr + proc.stdout)
            self.assertEqual(proc.stdout, "")

        with self.subTest(workspace="new"):
            start()
            self.assertEqual(list(self.home.iterdir()), [])
        db.parent.mkdir(parents=True, mode=0o700)
        self.make_db(db)
        before = db.read_bytes()
        with self.subTest(workspace="existing"):
            start()
            self.assertEqual(db.read_bytes(), before)
            self.assertEqual(list(db.parent.iterdir()), [db])

    def test_default_declines_without_directory_creation_or_old_workspace_search_in_both_layouts(self):
        old = self.home / "known-other.sqlite"
        self.make_db(old)
        original = old.read_bytes()
        for platform in ("darwin", "linux"):
            with self.subTest(platform=platform), patch.object(entry.sys, "platform", platform), \
                    patch("unix_frozen_entry.unix_launcher.main") as launch:
                self.confirm.reset_mock()
                self.assertEqual(entry.main([]), 0)
                self.confirm.assert_called_once_with(self.expected(platform))
                self.alert.assert_not_called()
                launch.assert_not_called()
                self.assertEqual(list(self.home.iterdir()), [old])
                self.assertEqual(old.read_bytes(), original)

    def test_exact_true_creates_fixed_private_default_and_reopens_without_prompt(self):
        for platform in ("darwin", "linux"):
            default = self.expected(platform)

            def opened(argv):
                self.assertEqual(argv, ["--db", str(default), "--port", "8765"])
                self.assertEqual(stat.S_IMODE(default.parent.stat().st_mode), 0o700)
                if not default.exists():
                    self.make_db(default)
                return 0

            with self.subTest(platform=platform), patch.object(entry.sys, "platform", platform), \
                    patch("unix_frozen_entry.unix_launcher.main", side_effect=opened) as launch:
                self.confirm.reset_mock()
                self.confirm.return_value = 1  # truthiness does not mean consent
                self.assertEqual(entry.main([]), 0)
                launch.assert_not_called()
                self.assertFalse(default.parent.exists())
                self.confirm.return_value = True
                self.assertEqual(entry.main([]), 0)
                self.assertEqual(self.confirm.call_count, 2)
                before = default.read_bytes()
                self.confirm.reset_mock()
                self.assertEqual(entry.main([]), 0)
                self.confirm.assert_not_called()
                self.assertEqual(launch.call_count, 2)
                self.assertEqual(default.read_bytes(), before)

    def test_missing_db_with_stranded_sidecars_or_empty_db_fails_closed_and_preserves_files(self):
        db = self.expected(sys.platform)
        db.parent.mkdir(mode=0o700, parents=True)
        auxiliary = db.with_name(db.name + "-wal")
        auxiliary.write_bytes(b"synthetic recovery fixture")
        auxiliary.chmod(0o600)
        with patch("unix_frozen_entry.unix_launcher.main") as launch:
            self.confirm.return_value = True
            self.assertEqual(entry.main([]), 1)
            self.alert.assert_called_once_with("recovery")
            self.assertFalse(db.exists())
            self.assertEqual(auxiliary.read_bytes(), b"synthetic recovery fixture")
            self.alert.reset_mock()
            db.touch(mode=0o600)
            self.assertEqual(entry.main([]), 1)
            self.alert.assert_called_once_with("recovery")
            self.assertEqual(db.stat().st_size, 0)
            self.alert.reset_mock()
            db.write_bytes(b"short synthetic original")
            original = db.read_bytes()
            self.assertEqual(entry.main([]), 1)
            self.alert.assert_called_once_with("recovery")
            self.assertEqual(db.read_bytes(), original)
            self.assertEqual(auxiliary.read_bytes(), b"synthetic recovery fixture")
            self.confirm.assert_not_called()
            launch.assert_not_called()

    def test_owner_readwrite_required_before_launch_even_for_existing_side_files(self):
        db = self.expected(sys.platform)
        db.parent.mkdir(mode=0o700, parents=True)
        self.make_db(db)
        before = db.read_bytes()
        with patch("unix_frozen_entry.unix_launcher.main") as launch:
            for suffix, mode in (("", 0o400), ("", 0o200), (".service-lock", 0o400),
                                 ("-wal", 0o400), ("-shm", 0o400), ("-journal", 0o400)):
                with self.subTest(suffix=suffix, mode=mode):
                    file = db.with_name(db.name + suffix)
                    if suffix:
                        file.write_bytes(b"synthetic side file")
                    file.chmod(mode)
                    original_names = set(db.parent.iterdir())
                    self.alert.reset_mock()
                    self.assertEqual(entry.main([]), 1)
                    self.alert.assert_called_once_with("access")
                    launch.assert_not_called()
                    self.confirm.assert_not_called()
                    self.assertEqual(set(db.parent.iterdir()), original_names)
                    self.assertEqual(stat.S_IMODE(file.stat().st_mode), mode)
                    file.chmod(0o600)
                    if suffix:
                        self.assertEqual(file.read_bytes(), b"synthetic side file")
                        file.unlink()
                    self.assertEqual(db.read_bytes(), before)

    def test_existing_profile_appearing_after_confirmation_is_not_silently_adopted(self):
        db = self.expected(sys.platform)

        def concurrent_creator(path):
            self.assertEqual(path, db)
            db.parent.mkdir(mode=0o700, parents=True)
            self.make_db(db)
            return True

        self.confirm.side_effect = concurrent_creator
        with patch("unix_frozen_entry.unix_launcher.main") as launch:
            self.assertEqual(entry.main([]), 1)
            self.alert.assert_called_once_with("locked")
            self.assertTrue(db.exists())
            launch.assert_not_called()

    def test_explicit_scope_rejects_links_and_untrusted_profile_permissions(self):
        real = self.home / "private"
        real.mkdir(mode=0o700)
        db = real / "target.sqlite"
        self.make_db(db)
        alias = self.home / "alias"
        alias.symlink_to(real, target_is_directory=True)
        symlink = real / "link.sqlite"
        symlink.symlink_to(db)
        copy_name = real / "second-name.sqlite"
        os.link(db, copy_name)
        stderr = StringIO()
        args = lambda path: ["--db", str(path), "--port", "0"]
        with redirect_stderr(stderr), patch("unix_frozen_entry.unix_launcher.main") as launch:
            for path in ("relative.sqlite", alias / db.name, symlink, copy_name, db):
                with self.subTest(path=path):
                    self.assertEqual(entry.main(args(path)), 1)
            copy_name.unlink()
            db.chmod(0o644)
            self.assertEqual(entry.main(args(db)), 1)
            db.chmod(0o600)
            sidecar = db.with_name(db.name + "-shm")
            sidecar.symlink_to(db)
            self.assertEqual(entry.main(args(db)), 1)
            sidecar.unlink()
            real.chmod(0o755)
            self.assertEqual(entry.main(args(db)), 1)
            launch.assert_not_called()
            self.assertNotIn(str(real), stderr.getvalue())
            self.confirm.assert_not_called()

    def test_default_rejects_a_linked_intermediate_parent(self):
        default = self.expected(sys.platform)
        first = self.home / default.relative_to(self.home).parts[0]
        other = self.tmp / "alternate"
        other.mkdir(mode=0o700)
        first.symlink_to(other, target_is_directory=True)
        self.confirm.return_value = True
        with patch("unix_frozen_entry.unix_launcher.main") as launch:
            self.assertEqual(entry.main([]), 1)
            self.alert.assert_called_once_with("workspace")
            self.confirm.assert_not_called()
            launch.assert_not_called()
            self.assertEqual(list(other.iterdir()), [])

    def test_strict_cli_forwards_only_local_workspace_and_port_and_does_not_echo_values(self):
        profile = self.home / "private"
        profile.mkdir(mode=0o700)
        db = profile / "empty-name-but-absent.sqlite"
        stderr = StringIO()
        with redirect_stderr(stderr), patch("unix_frozen_entry.unix_launcher.main", return_value=0) as launch:
            for args in (["--port", "0"], ["--db", str(db), "--port", "65536"], ["--d", str(db)],
                         ["--db", str(db), "--db", str(db)],
                         ["--db", str(db), "--chat-model", "forbidden-argument-value"],
                         ["--db", str(db), "--mobile-tls", "forbidden-argument-value"]):
                with self.subTest(args=args), self.assertRaises(SystemExit) as exc:
                    entry.main(args)
                self.assertEqual(exc.exception.code, 2)
            launch.assert_not_called()
            self.assertNotIn("forbidden-argument-value", stderr.getvalue())
            self.assertEqual(entry.main(["--db", str(db), "--port", "0"]), 0)
            launch.assert_called_once_with(["--db", str(db), "--port", "0"])
            self.confirm.assert_not_called()
            self.assertFalse(db.exists())

    def test_default_and_explicit_bind_collision_never_create_or_reset_db(self):
        class FakeRoot:
            _tclCommands = None

            def withdraw(self):
                pass

            def destroy(self):
                pass

        db = self.expected(sys.platform)
        explicit = self.home / "private"
        explicit.mkdir(mode=0o700)
        existing = explicit / "existing.sqlite"
        self.make_db(existing)
        before = existing.read_bytes()
        diagnostics = StringIO()
        with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as probe:
            probe.bind(("127.0.0.1", 0))
            probe.listen()
            port = probe.getsockname()[1]
            self.confirm.return_value = True
            # Use the real Unix launcher and real loopback bind, but do not
            # create a Tk display merely to verify the pre-window collision.
            with patch.object(entry, "_DEFAULT_PORT", port), \
                    patch("unix_launcher._initialize_tk", return_value=(SimpleNamespace(), FakeRoot())), \
                    redirect_stderr(diagnostics):
                self.assertEqual(entry.main([]), 1)
                self.alert.assert_called_once_with("port")
                self.assertFalse(db.exists())
                self.assertFalse(db.parent.exists())
                for path in (explicit / "new.sqlite", existing):
                    self.assertEqual(entry.main(["--db", str(path), "--port", str(port)]), 1)
                    self.assertFalse(path.with_name(path.name + ".service-lock").exists())
            self.assertEqual(existing.read_bytes(), before)
            self.assertFalse((explicit / "new.sqlite").exists())
            self.assertIn("本机端口已被占用", diagnostics.getvalue())

    def test_storage_failure_uses_safe_dialog_and_only_explicit_linux_router_hint(self):
        db = self.expected("linux")
        db.parent.mkdir(mode=0o700, parents=True)
        self.make_db(db)
        before = db.read_bytes()
        def fail(_args):
            print("启动失败：" + entry.unix_launcher._WORKSPACE_STORAGE, file=sys.stderr)
            return 1
        with patch.object(entry.sys, "platform", "linux"), \
                patch.object(entry.unix_launcher, "main", side_effect=fail):
            for enabled in (False, True):
                with self.subTest(enabled=enabled), redirect_stderr(StringIO()):
                    self.alert.reset_mock()
                    self.assertEqual(entry.main([], linux_recovery_help=enabled),1)
                    expected = {"linux_recovery_help": True} if enabled else {}
                    self.alert.assert_called_once_with("storage", **expected)
        self.assertEqual(db.read_bytes(),before)
        self.assertEqual(list(db.parent.iterdir()),[db])

    def test_windowed_no_streams_classifies_startup_and_restores_globals_without_logs(self):
        db = self.expected(sys.platform)
        db.parent.mkdir(mode=0o700, parents=True)
        self.make_db(db)
        backup = db.read_bytes()

        def stop(_argv):
            print("fixture hidden console message")
            print("启动失败：该数据库正被另一服务占用，或无法加锁。", file=sys.stderr)
            return 1

        with patch.object(sys, "stdout", None), patch.object(sys, "stderr", None), \
                patch.object(sys, "__stderr__", None), patch("unix_frozen_entry.unix_launcher.main", side_effect=stop):
            result = entry.main([])
            self.assertIsNone(sys.stdout)
            self.assertIsNone(sys.stderr)
        self.assertEqual(result, 1)
        self.alert.assert_called_once_with("locked")
        self.confirm.assert_not_called()
        self.assertEqual(db.read_bytes(), backup)
        self.assertEqual(list(db.parent.iterdir()), [db])
