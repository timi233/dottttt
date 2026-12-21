"""Synthetic NTFS observations; real SQLite and native-control flow."""
from contextlib import contextmanager
from dataclasses import fields, replace
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import windows_ordinary_backup_chat_catalog as catalog
import windows_ordinary_backup_preflight as preflight
from test_windows_ordinary_backup_chat_projection import (
    _BODY, _DECOY, _EARLY, _FIRST, _LATE, _MSGS, _SECOND, _TITLE, _fixture,
)
from test_windows_ordinary_backup_chat_staging import (
    MemoryBoundary, _LEAF, _MAIN, _PROFILE, _VENDOR, _VOLUME,
)
from windows_ordinary_backup_chat_projection import _ChatProjection


class CatalogBoundary(MemoryBoundary):
    def __init__(self, test, image, fault=None, *, change=None):
        super().__init__(test, image, fault)
        self.change = change
        self.known_handle, self.vendor_handle = 3, 4

    @contextmanager
    def parent(self, api, path, *, checked_close, create_right, include_parent_handle):
        self.test.assertIs(include_parent_handle, True)
        with super().parent(api, path, checked_close=checked_close, create_right=create_right) as observed:
            yield (*observed, self.known_handle if path == _PROFILE else self.vendor_handle)

    def identity(self, handle):
        if handle in (self.known_handle, self.vendor_handle):
            path = _PROFILE if handle == self.known_handle else _VENDOR
            self.test.assertIn(path, self.parents)
            number = handle + (10 if self.change == path else 0)
            return _VOLUME, bytes([number]) * 16
        original = super().identity(handle)
        if self.paths[handle] == self.change:
            return original[0], bytes([handle + 10]) * 16
        return original

    @contextmanager
    def native(self):
        with (patch.object(catalog, "os", SimpleNamespace(name="nt")),
              patch.object(catalog, "_BackupReader", return_value=self),
              patch.object(catalog, "_local_vendor", return_value=_VENDOR),
              patch.object(preflight, "os", SimpleNamespace(scandir=self.scan)),
              patch.object(preflight, "_held_creation_parent", new=self.parent),
              patch.object(preflight, "_held_vendor", new=self.parent)):
            yield
        self.test.assertEqual((self.paths, self.parents), ({}, set()))

    def _run(self, invoke, *, expect_sql=True):
        connect, boundary = sqlite3.connect, self

        class TrackedConnection(sqlite3.Connection):
            def close(self):
                super().close()
                boundary.engine_closed = True
                boundary.events.append("sqlite-closed")
                if boundary.fault == "sqlite-close":
                    raise sqlite3.OperationalError("synthetic SQLite close error")

        def only_memory(path, **kwargs):
            self.test.assertEqual(path, ":memory:")
            self.test.assertEqual(self.parents, {_PROFILE, _VENDOR})
            return connect(path, factory=TrackedConnection, **kwargs)

        with (self.native(), patch.object(sqlite3, "connect", side_effect=only_memory) as memory):
            result = invoke()
        if expect_sql:
            memory.assert_called_once_with(":memory:", isolation_level=None)
        else:
            memory.assert_not_called()
        return result

    def inventory(self):
        return self._run(lambda: catalog.catalog_selected_backup(_LEAF, confirmed=True))

    def project(self, page, ident, *, confirmed=True, expect_sql=True):
        return self._run(lambda: catalog.project_catalog_selection(page, ident, confirmed=confirmed),
                         expect_sql=expect_sql)


