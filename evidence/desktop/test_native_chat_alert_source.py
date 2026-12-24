"""Native notification source, synthetic records. No sending, marking read, or approving."""
from contextlib import closing
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from assistant_api import AssistantAPI as Service
from assistant_desktop import AssistantAPI, _alert_source, _read_chat_alert_source
from assistant_store import AssistantStore, utc
from evidence.desktop import test_ordinary_memory_native as native
from test_proposal_http import local_app, request
import test_task_alerts as tasks
from test_thread_reminder_alerts import START, REMINDER, ROOT, approve, route


class SourceBinding(unittest.TestCase):
    def test_only_exact_unread_original_after_final_recheck(self):
        target = tuple(str(i) * 32 for i in range(1, 5))
        row = dict(zip(("id", "reminder_id", "thread_id", "message_id"), target), state="unread")
        path = route(target[2])
        for mutation in ({"task_id": "x"}, {"kind": "file"}, {"rule_id": "x"},
                         {"thread_id": "bad"}, {"message_id": None}, {"state": "dismissed"}):
            self.assertIsNone(_alert_source({**row, **mutation}, [], []))
        self.assertEqual(_alert_source(row, [], []), ("chat", target))
        msg = {"thread_id": target[2], "id": target[3], "role": "user", "text": "原始文字"}
        bound = {"alerts": [row]}
        doc = {"messages": [msg]}

        def check(docs, expected, paths):
            api = Mock()
            api.request.side_effect = docs
            self.assertEqual(_read_chat_alert_source(api, target), expected)
            self.assertEqual([c.args for c in api.request.call_args_list], [(p,) for p in paths])

        index = path + "/alerts"
        check([{"alerts": []}], None, [index])  # don't fetch history when already withdrawn
        check([bound, doc, {"alerts": [dict(row, reminder_id="a" * 32)]}], None, [index, path, index])
        check([bound, doc, {"alerts": [row, row]}], None, [index, path, index])
        for records in ([], [dict(msg, role="assistant")], [msg, dict(msg, role="assistant")],
                        [msg, dict(msg, thread_id="a"*32)], [dict(msg, text=None)]):
            check([bound, {"messages": records}], None, [index, path])
        check([bound, doc, bound], msg["text"], [index, path, index])


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "private native X11 required")
class NativeChatSource(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "ordinary.sqlite"
        with closing(AssistantStore(self.db)) as store, patch(
                "assistant_store.utc", side_effect=lambda v=None: utc(START if v is None else v)):
            api = Service(store)
            self.a, self.b = [store.new_thread("同名会话")["id"] for _ in range(2)]
            self.ap = approve(api, self.a)
            self.bp = approve(api, self.b, REMINDER.replace("十", "10"))
        # First real service (separate process) produces a task notice and leaves
        # a proposal awaiting confirmation on the decoy. Then close the service.
        with local_app(self.db) as port:
            task = tasks.TaskAlertsTests()
            key = task.new_task(port, label="单独的未读任务", expected=1)
            task.upload(port, key)
            task.outcome(port, key, "complete")
            self.pending = request(port, route(self.b) + "/proposals",
                                   {"text": "十分钟后提醒我检查另一项", "timezone": "+08:00"})[1]["proposal"]["id"]
            self.notices = request(port, ROOT)[1]["alerts"]
            self.assertEqual(len(self.notices), 3)
            self.assertEqual([r["task_id"] for r in self.notices if "task_id" in r], [key])
            self.notice, = [r for r in self.notices if r.get("thread_id") == self.a]
            self.assertEqual(self.notice["text"], next(r["text"] for r in self.notices if r.get("thread_id")==self.b))
        self.fixture = native.OrdinaryMemoryNative()

    def test_restart_open_close_and_retire_delayed_reader(self):
        apath = route(self.a)
        writes, reads, stage = [], [], [-1]
        reached, release, arm = Event(), Event(), Event()
        self.addCleanup(release.set)
        real = AssistantAPI.request
        def wire(api, path, data=None, **kw):
            if data is not None:
                writes.append(path)
            if path in (apath, apath + "/alerts"):
                reads.append(path)
            result = real(api, path, data, **kw)
            if path == apath and arm.is_set() and not reached.is_set():
                reached.set()
                if not release.wait(3):
                    raise AssertionError("fixture did not release the completed history read")
            return result

        def driver(app):
            frame, _, box, detail = app.panels["alerts"]
            def select(tid):
                i, = [i for i, r in enumerate(app.snapshot["alerts"]) if r.get("thread_id") == tid]
                box.selection_clear(0, "end"); box.selection_set(i)
                box.event_generate("<<ListboxSelect>>")
            def body(): return detail.get("1.0", "end-1c")
            if not app.snapshot or (app.active and stage[0] != 4):
                return False
            if stage[0] == -1:
                app.tabs.select(frame)
            elif stage[0] == 0:
                self.assertTrue(frame.winfo_ismapped())
                self.assertEqual(app.chat_id, self.b)
                self.assertEqual([p["id"] for p in app.chat_proposals], [self.pending])
                app.compose.insert("1.0", "未发送的合成草稿")
                select(self.a)
                self.assertNotIn(REMINDER, body())
                self.assertEqual(reads, [])
                app._open_alert_button.focus_force()
                self.fixture.click(frame, "查看原消息")
            elif stage[0] == 1:
                self.assertIn(REMINDER, body())
                self.assertNotIn(REMINDER.replace("十", "10"), body())
                self.assertEqual(reads, [apath + "/alerts", apath, apath + "/alerts"])
                self.fixture.click(frame, "收起原消息")
                self.assertNotIn(REMINDER, body())
                self.assertIs(app.root.focus_get(), app._open_alert_button)
            elif stage[0] == 2:
                select(self.b)
                self.fixture.click(frame, "查看原消息")
            elif stage[0] == 3:
                self.assertNotIn(REMINDER, body())
                self.assertIn(REMINDER.replace("十", "10"), body())
                select(self.a)
                self.assertNotIn(REMINDER.replace("十", "10"), body())
                arm.set()
                self.fixture.click(frame, "查看原消息")
            elif stage[0] == 4:
                if not reached.is_set():
                    return False
                select(self.b); select(self.a)
                self.assertNotIn(REMINDER, body())
                release.set()
            elif stage[0] == 5:
                self.assertNotIn(REMINDER, body())
                self.assertEqual(app._open_alert_button.cget("text"), "查看原消息")
                self.assertEqual(app.chat_id, self.b)
                self.assertEqual(app.compose.get("1.0", "end-1c"), "未发送的合成草稿")
                self.assertEqual([p["id"] for p in app.chat_proposals], [self.pending])
                self.assertCountEqual(app.snapshot["alerts"], self.notices)
                self.assertEqual(writes, [])
                return True
            stage[0] += 1

        with patch.object(AssistantAPI, "request", wire):
            self.fixture.run_app(self.db, driver, discard_verified_text=True)
        with local_app(self.db) as port:
            self.assertCountEqual(request(port, ROOT)[1]["alerts"], self.notices)
            proposals = request(port, route(self.b)+"/proposals")[1]["proposals"]
            self.assertEqual([p["id"] for p in proposals if p["state"]=="pending"], [self.pending])


    def test_dismissed_during_read_and_closed_view_discard_original(self):
        stage, writes, reads = [-1], [], []
        arm, held, release = Event(), Event(), Event()
        self.addCleanup(release.set)
        original = AssistantAPI.request

        def wire(api, path, data=None, **kwargs):
            if data is not None:
                writes.append(path)
            result = original(api, path, data, **kwargs)
            if path in (route(self.a), route(self.a) + "/alerts"):
                reads.append(path)
            if arm.is_set() and path == route(self.a) and not held.is_set():
                held.set()
                if not release.wait(3):
                    raise AssertionError("fixture did not release history")
            return result

        def driver(app):
            frame, _, box, detail = app.panels["alerts"]
            if not app.snapshot or (app.active and stage[0] != 4):
                return False
            if stage[0] == -1:
                app.tabs.select(frame)
            elif stage[0] == 0:
                i, = [i for i, r in enumerate(app.snapshot["alerts"]) if r == self.notice]
                box.selection_clear(0, "end"); box.selection_set(i)
                box.event_generate("<<ListboxSelect>>")
                self.fixture.click(frame, "查看原消息")
            elif stage[0] == 1:
                self.assertIn(REMINDER, detail.get("1.0", "end-1c"))
                app.tabs.select(app.chat_tab)
            elif stage[0] == 2:
                self.assertNotIn(REMINDER, detail.get("1.0", "end-1c"))
                app.tabs.select(frame)
            elif stage[0] == 3:
                self.assertNotIn(REMINDER, detail.get("1.0", "end-1c"))
                self.assertEqual(len(reads), 3)  # no read on passive reopen
                arm.set()
                self.fixture.click(frame, "查看原消息")
            elif stage[0] == 4:
                if not held.is_set():
                    return False
                # Independent explicit dismissal in a second real first-party client.
                self.assertEqual(request(app.api.port, ROOT + "/alerts",
                                         {"id": self.notice["id"], "dismiss": True}), (200, {"ok": True}))
                release.set()
            elif stage[0] == 5:
                self.assertNotIn(REMINDER, detail.get("1.0", "end-1c"))
                self.assertIn("未能核对原消息", app.status.get())
                self.assertEqual(app.chat_id, self.b)
                self.assertEqual(writes, [])
                self.assertCountEqual(request(app.api.port, ROOT)[1]["alerts"],
                                      [r for r in self.notices if r != self.notice])
                return True
            stage[0] += 1

        with patch.object(AssistantAPI, "request", wire):
            self.fixture.run_app(self.db, driver)


if __name__ == "__main__":
    unittest.main()
