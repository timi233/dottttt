"""Exact-format synthetic databases in RAM; no profile, native or app route."""
from contextlib import closing, contextmanager
from dataclasses import fields, FrozenInstanceError
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import windows_ordinary_backup_chat_projection as projection
import windows_ordinary_backup_preflight as preflight
from windows_ordinary_backup_schema import V1


_FIRST = "a" * 32
_SECOND = "b" * 32
_DECOY = "c" * 32
_MSGS = tuple(i * 32 for i in "def0")
_PICK = (_SECOND, _FIRST)  # Caller order must not replace source order.
_EARLY = "2026-12-21T01:05:00.123456+00:00"
_LATE = "2026-12-24T15:23:00.000000+00:00"
_TITLE = "同名 🐸"
_BODY = " 第一条\n保持逐字及换行　🙂 "


def _fixture(extra=None, *, encoding="UTF-8"):
    with closing(sqlite3.connect(":memory:")) as db:
        if encoding == "UTF-16le":
            db.execute("PRAGMA encoding='UTF-16le'")
        for kind in ("table", "index", "trigger"):
            for entry_kind, _, _, sql in V1:
                if entry_kind == kind and sql is not None:
                    db.execute(sql)
        db.executemany("INSERT INTO assistant_threads(rowid,id,title,created_at) VALUES(?,?,?,?)", (
            (3, _FIRST, _TITLE, _LATE), (7, _DECOY, _TITLE, _EARLY), (23, _SECOND, _TITLE, _EARLY),
        ))
        db.executemany("INSERT INTO assistant_messages(rowid,id,thread_id,role,text,created_at) VALUES(?,?,?,?,?,?)", (
            (7, _MSGS[0], _FIRST, "user", _BODY, _LATE),
            (11, _MSGS[1], _SECOND, "user", "只在第二条里", _EARLY),
            (12, _MSGS[2], _DECOY, "assistant", "不选择就不投影", _EARLY),
            (33, _MSGS[3], _FIRST, "assistant", "这是更晚插入的重复时间", _EARLY),
        ))
        db.execute("INSERT INTO assistant_reminders VALUES('r','待执行',?,?,'scheduled')", (_EARLY, _LATE))
        db.execute("INSERT INTO assistant_drafts VALUES('d','不恢复',?,'approved')", (_EARLY,))
        db.execute("INSERT INTO assistant_memory VALUES('m','不恢复',?)", (_EARLY,))
        db.execute("INSERT INTO batches VALUES('batch','tasks','do not start',1,'queued')")
        db.execute("INSERT INTO workbench_tasks VALUES('batch','ignored','running',NULL,NULL)")
        db.execute("INSERT INTO outbox(batch_id,payload) VALUES('batch','do not dispatch')")
        db.execute("INSERT INTO assistant_turn_operations VALUES(?,?,?,?,?,0,NULL,NULL,?,?,?)",
                   ("op", _FIRST, _MSGS[0], None, "pending", _EARLY, _EARLY, _LATE))
        if extra is not None:
            extra(db)
        db.commit()
        return db.serialize()