class BackupCatalogTests(unittest.TestCase):
    def test_one_explicit_catalog_uses_exact_same_title_id_and_only_metadata(self):
        real = catalog._authorize_catalog
        access = []

        def observed(action, table, column, schema, context):
            if action == sqlite3.SQLITE_READ:
                access.append((table, column))
            return real(action, table, column, schema, context)

        source = CatalogBoundary(self, _fixture())
        with patch.object(catalog, "_authorize_catalog", observed):
            page = source.inventory()
        self.assertEqual([(row.id, row.title, row.created_at, row.message_count) for row in page.rows], [
            (_SECOND, _TITLE, _EARLY, 1), (_DECOY, _TITLE, _EARLY, 1), (_FIRST, _TITLE, _LATE, 2),
        ])
        self.assertFalse(page.has_more)
        self.assertEqual(tuple(f.name for f in fields(page.rows[0])), ("id", "title", "created_at", "message_count"))
        self.assertEqual({col for table, col in access if table == "assistant_messages"}, {"thread_id"})
        self.assertEqual({table for table, _ in access}, {"assistant_threads", "assistant_messages"})
        self.assertNotIn(_TITLE, repr(page))
        self.assertEqual(source.events[-5:], ["final-scan", ("closed", _MAIN),
                         ("closed", _MAIN.parent), ("released-parent", _VENDOR), ("released-parent", _PROFILE)])

    def test_exact_same_catalog_can_project_one_id_in_memory_but_never_other(self):
        image = _fixture()
        page = CatalogBoundary(self, image).inventory()
        for ident, text in ((_SECOND, "只在第二条里"), (_DECOY, "不选择就不投影")):
            boundary = CatalogBoundary(self, image)
            # Prove Win32 HANDLE values are not cross-round-trip identities.
            boundary.known_handle, boundary.vendor_handle = 33, 44
            old_identity = boundary.identity
            boundary.identity = lambda h: (_VOLUME, bytes([3 if h == 33 else 4]) * 16) if h in (
                33, 44) else old_identity(h)
            rows = boundary.project(page, ident)
            self.assertIs(type(rows), _ChatProjection)
            self.assertEqual([t.id for t in rows.threads], [ident])
            self.assertEqual([(m.thread_id, m.text) for m in rows.messages], [(ident, text)])
            self.assertEqual(boundary.events[-6:], ["final-file-id", "final-scan", ("closed", _MAIN),
                             ("closed", _MAIN.parent), ("released-parent", _VENDOR), ("released-parent", _PROFILE)])

    def test_reopen_refuses_same_file_with_different_bytes_and_identical_bytes_at_other_ids(self):
        image = _fixture()
        page = CatalogBoundary(self, image).inventory()
        changed = _fixture(lambda db: db.execute("UPDATE assistant_messages SET text=? WHERE id=?",
                                                  (_BODY.replace("第", "另"), _MSGS[0])))
        self.assertEqual(len(changed), len(image))
        self.assertNotEqual(changed, image)
        for candidate, replaced in ((changed, None), (image, _MAIN), (image, _MAIN.parent),
                                     (image, _PROFILE), (image, _VENDOR)):
            with self.subTest(replaced=replaced):
                boundary = CatalogBoundary(self, candidate, change=replaced)
                self.assertIsNone(boundary.project(page, _FIRST, expect_sql=False))

    def test_refusal_before_native_resolution_for_no_consent_unsafe_name_or_foreign_row(self):
        with (patch.object(catalog, "os", SimpleNamespace(name="nt")),
              patch.object(catalog, "_BackupReader") as native):
            for leaf, yes in ((_LEAF, False), (_LEAF, 1), (None, True),
                              ("../backup-staging", True), ("C:\\\\backup-staging", True)):
                self.assertIsNone(catalog.catalog_selected_backup(leaf, confirmed=yes))
        native.assert_not_called()
        page = CatalogBoundary(self, _fixture()).inventory()
        duplicated = replace(page, rows=(page.rows[0], page.rows[0]))
        with (patch.object(catalog, "os", SimpleNamespace(name="nt")),
              patch.object(catalog, "_BackupReader") as native):
            for candidate, ident, yes in ((page, _FIRST, False), (page, _FIRST, 1),
                                          (page, _TITLE, True), (page, "9" * 32, True),
                                          (duplicated, page.rows[0].id, True)):
                self.assertIsNone(catalog.project_catalog_selection(candidate, ident, confirmed=yes))
        native.assert_not_called()
        with (patch.object(catalog, "_held_selected_snapshot") as hold,
              self.assertRaisesRegex(ValueError, "no exact catalog choice")):
            with catalog._held_catalog_selection(None, _VENDOR, page, "9" * 32, confirmed=True):
                self.fail("unknown ID")
        hold.assert_not_called()
        with (patch.object(catalog, "_held_selected_snapshot") as hold,
              self.assertRaisesRegex(ValueError, "no exact catalog choice")):
            with catalog._held_catalog_selection(None, _VENDOR, page, _FIRST):
                self.fail("previous inventory does not confirm the second read")
        hold.assert_not_called()

    def test_missing_body_and_limit_are_distinct_from_an_invalid_or_empty_catalog(self):
        def append(db):
            db.executemany("INSERT INTO assistant_threads(id,title,created_at) VALUES(?,?,?)",
                           ((f"{i:032x}", _TITLE, _EARLY) for i in range(18)))

        page = CatalogBoundary(self, _fixture(append)).inventory()
        self.assertTrue(page.has_more)
        self.assertEqual(len(page.rows), 16)
        self.assertEqual([r.id for r in page.rows], [f"{i:032x}" for i in reversed(range(2, 18))])
        self.assertEqual({r.message_count for r in page.rows}, {0})
        blank = CatalogBoundary(self, _fixture(append)).project(page, page.rows[0].id)
        self.assertEqual(([row.id for row in blank.threads], blank.messages), ([page.rows[0].id], ()))
        with self.assertRaisesRegex(ValueError, "no exact catalog choice"):
            with catalog._held_catalog_selection(None, _VENDOR, page, _DECOY, confirmed=True):
                self.fail("off-page ID is not selectable")

        def empty(db):
            for table in ("assistant_turn_operations", "assistant_messages", "assistant_threads"):
                db.execute(f"DELETE FROM {table}")

        none = CatalogBoundary(self, _fixture(empty)).inventory()
        self.assertEqual((none.rows, none.has_more), ((), False))
        invalid = _fixture(lambda db: db.execute("UPDATE assistant_threads SET title='' WHERE id=?", (_FIRST,)))
        self.assertIsNone(CatalogBoundary(self, invalid).inventory())

    def test_permission_limits_forbid_reading_message_body_even_in_validated_database(self):
        with preflight._validated_image(_fixture(), lambda: None) as db:
            self.assertEqual(len(catalog._catalog_rows(db, lambda: None)[0]), 3)
            for sql in ("SELECT text FROM main.assistant_messages",
                        "SELECT id FROM main.assistant_messages",
                        "SELECT text FROM main.assistant_reminders", "SELECT * FROM main.outbox"):
                with self.subTest(sql=sql), self.assertRaises(sqlite3.DatabaseError):
                    db.execute(sql).fetchall()

    def test_final_recheck_or_checked_close_failure_never_returns_any_rows(self):
        for fault in ("late-file-id", "late-companion", "sqlite-close", "native-close"):
            with self.subTest(fault=fault):
                boundary = CatalogBoundary(self, _fixture(), fault)
                self.assertIsNone(boundary.inventory())
                self.assertIn("sqlite-closed", boundary.events)
                self.assertEqual((boundary.paths, boundary.parents), ({}, set()))


    def test_typed_projection_does_not_escape_on_final_native_or_sqlite_failure(self):
        image = _fixture()
        page = CatalogBoundary(self, image).inventory()
        real = catalog._project_rows
        for fault in ("late-file-id", "late-companion", "sqlite-close", "native-close"):
            with self.subTest(fault=fault), patch.object(catalog, "_project_rows", wraps=real) as project:
                boundary = CatalogBoundary(self, image, fault)
                self.assertIsNone(boundary.project(page, _FIRST))
                project.assert_called_once()
                self.assertEqual(project.call_args.args[1], (_FIRST,))
                self.assertIn("sqlite-closed", boundary.events)
                self.assertEqual((boundary.paths, boundary.parents), ({}, set()))

    def test_selected_schema_rows_are_revalidated_no_partial_valid_prefix_or_false_count(self):
        def malformed(db):
            db.execute("UPDATE assistant_messages SET role='system' WHERE id=?", (_MSGS[3],))

        image = _fixture(malformed)
        page = CatalogBoundary(self, image).inventory()
        self.assertIsNotNone(page)  # Count-only listing does not inspect roles.
        self.assertIsNone(CatalogBoundary(self, image).project(page, _FIRST))

        image = _fixture()
        page = CatalogBoundary(self, image).inventory()
        wrong_count = replace(page, rows=tuple(replace(row, message_count=999) if row.id == _FIRST else row
                                                for row in page.rows))
        self.assertIsNone(CatalogBoundary(self, image).project(wrong_count, _FIRST))


if __name__ == "__main__":
    unittest.main()
