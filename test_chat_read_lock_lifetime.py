"""Synthetic loopback coverage: SQLite snapshot lifetime vs response delivery.

No browser, provider, write retries or changes to SQLite's production settings.
The injected hold inside a read is a control, not a Windows root-cause claim.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event, local
import time
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from desktop import LocalAPI
from server import Handler
from test_task_alerts import running_httpd


class ChatReadLockLifetime(TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / 'synthetic.sqlite'
        self.app = self.enterContext(running_httpd(self.db))
        self.api = LocalAPI(self.app.server_port)
        self.thread = self.api.request('/api/assistant/threads', {'title': 'Synthetic read scope'})['id']
        self.path = '/api/assistant/threads/' + self.thread
        self.doc = {'id': str(uuid4()), 'text': 'Synthetic exact message'}

    def _verify_committed(self, receipt):
        # Independent connection: the POST response alone cannot prove persistence.
        turn = receipt['turn']
        self.assertEqual((turn['id'], turn['thread_id'], turn['state']),
                         (self.doc['id'], self.thread, 'complete'))
        with closing(sqlite3.connect(self.db.as_uri() + '?mode=ro', uri=True)) as read:
            rows = read.execute('''SELECT o.id, u.id, u.text, a.id, a.role FROM assistant_turn_operations o
                JOIN assistant_messages u ON u.id=o.user_message_id AND u.thread_id=o.thread_id
                JOIN assistant_messages a ON a.id=o.assistant_message_id AND a.thread_id=o.thread_id
                WHERE o.thread_id=? AND u.role='user' ''', (self.thread,)).fetchall()
            self.assertEqual(rows, [(self.doc['id'], turn['user_message']['id'], self.doc['text'],
                                     turn['assistant_message']['id'], 'assistant')])
            self.assertEqual(read.execute('SELECT count(*) FROM assistant_messages WHERE thread_id=?',
                                          (self.thread,)).fetchone(), (2,))

    def test_stalled_dashboard_and_selected_thread_replies_do_not_hold_database(self):
        # All five GETs are used by dashboard/selection. Hold at Handler.reply
        # after real queries; do not fabricate the payload, skip tick or stop the worker.
        paths = ['/api/assistant', self.path, *(self.path + suffix for suffix in
                 ('/turns', '/proposals', '/task-links'))]
        reached = {path: Event() for path in paths}
        release, reply = Event(), Handler.reply

        def hold(handler, status, body, *args, **kwargs):
            if handler.server is self.app and handler.command == 'GET' and handler.path in reached:
                reached[handler.path].set()
                if not release.wait(15):
                    raise AssertionError('read fixture not released')
            return reply(handler, status, body, *args, **kwargs)

        with patch.object(Handler, 'reply', hold), ThreadPoolExecutor(len(paths) + 1) as pool:
            readers = [pool.submit(self.api.request, p) for p in paths]
            try:
                self.assertTrue(all(e.wait(5) for e in reached.values()))
                writer = pool.submit(self.api.request, self.path + '/turns', self.doc)
                self._verify_committed(writer.result(timeout=5))
                self.assertFalse(any(f.done() for f in readers))
            finally:
                release.set()
            stale = [f.result(timeout=5) for f in readers]
        self.assertEqual(stale[1]['messages'], [])
        self.assertEqual(stale[2]['turns'], [])

    def test_open_task_links_snapshot_can_block_commit_but_release_does_not_need_resend(self):
        # Positive control on the real Workbench task-links GET: pause after
        # its first real SELECT, while its explicit read transaction is open.
        wb, store = self.app.workbench, self.app.assistant.store
        release, holding, at_commit = Event(), Event(), Event()
        get_thread, begin, context = wb._require_assistant_thread, store.begin_turn, local()

        def pause_snapshot(thread):
            get_thread(thread)
            if thread == self.thread:
                self.assertTrue(wb.db.in_transaction)
                holding.set()
                if not release.wait(15):
                    raise AssertionError('snapshot fixture not released')

        def mark_writer(*args, **kwargs):
            context.is_writer = True
            try:
                return begin(*args, **kwargs)
            finally:
                context.is_writer = False

        def mark_commit(sql):
            if getattr(context, 'is_writer', False) and sql == 'COMMIT':
                at_commit.set()

        with store._lock:
            store._db.set_trace_callback(mark_commit)
        try:
            with (patch.object(wb, '_require_assistant_thread', pause_snapshot),
                  patch.object(store, 'begin_turn', mark_writer), ThreadPoolExecutor(2) as pool):
                reader = pool.submit(self.api.request, self.path + '/task-links')
                try:
                    self.assertTrue(holding.wait(5))
                    writer = pool.submit(self.api.request, self.path + '/turns', self.doc)
                    self.assertTrue(at_commit.wait(5))
                    # Distinguish entry to COMMIT from a confirmed PENDING writer.
                    # Only a disposable zero-wait read observer is probed; the
                    # production connection and original POST are untouched.
                    with closing(sqlite3.connect(self.db.as_uri() + '?mode=ro', uri=True, timeout=0)) as peer:
                        limit = time.monotonic() + 3
                        while True:
                            try:
                                peer.execute('SELECT 1 FROM assistant_threads LIMIT 1').fetchall()
                            except sqlite3.OperationalError as exc:
                                if getattr(exc, 'sqlite_errorcode', 0) & 255 != sqlite3.SQLITE_BUSY:
                                    raise
                                break
                            if time.monotonic() >= limit:
                                self.fail('read observer did not see the pending writer')
                            time.sleep(.01)
                    self.assertFalse(writer.done())
                finally:
                    release.set()
                self.assertEqual(reader.result(timeout=5), {'tasks': []})
                self._verify_committed(writer.result(timeout=5))
        finally:
            with store._lock:
                store._db.set_trace_callback(None)
