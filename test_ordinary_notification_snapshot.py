"""Actual ordinary HTTP overview across scheduler and follow-up transitions."""
from contextlib import closing, contextmanager
import http.client
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest import TestCase
from unittest.mock import patch

import assistant_store
from assistant_store import AssistantStore
from test_task_alerts import running_service


_BASE = "/api/assistant"
_BEFORE = "2026-01-01T00:00:00+00:00"
_DUE = "2026-01-01T00:01:00+00:00"
_AFTER = "2026-01-01T00:02:00+00:00"


class OrdinaryNotificationSnapshot(TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory(prefix="pa-notices-"))).resolve()/"synthetic.sqlite"
        self.now = _BEFORE
        real_utc = assistant_store.utc
        # All real SQLite transactions/scheduler calls use a deterministic
        # synthetic wall clock. No OS time changes, user data or actual model.
        self.enterContext(patch.object(assistant_store,"utc",lambda value=None:real_utc(self.now if value is None else value)))
        self.model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("no model")))
        self.provider=self.enterContext(patch("assistant_api.AssistantAPI._model_response",side_effect=AssertionError("no provider")))

    def request(self,port,path=_BASE,payload=None):
        body=None if payload is None else json.dumps(payload).encode()
        headers={"Origin":f"http://127.0.0.1:{port}","Sec-Fetch-Site":"same-origin"}
        if body is not None:
            headers["Content-Type"]="application/json"
        with closing(http.client.HTTPConnection("127.0.0.1",port,timeout=8)) as conn:
            conn.request("GET" if payload is None else "POST",path,body,headers)
            reply=conn.getresponse()
            value=json.loads(reply.read())
        self.assertEqual(reply.status,200,value)
        return value

    @contextmanager
    def held_overview(self,port):
        # The actual first overview has reached the ordinary thread list read.
        # In the original route this follows its independent alert read but
        # precedes independent reminder/followup reads. Never fake returned
        # rows or replace the real API; allow concurrent real HTTP mutations.
        entered,release=Event(),Event()
        actual=AssistantStore.threads
        result,errors=[],[]
        def held(store):
            if not entered.is_set():
                entered.set()
                if not release.wait(6):
                    raise AssertionError("fixture overview not released")
            return actual(store)
        def read():
            try:
                result.append(self.request(port))
            except Exception as exc:
                errors.append(type(exc).__name__)
        with patch.object(AssistantStore,"threads",held):
            worker=Thread(target=read)
            worker.start()
            try:
                self.assertTrue(entered.wait(5),"actual overview did not reach read barrier")
                yield result
            finally:
                release.set();worker.join(8)
                self.assertFalse(worker.is_alive(),"overview did not return")
        self.assertEqual(errors,[])
        self.assertEqual(len(result),1)

    @staticmethod
    def by_id(rows):
        return {row["id"]:row for row in rows}

    @staticmethod
    def unread_by_plan(snapshot):
        return {a["reminder_id"]:a for a in snapshot["alerts"] if "reminder_id" in a}

    def test_due_between_reads_never_shows_fired_without_its_unread_notice(self):
        with running_service(self.db) as port:
            plan=self.request(port,_BASE+"/reminders",{"text":"fixture due", "due_at":_DUE,"request_id":"a"*32})
            self.assertEqual(plan["state"],"scheduled")
            with self.held_overview(port) as early:
                # A separate genuine overview drives the same actual due
                # timer after advancing disposable clock; no synthetic alert.
                self.now=_AFTER
                advanced=self.request(port)
                self.assertEqual(self.by_id(advanced["reminders"])[plan["id"]]["state"],"fired")
                alert=self.unread_by_plan(advanced)[plan["id"]]
                self.assertEqual(alert["state"],"unread")
            # The earlier complete snapshot may be old, but it must not be
            # a combination of rows from incompatible instants.
            before=early[0]
            self.assertNotIn(plan["id"],self.unread_by_plan(before))
            self.assertEqual(self.by_id(before["reminders"])[plan["id"]]["state"],"scheduled",
                             "overview without unread notification must not show the later fired plan")
            current=self.request(port)
            self.assertEqual(self.unread_by_plan(current)[plan["id"]],alert)
            self.assertEqual(len(current["alerts"]),1)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT reminder_id,state FROM assistant_alerts").fetchall(),[(plan["id"],"unread")])
        self.model.assert_not_called();self.provider.assert_not_called()

    def test_read_transaction_preserves_snapshot_while_independent_wal_writer_commits(self):
        # WAL permits a different actual SQLite connection to COMMIT while
        # a read snapshot remains open. Prove coherence does not merely rely
        # on the in-process store mutex or moving queries before threads().
        with closing(sqlite3.connect(self.db)) as initial:
            self.assertEqual(initial.execute("PRAGMA journal_mode=WAL").fetchone()[0],"wal")
        with running_service(self.db) as port, closing(AssistantStore(self.db)) as writer:
            created=self.request(port,_BASE+"/followups",{"text":"fixture WAL","next_step":"check",
                "due_at":_DUE,"request_id":"e"*32})
            fid,rid=created["followup"]["id"],created["reminder"]["id"]
            self.now=_AFTER
            alert=self.unread_by_plan(self.request(port))[rid]
            writer._db.execute("PRAGMA busy_timeout=0")
            read,release=Event(),Event()
            original=AssistantStore._alerts_locked
            results,errors=[],[]
            def held_alerts(store):
                notices=original(store)
                if not read.is_set():
                    self.assertTrue(store._db.in_transaction)
                    read.set()
                    if not release.wait(6):
                        raise AssertionError("fixture row read not released")
                return notices
            def overview():
                try:
                    results.append(self.request(port))
                except Exception as exc:
                    errors.append(type(exc).__name__)
            with patch.object(AssistantStore,"_alerts_locked",held_alerts):
                worker=Thread(target=overview)
                worker.start()
                try:
                    self.assertTrue(read.wait(5),"real notification read did not start")
                    # An independent, zero-busy-timeout writer can actually
                    # complete + commit; a write-reserving snapshot would
                    # fail this control. Still use the real Store operation.
                    self.assertEqual(writer.complete_followup(fid)["state"],"done")
                    self.assertFalse(writer._db.in_transaction)
                finally:
                    release.set();worker.join(8)
                self.assertFalse(worker.is_alive())
            self.assertEqual(errors,[])
            self.assertEqual(len(results),1)
            self.assertEqual(self.by_id(results[0]["followups"])[fid]["state"],"open")
            self.assertEqual(self.unread_by_plan(results[0])[rid],alert)
            latest=self.request(port)
            self.assertEqual(self.by_id(latest["followups"])[fid]["state"],"done")
            self.assertNotIn(rid,self.unread_by_plan(latest))
        self.model.assert_not_called();self.provider.assert_not_called()

    def test_overdue_restart_followup_completion_and_dismissal_use_coherent_notices(self):
        with running_service(self.db) as port:
            def followup(ident):
                wire={"text":"same synthetic title","next_step":"check fixture","due_at":_DUE,"request_id":ident*32}
                return self.request(port,_BASE+"/followups",wire)
            a,b=followup("b"),followup("c")
            manual=self.request(port,_BASE+"/reminders",{"text":"independent due","due_at":_DUE,"request_id":"d"*32})
            prior=self.request(port)
            self.assertEqual(len(prior["alerts"]),0)
            self.assertTrue(all(row["state"]=="scheduled" for row in prior["reminders"]))
        # The service was completely stopped during the due time. First real
        # request after ordinary restart must expose each overdue plan once.
        self.now=_AFTER
        rid_a,rid_b=a["reminder"]["id"],b["reminder"]["id"]
        aid,bid=a["followup"]["id"],b["followup"]["id"]
        with running_service(self.db) as port:
            overdue=self.request(port)
            notices=self.unread_by_plan(overdue)
            self.assertEqual(set(notices),{rid_a,rid_b,manual["id"]})
            self.assertEqual(len(overdue["alerts"]),3)
            self.assertEqual({r["state"] for r in overdue["reminders"]},{"fired"})
            with self.held_overview(port) as early:
                done=self.request(port,_BASE+"/followups",{"id":aid,"complete":True})
                self.assertEqual((done["id"],done["state"]),(aid,"done"))
            # Old unread alert must not be mixed with the new completed
            # source row, which would produce a falsely actionable notice.
            self.assertEqual(self.unread_by_plan(early[0])[rid_a],notices[rid_a])
            self.assertEqual(self.by_id(early[0]["followups"])[aid]["state"],"open",
                             "overview retaining the earlier unread alert must not show the later completion")
            current=self.request(port)
            self.assertEqual(self.by_id(current["followups"])[aid]["state"],"done")
            self.assertEqual(self.by_id(current["followups"])[bid]["state"],"open")
            self.assertEqual(set(self.unread_by_plan(current)),{rid_b,manual["id"]})
            self.assertEqual(self.unread_by_plan(current)[rid_b],notices[rid_b])
            self.assertEqual(self.request(port,_BASE+"/alerts",{"id":notices[rid_b]["id"],"dismiss":True}),{"ok":True})
        with running_service(self.db) as port:
            for _ in range(2):
                current=self.request(port)
                self.assertEqual(set(self.unread_by_plan(current)),{manual["id"]})
                self.assertEqual(self.unread_by_plan(current)[manual["id"]],notices[manual["id"]])
                self.assertEqual(self.by_id(current["followups"])[aid]["state"],"done")
                self.assertEqual(self.by_id(current["followups"])[bid]["state"],"open")
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(dict(db.execute("SELECT reminder_id,state FROM assistant_alerts")),
                             {rid_a:"dismissed",rid_b:"dismissed",manual["id"]:"unread"})
            self.assertEqual(db.execute("SELECT count(*) FROM assistant_reminders").fetchone()[0],3)
            self.assertEqual(db.execute("SELECT count(*) FROM assistant_followups").fetchone()[0],2)
        self.model.assert_not_called();self.provider.assert_not_called()
