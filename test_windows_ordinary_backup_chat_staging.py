"""Synthetic staging through real validation, SQL and final review, no disk DB.

Only the Windows filesystem/native operations are simulated here. There is
no runner, renderer, user profile, on-disk backup or fresh SQLite destination.
"""
from contextlib import contextmanager
from dataclasses import fields
from pathlib import PureWindowsPath
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import windows_ordinary_backup_chat_projection as projection
import windows_ordinary_backup_preflight as preflight
from test_windows_ordinary_backup_chat_projection import (
    _BODY, _DECOY, _EARLY, _FIRST, _LATE, _MSGS, _PICK, _SECOND, _TITLE, _fixture,
)


_PROFILE = PureWindowsPath(r"C:\Users\Synthetic\AppData\Local")
_VENDOR = _PROFILE / "Dottttt"
_LEAF = "backup-staging"
_DIRECTORY = _VENDOR / _LEAF
_MAIN = _DIRECTORY / "assistant.sqlite"
_SID = "S-1-5-21-1"
_VOLUME = 17


class MemoryBoundary:
    """In-memory file observations, never opens a file or substitutes SQL."""

    def __init__(self, test, image, fault=None):
        self.test, self.image, self.fault = test, image, fault
        self.events = []
        self.paths = {}
        self.parents = set()
        self.engine_closed = False

    @contextmanager
    def parent(self, api, path, *, checked_close, create_right):
        self.test.assertIs(api, self)
        self.test.assertIn(path, (_PROFILE, _VENDOR))
        self.test.assertEqual((checked_close, create_right), (True, 4))
        self.parents.add(path)

        def review():
            self.test.assertEqual(self.parents, {_PROFILE, _VENDOR})
            if self.engine_closed:
                self.events.append(("final-parent", path))

        try:
            yield _SID, _VOLUME, review
        finally:
            self.parents.remove(path)
            self.events.append(("released-parent", path))

    @contextmanager
    def scan(self, path):
        self.test.assertEqual(path, _DIRECTORY)
        self.test.assertEqual(self.parents, {_PROFILE, _VENDOR})
        self.test.assertIn(_DIRECTORY, self.paths.values())
        entries = [SimpleNamespace(name=_MAIN.name)]
        if self.engine_closed:
            self.events.append("final-scan")
            if self.fault == "late-companion":
                entries.append(SimpleNamespace(name="assistant.sqlite-wal"))
        yield iter(entries)

    def open_directory(self, path, *, read_acl):
        self.test.assertEqual((path, read_acl), (str(_DIRECTORY), True))
        return self.open_once(1, _DIRECTORY)

    def open_selected(self, path):
        self.test.assertEqual(path, str(_MAIN))
        return self.open_once(2, _MAIN)

    def open_once(self, handle, path):
        self.test.assertNotIn(handle, self.paths)
        self.paths[handle] = path
        return handle

    def info(self, handle):
        return (0x10 if self.paths[handle] == _DIRECTORY else 0, 1)

    def final(self, handle):
        return "\\\\?\\" + str(self.paths[handle])

    def identity(self, handle):
        file_id = handle
        if self.engine_closed and self.paths[handle] == _MAIN:
            self.events.append("final-file-id")
            if self.fault == "late-file-id":
                file_id += 10
        return _VOLUME, bytes([file_id]) * 16

    def sddl(self, handle):
        flags = "OICI" if self.paths[handle] == _DIRECTORY else ""
        return f"O:{_SID}D:P(A;{flags};FA;;;{_SID})"

    def read_image(self, handle, check_time):
        check_time()
        self.test.assertEqual(self.paths, {1: _DIRECTORY, 2: _MAIN})
        self.test.assertEqual(self.parents, {_PROFILE, _VENDOR})
        self.events.append("read")
        return self.image

    def close(self, handle):
        path = self.paths.pop(handle)
        self.events.append(("closed", path))
        if path == _MAIN and self.fault == "native-close":
            raise OSError("synthetic native close did not report success")
        return True

    def project(self):
        connect = sqlite3.connect
        boundary = self

        class TrackedConnection(sqlite3.Connection):
            def close(self):
                super().close()
                boundary.test.assertFalse(boundary.engine_closed)
                boundary.engine_closed = True
                boundary.events.append("sqlite-closed")
                if boundary.fault == "sqlite-close":
                    raise sqlite3.OperationalError("synthetic SQLite close error")

        def only_memory(path, **kwargs):
            self.test.assertEqual(path, ":memory:")
            self.test.assertEqual(self.paths, {1: _DIRECTORY, 2: _MAIN})
            self.events.append("sqlite-memory")
            return connect(path, factory=TrackedConnection, **kwargs)

        with (patch.object(projection, "os", SimpleNamespace(name="nt")),
              patch.object(projection, "_BackupReader", return_value=self),
              patch.object(projection, "_local_vendor", return_value=_VENDOR),
              patch.object(preflight, "os", SimpleNamespace(scandir=self.scan)),
              patch.object(preflight, "_held_creation_parent", new=self.parent),
              patch.object(preflight, "_held_vendor", new=self.parent),
              patch.object(sqlite3, "connect", side_effect=only_memory) as memory):
            staged = projection.project_selected_ordinary_backup_chats(_LEAF, _PICK, confirmed=True)
        self.events.append("caller-return")
        memory.assert_called_once_with(":memory:", isolation_level=None)
        self.test.assertEqual(self.paths, {})
        self.test.assertEqual(self.parents, set())
        return staged


