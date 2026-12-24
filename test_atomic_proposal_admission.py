"""Ordinary proposal POST atomicity, through real local HTTP and SQLite.

All fixtures use disposable synthetic inputs. The fault is injected by a real
SQLite BEFORE INSERT trigger; neither model inference nor approval is involved.
"""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import get_ident
from unittest import TestCase
from unittest.mock import patch

from assistant_store import PROPOSAL_TTL, utc
from test_proposal_http import request
from test_task_alerts import running_httpd


ROOT = '/api/assistant'
UTTERANCE = {'text': '十分钟后提醒我核对合成本机记录', 'timezone': '+08:00'}


class AtomicProposalAdmission(TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / 'synthetic.sqlite'
        self.app = self.enterContext(running_httpd(self.db))
        self.port = self.app.server_port
        self.thread = self.call(ROOT + '/threads', {'title': '同名合成'})['id']
        self.other = self.call(ROOT + '/threads', {'title': '同名合成'})['id']
        self.history = ROOT + '/threads/' + self.thread
        self.proposals = self.history + '/proposals'

    def call(self, path, body=None, status=200):
        actual, doc = request(self.port, path, body)
        self.assertEqual(actual, status, doc)
        return doc

    def records(self):
        # Independent read-only connection, not a cached service response.
        with closing(sqlite3.connect(self.db.as_uri() + '?mode=ro', uri=True)) as view:
            return (view.execute('SELECT id, thread_id,role,text,created_at FROM assistant_messages '
                                 'ORDER BY rowid').fetchall(),
                    view.execute('SELECT id,thread_id,message_id,state,created_at,expires_at '
                                 'FROM assistant_local_proposals ORDER BY rowid').fetchall())

    def test_second_write_failure_rolls_back_fresh_message_and_never_creates_action(self):
        # Leave an unrelated row so broad rollback or accidental target
        # confusion is also detected. No user message yet in target thread.
        decoy = self.call(ROOT + '/threads/' + self.other + '/proposals', UTTERANCE)['proposal']
        baseline = self.records()
        with closing(sqlite3.connect(self.db)) as injector:
            injector.execute('''CREATE TRIGGER synthetic_block_second BEFORE INSERT ON assistant_local_proposals
                WHEN NEW.thread_id <> (SELECT thread_id FROM assistant_local_proposals LIMIT 1)
                BEGIN SELECT RAISE(ABORT,'synthetic second write failure'); END''')
        # Storage error is definite in this fault fixture, not a simulated
        # lost response. No subsequent request attempts to resend it.
        self.call(self.proposals, UTTERANCE, status=500)
        self.assertEqual(self.records(), baseline)
        self.assertEqual(self.call(self.history)['messages'], [])
        self.assertEqual(self.call(self.proposals)['proposals'], [])
        self.assertEqual(self.call(ROOT + '/threads/' + self.other + '/proposals')['proposals'], [decoy])
        self.assertEqual(self.call(ROOT)['reminders'], [])
        self.assertEqual(self.call(ROOT)['followups'], [])

    def test_success_uses_one_commit_and_exact_durable_source_in_its_own_conversation(self):
        store = self.app.assistant.store
        transactions = []
        def trace(sql):
            # Test-only structural phases: no SQL text, model data, prompt or
            # row ID leaves the callback. Attribute only this HTTP worker's
            # transaction; the background scheduler may perform other reads.
            label = ('begin' if sql == 'BEGIN IMMEDIATE' else
                     'commit' if sql == 'COMMIT' else
                     'source' if sql.startswith('INSERT INTO assistant_messages ') else
                     'proposal' if sql.startswith('INSERT INTO assistant_local_proposals ') else None)
            if label is not None:
                transactions.append((get_ident(), label))
        with store._lock:
            store._db.set_trace_callback(trace)
        try:
            reply = self.call(self.proposals, UTTERANCE)
        finally:
            with store._lock:
                store._db.set_trace_callback(None)
        worker, = {owner for owner, label in transactions if label == 'proposal'}
        self.assertEqual([label for owner, label in transactions if owner == worker],
                         ['begin', 'source', 'proposal', 'commit'])
        self.assertEqual(reply['status'], 'proposal')
        proposal = reply['proposal']
        self.assertEqual(proposal['state'], 'pending')
        self.assertIsNone(proposal['receipt'])
        source, proposals = self.records()
        self.assertEqual(proposals, [(proposal['id'], self.thread, proposal['message_id'],
                                      'pending', proposal['created_at'], proposal['expires_at'])])
        self.assertEqual(source, [(proposal['message_id'], self.thread, 'user', UTTERANCE['text'],
                                   proposal['created_at'])])
        due = datetime.fromisoformat(proposal['payload']['due_at'])
        self.assertEqual(proposal['expires_at'], utc(min(due, datetime.fromisoformat(proposal['created_at']) + PROPOSAL_TTL)))
        self.assertEqual(due, datetime.fromisoformat(proposal['created_at']) + timedelta(minutes=10))
        self.assertEqual(self.call(self.proposals)['proposals'], [proposal])
        self.assertEqual(self.call(ROOT + '/threads/' + self.other)['messages'], [])
        self.assertEqual(self.call(ROOT + '/threads/' + self.other + '/proposals')['proposals'], [])
        self.assertEqual(self.call(ROOT)['reminders'], [])
        self.assertEqual(self.call(ROOT)['followups'], [])

    def test_preflight_valid_but_clock_advances_to_due_before_storage_no_message(self):
        early = datetime(2027, 1, 9, 8, 0, tzinfo=timezone.utc)
        due = early + timedelta(minutes=1)
        utterance = {'text': '请在2027-01-09T08:01提醒我核对本机', 'timezone': '+00:00'}
        # The API evaluates a valid preflight at early. The storage timestamp
        # is at the due minute, as if acquisition of storage was delayed.
        def storage_clock(value=None):
            return utc(due if value is None else value)
        with patch('assistant_api.datetime', wraps=datetime) as clock, \
                patch('assistant_store.utc', side_effect=storage_clock):
            clock.now.return_value = early
            result = self.call(self.proposals, utterance)
        self.assertEqual((result['status'],result['reason']), ('clarify','future_time_required'))
        self.assertEqual(self.records(), ([], []))
        self.assertEqual(self.call(self.proposals)['proposals'], [])
        self.assertEqual(self.call(self.history)['messages'], [])