class ChatProjection(unittest.TestCase):
    def setUp(self):
        self.trace = []

    def run_projection(self, image, ids=_PICK, *, fail_after_projection=False, limit=None, connects=True):
        @contextmanager
        def held(reader, vendor, leaf):
            self.assertEqual((reader, vendor, leaf), ("dummy-reader", "dummy-vendor", "backup-exact"))
            self.trace.append("held")
            try:
                yield image, limit or (lambda: None)
                self.trace.append("verified-after-projection")
                if fail_after_projection:
                    raise OSError("synthetic custody loss")
            finally:
                self.trace.append("released")

        connect = sqlite3.connect

        def only_memory(path, *args, **kwargs):
            self.assertEqual(path, ":memory:")
            self.assertEqual(self.trace[-1], "held")
            return connect(path, *args, **kwargs)

        with (patch.object(projection, "os", SimpleNamespace(name="nt")),
              patch.object(projection, "_held_selected_image", new=held),
              patch.object(projection, "_local_vendor", return_value="dummy-vendor"),
              patch.object(projection, "_BackupReader", return_value="dummy-reader"),
              patch.object(sqlite3, "connect", side_effect=only_memory) as memory):
            out = projection.project_selected_ordinary_backup_chats("backup-exact", ids, confirmed=True)
        if connects:
            memory.assert_called_once_with(":memory:", isolation_level=None)
        else:
            memory.assert_not_called()
        return out

    def test_two_same_title_ids_and_literal_interleaved_histories_not_sorted_by_time(self):
        raw = _fixture()
        summary = preflight._check_image(raw, lambda: None)
        self.assertEqual((summary.conversations, summary.messages), (3, 4))
        self.assertEqual(tuple(f.name for f in fields(summary)), ("conversations", "messages"))

        out = self.run_projection(raw)
        self.assertEqual(self.trace, ["held", "verified-after-projection", "released"])
        self.assertEqual([(t.rowid, t.id, t.title, t.created_at) for t in out.threads], [
            (3, _FIRST, _TITLE, _LATE), (23, _SECOND, _TITLE, _EARLY),
        ])
        self.assertEqual([(m.rowid, m.id, m.thread_id, m.role, m.text, m.created_at) for m in out.messages], [
            (7, _MSGS[0], _FIRST, "user", _BODY, _LATE),
            (11, _MSGS[1], _SECOND, "user", "只在第二条里", _EARLY),
            (33, _MSGS[3], _FIRST, "assistant", "这是更晚插入的重复时间", _EARLY),
        ])
        self.assertEqual(tuple(f.name for f in fields(out)), ("threads", "messages"))
        for value in (out, out.threads[0], out.messages[0]):
            self.assertNotIn(_TITLE, repr(value))
            self.assertNotIn(_BODY, repr(value))
            self.assertNotIn(_FIRST, repr(value))
        with self.assertRaises(FrozenInstanceError):
            out.messages = ()

    def test_absent_requested_id_returns_no_partial_rows_or_same_title_fallback(self):
        self.assertIsNone(self.run_projection(_fixture(), (_FIRST, "1" * 32)))
        self.assertEqual(self.trace, ["held", "released"])

    def test_an_explicitly_selected_empty_thread_is_valid(self):
        def empty(db):
            db.execute("INSERT INTO assistant_threads VALUES(?,?,?)", ("1" * 32, _TITLE, _EARLY))

        out = self.run_projection(_fixture(empty), ("1" * 32,))
        self.assertEqual([row.id for row in out.threads], ["1" * 32])
        self.assertEqual(out.messages, ())

    def test_invalid_approval_os_leaf_or_thread_selection_never_touches_native(self):
        class Text(str):
            pass

        class Pair(tuple):
            pass

        with (patch.object(projection, "os", SimpleNamespace(name="nt")),
              patch.object(projection, "_BackupReader", side_effect=AssertionError("unexpected native")),
              patch.object(projection, "_local_vendor", side_effect=AssertionError("unexpected profile"))):
            cases = [
                ("backup-exact", _PICK, 1), ("backup-exact", _PICK, False), ("data", _PICK, True),
                ("../backup-exact", _PICK, True), (Text("backup-exact"), _PICK, True),
                ("backup-exact:alternate", _PICK, True), ("backup-exact", None, True),
                ("backup-exact", [], True), ("backup-exact", (), True),
                ("backup-exact", Pair(_PICK), True), ("backup-exact", (_FIRST, _FIRST), True),
                ("backup-exact", (Text(_FIRST),), True), ("backup-exact", (_FIRST.upper(),), True),
                ("backup-exact", (123,), True),
                ("backup-exact", tuple(f"{i:032x}" for i in range(projection._MAX_THREADS + 1)), True),
            ]
            for leaf, ids, confirmed in cases:
                with self.subTest(leaf=leaf, ids=ids, confirmed=confirmed):
                    self.assertIsNone(projection.project_selected_ordinary_backup_chats(leaf, ids, confirmed=confirmed))
            with patch.object(projection, "os", SimpleNamespace(name="posix")):
                self.assertIsNone(projection.project_selected_ordinary_backup_chats("backup-exact", _PICK,
                                                                                  confirmed=True))

    def test_schema_header_or_excluded_authority_failure_happens_before_chat_projection(self):
        def wrong_schema(db):
            db.execute("CREATE INDEX stray ON assistant_threads(title)")

        def nonempty_exclusion(db):
            db.execute("INSERT INTO workbench_feishu_jobs VALUES('batch','connector')")

        def version(db):
            db.execute("PRAGMA user_version=2")

        with patch.object(projection, "_project_rows", side_effect=AssertionError("unverified rows reached projection")):
            for name, image in [
                ("schema", _fixture(wrong_schema)), ("authority", _fixture(nonempty_exclusion)),
                ("version", _fixture(version)), ("header", b"arbitrary bytes"),
            ]:
                with self.subTest(name=name):
                    self.assertIsNone(self.run_projection(image, connects=name != "header"))

    def test_shape_alone_does_not_trust_chat_payload_types(self):
        cases = [
            ("assistant_threads", "rowid", 0), ("assistant_threads", "title", " "),
            ("assistant_threads", "title", "😀" * 257), ("assistant_threads", "title", b"title"),
            ("assistant_threads", "created_at", "2026-02-30T01:05:00.123456+00:00"),
            ("assistant_messages", "rowid", -1), ("assistant_messages", "id", None),
            ("assistant_messages", "id", "z" * 32), ("assistant_messages", "text", "body\0suffix"),
            ("assistant_messages", "text", "😀" * 32769), ("assistant_messages", "text", b"bytes"),
            ("assistant_messages", "role", "system"), ("assistant_messages", "created_at", _EARLY[:-6]),
        ]
        for table, column, value in cases:
            ident = _FIRST if table == "assistant_threads" else _MSGS[3]
            with self.subTest(table=table, column=column):
                self.assertIsNone(self.run_projection(_fixture(
                    lambda db: db.execute(f'UPDATE {table} SET {column}=? WHERE id=?', (value, ident)))))
        self.assertIsNone(self.run_projection(_fixture(encoding="UTF-16le")))

    def test_count_and_byte_limits_refuse_instead_of_truncating(self):
        raw = _fixture()
        with patch.object(projection, "_MAX_MESSAGES", 3):
            self.assertEqual(len(self.run_projection(raw).messages), 3)
        with patch.object(projection, "_MAX_MESSAGES", 2):
            self.assertIsNone(self.run_projection(raw))
        accepted = self.run_projection(raw)
        total = sum(len(getattr(row, f.name).encode("utf-8"))
                    for row in (*accepted.threads, *accepted.messages)
                    for f in fields(row) if f.name != "rowid")
        with patch.object(projection, "_MAX_TEXT_BYTES", total):
            self.assertIsNotNone(self.run_projection(raw))
        with patch.object(projection, "_MAX_TEXT_BYTES", total - 1):
            self.assertIsNone(self.run_projection(raw))

    def test_postquery_custody_loss_and_budget_do_not_deliver_a_result(self):
        raw = _fixture()
        self.assertIsNone(self.run_projection(raw, fail_after_projection=True))
        self.assertEqual(self.trace, ["held", "verified-after-projection", "released"])
        ticks = 0

        def deadline():
            nonlocal ticks
            ticks += 1
            if ticks == 6:
                raise TimeoutError("synthetic deadline")

        self.assertIsNone(self.run_projection(raw, limit=deadline))
        self.assertEqual(ticks, 6)

    def test_projection_connection_cannot_read_other_tables_or_write(self):
        with preflight._validated_image(_fixture(), lambda: None) as db:
            self.assertIsNotNone(projection._project_rows(db, _PICK, lambda: None))
            for query in ("SELECT text FROM assistant_reminders", "SELECT payload FROM outbox",
                          "SELECT * FROM workbench_tasks", "ATTACH DATABASE ':memory:' AS other",
                          "DELETE FROM assistant_messages"):
                with self.subTest(query=query), self.assertRaises(sqlite3.DatabaseError):
                    db.execute(query).fetchall()


if __name__ == "__main__":
    unittest.main()
