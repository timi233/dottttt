"""Read-only current snapshot: no user profile, socket, provider or migration."""
from contextlib import closing
import ctypes as C
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import ssl
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic_ns
import unittest
from unittest.mock import patch

from assistant_store import AssistantStore
from mobile_windows_private_acl import _INVALID_HANDLE
import mobile_windows_private_workspace as creation
import server
import test_windows_private_workspace_creation as provision
import windows_current_private_inspection as reader


def _populate(app):
    with closing(AssistantStore(app)) as store:
        selected = store.new_thread("同名本机记录")
        other = store.new_thread("同名本机记录")
        stored = store.append(selected["id"], "user", "  精确原文\n   ")
        store.append(other["id"], "user", "不同对话，不应读出")
        return selected["id"], other["id"], stored


def _manifest(folder):
    return {path.name: path.read_bytes() for path in folder.iterdir()}


class PortableInspection(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory(prefix="current-inspect-"))).resolve()
        self.app, self.lease = self.home / creation._APP, self.home / creation._LEASE
        self.app.touch()
        self.lease.touch()
        creation._initialize_pair(self.app, self.lease, lambda: None)
        self.selected, self.other, self.note = _populate(self.app)
        for target, name in ((socket, "socket"), (socket, "create_connection"), (ssl, "SSLContext"),
                             (server, "serve"), (server, "ask_model")):
            self.enterContext(patch.object(target, name, side_effect=AssertionError("outside fixture")))

    def _read(self, selected=None):
        return reader._read_snapshot(self.app, self.lease, lambda: None,
                                     monotonic_ns() + 2_000_000_000, selected)

    def test_exact_immutable_readback_no_writes_and_connection_already_closed(self):
        connect, conns, statements = sqlite3.connect, [], []
        before = _manifest(self.home)

        def tracked(*args, **kw):
            self.assertTrue(args[0].endswith("?mode=ro"))
            self.assertEqual((kw["timeout"], kw["uri"]), (0, True))
            db = connect(*args, **kw)
            conns.append(db)
            db.set_trace_callback(statements.append)
            return db

        with patch.object(sqlite3, "connect", tracked), \
                patch.object(AssistantStore, "__init__", side_effect=AssertionError("store initialization")):
            index = self._read()
            self.assertEqual({row.id for row in index.threads}, {self.selected, self.other})
            exact = self._read(self.selected)
        self.assertEqual(exact.thread.id, self.selected)
        self.assertEqual(exact.messages, (reader.CurrentMessage(self.note["id"], self.note["text"]),))
        self.assertEqual(len(conns), 2)
        self.assertEqual(statements.count("PRAGMA temp_store=MEMORY"), 2)
        for db in conns:
            with self.assertRaises(sqlite3.ProgrammingError):
                _ = db.in_transaction
        self.assertEqual(before, _manifest(self.home))
        self.assertFalse(any(term in sql.upper() for sql in statements
                             for term in ("UPDATE ", "DELETE ", "INSERT ", "CREATE ", "REINDEX ", "VACUUM ")))

    def test_marker_copy_mismatch_and_virtual_projection_do_not_read_content(self):
        live = sqlite3.connect
        for db_path, sql in ((self.lease, "UPDATE private_workspace_marker SET marker=zeroblob(16)"),
                             (self.app, "DROP TABLE assistant_messages")):
            with closing(live(db_path, isolation_level=None)) as db:
                if db_path == self.app:
                    db.execute("DROP TABLE assistant_messages")
                    db.execute("CREATE VIEW assistant_messages AS SELECT * FROM assistant_threads")
                else:
                    db.execute(sql)
            queries = []

            def plot(*args, **opts):
                db = live(*args, **opts)
                db.set_trace_callback(queries.append)
                return db

            with patch.object(sqlite3, "connect", plot), self.assertRaises(ValueError):
                self._read(self.selected)
            self.assertFalse(any("FROM main.assistant_threads" in q or "FROM main.assistant_messages" in q
                                 for q in queries))
            # Repair synthetic marker for the next independently corrupted fixture only.
            if db_path == self.lease:
                with closing(live(self.app)) as app, closing(live(self.lease, isolation_level=None)) as lease:
                    marker = app.execute("SELECT marker FROM private_workspace_marker").fetchone()[0]
                    lease.execute("UPDATE private_workspace_marker SET marker=?", (marker,))

    def test_schema_collation_cannot_expand_the_exact_stored_roles(self):
        with closing(sqlite3.connect(self.lease, isolation_level=None)) as db:
            marker = db.execute("SELECT marker FROM private_workspace_marker").fetchone()[0]
            db.execute("DROP TABLE private_workspace_marker")
            db.execute("CREATE TABLE private_workspace_marker (version INTEGER PRIMARY KEY,"
                       "marker BLOB NOT NULL, role TEXT COLLATE NOCASE NOT NULL)")
            db.execute("INSERT INTO private_workspace_marker VALUES(1, ?, 'LEASE')", (marker,))
            with self.assertRaises(ValueError):
                self._read(self.selected)
            db.execute("UPDATE private_workspace_marker SET role='lease'")
        self.assertEqual(self._read(self.selected).messages[0].text, self.note["text"])

        for collation, role in (("NOCASE", "USER"), ("RTRIM", "user ")):
            with self.subTest(collation=collation), closing(sqlite3.connect(self.app, isolation_level=None)) as db:
                db.execute("DROP TABLE assistant_messages")
                db.execute(f"""CREATE TABLE assistant_messages (id TEXT PRIMARY KEY, thread_id TEXT NOT NULL,
                           role TEXT COLLATE {collation} NOT NULL, text TEXT NOT NULL, created_at TEXT NOT NULL)""")
                db.execute("INSERT INTO assistant_messages VALUES(?,?,?,?,?)",
                           (self.note["id"], self.selected, role, "not a verified user role", "2020-01-01"))
                with self.assertRaises(ValueError):
                    self._read(self.selected)
                db.execute("UPDATE assistant_messages SET role='user'")
            self.assertEqual(self._read(self.selected).messages[0].text, "not a verified user role")

    def test_overflow_and_unconfirmed_inputs_have_no_result(self):
        with patch.object(reader, "_MAX_THREADS", 1), self.assertRaises(ValueError):
            self._read()
        with patch.object(reader, "_MAX_MESSAGES", 0), self.assertRaises(ValueError):
            self._read(self.selected)
        with patch.object(reader, "_local_vendor", side_effect=AssertionError("no lookup")):
            for consent in (False, None, 1, "created_local_only"):
                self.assertIsNone(reader.inspect_current_windows_private_workspace(confirmed=consent))
            self.assertIsNone(reader.inspect_current_windows_private_workspace(
                confirmed=True, conversation_id="../../ordinary"))
            with self.assertRaises(TypeError):
                reader.inspect_current_windows_private_workspace(confirmed=True, path=self.app)

    def test_header_requires_bounded_whole_rollback_pages(self):
        header = self.app.read_bytes()[:100]
        size = self.app.stat().st_size
        self.assertTrue(reader._header_ok(size, header))
        self.assertFalse(reader._header_ok(size+1, header))
        self.assertFalse(reader._header_ok(reader._MAX_FILE+len(header), header))
        self.assertFalse(reader._header_ok(size, header[:18] + b"\2\2" + header[20:]))
        self.assertFalse(reader._header_ok(size, header[:16] + b"\3\0" + header[18:]))


