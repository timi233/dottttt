"""External X11 + installed Linux recover-chat CLI; synthetic cold SQLite only."""
from contextlib import closing, contextmanager
from hashlib import sha256
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from server import serve, LoopbackPortUnavailable
from unix_launcher import _OwnedService
from evidence.desktop import frozen_unix_acceptance as qa
from evidence.desktop.test_ordinary_text_one_shot_unix import private_display

ROOT=Path(__file__).resolve().parents[2]
TITLE='Two identical synthetic titles'
A='Chosen paper boat A44'
REPLY='It has two folded sails.'
DECOY='Only the other chat contains B68'
MEMORY='Fixture memory: M52'
DRAFT='Unapproved fixture: D91'
CRED='Non-credential test marker, vault G84'
ASK='查看备份的会话目录？'
CAT='Dottttt · 取回一段聊天'
FAIL='未确认恢复成功'
OK='已取回一段聊天'


def state(path):
    s=path.lstat()
    return s.st_dev,s.st_ino,s.st_mode,s.st_size,s.st_ctime_ns,s.st_mtime_ns,sha256(path.read_bytes()).digest()


def make_cold(root,native=None):
    live_folder=root/'live'; cold_folder=root/'cold'
    for d in (live_folder,cold_folder):d.mkdir(mode=0o700)
    live=live_folder/'assistant.sqlite'; cold=cold_folder/'assistant.sqlite'
    # Bootstrap the full ordinary schema, including the action table, using
    # the real desktop service. Merely combining Workbench + AssistantStore
    # would omit a table and make a "guard rejection" a false positive.
    service=_OwnedService(live,0,serve,LoopbackPortUnavailable)
    service.worker.start()
    try:
        if not service.available.wait(5) or not service.server:
            raise RuntimeError('temporary ordinary offline service did not start')
        store=service.server.assistant.store
        a,b=(store.new_thread(TITLE)['id'] for _ in range(2))
        store.append(a,'user',A);store.append(a,'assistant',REPLY)
        store.append(b,'user',DECOY)
        store.save_memory(MEMORY);store.draft(DRAFT)
        turns=({'complete':((b,'complete'),), 'pending':((b,'pending'),),
                'mixed':((a,'complete'),(b,'pending')),None:()})[native]
        for thread,kind in turns:
            operation,binding=str(uuid4()),b'Z'*32
            store.begin_native_model_turn(thread,operation,'Private synthetic '+kind,origin_binding=binding)
            if kind=='complete':
                claim=store.claim_native_model_turn(thread,operation,origin_binding=binding)
                store.complete_native_model_turn(thread,operation,claim['attempt_id'],'Synthetic native reply',
                                                 origin_binding=binding)
            if store.turn_status(thread,operation)['state']!=kind:
                raise RuntimeError('failed to seed genuine native state')
    finally:
        service.close()
    # Separate fake credential file stays in original live workspace; no
    # attempt to treat its directory (or lease) as a valid single-file cold backup.
    (live_folder/'fake-credential.fixture').write_text(CRED)
    with closing(sqlite3.connect(live.as_uri()+'?mode=ro',uri=True)) as s, closing(sqlite3.connect(cold)) as d:
        s.backup(d)
    cold.chmod(0o600)
    from windows_ordinary_backup import _schema
    from windows_ordinary_backup_schema import V3
    with closing(sqlite3.connect(cold.as_uri()+'?mode=ro',uri=True)) as read:
        if (_schema(read)!=V3 or read.execute('PRAGMA integrity_check').fetchall()!=[('ok',)] or
                read.execute('SELECT count(*) FROM assistant_native_turn_origins').fetchone()!=(len(turns),)):
            raise RuntimeError('fixture is not the exact ordinary cold schema and expected origin population')
    return live,cold,a,b


