"""Actual native Tk and loopback SQLite one-shot memory UI, synthetic only."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch
import os
import sys
import unittest

from assistant_desktop import AssistantAPI, AssistantWindow, BASE
from assistant_store import AssistantStore, memory_create_id, memory_match
from desktop import ClientError
from evidence.desktop import test_ordinary_memory_native as native

ONCE = BASE + '/memory/once'
MEMORY = BASE + '/memory'
TEXT = '合成记忆：偏好红茶'


def descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from descendants(child)


class MemoryCreateReceiptShape(TestCase):
    def test_id_text_and_current_row_timestamp_exact(self):
        pending = ('a'*32, TEXT)
        row = {'id':pending[0], 'text':TEXT, 'created_at':'2026-01-01T00:00:00.000000+00:00'}
        self.assertTrue(AssistantWindow._matches_memory_create(pending,row))
        for change in ({'id':'b'*32},{'text':'edited'},{'created_at':'yesterday'},{'extra':True}):
            self.assertFalse(AssistantWindow._matches_memory_create(pending,{**row,**change}))
        self.assertFalse(AssistantWindow._matches_memory_create(pending,None))


@unittest.skipUnless(sys.platform in ('linux','darwin') and (sys.platform=='darwin' or os.getenv('DISPLAY')),
                     'native Unix display required')
class NativeMemoryCreateOnce(TestCase):
    def review(self, app, pending, *, stop=False):
        closed, observed = False, []
        def choose():
            if closed:
                return
            windows = [w for w in app.root.winfo_children() if w.winfo_class()=='Toplevel'
                       and w.title()=='未确认的记忆' and w.winfo_viewable()]
            if not windows:
                app.root.after(10,choose)
                return
            dialog, = windows
            body, = [w for w in descendants(dialog) if w.winfo_class()=='Text']
            self.assertEqual(body.get('1.0','end-1c'),pending[1])
            self.assertEqual(body.cget('state'),'disabled')
            button, = [w for w in descendants(dialog) if w.winfo_class()=='TButton'
                       and w.cget('text')==('停止本次核对…' if stop else '仅核对原记忆')]
            observed.append(True)
            button.invoke()
        def timeout():
            for w in app.root.winfo_children():
                if w.winfo_class()=='Toplevel' and w.title()=='未确认的记忆':
                    w.destroy()
        alarm=app.root.after(2500,timeout)
        try:
            app.root.after(10,choose)
            app._memory_new_button.invoke()
        finally:
            closed=True
            app.root.after_cancel(alarm)
        self.assertEqual(observed,[True])

    def check_loss(self, mode):
        with TemporaryDirectory() as tmp:
            db=Path(tmp)/'memory.sqlite'
            with closing(AssistantStore(db)) as owner:
                unrelated=owner.save_memory('独立合成记忆')
            real=AssistantAPI.request
            posts, reads, committed, ordinary_edits = [], [], [], []
            stage=0
            key=None

            def transport(api,path,data=None,**kw):
                if path==ONCE and data is not None:
                    posts.append(data)
                    if len(posts)==1:
                        committed.append(real(api,path,data,**kw))
                        raise ClientError('synthetic lost response after real commit')
                if path.startswith(MEMORY+'/') and path!=ONCE and data is None:
                    reads.append(path)
                if path==MEMORY and data is not None:
                    ordinary_edits.append(data)
                return real(api,path,data,**kw)

            harness=native.OrdinaryMemoryNative()
            def drive(app):
                nonlocal stage,key
                if app.active or not app.snapshot:
                    return False
                frame,box,_=harness.open_panel(app) if stage==0 else (app.panels['memory'][0], None, None)
                if stage==0:
                    self.assertEqual(app.selected_record('memory'),unrelated)
                    harness.edit_dialog(app,'新增记忆',title='新增记忆',default='',value=TEXT)
                    stage=1
                elif stage==1:
                    [body]=posts
                    key=memory_create_id(body['creation_epoch'],body['request_id'])
                    self.assertEqual(app._pending_memory_create,(key,TEXT))
                    self.assertEqual(reads,[])  # no automatic read or repeat write
                    self.assertIn('尚未确认',app._memory_create_notice.cget('text'))
                    self.assertEqual(app.selected_record('memory'),unrelated)
                    # Another local owner explicitly changes/deletes the actual
                    # saved row while this window only has an uncertain receipt.
                    if mode=='edited':
                        real(app.api,MEMORY,{'id':key,'text':TEXT+' changed','if_match':memory_match(key,TEXT)})
                    elif mode=='deleted':
                        real(app.api,MEMORY,{'id':key,'delete':True,'if_match':memory_match(key,TEXT)})
                    app.refresh()
                    stage=2
                elif stage==2:
                    self.assertEqual(app._pending_memory_create,(key,TEXT))
                    # Current stored memories may already influence replies;
                    # never hide them just because creation was unconfirmed.
                    # Showing the list still cannot resolve the retained request.
                    hits = [r for r in app.snapshot['memory'] if r['id']==key]
                    self.assertEqual([r['text'] for r in hits], [] if mode=='deleted' else
                                     [TEXT+' changed' if mode=='edited' else TEXT])
                    self.assertEqual(app.selected_record('memory'),unrelated)
                    if hits:
                        _, _, box, detail = app.panels['memory']
                        index = next(i for i,r in enumerate(app._memory_rows) if r['id']==key)
                        box.selection_clear(0,'end'); box.selection_set(index); app.panel_detail('memory')
                        self.assertIn('尚未核对',detail.get('1.0','end-1c'))
                        self.assertTrue(all(button.instate(['disabled']) for button in app._memory_buttons))
                        idx = next(i for i,r in enumerate(app._memory_rows) if r['id']==unrelated['id'])
                        box.selection_clear(0,'end'); box.selection_set(idx); app.panel_detail('memory')
                    self.review(app,(key,TEXT))
                    # The exact lookup must not pull the user away from a tab
                    # they select while its receipt comes back.
                    app.tabs.select(app.panels['drafts'][0])
                    stage=3
                elif stage==3:
                    self.assertEqual(reads,[MEMORY+'/'+key])
                    self.assertEqual(len(posts),1)
                    self.assertEqual(app.tabs.select(),str(app.panels['drafts'][0]))
                    self.assertEqual(app.selected_record('memory'),unrelated)
                    if mode!='matching':
                        self.assertEqual(app._pending_memory_create,(key,TEXT))
                        self.assertIn('不能核实',app.status.get())
                        self.assertNotIn('已保存',app.status.get())
                        if mode=='edited':
                            app.tabs.select(app.panels['memory'][0])
                            with patch('tkinter.messagebox.askyesno',return_value=True) as confirmed:
                                self.review(app,(key,TEXT),stop=True)
                            confirmed.assert_called_once()
                            stage=5
                        else:
                            return True
                        return False
                    self.assertIsNone(app._pending_memory_create)
                    self.assertIn(committed[0],app.snapshot['memory'])
                    # A deliberate separate add after verification is allowed.
                    harness.edit_dialog(app,'新增记忆',title='新增记忆',default='',value=TEXT)
                    stage=4
                elif stage==4:
                    self.assertIsNone(app._pending_memory_create)
                    self.assertEqual(len(posts),2)
                    self.assertNotEqual(posts[0]['request_id'],posts[1]['request_id'])
                    return True
                elif stage==5:
                    self.assertIsNone(app._pending_memory_create)
                    self.assertEqual(len(posts),1)
                    _, _, box, _ = app.panels['memory']
                    index = next(i for i,r in enumerate(app._memory_rows) if r['id']==key)
                    box.selection_clear(0,'end'); box.selection_set(index); app.panel_detail('memory')
                    self.assertTrue(all(button.instate(['!disabled']) for button in app._memory_buttons))
                    harness.edit_dialog(app,'编辑所选',title='编辑记忆',default=TEXT+' changed',value=TEXT+' manually edited')
                    stage=6
                elif stage==6:
                    self.assertEqual(ordinary_edits,[{'id':key,'text':TEXT+' manually edited',
                                                      'if_match':memory_match(key,TEXT+' changed'),
                                                      'epoch':app.snapshot['memory_create_epoch']}])
                    self.assertEqual(len(posts),1)
                    return True
                return False
            with patch.object(AssistantAPI,'request',new=transport):
                harness.run_app(db,drive)
            with closing(AssistantStore(db)) as owner:
                rows=owner.memory()
                if mode=='matching':
                    self.assertEqual([r['text'] for r in rows],[TEXT,TEXT,unrelated['text']])
                    self.assertEqual(len({r['id'] for r in rows}),3)
                elif mode=='edited':
                    self.assertEqual([r['text'] for r in rows],[TEXT+' manually edited',unrelated['text']])
                else:
                    self.assertEqual(rows,[unrelated])

    def test_valid_create_receipt_arriving_after_external_edit_never_overwrites_current_row(self):
        with TemporaryDirectory() as tmp:
            db=Path(tmp)/'memory.sqlite'
            real=AssistantAPI.request
            committed, release = Event(), Event()
            posts, reads, saved = [], [], []
            stage=0
            edited=None
            def transport(api,path,data=None,**kw):
                if path==ONCE and data is not None:
                    posts.append(data)
                    saved.append(real(api,path,data,**kw))
                    committed.set()
                    if not release.wait(6):
                        raise AssertionError('fixture did not release the real POST receipt')
                    return saved[0]
                if path.startswith(MEMORY+'/') and path!=ONCE and data is None:
                    reads.append(path)
                return real(api,path,data,**kw)
            harness=native.OrdinaryMemoryNative()
            def drive(app):
                nonlocal stage,edited
                if not app.snapshot:
                    return False
                if stage==0 and not app.active:
                    harness.edit_dialog(app,'新增记忆',title='新增记忆',default='',value=TEXT)
                    stage=1
                elif stage==1 and committed.is_set():
                    row,=saved
                    # The POST receipt is real and valid, but it is now old.
                    edited=real(app.api,MEMORY,{'id':row['id'],'text':TEXT+' changed',
                                                'if_match':memory_match(row['id'],TEXT)})
                    app.refresh()
                    stage=2
                elif stage==2 and 'snapshot' not in app.active:
                    self.assertEqual(app.snapshot['memory'],[edited])
                    self.assertTrue(app._memory_create_observed)
                    release.set()
                    stage=3
                elif stage==3 and not app.active:
                    self.assertEqual(app._pending_memory_create,(edited['id'],TEXT))
                    self.assertEqual(app.snapshot['memory'],[edited])
                    self.assertIn('不能核实',app.status.get())
                    self.assertEqual(reads,[])
                    self.review(app,(edited['id'],TEXT))
                    stage=4
                elif stage==4 and not app.active:
                    self.assertEqual(app._pending_memory_create,(edited['id'],TEXT))
                    self.assertEqual(app.snapshot['memory'],[edited])
                    self.assertEqual(reads,[MEMORY+'/'+edited['id']])
                    self.assertEqual(len(posts),1)
                    return True
                return False
            try:
                with patch.object(AssistantAPI,'request',new=transport):
                    harness.run_app(db,drive)
            finally:
                release.set()
            with closing(AssistantStore(db)) as owner:
                self.assertEqual(owner.memory(),[edited])

    def test_lost_commit_exact_manual_read_and_separate_deliberate_add(self):
        self.check_loss('matching')

    def test_edited_before_exact_read_is_not_success_or_recreated(self):
        self.check_loss('edited')

    def test_deleted_before_exact_read_is_not_success_or_recreated(self):
        self.check_loss('deleted')


if __name__=='__main__':
    from evidence.browser.measure_offline_first_turn_webkit import private_display
    private_display()
    unittest.main()
