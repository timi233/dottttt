"""Ordinary attachment handoff: distinguish two long instructions before a permanent link."""
from contextlib import closing
import json
import sqlite3
import unittest
from unittest.mock import patch

from evidence.browser import test_dashboard_poll_receipt_webkit as harness
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler
import test_task_alerts as task_helpers
from assistant_desktop import BASE


class ExactLinkPreview(unittest.TestCase):
    setUp = harness.DashboardPollWebKit.setUp

    def test_cancel_one_link_the_other_by_exact_instruction(self):
        port, wb = self.srv.server_port, self.srv.workbench
        title = "季度资料"
        thread = self.api.request(BASE + "/threads", {"title": title})["id"]
        # Legacy previews of these *different* tasks were identical. The last
        # target is critical; the other difference is only in the middle.
        prefix = "核对账目𠮷，保持原始记录。" * 18
        texts = [prefix + office + "：逐项核实所有附注。" * 12 + end
                 for office, end in (("北馆", "仅用于内部草稿"), ("南馆", "生成最终归档"))]
        fixture = task_helpers.TaskAlertsTests()
        tasks = [fixture.new_task(port, label=s, expected=None) for s in texts]
        self.assertEqual([wb.status(k)["instruction"] for k in tasks], texts)
        posts, task_reads = [], []
        original = Handler.reply
        def observe(handler, status, body, html=False):
            if handler.server is self.srv and handler.command == "POST":
                posts.append((handler.path, status))
            if handler.server is self.srv and handler.command == "GET" and handler.path in ("/api/tasks/" + task for task in tasks):
                task_reads.append(handler.path)
            return original(handler, status, body, html)
        with patch.object(Handler, "reply", observe):
            for idx, (task, instruction) in enumerate(zip(tasks, texts)):
                self.b.navigate(f"http://127.0.0.1:{port}/#task={task}")
                self.b.expect(f"document.querySelector('#attachToChat')?.getAttribute('href')==='/assistant#attach={task}'", "workbench task not ready")
                self.b.act("document.querySelector('#attachToChat').click()")
                self.b.expect("!$('taskAttachConfirm').disabled&&$('taskAttachPreview').innerText.includes('核对账目')", "real association preview missing")
                self.b.expect(f"$('taskAttachPreview').innerText.endsWith({json.dumps(instruction[-6:])})",
                              "different task endings are invisible before permanent association")
                read_count = len(task_reads)
                self.b.act("$('taskAttachFull').querySelector('summary').click()")
                self.b.expect(f"$('taskAttachFull').open&&$('taskAttachInstruction').innerText==={json.dumps(instruction)}",
                              "exact instruction not readable before irreversible association")
                self.assertEqual(len(task_reads), read_count, "opening existing text refetched the task")
                self.assertEqual(posts, [])
                if idx == 0:
                    self.b.act("$('taskAttachCancel').click()")
                    self.b.expect("$('taskAttachTray').hidden", "preview cancel failed")
                    self.assertEqual(wb.chat_task_links(thread)["tasks"], [])
                else:
                    self.b.act("$('taskAttachConfirm').click()")
                    self.b.expect(f"$('linkedTaskList').querySelector('a')?.getAttribute('href')==='/#task={task}'", "exact task not linked")
            self.assertEqual(posts, [(BASE + "/threads/" + thread + "/task-links", 200)])
            with closing(sqlite3.connect(wb.db_path.as_uri() + "?mode=ro", uri=True)) as check:
                self.assertEqual(check.execute("SELECT task_id,assistant_thread_id FROM workbench_chat_task_links").fetchall(),
                                 [(tasks[1], thread)])


if __name__ == "__main__":
    private_display()
    unittest.main(verbosity=2)
