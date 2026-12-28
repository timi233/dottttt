"""A genuine pending completion can outlive the client that first wrote it."""
from contextlib import closing
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from assistant_store import AssistantStore
from desktop import ClientError
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "private native display and isolated HTTP required")
class NativeFollowupInflight(unittest.TestCase):
    def test_open_observed_before_first_commit_does_not_reauthorize_post(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "followup.sqlite"
        due = "2099-07-09T10:00:00Z"
        with closing(AssistantStore(db)) as store:
            a, b = [store.new_followup("同名跟进", "同样的下一步", due) for _ in range(2)]
        case = native.OrdinaryMemoryNative()
        queued, release, first_done = Event(), Event(), Event()
        writes, opens, receipts, exceptions = [], [], [], []
        request, complete = AssistantAPI.request, AssistantStore.complete_followup
        route = BASE + "/followups"
        def before_tx(store, key):
            if key == a["id"] and not queued.is_set():
                queued.set()
                if not release.wait(7):
                    raise AssertionError("private fixture did not release first completion")
            return complete(store, key)

        def wire(api, path, data=None, **kwargs):
            if path == route and data is not None:
                writes.append(dict(data))
                if len(writes) == 1:
                    # The genuine HTTP handler remains queued before its DB transaction;
                    # the client loses the receipt. No write/result is fabricated.
                    def original_post():
                        try:
                            receipts.append(request(api, path, data, **kwargs))
                        except Exception as exc:
                            exceptions.append(exc)
                        finally:
                            first_done.set()
                    Thread(target=original_post, daemon=True).start()
                    self.assertTrue(queued.wait(4))
                    raise ClientError("合成：请求已到达，原回执未收到")
            doc = request(api, path, data, **kwargs)
            if path == BASE and queued.is_set() and not release.is_set():
                opens.append(next(r["state"] for r in doc["followups"] if r["id"] == a["id"]))
            return doc

        phase = 0
        def drive(app):
            nonlocal phase, a, b
            if not app.snapshot or app.active:
                return False
            frame = app.panels["followups"][0]
            if phase == 0:
                app.tabs.select(frame)
                # Initial sort order is platform-dependent; select the same real
                # item subsequently by immutable ID, never by the shared text.
                if app.selected_record("followups")["id"] == b["id"]:
                    a, b = b, a
                self.assertEqual(app.selected_record("followups"), a)
                case.click(frame, "完成所选")
            elif phase == 1:
                if not opens:
                    return False
                self.assertEqual(app.selected_record("followups"), a)
                case.click(frame, "完成所选")
            elif phase == 2:
                # The same physical button is read-only during uncertainty. A fresh,
                # genuinely-open snapshot cannot prove the first handler stopped.
                self.assertEqual(writes, [{"id": a["id"], "complete": True,
                                           "epoch": app.snapshot["memory_create_epoch"]}])
                detail=app.panels["followups"][3].get("1.0", "end-1c")
                self.assertIn("不会再次提交", detail)
                self.assertIn("关联提醒：状态待核对", detail)
                self.assertNotIn("关联提醒：待触发", detail)
                self.assertEqual(ask.call_count, 1)
                self.assertGreaterEqual(len(opens), 2)
                self.assertTrue(all(state == "open" for state in opens))
                self.assertEqual(app.selected_record("followups"), a)
                self.assertEqual(next(row for row in app.snapshot["followups"] if row["id"] == b["id"]), b)
                release.set()
            elif phase == 3:
                if not first_done.is_set():
                    return False
                self.assertFalse(exceptions)
                app.refresh(explicit=True)
            else:
                current = next(row for row in app.snapshot["followups"] if row["id"] == a["id"])
                self.assertEqual(current, receipts[0])
                self.assertEqual(current["state"], "done")
                self.assertNotIn(a["id"], app._unverified_followups)
                self.assertEqual(next(row for row in app.snapshot["followups"] if row["id"] == b["id"]), b)
                plans = {row["id"]: row["state"] for row in app.snapshot["reminders"]}
                self.assertEqual((plans[a["reminder_id"]], plans[b["reminder_id"]]), ("cancelled", "scheduled"))
                self.assertEqual(app.selected_record("followups")["id"],a["id"])
                self.assertIn("关联提醒：已撤回",app.panels["followups"][3].get("1.0","end-1c"))
                self.assertEqual(len(writes), 1)
                return True
            phase += 1
            return False

        try:
            with patch.object(AssistantStore, "complete_followup", before_tx), patch.object(
                    AssistantAPI, "request", wire), patch("tkinter.messagebox.askyesno", return_value=True) as ask:
                case.run_app(db, drive)
        finally:
            release.set()
            if queued.is_set():
                first_done.wait(4)
