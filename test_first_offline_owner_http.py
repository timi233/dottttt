"""Explicit ordinary first send: real loopback, SQLite, epoch and exact receipts."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection, RemoteDisconnected
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Event, local
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from assistant_api import AssistantAPI, FIRST_OFFLINE, ROOT
from assistant_store import AssistantStore, OFFLINE
from server import Handler
from test_proposal_http import request
from test_task_alerts import running_httpd


class FirstOfflineOwnerHttp(TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "first.sqlite"
        self.service = self.enterContext(running_httpd(self.db))
        self.port = self.service.server_port
        self.store = self.service.assistant.store
        overview = request(self.port, ROOT)[1]
        self.assertTrue(overview["first_offline_turn_enabled"])
        self.body = dict(epoch=overview["memory_create_epoch"], operation_id=str(uuid4()),
                         title="本机第一条", text="普通的第一条合成消息", timezone="UTC")
        compact = self.body["operation_id"].replace("-", "")
        self.thread = compact[:12] + "8" + compact[13:]

    def receipt(self, body=None):
        body = self.body if body is None else body
        return FIRST_OFFLINE + "/" + body["epoch"] + "/" + body["operation_id"]

    def counts(self):
        with closing(sqlite3.connect(self.db)) as conn:
            return tuple(conn.execute("SELECT count(*) FROM assistant_" + table).fetchone()[0]
                         for table in ("threads", "messages", "turn_operations", "local_proposals", "reminders",
                                       "followups", "drafts"))

    def test_one_write_commit_and_read_only_exact_pair_not_next_chat(self):
        capture, traces = local(), {}
        api = self.service.assistant
        original = api.handle

        def handle(method, path, *args):
            capture.key = (method, path)
            try:
                return original(method, path, *args)
            finally:
                capture.key = None

        def trace(sql):
            key = getattr(capture, "key", None)
            if key and sql in ("BEGIN", "BEGIN IMMEDIATE", "COMMIT", "ROLLBACK"):
                traces.setdefault(key, []).append(sql)

        self.store._db.set_trace_callback(trace)
        self.addCleanup(self.store._db.set_trace_callback, None)
        with patch.object(api, "handle", handle), patch.object(api, "_answer", side_effect=AssertionError), \
             patch.object(self.store, "memory", side_effect=AssertionError):
            status, result = request(self.port, FIRST_OFFLINE, self.body)
            self.assertEqual(status, 200, result)
            self.assertEqual(traces["POST", FIRST_OFFLINE], ["BEGIN IMMEDIATE", "COMMIT"])
            self.assertEqual(self.counts(), (1, 2, 1, 0, 0, 0, 0))
            thread, turn, messages = (result[k] for k in ("thread", "turn", "messages"))
            self.assertEqual((result["status"], result["epoch"], result["operation_id"]),
                             ("complete", self.body["epoch"], self.body["operation_id"]))
            self.assertEqual((thread["id"], thread["title"], turn["thread_id"], turn["id"], turn["attempts"],
                              turn["retryable"]), (self.thread, self.body["title"], self.thread,
                                                   self.body["operation_id"], 1, False))
            self.assertEqual([m["text"] for m in messages], [self.body["text"], OFFLINE])
            self.assertEqual([m["role"] for m in messages], ["user", "assistant"])
            self.assertEqual(messages, [turn["user_message"], turn["assistant_message"]])
            self.assertNotEqual(messages[0]["id"], messages[1]["id"])
            self.assertEqual({m["created_at"] for m in [*messages, thread, turn]}, {thread["created_at"]})
            # Same durable conversation gets another turn. Its text is not
            # in the first-send receipt, and the original POST cannot replay.
            next_turn = ROOT + "/threads/" + self.thread + "/turns"
            self.assertEqual(request(self.port, next_turn, {"id": str(uuid4()), "text": "later"})[0], 200)
            self.assertEqual(request(self.port, self.receipt()), (200, result))
            self.assertEqual(traces["GET", self.receipt()], ["BEGIN", "COMMIT"])
            self.assertNotEqual(request(self.port, FIRST_OFFLINE, self.body)[0], 200)
            self.assertEqual(self.counts(), (1, 4, 2, 0, 0, 0, 0))

    def test_lost_post_commit_reply_get_only_then_reopened_and_relabelled_epochs_rejected(self):
        original, captured = Handler.reply, []
        def lost(handler, status, obj, *args, **kwargs):
            if handler.command == "POST" and handler.path == FIRST_OFFLINE and status == 200:
                captured.append(obj)
                handler.close_connection = True
                return
            return original(handler, status, obj, *args, **kwargs)
        with patch.object(Handler, "reply", lost):
            with self.assertRaises(RemoteDisconnected):
                request(self.port, FIRST_OFFLINE, self.body)
            self.assertEqual(len(captured), 1)
            self.assertEqual(request(self.port, self.receipt()), (200, captured[0]))
            self.assertEqual(self.counts(), (1, 2, 1, 0, 0, 0, 0))
        # Use a copied committed database and another real process-lifetime
        # service epoch, even when every row/value/ID exactly matches.
        other = self.db.with_name("cloned.sqlite")
        with closing(sqlite3.connect(self.db)) as src, closing(sqlite3.connect(other)) as dst:
            src.backup(dst)
        with running_httpd(other) as service:
            port = service.server_port
            new = request(port, ROOT)[1]["memory_create_epoch"]
            self.assertNotEqual(new, self.body["epoch"])
            for payload in (self.body, dict(self.body, epoch=new)):
                self.assertNotEqual(request(port, self.receipt(payload))[0], 200)
                code, rejection = request(port, FIRST_OFFLINE, payload)
                self.assertNotEqual(code, 200)
                self.assertNotIn("no_write", rejection)

    def test_typed_no_write_proposal_clarification_and_unknown_rejection(self):
        for text, zone in (("提醒我明天上午九点买牛奶", "Asia/Shanghai"),
                           ("提醒我买牛奶", ""), ("提醒我每隔一个工作日买牛奶", "invalid zone")):
            body = dict(self.body, text=text, timezone=zone, operation_id=str(uuid4()))
            compact = body["operation_id"].replace("-", "")
            code, row = request(self.port, FIRST_OFFLINE, body)
            self.assertEqual((code, row), (200, {"status": "not_eligible", "no_write": True,
                "operation_id": body["operation_id"], "thread_id": compact[:12] + "8" + compact[13:],
                "epoch": body["epoch"]}))
            # A consumed no-write request is not a license to resubmit with
            # different text or reclassify on a later real timestamp.
            code, rejection = request(self.port, FIRST_OFFLINE, dict(body, text=self.body["text"]))
            self.assertNotEqual(code, 200)
            self.assertNotIn("no_write", rejection)
            self.assertEqual(self.counts(), (0,) * 7)
        with patch("assistant_proposal.propose", return_value={"status": "unexpected"}):
            code, rejection = request(self.port, FIRST_OFFLINE, dict(self.body, operation_id=str(uuid4())))
            self.assertNotEqual(code, 200)
            self.assertNotIn("no_write", rejection)
        self.assertNotEqual(request(self.port, self.receipt())[0], 200)
        self.assertEqual(self.counts(), (0,) * 7)
        # Invalid/empty timezone is permitted ONLY for a plain-chat probe.
        self.assertEqual(request(self.port, FIRST_OFFLINE, dict(self.body, timezone=""))[0], 200)
        for changes in ({"text": "提醒我买牛奶"}, {"title": "changed"}):
            code, rejection = request(self.port, FIRST_OFFLINE, dict(self.body, **changes))
            self.assertNotEqual(code, 200)
            self.assertNotIn("no_write", rejection)
        self.assertEqual(self.counts(), (1, 2, 1, 0, 0, 0, 0))

    def test_rolled_back_acceptance_has_no_pair_or_recoverable_receipt(self):
        with self.store._lock:
            self.store._db.execute("""CREATE TEMP TRIGGER broken BEFORE INSERT ON assistant_messages
                 WHEN NEW.role='assistant' BEGIN SELECT RAISE(ABORT,'synthetic fault'); END""")
        status, error = request(self.port, FIRST_OFFLINE, self.body)
        self.assertNotEqual(status, 200)
        self.assertNotIn("no_write", error)
        self.assertNotEqual(request(self.port, self.receipt())[0], 200)
        self.assertEqual(self.counts(), (0,) * 7)

    def test_stale_identity_wrong_shape_and_browser_boundary_reject_before_acceptance(self):
        for extra in ({"model": "never"}, {"attachments": []}, {"approval": True}, {"retry": True},
                      {"thread_id": self.thread}, {"epoch": "0" * 32}, {"operation_id": " " + self.body["operation_id"]},
                      {"text": " altered "}, {"timezone": None}):
            code, rejection = request(self.port, FIRST_OFFLINE, dict(self.body, **extra))
            self.assertNotEqual(code, 200)
            self.assertNotIn("no_write", rejection)
        raw = json.dumps(self.body).replace('"title":', '"title":"different","title":')
        origin = f"http://127.0.0.1:{self.port}"
        for method, path, body, headers, expected in (
            ("POST", FIRST_OFFLINE, raw, {"Origin": origin, "Sec-Fetch-Site": "same-origin"}, 400),
            ("POST", FIRST_OFFLINE, json.dumps(self.body), {"Sec-Fetch-Site": "same-site"}, 403),
            ("POST", FIRST_OFFLINE, json.dumps(self.body), {"Sec-Fetch-Site": "same-origin"}, 403),
            ("GET", self.receipt(), None, {"Sec-Fetch-Site": "same-site"}, 403)):
            with closing(HTTPConnection("127.0.0.1", self.port, timeout=5)) as conn:
                conn.request(method, path, body, {**headers, "Content-Type": "application/json"})
                self.assertEqual(conn.getresponse().status, expected)
        self.assertEqual(self.counts(), (0,) * 7)

    def test_no_grant_for_other_modes_or_private_mobile_api(self):
        for idx, options in enumerate((dict(enable_first_offline_turn=False), dict(model="synthetic-disabled-test"))):
            with running_httpd(self.db.with_name(f"other-{idx}.sqlite"), **options) as service:
                overview = request(service.server_port, ROOT)[1]
                self.assertFalse(overview["first_offline_turn_enabled"])
                with patch.object(service.assistant, "_answer", side_effect=AssertionError):
                    status, error = request(service.server_port, FIRST_OFFLINE,
                                            dict(self.body, epoch=overview["memory_create_epoch"]))
                self.assertNotEqual(status, 200)
                self.assertNotIn("no_write", error)
                self.assertEqual(service.assistant.store.threads(), [])
        # Private helpers, trust contexts and the mobile route table never opt in.
        from mobile_policy import plan_request
        for method, path in (("GET", self.receipt()), ("POST", FIRST_OFFLINE)):
            self.assertIsNone(plan_request(method, path))
        for kw in ({}, {"legacy_turn_fencing": True}, {"native_chat_only": object()}, {"file_watch": object()}):
            api = AssistantAPI(self.store, **kw, first_offline_owner=bool(kw))
            self.assertFalse(api._can_first_offline())
            with self.assertRaises(ValueError):
                api.handle("POST", FIRST_OFFLINE, dict(self.body, epoch=api._memory_create_epoch))

    def test_fresh_windows_custody_does_not_publish_or_admit_the_route(self):
        # Actual fresh-data guard and service, empty synthetic private
        # profile. Not a Win11 native custody proof.
        profile = self.db.parent / "fixture-profile"
        profile.mkdir()
        special = profile / "Dottttt" / "data" / "assistant.sqlite"
        with patch.dict(os.environ, LOCALAPPDATA=str(profile)), running_httpd(special, _first_windows_data=True) as service:
            overview = request(service.server_port, ROOT)[1]
            self.assertFalse(overview["model_enabled"])
            self.assertFalse(overview["first_offline_turn_enabled"])
            body = dict(self.body, epoch=overview["memory_create_epoch"])
            self.assertNotEqual(request(service.server_port, FIRST_OFFLINE, body)[0], 200)
            self.assertNotEqual(request(service.server_port, self.receipt(body))[0], 200)
            self.assertEqual(service.assistant.store.threads(), [])

    def test_optional_native_text_pin_is_offline_admission_not_model_permission(self):
        if sys.platform not in ("darwin", "linux"):
            self.skipTest("Unix native text pin only")
        from server import _NATIVE_TEXT_STORE
        from ordinary_native_text_owner import NativeTextOwner, NativeWorkspacePin
        db = self.db.parent.resolve() / "native.sqlite"
        with closing(AssistantStore(db)):
            pass
        db.chmod(0o600)
        with running_httpd(db, _native_text_store=_NATIVE_TEXT_STORE) as service:
            api, store = service.assistant, service.assistant.store
            self.assertIs(type(store._ordinary_native_text_pin), NativeWorkspacePin)
            pin = store._ordinary_native_text_pin
            self.assertTrue(pin.current())
            port = service.server_port
            overview = request(port, ROOT)[1]
            self.assertTrue(overview["first_offline_turn_enabled"])
            self.assertFalse(overview["model_enabled"])
            body = dict(self.body, epoch=overview["memory_create_epoch"])
            writes, request_scope = [], local()
            original = api.handle
            def handle(method, path, *args):
                request_scope.first = method == "POST" and path == FIRST_OFFLINE
                try:
                    return original(method, path, *args)
                finally:
                    request_scope.first = False
            def trace(sql):
                if getattr(request_scope, "first", False) and sql in ("BEGIN IMMEDIATE", "COMMIT", "ROLLBACK"):
                    writes.append(sql)
            owner = NativeTextOwner(db, store, service_port=port, alive=service._native_text_lifetime.is_set)
            try:
                store._db.set_trace_callback(trace)
                with patch.object(api, "handle", handle), patch.object(api, "_model_response", side_effect=AssertionError), \
                     patch.object(api, "_answer", side_effect=AssertionError), \
                     patch.object(store, "begin_native_model_turn", side_effect=AssertionError):
                    status, result = request(port, FIRST_OFFLINE, body)
                    self.assertEqual(status, 200)
                    self.assertEqual(request(port, self.receipt(body)), (200, result))
                    self.assertEqual(writes, ["BEGIN IMMEDIATE", "COMMIT"])
                    self.assertEqual(2, len(store.history(self.thread)))
                    self.assertEqual(OFFLINE, result["turn"]["assistant_message"]["text"])
                    # Exact created thread can be explicitly selected later,
                    # but its offline receipt confers no model send approval.
                    model_port = 11434 if port != 11434 else 11435
                    offer = owner.prepare(self.thread, 1, "Synthetic separately reviewed text", "synthetic", model_port)
                    self.assertEqual(owner.run(offer).state, "not_authorized")
                    self.assertEqual(2, len(store.history(self.thread)))
                    self.assertTrue(pin.current())
                    self.assertIs(store._ordinary_native_text_pin, pin)
                with store._lock:
                    self.assertEqual(store._db.execute("SELECT COUNT(*) FROM assistant_native_turn_origins").fetchone()[0], 0)
                    self.assertEqual(store._db.execute("SELECT COUNT(*) FROM temp.sqlite_master").fetchone()[0], 0)
            finally:
                owner.close()
                store._db.set_trace_callback(None)

    def test_receipt_digest_rejects_altered_rows_and_witness_cap_does_not_evict(self):
        with patch("assistant_api.FIRST_OFFLINE_CAP", 1):
            status, result = request(self.port, FIRST_OFFLINE, self.body)
            self.assertEqual(status, 200)
            another = dict(self.body, operation_id=str(uuid4()))
            code, error = request(self.port, FIRST_OFFLINE, another)
            self.assertNotEqual(code, 200)
            self.assertNotIn("no_write", error)
            self.assertEqual(request(self.port, self.receipt()), (200, result))
            with self.store._tx(True):
                self.store._db.execute("UPDATE assistant_threads SET title=? WHERE id=?",
                                       ("altered", self.thread))
            code, error = request(self.port, self.receipt())
            self.assertNotEqual(code, 200)
            self.assertNotIn("no_write", error)
            self.assertEqual(self.counts(), (1, 2, 1, 0, 0, 0, 0))

    def test_interruption_after_real_commit_before_witness_is_unknown_never_replay(self):
        api = self.service.assistant
        with patch.object(api, "_first_offline_digest", side_effect=ValueError("synthetic post-commit fault")):
            code, error = request(self.port, FIRST_OFFLINE, self.body)
            self.assertNotEqual(code, 200)
            self.assertNotIn("no_write", error)
        self.assertEqual(self.counts(), (1, 2, 1, 0, 0, 0, 0))
        for route, body in ((self.receipt(), None), (FIRST_OFFLINE, self.body),
                            (FIRST_OFFLINE, dict(self.body, text="提醒我买牛奶"))):
            code, error = request(self.port, route, body)
            self.assertNotEqual(code, 200)
            self.assertNotIn("no_write", error)
        history = ROOT + "/threads/" + self.thread
        self.assertEqual([row["text"] for row in request(self.port, history)[1]["messages"]],
                         [self.body["text"], OFFLINE])  # Data is real, not a receipt.
        self.assertEqual(self.counts(), (1, 2, 1, 0, 0, 0, 0))

    def test_concurrent_same_id_cannot_reclassify_or_publish_unmarked_receipt(self):
        api = self.service.assistant
        committed, release = Event(), Event()
        original = self.store._begin_first_offline_turn
        def hold(*args, **kwargs):
            result = original(*args, **kwargs)
            committed.set()             # Genuine SQLite write COMMIT returned.
            if not release.wait(4):
                raise ValueError("fixture did not release committed turn")
            return result
        with patch.object(self.store, "_begin_first_offline_turn", hold), ThreadPoolExecutor(1) as worker:
            submit = worker.submit(request, self.port, FIRST_OFFLINE, self.body)
            try:
                self.assertTrue(committed.wait(4))
                self.assertEqual(self.counts(), (1, 2, 1, 0, 0, 0, 0))
                for route, body in ((self.receipt(), None), (FIRST_OFFLINE, self.body),
                                    (FIRST_OFFLINE, dict(self.body, text="提醒我买牛奶"))):
                    code, error = request(self.port, route, body)
                    self.assertNotEqual(code, 200)
                    self.assertNotIn("no_write", error)
            finally:
                release.set()
            code, result = submit.result(timeout=5)
            self.assertEqual(code, 200)
        self.assertEqual(request(self.port, self.receipt()), (200, result))
        self.assertEqual(self.counts(), (1, 2, 1, 0, 0, 0, 0))
