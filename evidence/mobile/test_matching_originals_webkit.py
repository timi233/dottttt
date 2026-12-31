"""Actual first-party phone controls via disposable Linux WebKitGTK (no handset).

Run only in a fresh network+mount namespace, isolated X11, generated TLS and SQLite.
Run: bash evidence/mobile/run_webkit_relay_draft.sh matching-originals
"""
from contextlib import ExitStack, closing
from ctypes import CDLL, CFUNCTYPE, POINTER, c_char_p, c_int, c_ulong, c_void_p
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
import unittest
import subprocess

from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
from evidence.mobile.run_webkit_relay_draft import Browser, bind
from assistant_store import AssistantStore
from mobile_first_party_host import LoopbackAttachmentBatch, open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from server import Workbench
from test_mobile_local_provider_composed import _synthetic_provider, _ANSWER

class TouchWindow(Browser):
    """Choose genuine local files via WebKit's run-file-chooser GTK signal."""
    def __init__(self, stack, cert):
        super().__init__(stack,cert)
        self.pending=None
        self.defer_picker=False
        self.held_chooser=None
        gtk=CDLL("libgtk-3.so.0"); wk=CDLL("libwebkit2gtk-4.1.so.0"); obj=CDLL("libgobject-2.0.so.0")
        ptr=c_void_p
        self.window=bind(gtk,"gtk_widget_get_toplevel",ptr,ptr)(self.view)
        self._resize=bind(gtk,"gtk_window_resize",None,ptr,c_int,c_int)
        select=bind(wk,"webkit_file_chooser_request_select_files",None,ptr,POINTER(c_char_p))
        ref=bind(obj,"g_object_ref",ptr,ptr)
        unref=bind(obj,"g_object_unref",None,ptr)
        cancel=bind(wk,"webkit_file_chooser_request_cancel",None,ptr)
        def resolve(paths=None):
            request=self.held_chooser
            self.held_chooser=None
            if request:
                if paths is None:
                    cancel(request)
                else:
                    values=[os.fsencode(p) for p in paths]
                    select(request,(c_char_p*(len(values)+1))(*values,None))
                unref(request)
        self.finish_picker=resolve
        stack.callback(resolve)
        @CFUNCTYPE(c_int,ptr,ptr,ptr)
        def chosen(_view,request,_):
            if self.defer_picker:
                assert self.held_chooser is None
                self.held_chooser=ref(request)
                return 1
            assert self.pending
            values= [os.fsencode(p) for p in self.pending]
            self.pending=None
            select(request,(c_char_p*(len(values)+1))(*values,None))
            return 1
        self._chosen=chosen
        token=bind(obj,"g_signal_connect_data",c_ulong,ptr,c_char_p,ptr,ptr,ptr,c_int)(self.view,b"run-file-chooser",chosen,None,None,0)
        stack.callback(bind(obj,"g_signal_handler_disconnect",None,ptr,c_ulong),self.view,token)
        xlib=CDLL("libX11.so.6"); xt=CDLL("libXtst.so.6")
        d=bind(xlib,"XOpenDisplay",ptr,c_char_p)(None)
        assert d
        stack.callback(bind(xlib,"XCloseDisplay",c_int,ptr),d)
        keycode=bind(xlib,"XKeysymToKeycode",c_int,ptr,c_ulong)
        press=bind(xt,"XTestFakeKeyEvent",c_int,ptr,c_int,c_int,c_ulong)
        flush=bind(xlib,"XSync",c_int,ptr,c_int)
        def keys(ctrl=False):
            for key,down in (([(0xffe3,1)] if ctrl else [])+[(0xff0d,1),(0xff0d,0)]+([(0xffe3,0)] if ctrl else [])):
                assert press(d,keycode(d,key),down,0)
            flush(d,0);self.spin(.1)
        self.enter=keys
        self.act("window.focus()")
        bind(gtk,"gtk_window_present",None,ptr)(self.window)
        bind(gtk,"gtk_widget_grab_focus",None,ptr)(self.view)

    def activate(self, id):
        self.act("document.querySelector("+json.dumps(id)+").focus()");self.spin(.09);self.enter()

    def pick(self,paths):
        self.pending=paths;self.activate("#attachment-choose");self.spin(.1)
        assert self.pending is None,"native file chooser was not invoked"

    def size(self,w,h):
        self._resize(self.window,w,h)
        self.expect(f"innerWidth==={w} && document.documentElement.scrollWidth<={w}","overflow or viewport mismatch")

    def screenshot(self,w,label):
        if not (dest:=os.environ.get("DOT_MATCHING_FILE_IMAGES")): return
        # WebKit snapshot of the rendered viewport (not Xorg's stale backing store).
        ptr=c_void_p; wk=CDLL("libwebkit2gtk-4.1.so.0"); cr=CDLL("libcairo.so.2")
        done=[]
        @CFUNCTYPE(None,ptr,ptr,ptr)
        def captured(source,result,_):
            surface=bind(wk,"webkit_web_view_get_snapshot_finish",ptr,ptr,ptr,ptr)(source,result,None)
            if surface:
                destfile=os.fsencode(Path(dest)/f"{w}-{label}.png")
                done.append(bind(cr,"cairo_surface_write_to_png",c_int,ptr,c_char_p)(surface,destfile))
                bind(cr,"cairo_surface_destroy",None,ptr)(surface)
            else:
                done.append(-1)
        bind(wk,"webkit_web_view_get_snapshot",None,ptr,c_int,c_int,ptr,ptr,ptr)(self.view,0,0,None,captured,None)
        until=monotonic()+6
        while not done and monotonic()<until:self.spin(.02)
        assert done==[0], "WebKit screenshot unavailable"

