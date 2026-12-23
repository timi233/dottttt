"""Private candidate-only proof. No public recovery menu/CLI calls this writer."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase,skipUnless
from uuid import uuid4

from evidence.desktop.test_linux_cold_restore_controls import (
    A,CRED,DECOY,DRAFT,MEMORY,REPLY,TITLE,make_cold,state,private_display)
from evidence.desktop import frozen_unix_acceptance as qa
from server import serve, LoopbackPortUnavailable
from unix_launcher import _OwnedService
from windows_ordinary_backup_schema import V3


@skipUnless(private_display(),'requires isolated Linux workspace, mount and loopback')
class IsolatedInertCandidate(TestCase):
    def setUp(self):
        # Candidate is intentionally not part of the Linux release payload.
        import linux_inert_chat_recovery as candidate
        import linux_recover_chat as formal
        self.candidate,self.formal=candidate,formal
        self.folder=Path(self.enterContext(TemporaryDirectory(prefix='new-inert-'))).resolve()
        self.live,self.cold,self.a,self.b=make_cold(self.folder,'mixed')
        self.before=(state(self.live),state(self.cold))
        self.dest=self.folder/'target';self.dest.mkdir(mode=0o700)
        self.ta=self.dest/'recovered-boat';self.tb=self.dest/'recovered-other'
        with closing(sqlite3.connect(self.cold.as_uri()+'?mode=ro',uri=True)) as s:
            self.operations=tuple(i for (i,) in s.execute('SELECT id FROM assistant_turn_operations'))
            self.old_ids=tuple(i for (i,) in s.execute('SELECT id FROM assistant_messages'))
            self.times=tuple(t for (t,) in s.execute('SELECT created_at FROM assistant_messages'))
            self.assertEqual(len(self.operations),2)
            self.assertEqual(s.execute('SELECT COUNT(*) FROM assistant_native_turn_origins').fetchone(),(2,))

    def assert_original(self):
        self.assertEqual((state(self.live),state(self.cold)),self.before)

    def read_target(self,path):
        from inert_history_store import read_inert_history
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,isolation_level=None)) as s:
            for cmd in ('foreign_keys=ON','trusted_schema=OFF','query_only=ON'):
                s.execute('PRAGMA '+cmd)
            for typ,table,_,_ in V3:
                if typ=='table':
                    self.assertEqual(s.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone(),(0,),table)
            return read_inert_history(s)

    def test_distinct_intent_exact_selected_completed_and_pending_become_text_only(self):
        with self.assertRaises((ValueError,OSError,sqlite3.Error)):
            self.formal.inspect(self.cold,self.ta)
        arows=(('user',A),('assistant',REPLY),('user','Private synthetic complete'),
               ('assistant','Synthetic native reply'))
        brows=(('user',DECOY),('user','Private synthetic pending'))
        for mine,destination,rows,other in (
                (self.a,self.ta,arows,[DECOY,'Private synthetic pending']),
                (self.b,self.tb,brows,[A,REPLY,'Private synthetic complete','Synthetic native reply'])):
            with self.subTest(thread=mine):
                plan=self.candidate.inspect_inert(self.cold,destination)
                self.assertEqual([(row.id,row.title) for row in plan.rows],[(self.b,TITLE),(self.a,TITLE)])
                self.assertFalse(self.formal.recover(plan,mine,confirmed=True))
                self.assertFalse(self.candidate.recover_inert(plan,mine,confirmed=False))
                self.assertFalse(self.candidate.recover_inert(plan,uuid4().hex,confirmed=True))
                self.assertFalse(destination.exists())
                self.assertTrue(self.candidate.recover_inert(plan,mine,confirmed=True))
                db=destination/'assistant.sqlite'; before=state(db)
                self.assertEqual(set(destination.iterdir()),{db})
                self.assertEqual(self.read_target(db),(TITLE,rows))
                self.assertEqual(self.read_target(db),(TITLE,rows))  # independent read-only connections
                raw=db.read_bytes()
                for forbidden in (self.a,self.b,*self.old_ids,*self.operations,*self.times,MEMORY,DRAFT,CRED,*other):
                    self.assertNotIn(forbidden.encode(),raw)
                self.assertNotIn(b'Z'*32,raw)
                self.assertFalse(self.candidate.recover_inert(plan,mine,confirmed=True))
                self.assertEqual(state(db),before)
                self.assert_original()

    def test_changed_source_or_target_and_unapproved_companion_never_published(self):
        plan=self.candidate.inspect_inert(self.cold,self.ta)
        self.ta.mkdir(mode=0o700);sentinel=self.ta/'keep';sentinel.write_bytes(b'unrelated')
        keep=state(sentinel)
        self.assertFalse(self.candidate.recover_inert(plan,self.a,confirmed=True))
        self.assertEqual(state(sentinel),keep)
        self.assertEqual(set(self.ta.iterdir()),{sentinel})
        plan=self.candidate.inspect_inert(self.cold,self.tb)
        other=self.cold.parent/'unapproved.fixture';other.write_text(CRED)
        self.assertFalse(self.candidate.recover_inert(plan,self.a,confirmed=True))
        self.assertFalse(self.tb.exists()); self.assertEqual(other.read_text(),CRED)
        self.assertEqual(set(self.dest.iterdir()),{self.ta});self.assert_original()
        damaged=self.folder/'bad-copy';damaged.mkdir(mode=0o700)
        truncated=damaged/'assistant.sqlite';truncated.write_bytes(self.cold.read_bytes()[:-29])
        truncated.chmod(0o600);was=state(truncated)
        with self.assertRaises((ValueError,OSError,sqlite3.Error)):
            self.candidate.inspect_inert(truncated,self.tb)
        self.assertEqual(state(truncated),was)
        self.assertEqual(set(self.dest.iterdir()),{self.ta});self.assert_original()

    def test_ordinary_service_on_disposable_copy_neither_replays_nor_sees_old_chats(self):
        plan=self.candidate.inspect_inert(self.cold,self.ta)
        self.assertTrue(self.candidate.recover_inert(plan,self.a,confirmed=True))
        protected=self.ta/'assistant.sqlite';prior=state(protected)
        trial=self.folder/'trial';trial.mkdir(mode=0o700)
        replica=trial/'assistant.sqlite';replica.write_bytes(protected.read_bytes());replica.chmod(0o600)
        # Intentionally boot *a separate disposable copy*. A successful
        # recovery must not start a service or mutate its sealed output.
        from assistant_store import AssistantStore
        with closing(AssistantStore(replica)) as s:
            self.assertEqual(s.threads(),[]);self.assertEqual(s.memory(),[]);self.assertEqual(s.drafts(),[])
            for ident in (self.a,self.b):
                for read in (s.history,s.model_history,s.tracked_turns):
                    with self.assertRaises(ValueError):
                        read(ident)
        service=_OwnedService(replica,0,serve,LoopbackPortUnavailable)
        service.worker.start()
        try:
            self.assertTrue(service.available.wait(5))
            self.assertIsNotNone(service.server)
            port=service.server.server_port
            current=qa.request(port,qa.BASE)
            self.assertFalse(current['model_enabled'])
            self.assertEqual(current['threads'],[])
            self.assertEqual(current['memory'],[])
            new=qa.request(port,qa.BASE+'/threads',{'title':TITLE})['id']
            self.assertNotIn(new,(self.a,self.b))
            route=qa.BASE+'/threads/'+new
            self.assertEqual(qa.request(port,route)['messages'],[])
            qa.request(port,route,{'text':'Fresh ordinary text'})
            shown=qa.request(port,route)['messages']
            self.assertEqual([m['text'] for m in shown if m['role']=='user'],['Fresh ordinary text'])
            self.assertFalse(any(A in m['text'] or DECOY in m['text'] for m in shown))
        finally:
            service.close()
        self.assertEqual(state(protected),prior)
        self.assert_original()
