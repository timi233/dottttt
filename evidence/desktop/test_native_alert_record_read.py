"""Native notification -> exact current plan, with genuine loopback HTTP/SQLite."""
from contextlib import closing
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from assistant_store import AssistantStore
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "private native X11 required")
class NativeAlertRecordRead(unittest.TestCase):
    def scenario(self, kind, *, delay=False):
        fixture = native.OrdinaryMemoryNative()
        db = Path(self.enterContext(TemporaryDirectory())) / "owned.sqlite"
        due = "2020-01-01T09:10:00+08:00"
        with closing(AssistantStore(db)) as store:
            if kind == "followup":
                records = [store.new_followup("同名事项", "核对原文件", due) for _ in range(2)]
            else:
                records = [store.schedule("同名事项", due) for _ in range(2)]
            target, sibling = records
            store.tick()
        link = target["reminder_id"] if kind == "followup" else target["id"]
        sibling_link = sibling["reminder_id"] if kind == "followup" else sibling["id"]
        label = "查看跟进" if kind == "followup" else "查看提醒计划"
        original = AssistantAPI.request
        ui_reads, ui_writes = [], []
        armed, captured, release = Event(), Event(), Event()
        owner = None

        def observe(client, path, data=None, **kwargs):
            result = original(client, path, data, **kwargs)
            if client is owner:
                if data is not None:
                    ui_writes.append((path, data))
                elif path == BASE and armed.is_set():
                    ui_reads.append(result)
                    if delay and not captured.is_set():
                        captured.set()
                        if not release.wait(6):
                            raise AssertionError("held genuine overview was never released")
            return result

        stage = 0
        selected = None
        def driver(app):
            nonlocal stage, owner, selected
            if not app.snapshot:
                return False
            frame, _, box, _ = app.panels["alerts"]
            def select(reminder_id):
                index, = [i for i,r in enumerate(app.snapshot["alerts"]) if r["reminder_id"]==reminder_id]
                box.selection_clear(0, "end")
                box.selection_set(index)
                box.activate(index)
                box.event_generate("<<ListboxSelect>>")
            if stage == 0:
                if app.active:
                    return False
                owner = app.api
                client = AssistantAPI(owner.port)  # separate local owner client
                app.tabs.select(frame)
                select(link)
                selected = app.selected_record("alerts")
                self.assertEqual(len(app.snapshot["alerts"]), 2)
                if not delay:
                    if kind == "followup":
                        reply = client.request(BASE+"/followups", {"id":target["id"],"complete":True})
                        self.assertEqual(reply["state"], "done")
                    else:
                        self.assertEqual(client.request(BASE+"/alerts", {"id":selected["id"],"dismiss":True}), {"ok":True})
                    self.assertEqual([r["reminder_id"] for r in client.request(BASE)["alerts"]], [sibling_link])
                    self.assertEqual(app.selected_record("alerts"), selected, "fixture no longer has a stale displayed notice")
                armed.set()
                fixture.click(frame, label)
                # A fresh read is not a navigation grant merely because the
                # old list displayed a button. The original bug jumps now.
                self.assertEqual(app.tabs.select(), str(frame),
                                 "stale native notification jumped before current binding was read")
            elif stage == 1 and delay:
                if not captured.is_set():
                    return False
                select(sibling_link)
                self.assertEqual(app.selected_record("alerts")["reminder_id"], sibling_link)
                release.set()
            elif stage == 1:
                if app.active:
                    return False
                self.assertTrue(ui_reads, "native click never read current HTTP state")
                self.assertEqual(app.tabs.select(), str(frame))
                self.assertIn("未打开", app.status.get())
                self.assertEqual(ui_writes, [])
                return True
            else:
                if app.active:
                    return False
                self.assertTrue(ui_reads)
                self.assertEqual(app.tabs.select(), str(frame), "late read stole selection")
                self.assertEqual(app.selected_record("alerts")["reminder_id"], sibling_link)
                self.assertEqual(ui_writes, [])
                return True
            stage += 1
            return False
        try:
            with patch.object(AssistantAPI, "request", observe):
                fixture.run_app(db, driver)
        finally:
            release.set()
        with closing(AssistantStore(db)) as store:
            self.assertEqual({r["reminder_id"] for r in store.alerts()},
                             {link,sibling_link} if delay else {sibling_link})
            if kind == "followup":
                self.assertEqual({r["id"]:r["state"] for r in store.followups()},
                                 {target["id"]: "open" if delay else "done", sibling["id"]:"open"})

    def test_other_client_finished_followup_before_source_click(self):
        self.scenario("followup")

    def test_other_client_read_reminder_before_source_click(self):
        self.scenario("reminder")

    def test_fresh_source_read_cannot_redirect_after_user_selects_sibling(self):
        self.scenario("followup", delay=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