class PhoneUX(unittest.TestCase):
    def setUp(self):
        loopback_only_linux()
        self.assertNotIn(os.environ.get("DOT_TEST_PARENT_MNTNS"),(None,os.readlink("/proc/self/ns/mnt")))
        self.assertIn(os.environ.get("DISPLAY"),(":321","127.0.0.1:321"))
        self.assertEqual(os.environ.get("HOME"),"/tmp/home")
        temp=Path(self.enterContext(TemporaryDirectory()))
        self.cert,self.key=temp/"cert.pem",temp/"key.pem"
        subprocess.run(["openssl","req","-new","-x509","-newkey","rsa:2048","-nodes","-days","1",
                        "-subj","/CN=Disposable phone UI","-addext","subjectAltName=IP:127.0.0.1",
                        "-keyout",str(self.key),"-out",str(self.cert)],stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True,timeout=15)
        self.app=self.enterContext(closing(AssistantStore(temp/"fixture.sqlite")))
        self.work=self.enterContext(closing(Workbench(temp/"fixture.sqlite")))
        self.shared=self.app.new_thread("合成交接")["id"]

    def counts(self,task):
        with self.work.lock:
            return tuple(self.work.db.execute(f"SELECT count(*) FROM {table} WHERE {key}=?",(task,)).fetchone()[0]
                         for table,key in (("files","batch_id"),("outbox","batch_id"),
                                           ("workbench_tasks","id"),("assistant_task_alerts","task_id")))

    def paths(self,temp,lines):
        paths=[]
        for i,line in enumerate(lines):
            path=temp/str(i)/"交接.txt";path.parent.mkdir()
            path.write_bytes(line.encode().ljust(48,b" ")+b"\n")
            os.utime(path,(1700000000,1700000000));paths.append(path)
        return paths

    def test_matching_metadata(self):
        t=self.work.new({"instruction":"查原文字段：编号、负责人、日期","expected":3})["batch_id"]
        self.work.link_chat_task(self.shared,{"task_id":t})
        with ExitStack() as stack:
            temp=Path(stack.enter_context(TemporaryDirectory()))
            paths=self.paths(temp,("编号：本地-003","负责人：甲","日期：周二"))
            port,model=stack.enter_context(_synthetic_provider(lambda _:200))
            host=stack.enter_context(open_first_party_mobile_host(enabled=True,assistant=self.app,workbench=self.work,
                thread_id=self.shared,local_model=LoopbackMobileTextProvider("synthetic",port,enabled=True,timeout_seconds=12),
                cert_file=self.cert,key_file=self.key,verify_private_directory=lambda _:True,loopback_attachment_batch=LoopbackAttachmentBatch(t,3),confirm_loopback_attachments=True))
            b=TouchWindow(stack,self.cert);b.size(375,667)
            b.navigate(host.origin+"/mobile/pair/")
            b.expect("document.querySelector('#invite:not(:disabled)')?.getClientRects().length","pair form")
            invite=host.pairing.new_invitation(confirmed=True)
            b.act("const e=document.querySelector('#invite');e.value="+json.dumps(invite.secret)+";e.dispatchEvent(new Event('input',{bubbles:true}));document.querySelector('#claim-action').click()")
            b.expect("document.querySelector('#compare-step:not([hidden])')?.getClientRects().length","owner compare")
            comp=host.pairing.snapshot().comparison
            b.expect("document.querySelector('#comparison-code').textContent==="+json.dumps(comp.code),"matching comparison")
            self.assertTrue(host.pairing.approve(comp,comp.code));b.act("document.querySelector('#redeem-action').click()")
            b.expect("document.querySelector('#connection-title')?.textContent==='未获得续聊权限'","no default grant")
            phone,=host.pairing.snapshot().phones
            self.assertTrue(host.allow_status_for_thread(phone,confirmed=True))
            self.assertTrue(host.attachment_controls.grant(phone,confirmed=True))
            b.activate("#connection-action");b.expect("document.querySelector('#attachment-choose').getClientRects().length","attachment grant")
            b.act("window.el=id=>document.getElementById(id)")
            b.pick(paths[:1]);b.pick(paths[1:])
            b.act("el('attachment-panel').scrollIntoView({block:'start'})");b.spin(.2)
            b.screenshot(375,"selected")
            b.expect("el('attachment-files').children.length===3 && document.activeElement===el('attachment-upload')","distinct originals lost or primary action unfocused")
            for w,h in ((320,568),(375,667),(390,844),(430,932)):
                b.size(w,h)
                b.expect("el('attachment-upload').getBoundingClientRect().height>=44 && el('attachment-files').children.length===3","touch or selection")
            self.assertEqual(self.counts(t),(0,0,1,0))
            # Same size, name and mtime *and* matching bytes must not write any item.
            b.activate("#attachment-cancel")
            duplicate=temp/"copy"/paths[0].name
            duplicate.parent.mkdir();duplicate.write_bytes(paths[0].read_bytes());os.utime(duplicate,(1700000000,1700000000))
            b.pick([paths[0],duplicate,paths[2]])
            b.expect("el('attachment-files').children.length===3","duplicate candidate list")
            b.activate("#attachment-upload")
            b.expect("el('attachment-status').textContent.includes('内容也完全相同') && document.activeElement===el('attachment-correction').querySelector('summary')","duplicate not correctly rejected")
            self.assertEqual(self.counts(t),(0,0,1,0))
            count="performance.getEntriesByType('resource').filter(e=>new URL(e.name).pathname==='/api/mobile/attachments/upload').length"
            b.expect(count+"===0","duplicate leaked an upload request")
            b.activate("#attachment-cancel");b.pick(paths)
            b.activate("#attachment-upload")
            b.expect("el('attachment-status').textContent.includes('电脑已收齐 3 个附件')","received all three")
            end=monotonic()+6
            while self.counts(t)!=(3,1,1,1) and monotonic()<end:b.spin(.05)
            self.assertEqual(self.counts(t),(3,1,1,1))
            b.expect(count+"===3","unexpected upload request count")
            with self.work.lock:
                rows=self.work.db.execute("SELECT filename,content FROM files WHERE batch_id=? ORDER BY seq",(t,)).fetchall()
            self.assertEqual([tuple(r) for r in rows],[(p.name,p.read_bytes()) for p in paths])
            self.assertTrue(host.attachment_controls.grant_result(phone,confirmed=True))
            b.activate("#connection-action")
            b.expect("el('attachment-open-result').getClientRects().length","result button")
            b.activate("#attachment-open-result")
            b.expect("el('attachment-result-fields').children.length===3 && el('attachment-result-fields').textContent.includes('本地-003') && document.activeElement.id==='attachment-result-title'","actual fields")
            for w,h in ((320,568),(375,667),(390,844),(430,932)):
                b.size(w,h);b.act("el('attachment-panel').scrollIntoView({block:'start'})");b.spin(.08)
                b.screenshot(w,"verified")
            self.assertEqual(model(),())
            self.assertEqual(host.owner_controls.allow(phone,self.shared,confirmed=True).state,"allowed")
            b.activate("#connection-action")
            b.expect("document.querySelector('[data-el=draft]:not(:disabled)')?.getClientRects().length","write scope")
            b.act("const d=document.querySelector('[data-el=draft]');d.focus();d.value='请继续本次合成对话。';d.dispatchEvent(new Event('input',{bubbles:true}));")
            b.spin(.1);b.enter(ctrl=True)
            b.expect("document.querySelector('[data-el=reply]').textContent==="+json.dumps(_ANSWER),"keyboard send and same-turn reply")
            self.assertEqual(len(model()),1)
            self.assertEqual(self.app.history(self.shared)[-1]['text'],_ANSWER)

if __name__=="__main__":unittest.main()
