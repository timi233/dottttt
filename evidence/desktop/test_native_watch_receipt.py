"""Actual native controls + loopback service: historical file events, not reminders."""
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import os
import sqlite3
import sys
import unittest
from unittest.mock import Mock, patch

from assistant_desktop import AssistantAPI, AssistantWindow, BASE, _read_watch_alert_source, _watch_alert_key
from file_watch import FileWatch
from test_file_watch import private_write
from test_task_alerts import running_httpd


def wait(predicate, tick=lambda: None):
    deadline = monotonic() + 7
    while monotonic() < deadline:
        tick()
        result = predicate()
        if result:
            return result
        sleep(.02)
    raise AssertionError("expected local fixture state did not arrive")


@contextmanager
def desktop(api):
    import tkinter as tk
    root = tk.Tk()
    errors = []
    root.report_callback_exception = lambda _, err, __: errors.append(err)
    win = AssistantWindow(root, api)
    try:
        wait(lambda: win.snapshot and not win.active, root.update)
        frame, _, box, pane = win.panels["alerts"]
        win.tabs.select(frame)
        root.update()
        def choose(alert):
            pos = box._row_ids.index(alert["id"])
            box.selection_clear(0, 'end')
            box.selection_set(pos)
            box.event_generate('<<ListboxSelect>>')
            root.update()
        yield win, choose, lambda: pane.get('1.0', 'end-1c')
        if errors:
            raise AssertionError(errors)
    finally:
        for alarm in root.tk.splitlist(root.tk.call('after', 'info')):
            root.after_cancel(alarm)
        root.destroy()


class WatchKeyTest(unittest.TestCase):
    def test_requires_file_notice_only_and_exact_namespace(self):
        row = {"kind": "file-watch", "state": "unread", "id": "watch:"+"a"*32, "rule_id":"b"*32}
        self.assertEqual(_watch_alert_key(row), ("a"*32, "b"*32))
        for edit in ({"kind":"task"}, {"id":"a"*32}, {"rule_id":"fixture.txt"},
                     {"thread_id":"a"*32}, {"task_id":"a"*32}, {"state":"read"}):
            self.assertIsNone(_watch_alert_key({**row, **edit}))


    def test_unrelated_malformed_or_acknowledged_receipt_cannot_be_displayed(self):
        target = ("a"*32, "b"*32)
        good = dict(receipt_id=target[0], rule_id=target[1], filename="arrival.txt", revision=1)
        api = Mock()
        for response in ([], {"receipt":None}, *({"receipt": {**good, **bad}} for bad in (
                {"receipt_id":target[1]}, {"rule_id":target[0]}, {"filename":"../other.txt"},
                {"revision":True}, {"revision":0}, {"text":"not a receipt field"}))):
            api.request.return_value = response
            self.assertIsNone(_read_watch_alert_source(api, target))


@unittest.skipUnless(sys.platform.startswith("linux") and os.environ.get("DISPLAY"), "private Linux Tk display required")
class NativeFileReceiptTest(unittest.TestCase):
    def test_closed_window_offline_event_switch_restart_open_exact_mark_read(self):
        # No model or connectors are configured; both names and text are synthetic.
        with TemporaryDirectory() as tmp, patch("file_watch_workbench.POLL_INTERVAL", .06):
            db = Path(tmp) / "test.sqlite"
            db.touch(mode=0o600)
            folder = db.parent / "dot-watch"
            path_a, path_b = folder / "arrival-a.txt", folder / "arrival-b.txt"
            def action(api, name, **kwargs):
                return api.request(BASE+"/file-watch", {"action":name, **kwargs})
            def notices(api):
                return [a for a in api.request(BASE)["alerts"] if a.get("kind") == "file-watch"]
            with running_httpd(db, enable_file_watch=True) as server:
                api = AssistantAPI(server.server_port)
                action(api, "prepare")
                private_write(path_a, b"synthetic baseline")
                first = action(api, "arm", confirm=True, filename=path_a.name)["active"]
                with desktop(api) as (win, _, _):
                    self.assertEqual(win.snapshot["alerts"], [])
                # No client is open, service is running. Missing input is not success.
                missing = Event()
                poll = FileWatch.poll

                def observe(watcher):
                    result = poll(watcher)
                    if result["status"] == "unavailable":
                        missing.set()
                    return result

                with patch.object(FileWatch, "poll", observe):
                    path_a.unlink()
                    self.assertTrue(missing.wait(4))
                self.assertEqual(notices(api), [])
                private_write(path_a, b"private marker A")
                a, = wait(lambda: notices(api))
                action(api, "stop", rule_id=first["rule_id"])
                path_a.unlink()
                private_write(path_b, b"synthetic baseline")
                second = action(api, "arm", confirm=True, filename=path_b.name)["active"]
                private_write(path_b, b"private marker B")
                wait(lambda: len(notices(api)) == 2)
            with running_httpd(db, enable_file_watch=True) as server:
                api = AssistantAPI(server.server_port)
                b, = [n for n in notices(api) if n["id"] != a["id"]]
                self.assertNotEqual(a["rule_id"], b["rule_id"])
                self.assertEqual(action(api, "inspect", receipt_id=a["id"][6:], rule_id=second["rule_id"]),
                                 {"receipt":None})
                with desktop(api) as (win, choose, pane):
                    choose(a)
                    self.assertNotIn(path_b.name, pane())
                    self.assertNotIn(path_a.name, pane())
                    self.assertEqual(win._open_alert_button.cget("text"), "查看变更回执")
                    # A service reply from A arrives after selection changed to B.
                    started, release = Event(), Event()
                    real = api.request
                    def delay(path, data=None):
                        result = real(path, data)
                        if data and data.get("action") == "inspect":
                            started.set()
                            if not release.wait(4):
                                raise AssertionError("fixture did not release local result")
                        return result
                    with patch.object(api, "request", delay):
                        try:
                            win._open_alert_button.invoke()
                            wait(started.is_set, win.root.update)
                            choose(b)
                        finally:
                            release.set()
                        wait(lambda: not win.active, win.root.update)
                        self.assertNotIn(path_a.name, pane())
                    choose(a)
                    win._open_alert_button.invoke()
                    wait(lambda: path_a.name in pane(), win.root.update)
                    self.assertIn("第 1 次确认变更", pane())
                    self.assertNotIn("private marker", pane())
                    self.assertNotIn(path_b.name, pane())
                    self.assertEqual({x["id"] for x in notices(api)}, {a["id"], b["id"]})
                    # Use the actual visible native button to acknowledge A only.
                    from evidence.desktop.test_ordinary_memory_native import OrdinaryMemoryNative
                    OrdinaryMemoryNative().click(win.panels["alerts"][0], "标为已读")
                    wait(lambda: not win.active and a["id"] not in win.panels["alerts"][2]._row_ids, win.root.update)
                self.assertEqual(action(api, "inspect", receipt_id=a["id"][6:], rule_id=first["rule_id"]),
                                 {"receipt":None})
            with running_httpd(db, enable_file_watch=True) as server:
                api = AssistantAPI(server.server_port)
                with desktop(api) as (win, choose, pane):
                    self.assertEqual(win.snapshot["alerts"], [b])
                    choose(b)
                    win._open_alert_button.invoke()
                    wait(lambda: path_b.name in pane(), win.root.update)
                    self.assertNotIn(path_a.name, pane())
            with closing(sqlite3.connect(db)) as conn:
                self.assertEqual(conn.execute(
                    "SELECT COUNT(*),COUNT(acknowledged_ns) FROM dot_file_watch_receipts").fetchone(), (2, 1))
