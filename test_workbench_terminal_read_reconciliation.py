"""Offline Workbench: a lost commit response need not reacquire a writer lock.

All files and DB rows are synthetic. Fault injection occurs after the real
terminal UPDATE/alert autocommit, with a second connection then holding a real
RESERVED writer lock. The normal conditional write and timeout are unchanged.
"""
import base64
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from desktop import LocalAPI
from server import Workbench
from test_task_alerts import running_httpd


class TerminalProbe:
    def __init__(self, db, real, fault):
        self.path, self.real, self.fault = db, real, fault
        self.attempts = 0
        self.lost = Event()
        self.writer = None

    def execute(self, sql, *args, **kwargs):
        terminal = ' '.join(sql.upper().split()).startswith('UPDATE WORKBENCH_TASKS SET OUTCOME=?')
        if terminal:
            self.attempts += 1
        cursor = self.real.execute(sql, *args, **kwargs)
        if terminal and cursor.rowcount == 1 and self.fault and not self.lost.is_set():
            # The real UPDATE has already committed, including its alert.
            self.writer = sqlite3.connect(self.path, timeout=0, isolation_level=None, check_same_thread=False)
            if self.fault == 'missing-alert':
                # Deliberately corrupt only this disposable DB: a persisted
                # complete row without its alert is not an exact receipt.
                self.writer.execute('DELETE FROM assistant_task_alerts')
            elif self.fault == 'dismissed-alert':
                self.writer.execute("UPDATE assistant_task_alerts SET state='dismissed'")
            elif self.fault == 'wrong-result':
                # A second writer can publish a different persisted result.
                self.writer.execute("UPDATE workbench_tasks SET result='{}' WHERE outcome='complete'")
            self.writer.execute('BEGIN IMMEDIATE')
            self.lost.set()
            error = sqlite3.OperationalError('synthetic post-commit receipt loss')
            error.sqlite_errorcode = sqlite3.SQLITE_BUSY
            raise error
        return cursor

    def __getattr__(self, key):
        return getattr(self.real, key)

    def release(self):
        if self.writer is not None:
            self.writer.rollback()
            self.writer.close()
            self.writer = None


class WorkbenchTerminalReadReconciliation(unittest.TestCase):
    def check_task(self, fault=None, *, exact=True):
        path = Path(self.enterContext(TemporaryDirectory())) / 'workbench.sqlite'
        completed, outcomes, executions = Event(), [], []
        real_process, real_settle = Workbench._process, Workbench._settle_terminal
        probe = None

        def prepare(app):
            nonlocal probe
            with app.workbench.lock:
                probe = TerminalProbe(path, app.workbench.db, fault)
                app.workbench.db = probe

        def process(owner, key, scope):
            executions.append(key)
            return real_process(owner, key, scope)

        def settle(owner, *args):
            result = real_settle(owner, *args)
            outcomes.append(result)
            completed.set()
            return result

        with (patch.object(Workbench, '_process', process),
              patch.object(Workbench, '_settle_terminal', settle),
              patch('server.ask_model', side_effect=AssertionError('no model')) as model,
              running_httpd(path, _prepare=prepare) as app):
            api = LocalAPI(app.server_port)
            key = api.request('/api/tasks', {'instruction': 'Exact synthetic write task', 'expected': None})['batch_id']
            other = api.request('/api/tasks', {'instruction': 'Unrelated synthetic task', 'expected': None})['batch_id']
            upload = {'filename': 'receipt.txt', 'data': base64.b64encode(b'synthetic receipt').decode(), 'event_id': 'source-one'}
            self.assertEqual(api.request('/api/tasks/' + key + '/files', upload)['state'], 'collecting')
            try:
                self.assertEqual(api.request('/api/tasks/' + key + '/start', {})['state'], 'queued')
                if fault:
                    self.assertTrue(probe.lost.wait(5), 'fixture did not reach real commit and held writer')
                    # Prove the lock is real without changing the worker's
                    # timeout. A second zero-wait writer must be rejected.
                    with closing(sqlite3.connect(path, timeout=0, isolation_level=None)) as observer:
                        with self.assertRaises(sqlite3.OperationalError) as blocked:
                            observer.execute('BEGIN IMMEDIATE')
                        self.assertEqual(blocked.exception.sqlite_errorcode & 255, sqlite3.SQLITE_BUSY)
                        # Yet a read of the committed task remains possible.
                        self.assertEqual(observer.execute('SELECT outcome FROM workbench_tasks WHERE id=?',
                                                          (key,)).fetchone(), ('complete',))
                    self.assertTrue(completed.wait(1.5), 'settlement still depends on an unnecessary writer lock')
                    self.assertTrue(probe.writer.in_transaction)
                else:
                    self.assertTrue(completed.wait(5))
                self.assertEqual(outcomes, [exact])
                self.assertEqual(probe.attempts, 1)
                self.assertEqual(executions, [key])
                model.assert_not_called()
                task = api.request('/api/tasks/' + key)
                # A corrupted result is withheld by the ordinary result policy;
                # its raw terminal DB row is still the one observed above.
                self.assertEqual(task['state'], 'failed' if fault == 'wrong-result' else 'complete')
                if fault == 'wrong-result':
                    self.assertIsNone(task['result'])
                self.assertEqual([f['filename'] for f in task['files']], ['receipt.txt'])
                receipt = api.request('/api/tasks/' + other)
                self.assertEqual((receipt['state'], receipt['files']), ('collecting', []))
                with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True)) as read:
                    alerts = read.execute('SELECT id,task_id,outcome,state FROM assistant_task_alerts').fetchall()
                    alert_state = 'dismissed' if fault == 'dismissed-alert' else 'unread'
                    self.assertEqual(alerts, [] if fault == 'missing-alert' else [('task:'+key, key, 'complete', alert_state)])
                self.assertTrue(app.workbench.worker.is_alive())
            finally:
                probe.release()

    def test_initial_settle_still_one_write(self):
        self.check_task()

    def test_ambiguous_committed_receipt_reconciles_under_held_writer_without_update(self):
        self.check_task('lost')

    def test_already_dismissed_exact_alert_is_not_recreated_or_marked_unread(self):
        self.check_task('dismissed-alert')

    def test_missing_terminal_alert_is_not_proof_of_exact_receipt(self):
        self.check_task('missing-alert', exact=False)

    def test_mismatched_result_is_not_proof_of_exact_receipt(self):
        self.check_task('wrong-result', exact=False)
