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
from time import sleep
import unittest
from unittest.mock import patch

from desktop import LocalAPI
from server import Workbench, _TERMINAL_WRITE_BUDGET_S
from test_task_alerts import running_httpd


class TerminalProbe:
    def __init__(self, db, real, fault, *, scheduler_lock, late=False):
        self.path, self.real, self.fault, self.late = db, real, fault, late
        self.scheduler_lock = scheduler_lock
        self.attempts = 0
        self.lost = Event()
        self.durable = Event()
        self.observation_finished = Event()
        self.observation_errorcode = None
        self.writer = None
        self.observations = 0

    def execute(self, sql, *args, **kwargs):
        command = ' '.join(sql.upper().split())
        terminal = command.startswith('UPDATE WORKBENCH_TASKS SET OUTCOME=?')
        if self.lost.is_set() and command.startswith('SELECT OUTCOME,RESULT,ERROR FROM WORKBENCH_TASKS'):
            self.observations += 1
            # Release the EXCLUSIVE writer only after SQLite itself has
            # returned (or rejected) the final read. Signalling before execute
            # allowed an exact, valid read to race with the intended BUSY case.
            try:
                return self.real.execute(sql, *args, **kwargs)
            except sqlite3.OperationalError as exc:
                self.observation_errorcode = getattr(exc, "sqlite_errorcode", None)
                raise
            finally:
                self.observation_finished.set()
        if terminal:
            self.attempts += 1
        cursor = self.real.execute(sql, *args, **kwargs)
        if terminal and cursor.rowcount == 1 and self.fault and not self.lost.is_set():
            # The real UPDATE has already committed, including its alert.
            # An idle reminder tick can hold a short SHARED read lock on its
            # own connection. After the real UPDATE, serialize *only* our
            # zero-timeout fixture writes with that reader. Otherwise DELETE
            # can raise SQLITE_BUSY, which the product correctly treats as
            # an ambiguous commit, before this fixture even arms its fault.
            with self.scheduler_lock:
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
                self.writer.execute('BEGIN EXCLUSIVE' if self.fault == 'busy-observation' else 'BEGIN IMMEDIATE')
            self.durable.set()
            if self.late:
                # A completed SQLite write may outlast the worker's deadline
                # (busy_timeout does not bound physical I/O). Delay only its
                # return to the worker after the real committed rows exist.
                # The write budget, busy timeout and subsequent test waits
                # are not altered.
                sleep(_TERMINAL_WRITE_BUDGET_S + .05)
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
    def check_task(self, fault=None, *, exact=True, late=False, resume=False):
        path = Path(self.enterContext(TemporaryDirectory())) / 'workbench.sqlite'
        completed, outcomes, executions = Event(), [], []
        real_process, real_settle = Workbench._process, Workbench._settle_terminal
        probe = None

        def prepare(app):
            nonlocal probe
            with app.workbench.lock:
                probe = TerminalProbe(path, app.workbench.db, fault,
                                      scheduler_lock=app.assistant.store._lock, late=late)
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
                    if late:
                        # Keep the same real-write gate as the original test,
                        # apart from the deliberate post-commit delay.
                        self.assertTrue(probe.durable.wait(5), 'real commit and held writer not observed')
                    self.assertTrue(probe.lost.wait(5), 'fixture did not reach real commit and held writer')
                    # Prove the lock is real without changing the worker's
                    # timeout. A second zero-wait writer must be rejected.
                    with closing(sqlite3.connect(path, timeout=0, isolation_level=None)) as observer:
                        with self.assertRaises(sqlite3.OperationalError) as blocked:
                            observer.execute('BEGIN IMMEDIATE')
                        self.assertEqual(blocked.exception.sqlite_errorcode & 255, sqlite3.SQLITE_BUSY)
                        # A RESERVED writer still permits an exact read.
                        # An EXCLUSIVE writer must not be confused with proof
                        # of the earlier commit.
                        statement = 'SELECT outcome FROM workbench_tasks WHERE id=?'
                        if fault == 'busy-observation':
                            with self.assertRaises(sqlite3.OperationalError) as read_busy:
                                observer.execute(statement, (key,)).fetchone()
                            self.assertEqual(read_busy.exception.sqlite_errorcode & 255, sqlite3.SQLITE_BUSY)
                        else:
                            self.assertEqual(observer.execute(statement, (key,)).fetchone(), ('complete',))
                    if fault == 'busy-observation':
                        self.assertTrue(probe.observation_finished.wait(5), 'final SQLite read did not return')
                        self.assertIsInstance(probe.observation_errorcode, int)
                        self.assertEqual(probe.observation_errorcode & 255, sqlite3.SQLITE_BUSY)
                        self.assertFalse(completed.is_set(), 'busy read must not be treated as an exact receipt')
                        self.assertEqual(probe.attempts, 1)
                        self.assertTrue(probe.writer.in_transaction)
                        probe.release()
                        self.assertTrue(completed.wait(5), 'bounded readiness did not resume after release')
                    else:
                        self.assertTrue(completed.wait(1.5), 'settlement still depends on an unnecessary writer lock')
                        self.assertTrue(probe.writer.in_transaction)
                else:
                    self.assertTrue(completed.wait(5))
                self.assertEqual(outcomes, [exact])
                self.assertEqual(probe.attempts, 1)
                if late:
                    self.assertEqual(probe.observations, 1)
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
            if resume:
                # Once the independent writer is released, the ordinary
                # worker can process another queued task. Neither the first
                # process nor its already-committed alert is repeated.
                completed.clear()
                upload = {**upload, 'event_id': 'source-other'}
                self.assertEqual(api.request('/api/tasks/' + other + '/files', upload)['state'], 'collecting')
                self.assertEqual(api.request('/api/tasks/' + other + '/start', {})['state'], 'queued')
                self.assertTrue(completed.wait(5))
                self.assertEqual(outcomes, [exact, True])
                self.assertEqual(executions, [key, other])
                self.assertEqual(probe.attempts, 2)
                self.assertEqual(api.request('/api/tasks/' + other)['state'], 'complete')
                with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True)) as read:
                    self.assertEqual(set(read.execute('SELECT id,task_id,outcome,state FROM assistant_task_alerts')),
                                     {('task:'+key, key, 'complete', 'unread'),
                                      ('task:'+other, other, 'complete', 'unread')})
                model.assert_not_called()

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

    def test_commit_response_outlasting_write_budget_still_reconciles_once(self):
        self.check_task('lost', late=True, resume=True)

    def test_late_missing_alert_is_not_proof_of_exact_receipt(self):
        self.check_task('missing-alert', late=True, exact=False)

    def test_late_mismatched_result_is_not_proof_of_exact_receipt(self):
        self.check_task('wrong-result', late=True, exact=False)

    def test_late_dismissed_alert_is_not_recreated(self):
        self.check_task('dismissed-alert', late=True)

    def test_late_busy_read_never_replays_the_terminal_write(self):
        self.check_task('busy-observation', late=True, exact=False)
