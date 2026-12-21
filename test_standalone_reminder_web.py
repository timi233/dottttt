"""Standalone reminders across real HTTP/SQLite restarts; optional served-JS evidence."""
from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase, main, skipUnless

from assistant_store import AssistantStore
from test_proposal_http import BASE, local_app, request


NODE = shutil.which('node')


class StandaloneReminderWeb(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / 'app.sqlite'
        due = '2001-01-01T08:00:00+00:00'
        with closing(AssistantStore(self.db)) as store:
            self.linked = store.new_followup('同名', '交付', due)
            self.a, self.b = [store.schedule('跟进：同名 · 交付', due) for _ in range(2)]
        # Let the ordinary service fire the three synthetic reminders once.
        with local_app(self.db) as port:
            self.first = self.projection(port)
        self.before = self.stored_rows()

    def projection(self, port):
        status, data = request(port, BASE)
        self.assertEqual(status, 200, data)
        return {k: data[k] for k in ('alerts', 'reminders', 'followups')}

    def stored_rows(self):
        # An independent reader after each lifetime; never open/create the
        # database through a writer just to check the evidence.
        with closing(sqlite3.connect(self.db.as_uri() + '?mode=ro', uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            tables = ('alerts', 'reminders', 'reminder_cancellations', 'followups',
                      'threads', 'messages', 'local_proposals', 'turn_operations')
            return {t: [dict(row) for row in conn.execute(f'SELECT * FROM assistant_{t} ORDER BY rowid')]
                    for t in tables}

    def test_exact_plan_preserves_unread_across_service_restart(self):
        expected = {self.a['id'], self.b['id'], self.linked['reminder_id']}
        self.assertEqual(len(expected), 3)
        with local_app(self.db) as port:
            reopened = self.projection(port)
        self.assertEqual(reopened, self.first)
        # Three indistinguishable labels/times, but three distinct persisted
        # reminder IDs and three separate alert-to-plan bindings. Only one
        # of those IDs belongs to the follow-up. This does not execute JS.
        self.assertCountEqual([r['id'] for r in reopened['reminders']], expected)
        self.assertCountEqual([a['reminder_id'] for a in reopened['alerts']], expected)
        self.assertEqual(reopened['followups'], [self.linked])
        for row in reopened['reminders']:
            self.assertEqual((row['text'], row['due_at'], row['state']),
                             (self.b['text'], self.b['due_at'], 'fired'))
        self.assertCountEqual(reopened['alerts'], self.before['alerts'])
        self.assertEqual(len({a['id'] for a in reopened['alerts']}), 3)
        for alert in reopened['alerts']:
            self.assertEqual((alert['text'], alert['due_at'], alert['state']),
                             (self.b['text'], self.b['due_at'], 'unread'))
        self.assertEqual(self.before['messages'], [])
        self.assertEqual(self.stored_rows(), self.before)

    @skipUnless(NODE, 'Node unavailable: served Web JS projection not exercised')
    def test_served_js_opens_only_exact_plan_without_writing(self):
        harness = Path(__file__).parent / 'evidence/browser/test_standalone_reminder_projection.cjs'
        with local_app(self.db) as port:
            run = subprocess.run([NODE, str(harness), str(port), self.b['id'], self.a['id'],
                                  self.linked['reminder_id']], capture_output=True, text=True, timeout=20)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(self.projection(port), self.first)
        self.assertEqual(self.stored_rows(), self.before)


if __name__ == '__main__':
    main()
