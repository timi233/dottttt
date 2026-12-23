"""Offline non-authoritative recovery: real SQLite, only synthetic plain text."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from assistant_store import AssistantStore
import inert_history_store as store
from ordinary_history_archive import encode_history
from windows_ordinary_backup_schema import V3
from windows_ordinary_backup_preflight import _validated_image


class InertHistoryStore(unittest.TestCase):
    DOC = encode_history("要复核的这段", [("user", "记住我？\n保留换行"), ("assistant", "仅供查看。")])
    EXPECTED = ("要复核的这段", (("user", "记住我？\n保留换行"), ("assistant", "仅供查看。")))

    def fresh(self):
        return self.enterContext(closing(store.new_inert_history_staging()))

    def save(self, db):
        store.save_inert_history(db, self.DOC, confirmed=True)

    def test_atomic_canonical_single_slot_no_live_messages_or_identity(self):
        db = self.fresh()
        before = db.serialize()
        self.assertEqual(store._inert_schema(db), V3)
        store.save_inert_history(db, self.DOC.rstrip() + b"  ", confirmed=True)
        self.assertEqual(store.read_inert_history(db), self.EXPECTED)
        self.assertEqual(db.execute("SELECT slot,document FROM assistant_inert_history_v1").fetchall(),
                         [(1, self.DOC)])
        for typ, name, _, _ in V3:
            if typ == "table":
                self.assertEqual(db.execute(f'SELECT count(*) FROM "{name}"').fetchone(), (0,), name)
        first = db.serialize()
        self.assertNotEqual(before, first)
        with self.assertRaises(ValueError):
            self.save(db)
        self.assertEqual(db.serialize(), first)
        with self.assertRaises(ValueError), _validated_image(first, lambda: None):
            self.fail("inert destination was misidentified as a recognized power-bearing backup")

    def test_unconfirmed_bad_document_and_extra_schema_have_no_write(self):
        db = self.fresh()
        initial = db.serialize()
        for confirmation in (False, None, 1, "yes"):
            with self.assertRaises(ValueError):
                store.save_inert_history(db, self.DOC, confirmed=confirmation)
        for bad in (b'{"task":"run something"}', self.DOC.replace(b'"user"', b'"tool"'),
                    self.DOC[:32], self.DOC.replace(b'"version":1', b'"version":1,"thread_id":"old"')):
            with self.assertRaises(ValueError):
                store.save_inert_history(db, bad, confirmed=True)
        self.assertEqual(initial, db.serialize())
        db.execute("CREATE TRIGGER ex AFTER INSERT ON assistant_messages BEGIN SELECT 1; END")
        altered = db.serialize()
        with self.assertRaises(ValueError):
            self.save(db)
        self.assertEqual(db.serialize(), altered)
        self.assertFalse(db.in_transaction)

    def test_nonempty_deleted_history_and_temp_shadow_fail_closed(self):
        db = self.fresh()
        db.execute("PRAGMA secure_delete=OFF")
        db.execute("INSERT INTO assistant_threads VALUES('source-id','ERASED-CANARY','time')")
        with self.assertRaises(ValueError):
            self.save(db)
        db.execute("DELETE FROM assistant_threads")
        self.assertIn(b"ERASED-CANARY", db.serialize())  # exact real SQLite page slack
        page_image = db.serialize()
        with self.assertRaises(ValueError):
            self.save(db)
        self.assertEqual(db.serialize(), page_image)
        other = self.fresh()
        other.execute("CREATE TEMP TABLE assistant_threads(fake)")
        with self.assertRaises(ValueError):
            self.save(other)
        extra = self.fresh()
        extra.execute("ATTACH ':memory:' AS decoy")
        with self.assertRaises(ValueError):
            self.save(extra)

    def test_insert_fault_rolls_back_created_table_as_well_as_data(self):
        db = self.fresh()
        prior = db.serialize()
        for action, target in ((sqlite3.SQLITE_INSERT, "assistant_inert_history_v1"),
                               (sqlite3.SQLITE_READ, "assistant_inert_history_v1"),
                               (sqlite3.SQLITE_TRANSACTION, "COMMIT")):
            seen = []
            def authorizer(op, source, col, database, trigger):
                if op == action and source == target:
                    seen.append(True)
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            db.set_authorizer(authorizer)
            try:
                with self.assertRaises(sqlite3.DatabaseError):
                    self.save(db)
            finally:
                db.set_authorizer(None)
            self.assertTrue(seen)
            self.assertFalse(db.in_transaction)
            self.assertEqual(store._inert_schema(db), V3)
            self.assertEqual(db.serialize(), prior)
        self.save(db)
        self.assertEqual(store.read_inert_history(db), self.EXPECTED)

    def test_dedicated_connection_does_not_commit_or_rollback_ambient_work(self):
        db = self.fresh()
        for option in ("PRAGMA trusted_schema=ON", "PRAGMA foreign_keys=OFF",
                       "PRAGMA query_only=ON", "PRAGMA writable_schema=ON"):
            other = self.fresh()
            other.execute(option)
            before = other.serialize()
            with self.assertRaises(ValueError):
                self.save(other)
            self.assertEqual(other.serialize(), before)
        db.execute("BEGIN")
        db.execute("INSERT INTO assistant_threads VALUES('pending','private','time')")
        with self.assertRaises(ValueError):
            self.save(db)
        self.assertTrue(db.in_transaction)
        db.rollback()
        self.assertEqual(db.execute("SELECT count(*) FROM assistant_threads").fetchone(), (0,))

    def test_read_exact_on_checked_read_only_disk_but_no_disk_write_or_auto_migration(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "assistant.sqlite"
            ram = self.fresh()
            path.write_bytes(ram.serialize())
            with closing(sqlite3.connect(str(path), isolation_level=None)) as disk:
                disk.execute("PRAGMA foreign_keys=ON")
                disk.execute("PRAGMA trusted_schema=OFF")
                with self.assertRaises(ValueError):
                    self.save(disk)
                self.assertEqual(store._inert_schema(disk), V3)
            self.save(ram)
            path.write_bytes(ram.serialize())
            before = path.read_bytes()
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True,
                                         isolation_level=None)) as disk:
                disk.execute("PRAGMA foreign_keys=ON")
                disk.execute("PRAGMA trusted_schema=OFF")
                with self.assertRaises(ValueError):
                    store.read_inert_history(disk)
                disk.execute("PRAGMA query_only=ON")
                self.assertEqual(store.read_inert_history(disk), self.EXPECTED)
            self.assertEqual(path.read_bytes(), before)
            with closing(AssistantStore(path)) as ordinary:
                self.assertEqual(ordinary.threads(), [])
                self.assertEqual(ordinary.memory(), [])
            self.assertEqual(path.read_bytes(), before)

    def test_body_is_verified_at_read_time_no_partial_or_disguised_output(self):
        db = self.fresh()
        self.save(db)
        for body in (self.DOC.replace(b'"user"', b'"system"'), b'{"role":"user"}',
                     self.DOC.rstrip() + b"  "):
            db.execute("UPDATE assistant_inert_history_v1 SET document=?", (body,))
            with self.assertRaises(ValueError):
                store.read_inert_history(db)
        db.execute("UPDATE assistant_inert_history_v1 SET document=?", (self.DOC,))
        db.execute("INSERT INTO assistant_memory VALUES('m','live memory','0')")
        with self.assertRaises(ValueError):
            store.read_inert_history(db)
