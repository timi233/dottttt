"""Private chat provenance and catch-up across real local service lifetimes."""
from contextlib import closing
from datetime import datetime, timezone
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI, ROOT
from assistant_store import AssistantStore, utc
from assistant_desktop import AssistantAPI as DesktopClient
from mobile_policy import plan_request
from mobile_projection import dashboard_projected, MobileProjectionScope
from server import Workbench
from test_proposal_http import local_app, request


START = datetime(2020, 1, 1, tzinfo=timezone.utc)
DUE = "2020-01-01T00:10:00+00:00"
REMINDER = "十分钟后提醒我核对验收结果"
FOLLOWUP = "记个跟进：测试任务；下一步核对验收结果；提醒时间：十分钟后"


def route(thread):
    return f"{ROOT}/threads/{thread}"


def approve(api, thread, text=REMINDER):
    path = route(thread) + "/proposals"
    preview = api.handle("POST", path, {"text": text, "timezone": "+08:00"})["proposal"]
    return api.handle("POST", path, {"id": preview["id"], "decision": "approve"})["proposal"]


class ThreadReminderTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "synthetic.sqlite"
        with closing(AssistantStore(self.db)) as store, patch(
            "assistant_store.utc", side_effect=lambda v=None: utc(START if v is None else v)
        ):
            api = AssistantAPI(store)
            self.a, self.b = (api.handle("POST", ROOT + "/threads", {"title": "同名会话"})["id"]
                              for _ in range(2))
            self.first = approve(api, self.a)
            self.second = approve(api, self.b)
            self.manual = store.schedule("核对验收结果", DUE)
            self.assertEqual(store.tick("2020-01-01T00:09:59.999999Z"), [])
            self.assertEqual(store.alerts(), [])

    def test_scheduler_catches_up_once_and_read_receipt_survives_restart(self):
        path = route(self.a) + "/alerts"
        with local_app(self.db) as port:
            # No dashboard GET, which would itself call tick(). Wait only for
            # the restarted background scheduler, using the read-only route.
            deadline = time.monotonic() + 5
            while True:
                code, state = request(port, path)
                self.assertEqual(code, 200, state)
                if state["alerts"]:
                    break
                if time.monotonic() >= deadline:
                    self.fail("scheduler did not deliver the overdue reminder")
                time.sleep(.025)
            first, = state["alerts"]
            other, = request(port, route(self.b) + "/alerts")[1]["alerts"]
            self.assertNotEqual(first["id"], other["id"])
            for notice, proposal in ((first, self.first), (other, self.second)):
                self.assertEqual(notice["thread_id"], proposal["thread_id"])
                self.assertEqual(notice["message_id"], proposal["message_id"])
                self.assertEqual(notice["reminder_id"], proposal["receipt"]["reminder_id"])
                self.assertEqual(notice["state"], "unread")
            self.assertEqual(request(port, route(self.a) + "/proposals",
                                     {"id": self.first["id"], "decision": "approve"}),
                             (200, {"status": "decided", "proposal": self.first}))
            client = DesktopClient(port)
            snapshot = client.request(ROOT)
            self.assertEqual(len(snapshot["reminders"]), 3)
            self.assertEqual(len(snapshot["alerts"]), 3)
            manual, = (r for r in snapshot["alerts"] if r["reminder_id"] == self.manual["id"])
            self.assertNotIn("thread_id", manual)
            self.assertNotIn("message_id", manual)
            self.assertCountEqual(snapshot["alerts"], [manual, first, other])
            self.assertEqual(request(port, path), (200, state))
            self.assertEqual(client.request(ROOT + "/alerts", {"id": first["id"], "dismiss": True}),
                             {"ok": True})
        with local_app(self.db) as port:
            self.assertCountEqual(request(port, ROOT)[1]["alerts"], [manual, other])
            self.assertEqual(request(port, path), (200, {"alerts": []}))
            self.assertEqual(request(port, route(self.b) + "/alerts"), (200, {"alerts": [other]}))
            msg, = request(port, route(self.a))[1]["messages"]
            self.assertEqual(msg["id"], self.first["message_id"])
            self.assertEqual(msg["role"], "user")  # no new chat/model turns
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM assistant_alerts").fetchone()[0], 3)

    def test_read_only_not_a_mobile_grant_or_an_execution_path(self):
        path = route(self.a) + "/alerts"
        with closing(AssistantStore(self.db)) as store:
            api = AssistantAPI(store)
            self.assertEqual(api.handle("GET", path), {"alerts": []})
            self.assertTrue(all(r["state"] == "scheduled" for r in store.reminders()))
            store.tick(DUE)
            expected = {"alerts": store.thread_alerts(self.a)}
            self.assertEqual([alert["message_id"] for alert in expected["alerts"]], [self.first["message_id"]])
            self.assertIsNone(plan_request("GET", path, session_verified=True,
                                          origin_acceptable=True, thread_allowed=lambda _: True))
            scope = MobileProjectionScope(session_verified=True, thread_ids=frozenset({self.a}))
            self.assertEqual(dashboard_projected(api.handle("GET", ROOT), scope=scope),
                             {"threads": [{"id": self.a}], "alerts": []})
            for val in (None, "", "0" * 32):
                with self.assertRaises(ValueError):
                    store.thread_alerts(val)
        def reminder_state():
            with closing(sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True)) as db:
                return tuple(db.execute(f"SELECT * FROM {table} ORDER BY id").fetchall() for table in (
                    "assistant_threads", "assistant_messages", "assistant_local_proposals",
                    "assistant_reminders", "assistant_alerts"))

        before = reminder_state()
        # This case replays already-due reminder state, not first-run
        # Workbench DDL. Finish the unrelated, empty attachment schema once
        # on the same disposable database, with no worker or listener. The
        # real child still takes its usual lease, runs startup and serves
        # within the unchanged local_app deadline. Cold start is separate.
        with closing(Workbench(self.db, _defer_worker=True)) as prepared:
            self.assertIsNone(prepared.worker.ident)

        self.assertEqual(reminder_state(), before)
        with local_app(self.db, observe_slow_startup=True) as port:
            # The warm-up owner closed. The actual serving child must now
            # hold its own ordinary Workbench lease; a stub cannot pass.
            lease = self.db.with_name(self.db.name + ".service-lock")
            with closing(sqlite3.connect(lease, timeout=0)) as contender:
                with self.assertRaises(sqlite3.OperationalError) as denied:
                    contender.execute("BEGIN IMMEDIATE")
                self.assertEqual(denied.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
            self.assertEqual(request(port, path, {"dismiss": True})[0], 400)
            self.assertEqual(request(port, path + "?thread=" + self.b)[0], 400)
            self.assertEqual(request(port, route("0" * 32) + "/alerts")[0], 400)
            origin = f"http://127.0.0.1:{port}"
            for headers, status in (({"Origin": origin}, 200), ({"Origin": "https://other.invalid"}, 403),
                                    ({"Host": "other.invalid"}, 403), ({"Sec-Fetch-Site": "cross-site"}, 403)):
                with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
                    conn.request("GET", path, headers=headers)
                    response = conn.getresponse()
                    self.assertEqual(response.status, status)
                    self.assertEqual(response.getheader("Cache-Control"), "no-store")
                    if status == 200:
                        self.assertEqual(json.loads(response.read()), expected)
                    else:
                        self.assertNotIn(self.first["message_id"].encode(), response.read())
        self.assertEqual(reminder_state(), before)

    def test_timed_followup_completion_and_cancellation_do_not_affect_other_threads(self):
        with closing(AssistantStore(self.db)) as store, patch(
            "assistant_store.utc", side_effect=lambda v=None: utc(START if v is None else v)
        ):
            api = AssistantAPI(store)
            follow = approve(api, self.a, FOLLOWUP)
            store.cancel_reminder(self.first["receipt"]["reminder_id"])
            # The confirmed record drops off the bounded proposal view.
            for _ in range(50):
                api.handle("POST", route(self.a) + "/proposals", {"text": REMINDER, "timezone": "+08:00"})
            self.assertNotIn(follow["id"], [p["id"] for p in store.proposals(self.a)])
        with closing(AssistantStore(self.db)) as store:
            store.tick(DUE)
            only, = store.thread_alerts(self.a)
            self.assertEqual(only["message_id"], follow["message_id"])
            store.complete_followup(follow["receipt"]["target_id"])
        with closing(AssistantStore(self.db)) as store:
            self.assertEqual(store.tick(DUE), [])
            self.assertEqual(store.thread_alerts(self.a), [])
            other, = store.thread_alerts(self.b)
            self.assertEqual(other["message_id"], self.second["message_id"])

    def test_invalid_source_never_rebinds_to_a_similar_conversation(self):
        with closing(AssistantStore(self.db)) as store:
            store.tick(DUE)
        # Simulate a damaged legacy import; normal app FKs prevent deletion.
        with closing(sqlite3.connect(self.db, isolation_level=None)) as db:
            db.execute("PRAGMA foreign_keys=OFF")
            db.execute("UPDATE assistant_messages SET thread_id=? WHERE id=?",
                       (self.b, self.first["message_id"]))
            db.execute("DELETE FROM assistant_messages WHERE id=?", (self.second["message_id"],))
        with closing(AssistantStore(self.db)) as store:
            self.assertEqual(store.thread_alerts(self.a), [])
            self.assertEqual(store.thread_alerts(self.b), [])
            notices = store.alerts()
            self.assertEqual(len(notices), 3)
            self.assertFalse(any("thread_id" in a or "message_id" in a for a in notices))


if __name__ == "__main__":
    unittest.main()
