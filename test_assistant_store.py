from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_store import AssistantStore


class AssistantStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "private.db"
        self.store = self.conn()

    def conn(self):
        store = AssistantStore(self.path)
        self.addCleanup(store.close)
        return store

    def test_history_persistent_and_scoped(self):
        a, b = [self.store.new_thread(n)["id"] for n in ("alpha", "beta")]
        self.store.append(a, "user", "hello")
        self.store.append(a, "assistant", "world")
        later = self.conn()
        self.assertEqual([r["text"] for r in later.history(a)], ["hello", "world"])
        self.assertEqual(later.history(b), [])
        self.assertEqual([r["id"] for r in later.threads()], [b, a])
        for fn in [lambda: later.history("absent"), lambda: later.append(a, "system", "s"),
                   lambda: later.append(b, "user", "\x00")]:
            with self.assertRaises(ValueError):
                fn()

    def test_thread_head_hints_at_exact_last_message_without_changing_legacy_overview(self):
        a, b = [self.store.new_thread("same title") for _ in range(2)]
        self.assertIsNone(self.store.history_head(a["id"]))
        m1 = self.store.append(a["id"], "user", "same literal")
        m2 = self.store.append(b["id"], "user", "same literal")
        self.assertEqual(self.store.history_head(a["id"]), m1["id"])
        m3 = self.store.append(a["id"], "assistant", "same literal")
        before = self.store._db.total_changes
        self.assertEqual(self.store.history_head(a["id"]), m3["id"])
        self.assertEqual(self.store.history_head(b["id"]), m2["id"])
        self.assertEqual(self.store.threads(), [b, a])
        with self.assertRaises(ValueError):
            self.store.history_head("absent")
        self.assertEqual(self.store._db.total_changes, before)

    def test_memory_write_delete_and_boundaries(self):
        key = self.store.save_memory("synthetic preference")["id"]
        self.assertEqual(self.conn().memory()[0]["id"], key)
        self.assertTrue(self.store.delete_memory(key))
        self.assertFalse(self.store.delete_memory(key))
        self.assertEqual(self.conn().memory(), [])
        for text in ("   ", "x" * 8193):
            with self.assertRaises(ValueError):
                self.store.save_memory(text)

    def test_edit_memory_preserves_identity_and_saved_time(self):
        old = self.store.save_memory("original")
        another = self.conn()
        edited = another.edit_memory(old["id"], "replacement")
        self.assertEqual(edited, {**old, "text": "replacement"})
        self.assertEqual(self.store.memory(), [edited])
        self.store.delete_memory(old["id"])
        with self.assertRaises(ValueError):
            another.edit_memory(old["id"], "must not recreate")

    def test_cancellation_survives_restart_and_does_not_retract_fired_alert(self):
        future = "2030-01-02T00:00Z"
        r = self.store.schedule("cancel me", future)
        self.store.cancel_reminder(r["id"])
        other = self.conn()
        self.assertEqual(other.cancel_reminder(r["id"])["state"], "cancelled")
        saved, = other.reminders()
        self.assertEqual(saved["state"], "cancelled")
        self.assertTrue(saved["cancelled_at"])
        self.assertEqual(other.tick(future), [])
        self.assertEqual(other.alerts(), [])
        fired = other.schedule("fire me", future)
        other.tick(future)
        with self.assertRaises(ValueError):
            self.store.cancel_reminder(fired["id"])
        self.assertEqual(other.alerts()[0]["reminder_id"], fired["id"])

    def test_due_time_restart_and_dismiss(self):
        r = self.store.schedule("read fixtures", "2030-02-03T09:00:00+08:00")
        self.assertEqual(self.store.tick("2030-02-03T00:59:59.999999Z"), [])
        after = self.conn()
        alert, = after.tick("2030-02-03T01:00:00Z")
        self.assertEqual(alert["reminder_id"], r["id"])
        self.assertEqual(self.store.reminders()[0]["state"], "fired")
        self.assertFalse(self.store.tick("2031-01-01T00:00Z"))
        self.assertEqual(self.store.alerts(), [alert])
        self.assertTrue(after.dismiss(alert["id"]))
        self.assertFalse(after.dismiss(alert["id"]))
        self.assertFalse(self.conn().alerts())

    def test_invalid_dates(self):
        for moment in ("2030-01-01", "2030-01-01T01:00", "2030-02-30T00:00Z", "", None):
            with self.assertRaises(ValueError):
                self.store.schedule("no", moment)

    def test_concurrent_tick(self):
        self.store.schedule("once", "2030-01-01T00:00Z")
        two = [self.store, self.conn()]
        with ThreadPoolExecutor(2) as pool:
            outputs = list(pool.map(lambda s: s.tick("2030-02-01T00:00Z"), two))
        self.assertEqual(sorted(map(len, outputs)), [0, 1])
        self.assertEqual(len(self.conn().alerts()), 1)

    def test_idle_tick_does_not_request_a_reserved_workspace_write_lock(self):
        due = "2030-01-02T00:00Z"
        reminder = self.store.schedule("synthetic reminder", due)
        with self.store._lock:
            self.store._db.execute("PRAGMA busy_timeout=0")
        with closing(sqlite3.connect(self.path, isolation_level=None)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            try:
                self.assertEqual(self.store.tick("2030-01-01T00:00Z"), [])
                self.assertEqual(self.store.alerts(), [])
                with self.assertRaises(sqlite3.OperationalError) as caught:
                    self.store.tick(due)
                self.assertEqual(caught.exception.sqlite_errorcode & 0xff, sqlite3.SQLITE_BUSY)
                self.assertFalse(self.store._db.in_transaction)
            finally:
                writer.rollback()
        self.assertEqual([alert["reminder_id"] for alert in self.store.tick(due)], [reminder["id"]])
        self.assertEqual(self.store.tick(due), [])

    def test_tick_rechecks_cancellation_after_releasing_its_due_probe(self):
        due = "2030-01-02T00:00Z"
        reminder = self.store.schedule("synthetic reminder", due)
        another = self.conn()
        native_tx = self.store._tx

        def cancel_then_write(write=False):
            # The preflight already observed a due reminder; a competing
            # connection now cancels it before the real write starts.
            if write:
                another.cancel_reminder(reminder["id"])
            return native_tx(write)

        with patch.object(self.store, "_tx", new=cancel_then_write):
            self.assertEqual(self.store.tick(due), [])
        self.assertEqual(self.store.reminders()[0]["state"], "cancelled")
        self.assertEqual(self.store.alerts(), [])

    def test_followup_lifecycle_leaves_other_alerts_alone(self):
        due = "2030-01-02T00:00Z"
        plain = self.store.new_followup("review", "compare two synthetic drafts")
        active = self.store.new_followup("call", "check synthetic status", due)
        other = self.store.schedule("ordinary reminder", due)
        reopened = self.conn()
        self.assertEqual([x["id"] for x in reopened.followups()], [active["id"], plain["id"]])
        self.assertIsNone(plain["reminder_id"])
        self.assertTrue(reopened.complete_followup(plain["id"])["completed_at"])
        reopened.tick(due)
        self.assertEqual({r["reminder_id"] for r in reopened.alerts()},
                         {active["reminder_id"], other["id"]})
        completed = reopened.complete_followup(active["id"])
        self.assertEqual(completed["state"], "done")
        self.assertEqual(reopened.complete_followup(active["id"]), completed)
        self.assertEqual([r["reminder_id"] for r in reopened.alerts()], [other["id"]])

    def test_followup_completion_races_tick_without_leaving_unread_alert(self):
        due = "2030-01-02T00:00Z"
        with self.assertRaises(ValueError):
            self.store.new_followup("review", "valid", "2030-01-02")
        self.assertFalse(self.store.followups())
        self.assertFalse(self.store.reminders())
        item = self.store.new_followup("review", "check the synthetic results", due)
        another = self.conn()
        with ThreadPoolExecutor(2) as pool:
            cancel = pool.submit(another.complete_followup, item["id"])
            fire = pool.submit(self.store.tick, due)
            self.assertEqual(cancel.result()["state"], "done")
            fire.result()
        self.assertFalse(self.conn().alerts())
        self.assertFalse(self.store.tick(due))
        self.assertEqual(self.conn().followups()[0]["state"], "done")

    def test_draft_terminal_decision(self):
        one = self.store.draft("approved artifact")
        two = self.store.draft("rejected artifact")
        approved = self.store.decide(one["id"], True)
        self.assertEqual((approved["text"], approved["state"]), ("approved artifact", "approved"))
        self.assertEqual(self.conn().decide(one["id"], True), approved)
        self.assertEqual(self.store.decide(two["id"], False)["state"], "rejected")
        self.assertEqual(len(self.conn().drafts()), 2)
        for key, choice in [(one["id"], False), (two["id"], True), (one["id"], 1), ("bad", True)]:
            with self.assertRaises(ValueError):
                self.store.decide(key, choice)


class AssistantSchemaInitializationTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.path = root / "private.db"

    def test_interrupted_wal_schema_rolls_back_new_tables_and_preserves_existing_rows(self):
        connect = sqlite3.connect
        record = {"id": "saved", "text": "legacy preference", "created_at": "2030-01-01T00:00:00Z"}
        schema_query = "SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY name"
        with closing(connect(self.path, isolation_level=None)) as previous:
            self.assertEqual(previous.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
            previous.execute(
                "CREATE TABLE assistant_memory("
                "id TEXT PRIMARY KEY,text TEXT NOT NULL,created_at TEXT NOT NULL)"
            )
            previous.execute("INSERT INTO assistant_memory VALUES (:id,:text,:created_at)", record)
            original_schema = previous.execute(schema_query).fetchall()
            attempted, opened = [], []

            def authorize(action, target, *_):
                if action == sqlite3.SQLITE_CREATE_TABLE:
                    attempted.append(target)
                    if target == "assistant_reminders":
                        return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            def faulted_connect(*args, **kwargs):
                connection = connect(*args, **kwargs)
                opened.append(connection)
                connection.set_authorizer(authorize)
                return connection

            with patch("assistant_store.sqlite3.connect", new=faulted_connect):
                with self.assertRaises(sqlite3.DatabaseError) as denied:
                    AssistantStore(self.path)
            self.assertEqual(denied.exception.sqlite_errorcode, sqlite3.SQLITE_AUTH)
            self.assertIn("assistant_threads", attempted)
            self.assertIn("assistant_reminders", attempted)
            [failed_connection] = opened
            with self.assertRaises(sqlite3.ProgrammingError):
                failed_connection.execute("SELECT 1")
            self.assertEqual(previous.execute(schema_query).fetchall(), original_schema)
            self.assertEqual(previous.execute("SELECT * FROM assistant_memory").fetchall(),
                             [tuple(record.values())])

            with closing(AssistantStore(self.path)) as recovered:
                self.assertEqual(recovered.memory(), [record])
                thread_id = recovered.new_thread("recovered")["id"]
                recovered.append(thread_id, "user", "the new schema is usable")
                self.assertEqual(recovered.history(thread_id)[0]["text"], "the new schema is usable")

    def test_warm_wal_schema_does_not_reserve_writer_and_keeps_saved_data(self):
        connect = sqlite3.connect
        with closing(connect(self.path, isolation_level=None)) as writer:
            self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
            with closing(AssistantStore(self.path)) as original:
                record = original.save_memory("before the other writer commits")
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("UPDATE assistant_memory SET text=? WHERE id=?", ("committed later", record["id"]))

            def connect_without_waiting(*args, **kwargs):
                return connect(*args, **{**kwargs, "timeout": 0})

            try:
                with patch("assistant_store.sqlite3.connect", new=connect_without_waiting):
                    with closing(AssistantStore(self.path)) as warm:
                        self.assertEqual(warm.memory(), [record])
                        writer.commit()
                        self.assertEqual(warm.memory(), [{**record, "text": "committed later"}])
            finally:
                writer.rollback()


if __name__ == "__main__":
    unittest.main()
