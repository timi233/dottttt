"""Ordinary served Web JS with temporary HTTP/SQLite; controlled DOM, not a device."""
from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase, main

from assistant_store import AssistantStore
from test_proposal_http import BASE, local_app, request


class StandaloneReminderWeb(TestCase):
    def test_exact_plan_preserves_unread_across_service_restart(self):
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / 'app.sqlite'
            due = '2001-01-01T08:00:00+00:00'
            with closing(AssistantStore(db)) as store:
                linked = store.new_followup('同名', '交付', due)
                a, b = [store.schedule('跟进：同名 · 交付', due) for _ in range(2)]
            with local_app(db) as port:
                snapshot = request(port, BASE)[1]
                self.assertEqual(len(snapshot['alerts']), 3)
                self.assertTrue(all(r['state'] == 'fired' for r in snapshot['reminders']))
            with local_app(db) as port:
                harness = Path(__file__).parent / 'evidence/browser/test_standalone_reminder_projection.cjs'
                node = shutil.which('node')
                self.assertIsNotNone(node, 'Node required for the served JS projection')
                run = subprocess.run([node, str(harness), str(port), b['id'], a['id'], linked['reminder_id']],
                                     capture_output=True, text=True, timeout=20)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertEqual(request(port, BASE)[1]['alerts'], snapshot['alerts'])
            with closing(sqlite3.connect(db)) as conn:
                self.assertEqual(conn.execute('SELECT count(*) FROM assistant_alerts WHERE state="unread"').fetchone()[0], 3)
                self.assertEqual(conn.execute('SELECT count(*) FROM assistant_messages').fetchone()[0], 0)


if __name__ == '__main__':
    main()