@unittest.skipUnless(os.name == "nt", "needs actual fixed NTFS")
class NativeCurrentInspection(unittest.TestCase):
    def setUp(self):
        provision.NativeWindowsFreshCreation.setUp(self)
        self.app, self.lease = self.slot / creation._APP, self.slot / creation._LEASE
        self.assertEqual(creation.create_windows_private_workspace(confirmed=True), "created_local_only")
        self.selected, self.other, self.note = _populate(self.app)
        for target, name in ((socket, "create_connection"), (socket, "getaddrinfo"),
                             (ssl, "SSLContext"), (server, "ask_model"), (server, "serve")):
            self.enterContext(patch.object(target, name, side_effect=AssertionError("outside fixture")))

    def _read(self, key=None):
        return reader.inspect_current_windows_private_workspace(confirmed=True, conversation_id=key)

    def _open_write(self, path):
        # Passive share test only. Never write through these handles.
        return self.api._open(str(path), 0xC0000000, 7, None, 3, 0x00200000, None)

    def _deny_before_sql(self):
        with patch.object(sqlite3, "connect", side_effect=AssertionError("must deny before SQLite")):
            self.assertIsNone(self._read(self.selected))

    def test_native_reader_guard_and_real_readonly_attach_coexist(self):
        physical = _manifest(self.slot)
        read = reader._read_snapshot
        observed = []

        def guarded(*args):
            for file in (self.app, self.lease):
                h = self._open_write(file)
                err = None if h not in (None, _INVALID_HANDLE) else C.get_last_error()
                if err is None:
                    self.api.close(h)
                self.assertEqual(err, 32)
                observed.append(err)
            return read(*args)

        with patch.object(reader, "_read_snapshot", guarded), \
                patch.object(AssistantStore, "__init__", side_effect=AssertionError("constructor prohibited")), \
                patch.object(server, "Workbench", side_effect=AssertionError("lease must never be taken")):
            catalog = self._read()
            result = self._read(self.selected)
        self.assertIs(type(catalog), reader.CurrentCatalog)
        self.assertEqual({item.id for item in catalog.threads}, {self.selected, self.other})
        self.assertIs(type(result), reader.CurrentConversation)
        self.assertEqual(result.thread.id, self.selected)
        self.assertEqual(result.messages, (reader.CurrentMessage(self.note["id"], self.note["text"]),))
        self.assertEqual(observed, [32, 32, 32, 32])
        self.assertEqual(physical, _manifest(self.slot))
        for file in (self.app, self.lease):
            h = self._open_write(file)
            self.assertNotIn(h, (None, _INVALID_HANDLE))
            self.assertTrue(self.api.close(h))

    def test_existing_native_writable_app_or_lease_handle_refuses_before_sqlite(self):
        physical = _manifest(self.slot)
        for file in (self.app, self.lease):
            with self.subTest(file=file.name):
                h = self._open_write(file)
                self.assertNotIn(h, (None, _INVALID_HANDLE))
                try:
                    self._deny_before_sql()
                finally:
                    self.assertTrue(self.api.close(h))
        self.assertEqual(physical, _manifest(self.slot))

    def test_real_live_workbench_sqlite_owner_refuses_before_sqlite_even_without_sidecar(self):
        physical = _manifest(self.slot)
        with closing(server.Workbench(self.app)) as active:
            self.assertTrue(active.owner.in_transaction)
            self.assertEqual(set(_manifest(self.slot)), {creation._APP, creation._LEASE})
            self._deny_before_sql()
        after = _manifest(self.slot)
        self.assertEqual(physical[creation._LEASE], after[creation._LEASE])
        self.assertIs(type(self._read(self.selected)), reader.CurrentConversation)

    def test_sidecar_unknown_entry_hardlink_and_wal_header_refuse_before_sqlite(self):
        for name in (creation._APP + "-journal", creation._LEASE + "-shm", "unreviewed.file"):
            stranger = self.slot / name
            stranger.write_bytes(b"never open")
            self._deny_before_sql()
            self.assertEqual(stranger.read_bytes(), b"never open")
            stranger.unlink()
        elsewhere = self.vendor / "additional-hardlink"
        os.link(self.app, elsewhere)
        self._deny_before_sql()
        elsewhere.unlink()
        content = self.app.read_bytes()
        self.app.write_bytes(content[:18] + b"\2\2" + content[20:])
        self._deny_before_sql()
        self.app.write_bytes(content)
        self.assertIs(type(self._read(self.selected)), reader.CurrentConversation)

    def test_wrong_knownfolder_or_foreign_leaf_acl_denies_without_fallback(self):
        with patch.dict(os.environ, {"LOCALAPPDATA": str(self.home)}):
            self._deny_before_sql()
        icacls = Path(os.environ["SystemRoot"]) / "System32" / "icacls.exe"
        result = subprocess.run([str(icacls), str(self.app), "/grant:r", "*S-1-1-0:(R)"],
                                capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, "could not provision test-only foreign ACL")
        self._deny_before_sql()

    def test_replacement_before_fresh_selection_is_current_not_previous_identity(self):
        original = self.vendor / "prior-synthetic-contents"
        self.slot.rename(original)
        sid = self.api.user_sid()
        self.api.create_directory(str(self.slot), sid)
        for path in (self.app, self.lease):
            self.api.close(self.api.create_file(str(path), sid))
            shutil.copyfile(original / path.name, path)
        self.assertEqual(_manifest(original), _manifest(self.slot))
        # Fresh explicit selection is current-contents only. It cannot make
        # this copy the previously owned object or issue a writable permit.
        result = self._read(self.selected)
        self.assertEqual(result.messages[0].id, self.note["id"])
        self.assertFalse(hasattr(result, "path"))
        self.assertFalse(hasattr(result, "grant"))
