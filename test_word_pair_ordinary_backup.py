"""Real loopback producer and SQLite copy; synthetic Windows reader boundary."""
from contextlib import closing
from dataclasses import asdict, fields
from hashlib import sha256
import sqlite3
import unittest
from unittest.mock import patch

from docx_evidence import read_docx
from mobile_windows_private_workspace import _APP
from record_word_pair import WORD_PAIR_TITLES
import test_windows_ordinary_backup as backup_fixture
from test_windows_ordinary_backup_chat_catalog import CatalogBoundary
import test_word_pair_workbench as producer_fixture
from windows_ordinary_backup import _MUST_BE_EMPTY, _schema
import windows_ordinary_backup_chat_catalog as catalog
from windows_ordinary_backup_chat_preview import BackupChatPreview
import windows_ordinary_backup_chat_projection as projection
from windows_ordinary_backup_preflight import _check_image, _validated_image, OrdinaryBackupSummary
from windows_ordinary_backup_schema import V1, V2, V3
from windows_ordinary_owned_runtime import OrdinaryBackupState


class WordPairOrdinaryBackup(unittest.TestCase):
    def test_real_word_pair_is_copied_but_not_projected_and_old_schema_still_reads(self):
        # Borrow fixture plumbing, not a second test. Production code starts
        # the ordinary listener, generates the Word files and copies on drain.
        backup = backup_fixture.OrdinaryBackupAcceptance()
        self.addCleanup(backup.doCleanups)
        backup.setUp()
        producer = producer_fixture.WordPairWorkbench()
        history = {}
        with (patch("server.ask_model", side_effect=AssertionError("no model")) as work_model,
              patch("assistant_api.AssistantAPI._model_response", side_effect=AssertionError("no model")) as chat_model,
              backup.running() as (app, client)):
            owner, decoy = backup.create_pair(client)
            key, manifest = producer.batch(client.port, owner)
            for slot in range(len(manifest)):
                producer.upload(client.port, key, slot)
            producer.result(client.port, key)
            self.assertEqual(producer.links(client.port, owner),
                             [{"task_id": key, "state": "complete", "inline": True, "word_pair": True}])
            self.assertEqual(producer.links(client.port, decoy), [])
            payloads = []
            for slot in (1, 2):
                status, blob, _ = producer.slot(client.port, owner, key, slot)
                self.assertEqual(status, 200)
                payloads.append(blob)
                self.assertEqual(producer.slot(client.port, decoy, key, slot)[0], 404)
            self.assertNotEqual(*payloads)
            self.assertEqual(tuple(read_docx(blob)[0] for blob in payloads), WORD_PAIR_TITLES)
            for ident in (owner, decoy):
                history[ident] = client.request(f"{backup.endpoint}/{ident}")["messages"]
            before_close = backup.original_snapshot()
            self.assertTrue(app.request_backup_and_close(backup.leaf, confirmed=True))
        work_model.assert_not_called()
        chat_model.assert_not_called()
        self.assertIs(app.backup_state, OrdinaryBackupState.COPIED)
        self.assertTrue(app.closed_and_stopped())
        self.assertEqual(backup.original_snapshot(), before_close)

        copy_file = backup.vendor / backup.leaf / _APP
        self.assertEqual(set(copy_file.parent.iterdir()), {copy_file})
        with backup.database(copy_file) as copied:
            # Privileged fixture inspection only: assert the *two downloaded*
            # packages survived the producer, SQLite snapshot and close.
            self.assertEqual(_schema(copied), V3)
            self.assertEqual(copied.execute(
                "SELECT task_id,assistant_thread_id,first,second FROM workbench_word_pairs"
            ).fetchall(), [(key, owner, *payloads)])
            self.assertTrue(all(copied.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() is None
                                for table in _MUST_BE_EMPTY))
        image, stat = copy_file.read_bytes(), copy_file.stat()
        self.assert_history_only(image, history, backup.title, key)
        # The projection connection must also *deny* these reads if later
        # code tries them. The test above already proves the rows do exist.
        with _validated_image(image, lambda: None) as read:
            projection._project_rows(read, (owner,), lambda: None)
            for query in ("SELECT first,second FROM main.workbench_word_pairs",
                          "SELECT task_id FROM main.workbench_chat_task_links",
                          "SELECT content FROM main.files"):
                with self.assertRaises(sqlite3.DatabaseError) as denied:
                    read.execute(query)
                self.assertEqual(denied.exception.sqlite_errorcode, sqlite3.SQLITE_AUTH)

        # Simulate only the exact historical schema delta, in memory. No
        # restore, startup, migration or change to the produced V3 image.
        with closing(sqlite3.connect(":memory:")) as legacy:
            legacy.deserialize(image)
            legacy.execute("DROP TABLE assistant_native_turn_origins")
            self.assertEqual(_schema(legacy), V2)
            self.assert_history_only(legacy.serialize(), history, backup.title, key)
            legacy.execute("DROP TABLE workbench_word_pairs")
            self.assertEqual(_schema(legacy), V1)
            self.assert_history_only(legacy.serialize(), history, backup.title, key)
            legacy.execute("CREATE TABLE workbench_word_pairs(task_id TEXT PRIMARY KEY, first BLOB)")
            malformed = legacy.serialize()
        with self.assertRaisesRegex(ValueError, "unsupported ordinary schema"):
            _check_image(malformed, lambda: None)
        self.assertIsNone(CatalogBoundary(self, malformed).inventory())
        self.assertEqual(set(copy_file.parent.iterdir()), {copy_file})
        self.assertEqual((copy_file.stat().st_ino, copy_file.stat().st_mtime_ns), (stat.st_ino, stat.st_mtime_ns))
        self.assertEqual(sha256(copy_file.read_bytes()).digest(), sha256(image).digest())
        self.assertEqual(backup.original_snapshot(), before_close)

    def assert_history_only(self, image, history, title, task_id):
        self.assertEqual(_check_image(image, lambda: None),
                         OrdinaryBackupSummary(len(history), sum(map(len, history.values()))))

        def observe(authorize, reads):
            def audit(action, table, column, schema, context):
                if action == sqlite3.SQLITE_READ:
                    reads.add((table, column.lower()))
                return authorize(action, table, column, schema, context)

            return audit

        # Whole-image integrity validation can examine the database. The
        # catalog and projected row queries after that must not read data
        # from outputs, task links, unrelated files, receipts or memory.
        reads = set()
        with patch.object(catalog, "_authorize_catalog", observe(catalog._authorize_catalog, reads)):
            page = CatalogBoundary(self, image).inventory()
        self.assertIsNotNone(page)
        self.assertFalse(page.has_more)
        self.assertCountEqual([(r.id, r.title, r.message_count) for r in page.rows],
                              [(ident, title, len(messages)) for ident, messages in history.items()])
        self.assertEqual(tuple(f.name for f in fields(page.rows[0])), ("id", "title", "created_at", "message_count"))
        self.assertEqual(reads, {("assistant_threads", f) for f in ("rowid", "id", "title", "created_at")}
                         | {("assistant_messages", "thread_id")})
        for ident, messages in history.items():
            reads.clear()
            with patch.object(projection, "_authorize", observe(projection._authorize, reads)):
                selected = CatalogBoundary(self, image).project(page, ident)
            self.assertIsNotNone(selected)
            self.assertEqual({tbl for tbl, _ in reads}, {"assistant_threads", "assistant_messages"})
            self.assertEqual([r.id for r in selected.threads], [ident])
            self.assertEqual([(r.id, r.thread_id, r.role, r.text, r.created_at) for r in selected.messages],
                             [(m["id"], ident, m["role"], m["text"], m["created_at"]) for m in messages])
            preview = BackupChatPreview()
            ticket = preview.begin("backup-staging", (ident,), confirmed=True)
            self.assertTrue(preview.finish(ticket, selected))
            self.assertEqual(preview.view.selected_id, ident)
            self.assertEqual([m.text for m in preview.view.messages], [m["text"] for m in messages])
            public = repr(asdict(preview.view))
            for marker in (task_id, "word-results", "workbench_word_pairs", *WORD_PAIR_TITLES):
                self.assertNotIn(marker, public)