@unittest.skipUnless(private_display(),'requires disposable Linux X11, mount & loopback namespaces')
class InstalledColdChat(unittest.TestCase):
    def setUp(self):
        root=Path(self.enterContext(TemporaryDirectory(prefix='cold-recovery-'))).resolve()
        self.root=root
        self.dest=root/'dest';self.dest.mkdir(mode=0o700)
        self.target=self.dest/'recovered-story'
        env=qa.display(qa.isolated_environment(root))
        self.env=env
        # Isolate child imports and launch product code through a real
        # checksum-verified per-user install, not Python monkeypatches.
        def install(*args):
            return subprocess.check_output([sys.executable,'-IBS',str(ROOT/'unix/install.py'),*args],
                                           cwd=root,env=env,text=True,timeout=15).strip()
        pin=install('source-id')
        self.assertRegex(pin,r'^[0-9a-f]{64}$')
        install('install','--expect-source-sha256',pin)
        self.launch=Path(env['HOME'])/'.dottttt-program/dottttt'
        # private_x11_controls is a sibling of frozen_unix_acceptance.py.
        import importlib
        with patch.object(sys,'path',[str(ROOT/'evidence/desktop'),*sys.path]):
            controls=importlib.import_module('private_x11_controls')
        self.x=self.enterContext(controls.X11(env))

    @contextmanager
    def command(self,source):
        args=[sys.executable,'-IBS',str(self.launch),'recover-chat','--backup',str(source),
              '--new-workspace',str(self.target)]
        proc=subprocess.Popen(args,env=self.env,cwd=self.root,stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
        try:
            yield proc
        finally:
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.communicate(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill();proc.communicate(timeout=3)

    def window(self,name):
        return qa.await_condition(lambda:self.x.window(name),name,5)

    def dialog_choice(self,title,n,index):
        win=self.window(title)
        def choices():
            tree=self.x.children(win)
            parents={w.parent for w in tree}
            # Stock Tk message box: bottom, horizontally grouped button(s);
            # catalog confirm/cancel is also at the bottom, below the list.
            bottom=[w for w in tree if w.id not in parents and w.y>=win.y+win.height*.56 and
                    w.width<win.width*.85 and w.height>=14]
            if not bottom:return None
            last=max(w.y for w in bottom)
            buttons=sorted((w for w in bottom if abs(w.y-last)<=3),key=lambda w:w.x)
            return buttons if len(buttons)==n else None
        button=qa.await_condition(choices,title+' buttons',4)[index]
        self.x.click(button.x+button.width//2,button.y+button.height//2)

    def select_a(self,a,b,stamps):
        win=self.window(CAT)
        def listbox():
            tree=self.x.children(win);parents={n.parent for n in tree}
            leaves=[w for w in tree if w.id not in parents and w.width>win.width*.75 and w.height>win.height*.22]
            return leaves[0] if len(leaves)==1 else None
        rail=qa.await_condition(listbox,'real selection list',4)
        # Titles match, and the list may abbreviate them. Verify what an
        # actual person can select/copy from the now-visible detail pane:
        # full title, precise ID and timestamp for BOTH selections.
        def detail():
            tree=self.x.children(win);parents={n.parent for n in tree}
            fields=[n for n in tree if n.id not in parents and n.y>=rail.y+rail.height
                    and n.width>win.width*.65 and n.height>35]
            return fields[0] if len(fields)==1 else None
        field=qa.await_condition(detail,'selected-chat detail',4)
        for index,(ident,other) in enumerate(((b,a),(a,b))):
            self.x.click(rail.x+15,rail.y+7);self.x.key('Home')
            if index:self.x.key('Down')
            self.x.click(field.x+field.width//2,field.y+field.height//2)
            self.x.key('Control_L','Home');self.x.key('Control_L','Shift_L','End')
            self.x.reset_clipboard();self.x.key('Control_L','c')
            visible=self.x.clipboard()
            for expected in (ident,TITLE,stamps[ident]):self.assertIn(expected,visible)
            self.assertNotIn(other,visible)
        self.dialog_choice(CAT,2,1)

    def failed(self,cold):
        with self.command(cold) as p:
            self.dialog_choice(ASK,2,0)
            self.window(FAIL)
            self.assertIsNone(self.x.window(CAT))
            self.dialog_choice(FAIL,1,0)
            self.assertEqual(p.wait(timeout=6),2)

    def test_complete_and_pending_native_both_refuse_even_when_decoy_only(self):
        for kind in ('complete','pending'):
            with self.subTest(kind=kind):
                d=self.root/kind;d.mkdir(mode=0o700)
                live,cold,_,_=make_cold(d,kind)
                old=(state(live),state(cold))
                self.failed(cold)
                self.assertEqual(list(self.dest.iterdir()),[])
                self.assertEqual((state(live),state(cold)),old)

    def test_cancel_at_consent_and_catalog_and_refuse_unreadable_image(self):
        live,cold,_,_=make_cold(self.root)
        before=(state(live),state(cold))
        with self.command(cold) as p:
            self.dialog_choice(ASK,2,1)
            self.assertEqual(p.wait(timeout=6),0)
        with self.command(cold) as p:
            self.dialog_choice(ASK,2,0)
            self.dialog_choice(CAT,2,0)
            self.assertEqual(p.wait(timeout=6),0)
        self.assertEqual(list(self.dest.iterdir()),[])
        self.assertEqual((state(live),state(cold)),before)
        # Corrupt only a separate synthetic copy, not the user's/original bytes.
        folder=self.root/'damaged';folder.mkdir(mode=0o700)
        broken=folder/'assistant.sqlite';broken.write_bytes(cold.read_bytes()[:-17]);broken.chmod(0o600)
        was=state(broken);self.failed(broken)
        self.assertEqual(state(broken),was);self.assertEqual((state(live),state(cold)),before)
        self.assertEqual(list(self.dest.iterdir()),[])

    def test_existing_destination_untouched_then_exact_confirmed_new_chat_only(self):
        live,cold,a,b=make_cold(self.root);before=(state(live),state(cold))
        self.target.mkdir(mode=0o700)
        sentinel=self.target/'keep';sentinel.write_bytes(b'unrelated-folder')
        existing=(self.target.stat().st_ino,state(sentinel))
        self.failed(cold)
        self.assertEqual(existing,(self.target.stat().st_ino,state(sentinel)))
        self.assertEqual(set(self.dest.iterdir()),{self.target})
        self.target=self.dest/'recovered-fresh'
        with closing(sqlite3.connect(cold.as_uri()+'?mode=ro',uri=True)) as s:
            stamps=dict(s.execute('SELECT id,created_at FROM assistant_threads'))
        with self.command(cold) as p:
            self.dialog_choice(ASK,2,0);self.select_a(a,b,stamps)
            self.dialog_choice(OK,1,0);self.assertEqual(p.wait(timeout=6),0)
        db=self.target/'assistant.sqlite'
        self.assertEqual(set(self.target.iterdir()),{db})
        self.assertEqual((stat.S_IMODE(self.target.stat().st_mode),stat.S_IMODE(db.stat().st_mode)),(0o700,0o600))
        with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as r:
            self.assertEqual(r.execute('PRAGMA integrity_check').fetchall(),[('ok',)])
            self.assertEqual(r.execute('SELECT id,title FROM assistant_threads').fetchall(),[(a,TITLE)])
            self.assertEqual(r.execute('SELECT thread_id,role,text FROM assistant_messages ORDER BY rowid').fetchall(),
                             [(a,'user',A),(a,'assistant',REPLY)])
            for (table,) in r.execute("SELECT name FROM sqlite_schema WHERE type='table'"):
                if table not in ('assistant_threads','assistant_messages'):
                    self.assertEqual(r.execute(f'SELECT 1 FROM "{table}" LIMIT 1').fetchall(),[],table)
        image=db.read_bytes()
        for banned in (b,DECOY,MEMORY,DRAFT,CRED):
            self.assertNotIn(banned.encode(),image)
        self.assertEqual((state(live),state(cold)),before)
        self.assertEqual(existing,(sentinel.parent.stat().st_ino,state(sentinel)))