class BackupChatStaging(unittest.TestCase):
    def assert_staged_chat(self, staged):
        self.assertIsNotNone(staged)
        self.assertEqual(tuple(field.name for field in fields(staged)), ("threads", "messages"))
        self.assertEqual(tuple((row.rowid, row.id, row.title, row.created_at) for row in staged.threads), (
            (3, _FIRST, _TITLE, _LATE), (23, _SECOND, _TITLE, _EARLY),
        ))
        self.assertEqual(tuple((row.rowid, row.id, row.thread_id, row.role, row.text, row.created_at)
                               for row in staged.messages), (
            (7, _MSGS[0], _FIRST, "user", _BODY, _LATE),
            (11, _MSGS[1], _SECOND, "user", "只在第二条里", _EARLY),
            (33, _MSGS[3], _FIRST, "assistant", "这是更晚插入的重复时间", _EARLY),
        ))
        grouped = {thread.id: tuple(m.id for m in staged.messages if m.thread_id == thread.id)
                   for thread in staged.threads}
        self.assertEqual(grouped, {_FIRST: (_MSGS[0], _MSGS[3]), _SECOND: (_MSGS[1],)})
        self.assertNotIn(_DECOY, grouped)

    def test_fresh_exact_stage_only_appears_after_real_final_review_and_close(self):
        image = _fixture()
        source = MemoryBoundary(self, image)
        staged = source.project()
        self.assert_staged_chat(staged)
        self.assertEqual(source.events, [
            "read", "sqlite-memory", "sqlite-closed", ("final-parent", _PROFILE), ("final-parent", _VENDOR),
            "final-file-id", "final-scan", ("closed", _MAIN), ("closed", _DIRECTORY),
            ("released-parent", _VENDOR), ("released-parent", _PROFILE), "caller-return",
        ])

        again = MemoryBoundary(self, image).project()
        self.assertEqual(staged, again)
        for rows, fresh_rows in ((staged.threads, again.threads), (staged.messages, again.messages)):
            self.assertIsNot(rows, fresh_rows)
            self.assertTrue(all(row is not fresh for row, fresh in zip(rows, fresh_rows)))

    def test_malformed_final_selected_message_does_not_deliver_valid_prefix(self):
        def mutate(db):
            db.execute("UPDATE assistant_messages SET role='system' WHERE id=?", (_MSGS[3],))

        source = MemoryBoundary(self, _fixture(mutate))
        # Count real row construction, without changing the returned row type.
        with patch.object(projection, "_ChatMessage", wraps=projection._ChatMessage) as make_row:
            self.assertIsNone(source.project())
            self.assertEqual([call.args[1] for call in make_row.call_args_list], [_MSGS[0], _MSGS[1]])
        self.assertIn("sqlite-closed", source.events)
        self.assertNotIn("final-file-id", source.events)
        self.assert_staged_chat(MemoryBoundary(self, _fixture()).project())

    def test_failures_after_sql_never_deliver_staged_rows(self):
        image = _fixture()
        tails = {
            "late-file-id": ["final-file-id"],
            "late-companion": ["final-file-id", "final-scan"],
            "sqlite-close": [],
            "native-close": ["final-file-id", "final-scan"],
        }
        for fault, expected in tails.items():
            with self.subTest(fault=fault):
                source = MemoryBoundary(self, image, fault)
                with patch.object(projection, "_project_rows", wraps=projection._project_rows) as real_sql:
                    self.assertIsNone(source.project())
                real_sql.assert_called_once()
                self.assertEqual([event for event in source.events if event in ("final-file-id", "final-scan")],
                                 expected)
                self.assertEqual(source.events[-5:], [
                    ("closed", _MAIN), ("closed", _DIRECTORY),
                    ("released-parent", _VENDOR), ("released-parent", _PROFILE), "caller-return",
                ])
        self.assert_staged_chat(MemoryBoundary(self, image).project())


if __name__ == "__main__":
    unittest.main()
