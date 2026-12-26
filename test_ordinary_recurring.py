"""Ordinary session-controlled schedules; synthetic owner, real SQLite and loopback."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from assistant_store import AssistantStore, utc
from test_proposal_http import local_app, request
import windows_ordinary_backup as cold
from windows_ordinary_backup_schema import V3, V4
from windows_ordinary_backup_preflight import _validated_image
from windows_ordinary_backup_chat_projection import _project_rows
from linux_recover_chat import _clean_copy


ROUTE = "/api/assistant/recurring"
ID = "a" * 32
ORIGINAL = "每次核对本地待办"
OPEN = "2026-01-02T08:00:00+00:00"


def create(current_epoch, **changes):
    return {"op":"create", "epoch":current_epoch, "id":ID, "text":ORIGINAL, "zone":"UTC",
            "minute":"09:00", "weekday":None, **changes}


class StoreRules(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "app.sqlite"
        self.s = self.enterContext(closing(AssistantStore(self.db)))
        self.epoch = self.s.recurring_rules()["epoch"]

    def make(self, at=OPEN, **changes):
        return self.s.recurring_change(create(self.epoch, **changes), at=at)["rule"]

    def ctl(self, op, revision, at=OPEN):
        return self.s.recurring_change({"op":op,"epoch":self.epoch,"id":ID,"revision":revision}, at=at)["rule"]

    def test_read_only_old_schema_and_invalid_requests_have_no_effect(self):
        before = self.db.read_bytes()
        self.assertEqual(self.s.recurring_rules(), {"epoch":self.epoch,"rules":[]})
        for changes in ({"epoch":None},{"minute":"9:00"},{"minute":540},{"weekday":True},
                        {"weekday":7},{"zone":"nonexistent/timezone-name"},{"text":"x\ny"},
                        {"zone":"+08:00"},{"text":None},{"extra":1}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.make(**changes)
        self.assertEqual(self.db.read_bytes(), before)
        self.assertFalse(self.s._recurring_exists())

    def test_transactions_concurrent_scan_stop_resume_and_no_backlog(self):
        rule = self.make()
        self.assertTrue(rule["active"])
        self.assertEqual(self.make(), rule)
        with self.assertRaises(ValueError):
            self.make(text="different")
        with ThreadPoolExecutor(max_workers=6) as pool:
            replies = list(pool.map(lambda _: self.s.tick("2026-04-16T09:00:00+00:00"), range(12)))
        self.assertEqual(sum(map(len, replies)), 1)
        notice, = self.s.alerts()
        self.assertEqual((notice["text"], notice["due_at"]), (ORIGINAL,utc("2026-04-16T09:00:00+00:00")))
        self.assertEqual(len(self.s.reminders()), 1)
        stopped = self.ctl("stop",1,"2026-04-16T09:01:00+00:00")
        self.assertEqual((stopped["active"],stopped["revision"],stopped["last_day"]),(False,2,"2026-04-16"))
        self.assertFalse(self.make()["active"])  # repeated creation cannot reactivate
        self.assertEqual(self.s.tick("2026-05-16T09:00:00+00:00"),[])
        restarted = self.ctl("start",2,"2026-05-16T09:01:00+00:00")
        self.assertTrue(restarted["active"])
        with self.assertRaises(ValueError):
            self.ctl("stop",1)
        self.assertEqual(self.s.tick("2026-05-16T09:02:00+00:00"),[])
        self.assertEqual(len(self.s.tick("2026-05-17T09:00:00+00:00")),1)
        self.assertEqual(len(self.s.reminders()),2)

    def test_delete_requires_separate_stop_and_never_resurrects_old_create(self):
        self.make()
        with self.assertRaises(ValueError):
            self.ctl("delete",1)
        self.ctl("stop",1)
        with self.assertRaises(ValueError):
            self.ctl("delete",1)
        out = self.s.recurring_change({"op":"delete","epoch":self.epoch,"id":ID,"revision":2},at=OPEN)
        self.assertEqual(out["deleted"],ID)
        self.assertEqual(self.s.recurring_rules()["rules"],[])
        with self.assertRaises(ValueError):
            self.make()
        self.assertEqual(self.s.tick("2026-01-04T09:00:00+00:00"),[])

    def test_clock_fold_gap_utc_week_and_rollback(self):
        try:
            ZoneInfo("America/New_York")
        except ZoneInfoNotFoundError:
            self.skipTest("existing IANA timezone files not installed")
        self.make("2026-03-07T18:00:00+00:00",zone="America/New_York",minute="02:30",weekday=6)
        self.assertEqual(self.s.tick("2026-03-08T14:00:00+00:00"),[])  # nonexistent Sunday clock
        self.assertEqual([r["due_at"] for r in self.s.tick("2026-03-15T07:00:00+00:00")],
                         [utc("2026-03-15T06:30:00+00:00")])
        self.ctl("stop",1,"2026-03-15T07:01:00+00:00")
        self.make("2026-10-31T18:00:00+00:00",id="b"*32,zone="America/New_York",minute="01:30",weekday=6)
        self.assertEqual([r["due_at"] for r in self.s.tick("2026-11-01T05:30:00+00:00")],
                         [utc("2026-11-01T05:30:00+00:00")])
        self.assertEqual(self.s.tick("2026-11-01T06:30:00+00:00"),[])
        self.assertEqual(self.s.tick("2026-10-25T06:00:00+00:00"),[])

    def test_tick_rollback_leaves_no_partial_occurrence_and_idle_does_not_take_writer(self):
        self.make()
        with closing(sqlite3.connect(self.db)) as other:
            other.execute("BEGIN IMMEDIATE")
            self.assertEqual(self.s.tick(OPEN),[])
            other.rollback()
            other.execute("""CREATE TRIGGER fail_alert BEFORE INSERT ON assistant_alerts
                BEGIN SELECT RAISE(ABORT, 'fixture interruption'); END""")
            with self.assertRaises(sqlite3.IntegrityError):
                self.s.tick("2026-01-02T09:00:00+00:00")
            self.assertEqual(self.s.reminders(),[])
            self.assertIsNone(self.s.recurring_rules()["rules"][0]["last_day"])
            other.execute("DROP TRIGGER fail_alert")
        self.assertEqual(len(self.s.tick("2026-01-02T09:00:00+00:00")),1)

    def test_invalid_rule_row_and_changed_catalog_do_not_starve_ordinary_alerts(self):
        self.make()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE assistant_recurring_rules SET last_day=x'ff'")
        self.s.schedule("independent",OPEN)
        self.assertEqual([n["text"] for n in self.s.tick("2026-03-15T09:00:00+00:00")], ["independent"])
        self.assertFalse(self.s.recurring_rules()["rules"][0]["active"])
        self.make(id="b"*32)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE INDEX unexpected ON assistant_recurring_rules(revision)")
        self.s.schedule("another independent",OPEN)
        self.assertEqual([n["text"] for n in self.s.tick("2026-03-16T09:00:00+00:00")], ["another independent"])
        self.assertEqual(self.s._recurring_active,{})

    def test_copied_rule_is_inert_even_with_same_id_and_unchanged_revision(self):
        self.make()
        copy = self.db.with_name("copy.sqlite")
        copy.write_bytes(self.db.read_bytes())
        with closing(AssistantStore(copy)) as clone:
            rules = clone.recurring_rules()
            self.assertNotEqual(rules["epoch"],self.epoch)
            self.assertFalse(rules["rules"][0]["active"])
            self.assertFalse(clone.recurring_change(create(rules["epoch"]))["rule"]["active"])
            self.assertEqual(clone.tick("2036-02-03T20:00:00+00:00"),[])
            with self.assertRaises(ValueError):
                clone.recurring_change(create(self.epoch))
        self.assertEqual(self.s.alerts(),[])

    def test_external_changed_spec_does_not_inherit_active_grant(self):
        self.make()
        with closing(sqlite3.connect(self.db)) as other, other:
            other.execute("UPDATE assistant_recurring_rules SET text='different'")
        self.assertFalse(self.s.recurring_rules()["rules"][0]["active"])
        self.assertEqual(self.s.tick("2036-01-02T09:00:00+00:00"),[])


@contextmanager
def running(db):
    import server
    ready, server_obj, errors = Event(), [], []
    def publish(srv):
        server_obj.append(srv)
        ready.set()
    def serve():
        try:
            server.serve(db, 0, on_ready=publish)
        except Exception as exc:
            errors.append(exc)
            ready.set()
    child = Thread(target=serve, daemon=True)
    child.start()
    try:
        if not ready.wait(8) or not server_obj:
            raise RuntimeError("test local service did not start", errors)
        yield server_obj[0].server_port
    finally:
        if server_obj:
            server_obj[0].shutdown()
        child.join(8)
        if child.is_alive() or errors:
            raise RuntimeError("test local service did not close", errors)


class RealOrdinaryRules(unittest.TestCase):
    def test_actual_background_and_original_overview_two_service_epochs_and_cold_projection(self):
        with TemporaryDirectory() as directory:
            db = Path(directory)/"app.sqlite"
            # Only the clock is controlled; the application's ordinary HTTP handler,
            # own background loop, transactions, durable alert and second boot are real.
            clock = [OPEN]
            with patch("assistant_store.utc", side_effect=lambda value=None: utc(clock[0] if value is None else value)):
                with running(db) as port:
                    self.assertEqual(request(port, ROUTE)[0],200)
                    epoch = request(port, ROUTE)[1]["epoch"]
                    thread = request(port,"/api/assistant/threads",{"title":"只选这条"})[1]["id"]
                    request(port,"/api/assistant/threads/"+thread,{"text":"这段原文要保留"})
                    with closing(sqlite3.connect(db)) as s:
                        self.assertEqual(cold._schema(s),V3)
                    self.assertEqual(request(port,ROUTE,create(epoch))[1]["rule"]["active"],True)
                    clock[0] = "2026-01-02T09:00:00+00:00"
                    end = time.monotonic()+5
                    with closing(sqlite3.connect(db)) as s:
                        while not s.execute("SELECT 1 FROM assistant_alerts").fetchone() and time.monotonic()<end:
                            time.sleep(.02)
                        self.assertEqual(s.execute("SELECT text FROM assistant_alerts").fetchall(),[(ORIGINAL,)])
                        self.assertEqual(cold._schema(s),V4)
                    overview = request(port,"/api/assistant")[1]
                    self.assertEqual([a["text"] for a in overview["alerts"]],[ORIGINAL])
                # Restart after a skipped month: same rule, completed alert, no new grant.
                clock[0] = "2026-02-02T10:00:00+00:00"
                with running(db) as port:
                    state = request(port,ROUTE)[1]
                    rule, = state["rules"]
                    self.assertFalse(rule["active"])
                    self.assertEqual(rule["last_day"],"2026-01-02")
                    self.assertEqual(len(request(port,"/api/assistant")[1]["alerts"]),1)
                    self.assertEqual(request(port,ROUTE,create(epoch))[0],400)
                    again = request(port,ROUTE,dict(op="start",epoch=state["epoch"],id=ID,revision=rule["revision"]))
                    self.assertTrue(again[1]["rule"]["active"])
                    self.assertEqual(len(request(port,"/api/assistant")[1]["alerts"]),1)
                image = db.read_bytes()
                with _validated_image(image, lambda:None) as read:
                    projection = _project_rows(read,(thread,),lambda:None)
                # Common actual Linux selected-chat reconstruction: only the chosen
                # thread's history, never active-state grants, notices, or templates.
                clean = _clean_copy(projection,lambda:None)
                with _validated_image(clean,lambda:None) as read:
                    self.assertEqual(cold._schema(read), V3)
                    self.assertFalse(read.execute("SELECT 1 FROM assistant_alerts").fetchone())
                    self.assertTrue(read.execute("SELECT 1 FROM assistant_threads WHERE id=?",(thread,)).fetchone())
                if sys.platform == "linux":
                    import linux_recover_chat as recovery
                    source_dir, dest_dir = Path(directory)/"source", Path(directory)/"dest"
                    source_dir.mkdir(mode=0o700)
                    dest_dir.mkdir(mode=0o700)
                    source, dest = source_dir/"assistant.sqlite", dest_dir/"recovered-rules"
                    source.write_bytes(image)
                    source.chmod(0o400)
                    pick = recovery.inspect(source,dest)
                    self.assertFalse(recovery.recover(pick,thread,confirmed=False))
                    self.assertTrue(recovery.recover(pick,thread,confirmed=True))
                    self.assertEqual(source.read_bytes(),image)
                    with local_app(dest/"assistant.sqlite") as port:
                        self.assertEqual(request(port,ROUTE)[1]["rules"],[])
                        self.assertEqual(request(port,"/api/assistant")[1]["alerts"],[])
                        self.assertEqual(request(port,"/api/assistant/threads/"+thread)[1]["messages"][0]["text"],
                                         "这段原文要保留")

    def test_v4_with_native_origin_still_refuses_ordinary_restore(self):
        from test_linux_inert_chat_recovery import source_image
        from assistant_store import RECURRENCE_DDL
        image = source_image(extra=lambda c:c.execute(RECURRENCE_DDL))
        with self.assertRaises(ValueError), _validated_image(image, lambda:None):
            self.fail("native-origin authority accepted")

    def test_exact_only_schema_and_http_guards(self):
        with TemporaryDirectory() as directory:
            db=Path(directory)/"app.sqlite"
            with local_app(db) as port:
                epoch = request(port,ROUTE)[1]["epoch"]
                self.assertEqual(request(port,ROUTE,create(epoch),origin="https://unrelated.invalid")[0],403)
                for method in ("GET","POST"):
                    for sites in (("same-site",),("none",),("same-origin","same-origin")):
                        with closing(HTTPConnection("127.0.0.1",port,timeout=5)) as peer:
                            peer.putrequest(method,ROUTE)
                            peer.putheader("Origin",f"http://127.0.0.1:{port}")
                            for site in sites:
                                peer.putheader("Sec-Fetch-Site",site)
                            peer.endheaders()
                            self.assertEqual(peer.getresponse().status,403)
                with closing(HTTPConnection("127.0.0.1",port,timeout=5)) as peer:
                    body=json.dumps(create(epoch)).replace('"op": "create"', '"op":"start","op":"create"')
                    peer.request("POST",ROUTE,body,{"Content-Type":"application/json"})
                    self.assertEqual(peer.getresponse().status,400)
                self.assertEqual(request(port,ROUTE)[1]["rules"],[])
                self.assertTrue(request(port,ROUTE,create(epoch))[1]["rule"]["active"])
            with closing(sqlite3.connect(db)) as s:
                s.execute("CREATE INDEX unreviewed_rule_index ON assistant_recurring_rules(minute)")
            with self.assertRaises(ValueError), _validated_image(db.read_bytes(),lambda:None):
                self.fail("extra SQL accepted")
