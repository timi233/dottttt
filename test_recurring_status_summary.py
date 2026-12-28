"""Presentation-only recurring count; no schema creation or restored grant."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from assistant_store import AssistantStore
from test_proposal_http import BASE, local_app, request


class RecurringStatusSummary(unittest.TestCase):
    def test_no_table_and_malformed_catalog_are_distinct_without_starving_one_time_plan(self):
        db=Path(self.enterContext(TemporaryDirectory()))/"ordinary.sqlite"
        with closing(AssistantStore(db)) as store:
            original=store.notification_snapshot()
            self.assertEqual(set(original),{"alerts","reminders","followups"})
            before=db.read_bytes()
            self.assertEqual(store.notification_snapshot(include_recurring_status=True),
                             {**original,"recurring_status":{"active":0,"inactive":0}})
            self.assertEqual(db.read_bytes(),before)
            self.assertFalse(store._recurring_exists())
            plan=store.schedule("合成独立一次提醒",
                                (datetime.now(timezone.utc)+timedelta(days=2)).isoformat())
        with closing(sqlite3.connect(db)) as sql, sql:
            sql.execute("CREATE TABLE assistant_recurring_rules(bad TEXT)")
            sql.execute("INSERT INTO assistant_recurring_rules VALUES('synthetic damaged shape')")
        def damage():
            with closing(sqlite3.connect(db)) as sql:
                return (sql.execute("SELECT * FROM assistant_recurring_rules").fetchall(),
                        sql.execute("SELECT sql FROM sqlite_schema WHERE name='assistant_recurring_rules'").fetchall(),
                        sql.execute("SELECT id,state FROM assistant_reminders").fetchall(),
                        sql.execute("SELECT count(*) FROM assistant_alerts").fetchone()[0])
        before=damage()
        with local_app(db) as port:
            status,overview=request(port,BASE)
            self.assertEqual(status,200)
            self.assertIsNone(overview["recurring_status"])
            self.assertEqual([(r["id"],r["state"]) for r in overview["reminders"]],[(plan["id"],"scheduled")])
            self.assertEqual(overview["alerts"],[])
        self.assertEqual(damage(),before)
