"""Storage-policy tests only. All files are synthetic and auto-cleaned."""
from contextlib import closing
import os
from pathlib import Path, PureWindowsPath
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import mobile_windows_app_preflight as app
from assistant_store import existing_thread_stamp


_THREAD = "1" * 32
_HEADER = b"SQLite format 3\0\0\0\1\1" + b"\0" * 80
_SCHEMA = ("CREATE TABLE assistant_threads(id TEXT PRIMARY KEY,title TEXT NOT NULL,"
           "created_at TEXT NOT NULL)")
_ROW = (_THREAD, "本地示例", "seed")


def seed(path, schema=_SCHEMA, *, row=True):
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.execute(schema)
        if row:
            db.execute("INSERT INTO assistant_threads VALUES(?,?,?)", _ROW)


def expected():
    return app.SelectedAppStorage(existing_thread_stamp(_THREAD, 1, "seed"), _ROW[1])


class SqlObservationTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.path = self.home / "assistant # %23 \u6d4b.sqlite"

    def take(self, check=lambda: None):
        return app._take_selected(self.path, _THREAD, check)

    def test_read_does_not_modify_app_or_leave_sidecars(self):
        seed(self.path)
        before = self.path.read_bytes()
        calls = []
        with patch.object(app.sqlite3, "connect", wraps=sqlite3.connect) as connect:
            self.assertEqual(self.take(lambda: calls.append(1)), expected())
        connect.assert_called_once_with(self.path.as_uri() + "?mode=ro",
                                        uri=True, timeout=0, isolation_level=None)
        self.assertEqual(calls, [1, 1, 1, 1])
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.home.iterdir()), [self.path])

    def test_missing_app_never_created_and_invalid_header_denies(self):
        with self.assertRaises(sqlite3.OperationalError):
            self.take()
        self.assertEqual(list(self.home.iterdir()), [])
        for header in (b"", _HEADER[:19], _HEADER[:-1], b"bad" + _HEADER[3:],
                       _HEADER[:18] + b"\2\2" + _HEADER[20:],
                       _HEADER[:18] + b"\1\2" + _HEADER[20:]):
            self.assertFalse(app._clean_header(header))
        self.assertTrue(app._clean_header(_HEADER))

    def test_declines_wrong_schema_missing_row_and_nul(self):
        seed(self.path, _SCHEMA + " WITHOUT ROWID")
        self.assertIsNone(self.take())
        self.path.unlink()
        seed(self.path, row=False)
        self.assertIsNone(self.take())
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO assistant_threads VALUES(?, ?, ?)", (_THREAD, "a\0b", "seed"))
        self.assertIsNone(self.take())

    def test_named_field_must_be_exact_even_under_nonstock_sqlite_collation(self):
        seed(self.path, _SCHEMA.replace("PRIMARY KEY", "COLLATE NOCASE PRIMARY KEY"), row=False)
        other = "a" * 32
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO assistant_threads VALUES(?,?,?)", (other.upper(), "wrong", "seed"))
        self.assertIsNone(app._take_selected(self.path, other, lambda: None))

    def test_contention_fails_closed_and_does_not_release_writer_lock(self):
        seed(self.path)
        with closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            db.execute("BEGIN EXCLUSIVE")
            with self.assertRaises(sqlite3.OperationalError) as err:
                self.take()
            self.assertEqual(err.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
            self.assertTrue(db.in_transaction)
            db.rollback()
        self.assertEqual(self.take(), expected())

    def test_sql_does_not_start_until_native_recheck_passes(self):
        with patch.object(app.sqlite3, "connect", side_effect=AssertionError("opened")):
            def changed():
                raise ValueError("stable file changed")
            with self.assertRaises(ValueError):
                self.take(changed)
        with patch.object(app, "_AppNative", side_effect=AssertionError("native opened")):
            self.assertIsNone(app.preflight_selected_windows_app())
            self.assertIsNone(app.preflight_selected_windows_app(
                enabled=True, confirmed=True, app_path=self.path, thread="bad"))


class _Missing(FileNotFoundError):
    winerror = 2


class _NativeShape:
    def __init__(self):
        self.path = PureWindowsPath(r"C:\work\private\assistant.sqlite")
        self.handles = {}
        self.sidecar = ""
        self.bad_acl = ""
        self.id_after = None
        self.header_bytes = _HEADER
        self.reparse = ""
        self.alias = ""
        self.links = 1
        self.ntfs = True
        self.user = "S-1-5-21-10-20-30-1000"

    def open(self, name, *, read_acl=False):
        if name.endswith(app._SIDECARS) and not name.endswith(self.sidecar or "<never>"):
            raise _Missing
        handle = object()
        self.handles[handle] = name
        return handle

    open_app = open
    open_directory = open

    def close(self, handle):
        del self.handles[handle]

    def identity(self, handle):
        name = self.handles[handle]
        if name == str(self.path):
            matches = list(h for h, n in self.handles.items() if n == name)
            return 33, self.id_after if len(matches) > 1 and self.id_after else b"app"
        return 33, b"directory"

    def info(self, handle):
        name = self.handles[handle]
        attrs = 0 if str(self.path) in name else app._DIRECTORY
        return attrs | (app._REPARSE if name == self.reparse else 0), self.links

    def final(self, handle):
        name = self.handles[handle]
        return "\\\\?\\" + (name + ".alias" if name == self.alias else name)

    def user_sid(self):
        return self.user

    def fixed_ntfs(self, drive):
        return drive == "C:\\" and self.ntfs

    def sddl(self, handle):
        name = self.handles[handle]
        if name == self.bad_acl:
            return ""
        controls = "D:(A;;FA;;;" if name == str(self.path) else "D:P(A;OICI;FA;;;"
        return "O:" + self.user + controls + self.user + ")"

    def header(self, handle):
        return self.header_bytes


class NativeShapeTests(unittest.TestCase):
    def test_requires_approved_canonical_absolute_private_file(self):
        with patch.object(app, "_take_selected", side_effect=AssertionError("SQLite opened")):
            for key, value in (("ntfs", False), ("path", PureWindowsPath(r"C:\work\other.sqlite"))):
                api = _NativeShape()
                setattr(api, key, value)
                self.assertIsNone(app._windows_take(api.path, _THREAD, api))
                self.assertFalse(api.handles)
            for key, value in (("bad_acl", r"C:\work\private"),
                               ("alias", r"C:\work"),
                               ("reparse", r"C:\work"),
                               ("links", 2), ("id_after", b"different"),
                               ("header_bytes", _HEADER[:18] + b"\2\2" + _HEADER[20:]),
                               ("sidecar", "-journal"), ("sidecar", "-wal"), ("sidecar", "-shm")):
                with self.subTest(key=key, value=value):
                    api = _NativeShape()
                    setattr(api, key, value)
                    with patch.object(app, "_take_selected", side_effect=lambda p, t, check: check()):
                        with self.assertRaises(ValueError):
                            app._windows_take(api.path, _THREAD, api)
                    self.assertFalse(api.handles)

    def test_ancestry_and_app_held_through_read_and_revalidates_before_return(self):
        api = _NativeShape()

        def take(path, thread, check):
            self.assertEqual((path, thread), (api.path, _THREAD))
            self.assertEqual(set(api.handles.values()),
                             {"C:\\", r"C:\work", r"C:\work\private", str(api.path)})
            check()
            api.id_after = b"new user replacement"
            check()
            self.fail("accepted changed App identity")

        with patch.object(app, "_take_selected", side_effect=take):
            with self.assertRaises(ValueError):
                app._windows_take(api.path, _THREAD, api)
        self.assertFalse(api.handles)


@unittest.skipUnless(os.name == "nt", "actual Windows NTFS fixture required")
class NativeWindowsAppTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory(prefix="app-read-proof-"))).resolve()
        self.proposed = self.home / "private"
        self.proposed.mkdir()
        native = app._AppNative()
        self.user = native.user_sid()
        self.icacls = Path(os.environ["SystemRoot"]) / "System32" / "icacls.exe"
        own = "*" + self.user
        self.command(self.proposed, "/setowner", own)
        self.command(self.proposed, "/grant:r", own + ":(OI)(CI)F")
        self.command(self.proposed, "/inheritance:r")
        self.path = self.proposed / "assistant.sqlite"

    def command(self, path, *args):
        self.assertTrue(path.is_relative_to(self.home) and path != self.home)
        status = subprocess.run([str(self.icacls), str(path), *args],
                                capture_output=True, check=False, timeout=10)
        self.assertEqual(status.returncode, 0, "test ACL setup failed")

    def seed(self):
        seed(self.path)
        self.command(self.path, "/setowner", "*" + self.user)

    def read(self):
        return app.preflight_selected_windows_app(enabled=True, confirmed=True,
                                                   app_path=self.path, thread=_THREAD)

    def test_native_live_directory_handle_excludes_delete_access(self):
        native = app._AppNative()
        raw = str(self.proposed)

        def probe():
            # Request DELETE access on our own empty directory, but do
            # not set delete-on-close, rename or change its attributes.
            handle = native._open(raw, 0x10000, 7, None, 3, 0x02200000, None)
            if handle in (None, app._INVALID_HANDLE):
                return app.C.get_last_error()
            native.close(handle)
            return 0

        self.assertEqual(probe(), 0)
        handle = native.open_directory(raw, read_acl=True)
        try:
            self.assertEqual(probe(), 32)  # ERROR_SHARING_VIOLATION
        finally:
            native.close(handle)
        self.assertEqual(probe(), 0)

    def test_native_never_creates_app_or_repairs_hot_state(self):
        self.assertIsNone(self.read())
        self.assertFalse(self.path.exists())
        self.seed()
        self.assertEqual(self.read(), expected())
        # A real read-only connection may create WAL sidecars if the profile
        # was not inspected first. Force persisted WAL with no live writer.
        with closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
        before = self.path.read_bytes()
        self.assertEqual(before[18:20], b"\2\2")
        self.assertEqual(list(self.proposed.iterdir()), [self.path])
        with patch.object(app.sqlite3, "connect", side_effect=AssertionError("opened WAL")):
            self.assertIsNone(self.read())
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.proposed.iterdir()), [self.path])

    def test_native_rejects_second_hardlink_and_preserves_selected_db(self):
        self.seed()
        self.assertEqual(self.read(), expected())
        hardlink = self.proposed / "another.sqlite"
        os.link(self.path, hardlink)
        self.assertIsNone(self.read())
        self.assertEqual(self.path.read_bytes(), hardlink.read_bytes())
        hardlink.unlink()
        self.assertEqual(self.read(), expected())


if __name__ == "__main__":
    unittest.main()
