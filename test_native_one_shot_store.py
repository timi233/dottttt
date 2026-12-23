"""Temporary synthetic native turns; SQLite persistence and fake model boundaries only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from assistant_api import AssistantAPI, ROOT
from assistant_store import AssistantStore, TURN_LEASE, TURN_TTL
from windows_ordinary_backup import _schema
from windows_ordinary_backup_preflight import _check_image
from windows_ordinary_backup_schema import V1, V2, V3

TEXT, REPLY = "single-synthetic-pear", "single-synthetic-ridge"
BIND = b"N" * 32
T = datetime(2026, 7, 1, tzinfo=timezone.utc)


class NativeTurnStore(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "fixture.db"
        self.store = self.connect()
        self.t, self.other = [self.store.new_thread("same title")["id"] for _ in range(2)]
        self.op = str(uuid4())

    def connect(self):
        return self.enterContext(closing(AssistantStore(self.path)))

    def begin(self, **kw):
        options = {"origin_binding": BIND, "now": T, **kw}
        return self.store.begin_native_model_turn(self.t, self.op, TEXT, **options)

    def claim(self, **kw):
        return self.store.claim_native_model_turn(self.t, self.op, origin_binding=BIND, **kw)

    def finish(self, store, attempt, **kw):
        return store.complete_native_model_turn(self.t, self.op, attempt, REPLY, origin_binding=BIND, **kw)

    def test_only_one_claim_even_with_concurrent_connections_and_restart(self):
        self.assertEqual(self.begin(), {"created": True, "state": "pending"})
        self.assertFalse(self.begin()["created"])
        pending = self.store.tracked_turns(self.t, now=T)[0]
        self.assertEqual((pending["origin"], pending["max_attempts"], pending["retryable"]), ("native_once", 1, False))
        stores = [self.connect(), self.connect()]
        barrier = Barrier(2)
        def race(s):
            barrier.wait(timeout=2)
            return s.claim_native_model_turn(self.t, self.op, origin_binding=BIND, now=T)["attempt_id"]
        with ThreadPoolExecutor(2) as pool:
            tokens = [x for x in pool.map(race, stores) if x]
        self.assertEqual(len(tokens), 1)
        self.assertEqual(self.finish(stores[1], tokens[0], now=T)["state"], "complete")
        self.assertEqual(self.claim(now=T), {"attempt_id": None, "ack": {"state": "complete", "attempts": 1, "retryable": False}})
        reopened = self.connect()
        v = reopened.turn_status(self.t, self.op, now=T)
        self.assertEqual([v["user_message"]["text"], v["assistant_message"]["text"]], [TEXT, REPLY])
        self.assertNotIn("origin_binding", v)
        self.assertNotIn("attempt_id", v)
        self.assertEqual(reopened.tracked_turns(self.t, now=T), [])
        self.assertEqual([m["text"] for m in reopened.history(self.t)], [TEXT, REPLY])

    def test_claim_reads_no_text_memory_or_history(self):
        self.begin()
        def guard(action, table, col, db, trigger):
            if action == sqlite3.SQLITE_READ and (table == "assistant_memory" or
                    (table == "assistant_messages" and col == "text")):
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        self.store._db.set_authorizer(guard)
        try:
            c = self.claim(now=T)
            self.assertTrue(c["attempt_id"])
            self.assertEqual(set(c), {"attempt_id", "ack"})
        finally:
            self.store._db.set_authorizer(None)

    def test_scope_mismatches_mobile_legacy_and_public_attempts_cannot_adopt(self):
        self.begin()
        token = self.claim(now=T)["attempt_id"]
        s = self.store
        for f in (
            lambda: s.begin_native_model_turn(self.t, self.op, TEXT+"x", origin_binding=BIND, now=T),
            lambda: s.begin_native_model_turn(self.other, self.op, TEXT, origin_binding=BIND, now=T),
            lambda: s.begin_native_model_turn(self.t, self.op, TEXT, origin_binding=b"M"*32, now=T),
            lambda: s.claim_native_model_turn(self.t, self.op, origin_binding=bytearray(BIND), now=T),
            lambda: s.complete_native_model_turn(self.other, self.op, token, "wrong", origin_binding=BIND, now=T),
            lambda: s.fail_native_model_turn(self.t, self.op, token, origin_binding=b"M"*32, now=T),
            lambda: s.fail_native_model_turn(self.t, self.op, "wrong", origin_binding=BIND, now=T),
            lambda: s.begin_turn(self.t, self.op, TEXT, now=T),
            lambda: s.claim_turn(self.t, self.op, now=T),
            lambda: s.claim_turn(self.t, self.op, now=T, retry=True, expected_attempts=1),
            lambda: s.complete_turn(self.t, self.op, token, "wrong", now=T),
            lambda: s.complete_turn_fenced(self.t, self.op, token, "wrong", now=T),
            lambda: s.fail_turn(self.t, self.op, token, now=T),
            lambda: s.legacy_desktop_turn_messages(self.t, self.op),
            lambda: s.begin_mobile_model_turn(self.t, self.op, TEXT, origin_binding=BIND, now=T),
            lambda: s.claim_mobile_model_turn(self.t, self.op, origin_binding=BIND, expected_attempts=1, now=T),
            lambda: s.complete_mobile_model_turn(self.t, self.op, token, "wrong", origin_binding=BIND, now=T),
        ):
            with self.assertRaises(ValueError):
                f()
        self.assertEqual(self.store.history(self.other), [])
        self.assertEqual([m["text"] for m in s.history(self.t)], [TEXT])
        for lane in ("ordinary", "mobile"):
            op = str(uuid4())
            if lane == "ordinary":
                s.begin_turn(self.other, op, TEXT, now=T)
            else:
                s.begin_mobile_model_turn(self.other, op, TEXT, origin_binding=BIND, now=T)
            with self.assertRaises(ValueError):
                s.begin_native_model_turn(self.other, op, TEXT, origin_binding=BIND, now=T)

    def test_unknown_failed_superseded_expired_do_not_publish_even_late(self):
        for state in ("unknown", "failed", "superseded", "expired"):
            self.t = self.store.new_thread("same")["id"]
            self.op = str(uuid4())
            self.begin()
            if state == "expired":
                self.assertIsNone(self.claim(now=T+TURN_TTL)["attempt_id"])
                self.assertFalse(self.store.turn_status(self.t, self.op, now=T+TURN_TTL)["retryable"])
                continue
            token = self.claim(now=T)["attempt_id"]
            if state == "failed":
                self.store.fail_native_model_turn(self.t, self.op, token, origin_binding=BIND, now=T)
            elif state == "superseded":
                self.store.begin_turn(self.t, str(uuid4()), "new text", now=T)
            else:
                self.assertEqual(self.connect().turn_status(self.t, self.op, now=T+TURN_LEASE)["state"], "unknown")
            ack = self.finish(self.connect(), token, now=T+TURN_LEASE)
            self.assertEqual(ack, {"state": state, "attempts": 1, "retryable": False})
            self.assertFalse(any(row["role"] == "assistant" for row in self.store.history(self.t)))
            self.store.begin_turn(self.t, str(uuid4()), "next legitimate text", now=T+TURN_LEASE)
            self.assertEqual(self.store.turn_status(self.t, self.op, now=T+TURN_LEASE)["state"], state)

    def test_new_models_never_receive_one_shot_rows_but_owner_still_sees_them(self):
        self.begin()
        self.finish(self.store, self.claim(now=T)["attempt_id"], now=T)
        for legacy, tracked in ((False, False), (False, True), (True, False)):
            api = AssistantAPI(self.store, "synthetic", 11111, legacy_turn_fencing=legacy)
            seen = []
            def model(history, memory):
                seen.extend([r["text"] for r in history])
                return "ordinary synthetic reply"
            with patch.object(api, "_answer", model):
                path = ROOT + "/threads/" + self.t
                if tracked:
                    api.handle("POST", path+"/turns", {"id": str(uuid4()), "text": "fresh"})
                else:
                    api.handle("POST", path, {"text": "fresh"})
            self.assertIn("fresh", seen)
            self.assertNotIn(TEXT, seen)
            self.assertNotIn(REPLY, seen)
            self.assertEqual([m["text"] for m in api.handle("GET", path)["messages"]][:2], [TEXT, REPLY])

    def test_even_named_mobile_history_selection_cannot_disclose_native_text(self):
        from hashlib import sha256
        from mobile_model_context import SelectedPriorUserText, TrustedTurnSelection, read_mobile_model_context
        from assistant_store import utc
        now = datetime.now(timezone.utc)
        self.begin(now=now)
        attempt = self.claim(now=now)["attempt_id"]
        original = self.store.history(self.t)[0]
        digest = lambda x: sha256(x.encode()).hexdigest()
        with patch("mobile_model_context.utc", return_value=utc(now)):
            wrong_current = TrustedTurnSelection(self.t, self.op, attempt, digest(TEXT))
            self.assertIsNone(read_mobile_model_context(self.store, wrong_current, enabled=True))
            self.finish(self.store, attempt, now=now)
            current = str(uuid4())
            self.store.begin_mobile_model_turn(self.t, current, "new mobile text", origin_binding=b"M"*32, now=now)
            token = self.store.claim_mobile_model_turn(self.t, current, origin_binding=b"M"*32,
                                                       expected_attempts=0, now=now)["attempt_id"]
            selection = TrustedTurnSelection(self.t, current, token, digest("new mobile text"))
            self.assertEqual([r["text"] for r in read_mobile_model_context(self.store, selection, enabled=True).history],
                             ["new mobile text"])
            with_prior = TrustedTurnSelection(self.t, current, token, digest("new mobile text"),
                                              (SelectedPriorUserText(original["id"], digest(TEXT)),))
            self.assertIsNone(read_mobile_model_context(self.store, with_prior, enabled=True))

    def test_binding_insert_failure_rolls_back_original_admission_and_supersession(self):
        old = str(uuid4())
        self.store.begin_turn(self.t, old, "previous", now=T)
        self.store._db.execute("""CREATE TRIGGER refuse_marker BEFORE INSERT ON assistant_native_turn_origins
                                  BEGIN SELECT RAISE(ABORT,'synthetic refusal'); END""")
        with self.assertRaises(sqlite3.Error):
            self.begin()
        self.assertEqual(self.store.turn_status(self.t, old, now=T)["state"], "pending")
        self.assertEqual([m["text"] for m in self.store.history(self.t)], ["previous"])
        with self.assertRaises(ValueError):
            self.store.turn_status(self.t, self.op, now=T)

    def test_old_db_upgrades_without_changing_existing_turns_or_granting_native_scope(self):
        old = str(uuid4())
        self.store.begin_turn(self.t, old, "old ordinary", now=T)
        self.store._db.execute("DROP TABLE assistant_native_turn_origins")
        fresh = self.connect()
        self.assertTrue(fresh.turn_status(self.t, old, now=T)["retryable"])
        self.assertNotIn("origin", fresh.turn_status(self.t, old, now=T))
        with self.assertRaises(ValueError):
            fresh.claim_native_model_turn(self.t, old, origin_binding=BIND, now=T)
        self.assertEqual(list(fresh._db.execute("SELECT * FROM assistant_native_turn_origins")), [])

    def test_v1_v2_v3_only_and_reject_bound_native_backup(self):
        for version in (V1, V2, V3):
            with closing(sqlite3.connect(":memory:")) as db:
                for kind in ("table", "index", "trigger"):
                    for k, _, _, sql in version:
                        if kind == k and sql:
                            db.execute(sql)
                db.commit()
                self.assertEqual(_schema(db), version)
                self.assertEqual(_check_image(db.serialize(), lambda: None).conversations, 0)
                if version is V3:
                    # Valid, existing FK chain; the binding, not corruption, blocks export.
                    tid, mid, op = "a"*32, "b"*32, str(uuid4())
                    stamp = T.isoformat(timespec="microseconds")
                    db.execute("INSERT INTO assistant_threads VALUES(?,?,?)", (tid, "old", stamp))
                    db.execute("INSERT INTO assistant_messages VALUES(?,?,?,?,?)", (mid, tid, "user", TEXT, stamp))
                    db.execute("INSERT INTO assistant_turn_operations VALUES(?,?,?,NULL,'pending',0,NULL,NULL,?,?,?)",
                               (op, tid, mid, stamp, stamp, stamp))
                    db.execute("INSERT INTO assistant_native_turn_origins VALUES(?,?)", (op, BIND))
                    db.commit()
                    self.assertIsNone(db.execute("PRAGMA foreign_key_check").fetchone())
                    with self.assertRaisesRegex(ValueError, "ordinary data format not verified"):
                        _check_image(db.serialize(), lambda: None)
                    db.execute("DROP TABLE assistant_native_turn_origins")
                    db.execute("CREATE TABLE assistant_native_turn_origins(operation_id TEXT, origin_binding BLOB)")
                    with self.assertRaisesRegex(ValueError, "unsupported ordinary schema"):
                        _check_image(db.serialize(), lambda: None)
