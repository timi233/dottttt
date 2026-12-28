"""Actual private WebKitGTK paired phone UI; result-focused keyboard controls.

Run through the existing disposable isolated X11/TLS harness. No true handset,
provider inference, external network, real files, or automatic resend.
"""
from contextlib import ExitStack
from ctypes import CDLL, c_char_p, c_int, c_ulong, c_void_p
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from time import monotonic
import unittest
from unittest.mock import patch

from evidence.mobile import test_matching_originals_webkit as fixture
from evidence.mobile.run_webkit_relay_draft import bind
from mobile_first_party_attachment_protocol import ATTACHMENT_RESULT_READ_ROUTE as READ, ATTACHMENT_UPLOAD_ROUTE as UPLOAD
from mobile_first_party_chat import SEND_ROUTE
from mobile_first_party_host import LoopbackAttachmentBatch, open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from test_mobile_local_provider_composed import _synthetic_provider


OPEN='#attachment-open-result'
FIELDS='#attachment-result-fields'


class KeyboardPhone(fixture.TouchWindow):
    def __init__(self, stack, cert):
        super().__init__(stack,cert)
        x11, xt=CDLL('libX11.so.6'), CDLL('libXtst.so.6')
        d=bind(x11,'XOpenDisplay',c_void_p,c_char_p)(None)
        assert d
        stack.callback(bind(x11,'XCloseDisplay',c_int,c_void_p),d)
        code=bind(x11,'XKeysymToKeycode',c_int,c_void_p,c_ulong)(d,0xff09)
        press=bind(xt,'XTestFakeKeyEvent',c_int,c_void_p,c_int,c_int,c_ulong)
        sync=bind(x11,'XSync',c_int,c_void_p,c_int)
        def tab():
            assert press(d,code,1,0) and press(d,code,0,0)
            sync(d,0);self.spin(.12)
        self.tab=tab

    def reachable(self, selector):
        # Measure the actual scrolled viewport and hit-testing, not just the
        # document scrollWidth (an overflow-clipped control can still be lost).
        item='document.querySelector('+json.dumps(selector)+')'
        self.act(item+'.scrollIntoView({block:"center",inline:"nearest"})')
        self.spin(.12)
        self.expect('(()=>{const e='+item+',r=e.getBoundingClientRect();'
                    +'const hit=document.elementFromPoint((r.left+r.right)/2,(r.top+r.bottom)/2);'
                    +'return r.width>=44&&r.height>=44&&r.left>=0&&r.right<=innerWidth&&r.top>=0&&r.bottom<=innerHeight'
                    +'&&e.contains(hit)&&!e.hidden&&!e.disabled})()', 'reachable ' + selector)

    def focus_name(self):
        self.act("document.title='focus:'+document.activeElement.tagName+':'+document.activeElement.id")
        self.spin(.05)
        value=self._title(self.view)
        return value.decode() if value else ''


class ResultKeyboardUX(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp
    counts = fixture.PhoneUX.counts

    def test_large_text_multi_file_review_keeps_filename_selection_and_keyboard_path(self):
        """Real direct TLS, native file chooser, WebKit text zoom and keys."""
        from ctypes import c_double
        from mobile_first_party_attachment_protocol import ATTACHMENT_BOOTSTRAP_ROUTE as BOOT
        task=self.work.new({"instruction":"查原文字段：编号","expected":2})["batch_id"]
        self.work.link_chat_task(self.shared,{"task_id":task})
        with ExitStack() as stack:
            folder=Path(stack.enter_context(TemporaryDirectory()))
            prefix="synthetic-review-"+("longfilename"*15)
            paths=[folder/(prefix+suffix) for suffix in ("-first.txt","-second.txt")]
            paths[0].write_text("编号：本地合成-A0\n",encoding="utf-8")
            paths[1].write_text("备注：仅为合成附件核对\n",encoding="utf-8")
            port,model=stack.enter_context(_synthetic_provider(lambda _:200))
            host=stack.enter_context(open_first_party_mobile_host(enabled=True,assistant=self.app,workbench=self.work,
                thread_id=self.shared,local_model=LoopbackMobileTextProvider("synthetic",port,enabled=True,timeout_seconds=12),
                cert_file=self.cert,key_file=self.key,verify_private_directory=lambda _:True,
                loopback_attachment_batch=LoopbackAttachmentBatch(task,2),confirm_loopback_attachments=True))
            original=host._server._emit
            seen,lock=[],Lock()
            def observe(conn,route,reply,body):
                with lock:seen.append((route,reply.status))
                return original(conn,route,reply,body)
            stack.enter_context(patch.object(host._server,"_emit",new=observe))
            def calls():
                with lock:return list(seen)
            def count(route):
                return sum(r==route for r,_ in calls())

            b=KeyboardPhone(stack,self.cert);b.size(320,568)
            b.navigate(host.origin+"/mobile/pair/")
            b.expect("document.querySelector('#invite:not(:disabled)')?.getClientRects().length","pairing")
            invite=host.pairing.new_invitation(confirmed=True)
            b.act("document.querySelector('#invite').value="+json.dumps(invite.secret)+";document.querySelector('#claim-action').click()")
            b.expect("!document.querySelector('#compare-step').hidden","real compare")
            shown=host.pairing.snapshot().comparison;self.assertTrue(host.pairing.approve(shown,shown.code))
            b.activate("#redeem-action")
            b.expect("document.querySelector('#connection-title').textContent==='未获得续聊权限'","no default grant")
            phone,=host.pairing.snapshot().phones
            self.assertTrue(host.allow_status_for_thread(phone,confirmed=True))
            self.assertEqual(host.owner_controls.allow(phone,self.shared,confirmed=True).state,"allowed")
            owner=host.attachment_controls
            self.assertTrue(owner.grant(phone,confirmed=True))
            b.activate("#connection-action")
            b.expect("document.querySelector('#attachment-choose')?.getClientRects().length","exact attachment grant")
            b.act("window.el=id=>document.getElementById(id)")
            wk=CDLL("libwebkit2gtk-4.1.so.0")
            settings=bind(wk,"webkit_web_view_get_settings",c_void_p,c_void_p)(b.view)
            bind(wk,"webkit_settings_set_zoom_text_only",None,c_void_p,c_int)(settings,1)
            bind(wk,"webkit_web_view_set_zoom_level",None,c_void_p,c_double)(b.view,1.45);b.spin(.2)
            b.reachable("#attachment-choose")
            b.pick(paths)
            b.expect("el('attachment-files').children.length===2&&document.activeElement===el('attachment-upload')&&"+
                     "el('attachment-files').children[0].textContent==="+json.dumps(paths[0].name)+"&&"+
                     "el('attachment-files').children[1].textContent==="+json.dumps(paths[1].name),
                     "actual native picker keeps exact two long filenames in order")
            b.expect("innerWidth===320&&document.documentElement.scrollWidth<=innerWidth","large text no horizontal overflow")
            self.assertEqual(self.counts(task),(0,0,1,0));self.assertEqual(count(UPLOAD),0)
            # One real same-scope status refresh, triggered by a controlled
            # foreground signal, must not destroy the reader's selected text
            # or identical filename DOM nodes.
            b.spin(.2)
            b.act("""window.firstName=el('attachment-files').children[0];window.secondName=el('attachment-files').children[1];
              const range=document.createRange(),text=firstName.firstChild;
              range.setStart(text,text.length-9);range.setEnd(text,text.length);
              const selected=getSelection();selected.removeAllRanges();selected.addRange(range);
              window.selectedName=selected.toString();""")
            b.expect("selectedName.length>0&&getSelection().toString()===selectedName","filename suffix actively selected")
            before_boot=count(BOOT)
            b.act("dispatchEvent(new Event('focus'))")
            end=monotonic()+5
            while count(BOOT)==before_boot and monotonic()<end:b.spin(.025)
            self.assertEqual(count(BOOT),before_boot+1)
            b.spin(.25)
            try:
                b.expect("el('attachment-files').children[0]===firstName&&el('attachment-files').children[1]===secondName&&"+
                         "getSelection().toString()===selectedName","same-scope refresh preserves filename reading selection")
            except AssertionError:
                b.expect("!firstName.isConnected&&!secondName.isConnected&&getSelection().toString()!==selectedName",
                         "same-scope refresh lost selected filename")
                self.fail("ordinary metadata refresh replaced unchanged selected filename nodes")
            b.expect("el('attachment-files').scrollHeight>el('attachment-files').clientHeight",
                     "long enlarged filenames stay in a bounded vertical review list")
            # Actual Shift+Tab reaches cancel then the named list.
            b.act("getSelection().removeAllRanges();el('attachment-upload').focus()")
            x11,xt=CDLL("libX11.so.6"),CDLL("libXtst.so.6")
            d=bind(x11,"XOpenDisplay",c_void_p,c_char_p)(None);self.assertTrue(d)
            stack.callback(bind(x11,"XCloseDisplay",c_int,c_void_p),d)
            keycode=bind(x11,"XKeysymToKeycode",c_int,c_void_p,c_ulong)
            press=bind(xt,"XTestFakeKeyEvent",c_int,c_void_p,c_int,c_int,c_ulong)
            sync=bind(x11,"XSync",c_int,c_void_p,c_int)
            def keys(*values):
                for symbol,down in values:self.assertTrue(press(d,keycode(d,symbol),down,0))
                sync(d,0);b.spin(.12)
            twice=lambda:keys((0xffe1,1),(0xff09,1),(0xff09,0),(0xffe1,0))
            twice();b.expect("document.activeElement===el('attachment-cancel')","cancel before upload remains reachable")
            twice();b.expect("document.activeElement===el('attachment-files')","keyboard reaches named exact filename review")
            b.expect("el('attachment-files').getAttribute('aria-label')==='本页所选文件'","review list has useful accessible name")
            b.act("el('attachment-files').scrollTop=0")
            keys((0xff56,1),(0xff56,0))
            b.expect("document.activeElement===el('attachment-files')&&el('attachment-files').scrollTop>0",
                     "real PageDown scrolls the selected filename list")
            b.tab();b.expect("document.activeElement===el('attachment-cancel')","Tab returns to cancel")
            before=count(UPLOAD);b.enter()
            b.expect("el('attachment-files').hidden&&!el('attachment-files').children.length&&!firstName.isConnected&&!secondName.isConnected",
                     "explicit cancel scrubs old review list")
            self.assertEqual(count(UPLOAD),before);self.assertEqual(self.counts(task),(0,0,1,0))
            b.pick(paths)
            b.expect("el('attachment-files').children.length===2&&document.activeElement===el('attachment-upload')&&"+
                     "el('attachment-files').children[0]!==firstName","fresh chooser displays new review")
            b.enter()
            b.expect("el('attachment-status').textContent.includes('收齐不代表处理完成')&&"+
                     "document.activeElement===el('attachment-status')&&el('attachment-files').hidden&&"+
                     "!el('attachment-files').children.length&&el('attachment-result').hidden",
                     "after actual upload keyboard remains on truthful pending receipt, no false result")
            end=monotonic()+6
            while self.counts(task)!=(2,1,1,1) and monotonic()<end:b.spin(.05)
            self.assertEqual(self.counts(task),(2,1,1,1));self.assertEqual(count(UPLOAD),2)
            self.assertTrue(owner.grant_result(phone,confirmed=True))
            b.act("dispatchEvent(new Event('focus'))")
            b.expect("el('attachment-open-result').getClientRects().length&&document.activeElement===el('attachment-status')",
                     "explicit result approval adds action without moving receipt focus")
            b.tab();b.expect("document.activeElement===el('attachment-open-result')","Tab reaches result")
            b.reachable("#attachment-open-result")
            b.enter()
            b.expect("el('attachment-result-fields').textContent.includes('本地合成-A0')&&"+
                     "document.activeElement===el('attachment-result-title')&&innerWidth===320&&"+
                     "document.documentElement.scrollWidth<=innerWidth","explicit result readable in enlarged narrow view")
            self.assertEqual(count(READ),1);self.assertEqual(count(UPLOAD),2);self.assertEqual(count(SEND_ROUTE),0)
            self.assertEqual(model(),());self.assertEqual(self.app.history(self.shared),[])

    def test_retry_focus_and_late_result_do_not_steal_keyboard(self):
        task=self.work.new({'instruction':'查原文字段：编号','expected':1})['batch_id']
        self.work.link_chat_task(self.shared,{'task_id':task})
        with ExitStack() as stack:
            folder=Path(stack.enter_context(TemporaryDirectory()))
            path=folder/'合成.txt';path.write_text('编号：本地-003\n',encoding='utf-8')
            port,model=stack.enter_context(_synthetic_provider(lambda _:200))
            host=stack.enter_context(open_first_party_mobile_host(
                enabled=True,assistant=self.app,workbench=self.work,thread_id=self.shared,
                local_model=LoopbackMobileTextProvider('synthetic',port,enabled=True,timeout_seconds=12),
                cert_file=self.cert,key_file=self.key,verify_private_directory=lambda _:True,
                loopback_attachment_batch=LoopbackAttachmentBatch(task,1),confirm_loopback_attachments=True))
            real_emit=host._server._emit
            seen,lock=[],Lock()
            fault={'drop':False,'hold':False}
            held,release=Event(),Event()
            stack.callback(release.set)
            def emit(conn,target,reply,body):
                with lock:
                    seen.append(target)
                    drop=target==READ and reply.status==200 and fault['drop']
                    hold=target==READ and reply.status==200 and fault['hold']
                if hold:
                    held.set()
                    if not release.wait(8):
                        return
                if drop:
                    conn.sendall(b'HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: 8\r\n\r\n{')
                    return
                return real_emit(conn,target,reply,body)
            stack.enter_context(patch.object(host._server,'_emit',new=emit))
            def counts():
                with lock:
                    return seen.count(READ),seen.count(UPLOAD),seen.count(SEND_ROUTE)
            b=KeyboardPhone(stack,self.cert)
            b.size(320,568)
            b.navigate(host.origin+'/mobile/pair/')
            b.expect("document.querySelector('#invite:not(:disabled)')?.getClientRects().length",'pair ready')
            for w,h in ((320,568),(375,667),(390,844)):
                b.size(w,h);b.reachable('#invite');b.reachable('#claim-action')
            invite=host.pairing.new_invitation(confirmed=True)
            b.act("const e=document.querySelector('#invite');e.value="+json.dumps(invite.secret)+";e.dispatchEvent(new Event('input',{bubbles:true}))")
            b.activate('#claim-action')
            b.expect("document.querySelector('#compare-step:not([hidden])')?.getClientRects().length",'pair compare')
            comparison=host.pairing.snapshot().comparison
            b.expect("document.querySelector('#comparison-code').textContent==="+json.dumps(comparison.code),'exact compare')
            for w,h in ((320,568),(375,667),(390,844)):
                b.size(w,h);b.reachable('#redeem-action');b.reachable('#reset-action')
            self.assertTrue(host.pairing.approve(comparison,comparison.code))
            b.activate('#redeem-action')
            b.expect("document.querySelector('#connection-title')?.textContent==='未获得续聊权限'",'paired no default grant')
            phone,=host.pairing.snapshot().phones
            owner=host.attachment_controls
            self.assertTrue(host.allow_status_for_thread(phone,confirmed=True))
            self.assertTrue(owner.grant(phone,confirmed=True))
            b.activate('#connection-action')
            b.expect("document.querySelector('#attachment-choose')?.getClientRects().length",'attachment grant')
            for w,h in ((320,568),(375,667),(390,844)):
                b.size(w,h);b.reachable('#connection-action');b.reachable('#attachment-choose')
            b.pick([path])
            for w,h in ((320,568),(375,667),(390,844)):
                b.size(w,h);b.reachable('#attachment-cancel');b.reachable('#attachment-upload')
            b.activate('#attachment-upload')
            b.expect("document.querySelector('#attachment-status').textContent.includes('电脑已收齐')",'one real upload')
            until=monotonic()+6
            while self.counts(task)!=(1,1,1,1) and monotonic()<until:b.spin(.05)
            self.assertEqual(self.counts(task),(1,1,1,1))
            self.assertTrue(owner.grant_result(phone,confirmed=True))
            b.activate('#connection-action')
            visible='document.querySelector('+json.dumps(OPEN)+')'
            fields='document.querySelector('+json.dumps(FIELDS)+')'
            b.expect(visible+".getClientRects().length && "+visible+".textContent==='查看结果'",'result ready')
            for w,h in ((320,568),(375,667),(390,844)):
                b.size(w,h);b.reachable(OPEN)
            b.size(320,568)
            # Actual HTTP response lost after server computed the exact result.
            with lock: fault.update(drop=True,hold=True)
            b.activate(OPEN)
            self.assertTrue(held.wait(2))
            # Hold an actual response long enough for a native disabled focus
            # change to be observable, rather than relying on fast-I/O timing.
            b.spin(.25)
            b.expect(visible+".getAttribute('aria-disabled')==='true' && !"+visible+".disabled"
                     +" && document.activeElement==="+visible, 'pending read retains keyboard focus')
            b.enter()
            self.assertEqual(counts(),(1,1,0))
            release.set()
            b.expect(visible+".textContent==='重新查看结果' && !"+fields+".children.length",'read-only retry')
            self.assertEqual(counts(),(1,1,0))
            self.assertEqual(b.focus_name(),'focus:BUTTON:attachment-open-result',
                             'keyboard retry lost its original focus')
            for w,h in ((320,568),(375,667),(390,844)):
                b.size(w,h);b.reachable(OPEN)
            with lock: fault.update(drop=False,hold=False)
            b.enter()  # exact same already focused button: no JS re-focus
            b.expect(fields+".textContent.includes('本地-003') && document.activeElement.id==='attachment-result-title'",'keyboard retry read result')
            self.assertEqual(counts(),(2,1,0))
            # Fresh page displays no old result until an explicit read.
            b.navigate(host.origin+'/mobile/chat/')
            b.expect(visible+".getClientRects().length && !"+fields+".children.length",'fresh result entry')
            held.clear();release.clear()
            with lock: fault['hold']=True
            b.activate(OPEN)
            self.assertTrue(held.wait(2))
            b.expect(visible+".getAttribute('aria-disabled')==='true' && !"+visible+".disabled"
                     +" && document.activeElement==="+visible, 'pending action retains focus')
            b.enter()  # a second keypress while pending must not repeat the read
            self.assertEqual(counts(),(3,1,0))
            # Move deliberately to an unrelated help control by physical Tab.
            # The exact read should not steal that user's later keyboard focus.
            for _ in range(10):
                b.tab()
                if b.focus_name().startswith('focus:SUMMARY:'):break
            b.expect("document.activeElement.tagName==='SUMMARY'",'user selected help during delayed read')
            release.set()
            b.expect(fields+".textContent.includes('本地-003')",'late result displayed')
            self.assertTrue(b.focus_name().startswith('focus:SUMMARY:'),'late result stole unrelated keyboard focus')
            self.assertEqual(counts(),(3,1,0))
            # Owner revoke removes disclosure and requires a new explicit
            # grant; a fresh read-only reachability check never resends files.
            self.assertTrue(owner.revoke_result(phone,confirmed=True))
            b.activate('#connection-action')
            b.expect("document.querySelector('#attachment-result').hidden && !"+fields+".children.length",'result grant revoked')
            self.assertEqual(counts(),(3,1,0))
            b.reachable('#connection-action')



class UploadKeyboardUX(unittest.TestCase):
    """Late receipts may update the upload card, not interrupt a new draft."""
    setUp = fixture.PhoneUX.setUp
    counts = fixture.PhoneUX.counts

    def exercise(self, *, drop=False, move=False):
        task = self.work.new({'instruction': '查原文字段：编号', 'expected': 1})['batch_id']
        self.work.link_chat_task(self.shared, {'task_id': task})
        with ExitStack() as stack:
            folder = Path(stack.enter_context(TemporaryDirectory()))
            original = folder/'合成.txt'
            original.write_text('编号：本地-067\n', encoding='utf-8')
            port, model = stack.enter_context(_synthetic_provider(lambda _: 200))
            host = stack.enter_context(open_first_party_mobile_host(
                enabled=True, assistant=self.app, workbench=self.work, thread_id=self.shared,
                local_model=LoopbackMobileTextProvider('synthetic', port, enabled=True, timeout_seconds=12),
                cert_file=self.cert, key_file=self.key, verify_private_directory=lambda _: True,
                loopback_attachment_batch=LoopbackAttachmentBatch(task, 1), confirm_loopback_attachments=True))
            original_emit = host._server._emit
            held, release = Event(), Event()
            seen, lock = [], Lock()

            def emit(conn, target, reply, body):
                with lock:
                    seen.append(target)
                if target == UPLOAD and reply.status == 200:
                    held.set()
                    if not release.wait(8):
                        return
                    if drop:
                        conn.sendall(b'HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: 8\r\n\r\n{')
                        return
                return original_emit(conn, target, reply, body)
            stack.enter_context(patch.object(host._server, '_emit', new=emit))
            stack.callback(release.set)
            b = KeyboardPhone(stack, self.cert)
            b.size(375, 667)
            b.navigate(host.origin+'/mobile/pair/')
            b.expect("document.querySelector('#invite:not(:disabled)')?.getClientRects().length", 'pair form')
            invitation = host.pairing.new_invitation(confirmed=True)
            b.act("const e=document.querySelector('#invite');e.value="+json.dumps(invitation.secret)+
                  ";e.dispatchEvent(new Event('input',{bubbles:true}));document.querySelector('#claim-action').click()")
            b.expect("document.querySelector('#compare-step:not([hidden])')?.getClientRects().length", 'compare')
            cmp = host.pairing.snapshot().comparison
            self.assertTrue(host.pairing.approve(cmp, cmp.code))
            b.activate('#redeem-action')
            b.expect("document.querySelector('#connection-title')?.textContent==='未获得续聊权限'", 'no implicit chat')
            phone, = host.pairing.snapshot().phones
            self.assertTrue(host.allow_status_for_thread(phone, confirmed=True))
            self.assertEqual(host.owner_controls.allow(phone, self.shared, confirmed=True).state, 'allowed')
            self.assertTrue(host.attachment_controls.grant(phone, confirmed=True))
            b.activate('#connection-action')
            b.expect("document.querySelector('#attachment-choose').getClientRects().length && "
                     "document.querySelector('[data-el=draft]:not(:disabled)')", 'paired chat and upload')
            b.pick([original])
            b.expect("document.querySelector('#attachment-upload:not([hidden])')?.getClientRects().length && "
                     "document.querySelector('#attachment-files').textContent==='合成.txt'", 'selection visible before send')
            b.activate('#attachment-upload')
            end = monotonic() + 2
            while not held.is_set() and monotonic() < end:
                b.spin(.02)
            self.assertTrue(held.is_set(), 'post-commit reply was not held')
            draft = "document.querySelector('[data-el=draft]')"
            if move:
                b.act("const e="+draft+";e.focus();e.value='尚未发送的第二件事';"
                      "e.dispatchEvent(new Event('input',{bubbles:true}));e.setSelectionRange(2,5)")
                b.expect("document.activeElement==="+draft, 'focus moved to new unsent draft')
            release.set()
            target = "document.getElementById('attachment-"+('retry' if drop else 'status')+"')"
            receipt = "document.getElementById('attachment-status').textContent"
            b.expect(receipt+(".includes('没有自动重试')" if drop else ".includes('电脑已收齐')"), 'terminal upload notice')
            b.expect("document.activeElement==="+(draft if move else target), 'late upload receipt stole or lost focus')
            if move:
                b.expect(f"{draft}.value==='尚未发送的第二件事' && {draft}.selectionStart===2 && {draft}.selectionEnd===5",
                         'draft or selection changed')
            self.assertEqual(self.app.history(self.shared), [])
            self.assertEqual(model(), ())
            with lock:
                self.assertEqual((seen.count(UPLOAD), seen.count(READ), seen.count(SEND_ROUTE)), (1, 0, 0))
            self.assertEqual(self.counts(task), (1, 1, 1, 1))

    def test_delayed_upload_keeps_composer(self):
        self.exercise(move=True)

    def test_lost_receipt_keeps_composer(self):
        self.exercise(move=True, drop=True)

    def test_unmoved_keyboard_upload_reaches_status(self):
        self.exercise()

    def test_unmoved_keyboard_upload_reaches_retry(self):
        self.exercise(drop=True)


class PickerGrantUX(unittest.TestCase):
    """A real delayed OS file chooser belongs to the grant that opened it."""
    setUp = fixture.PhoneUX.setUp
    counts = fixture.PhoneUX.counts

    def exercise(self, replace):
        task=self.work.new({'instruction':'查原文字段：编号','expected':1})['batch_id']
        self.work.link_chat_task(self.shared,{'task_id':task})
        with ExitStack() as stack:
            directory=Path(stack.enter_context(TemporaryDirectory()))
            first=directory/'原选择.txt'
            next_file=directory/'新选择.txt'
            first.write_text('编号：原批次\n',encoding='utf-8')
            next_file.write_text('编号：新批次\n',encoding='utf-8')
            port,model=stack.enter_context(_synthetic_provider(lambda _:200))
            host=stack.enter_context(open_first_party_mobile_host(
                enabled=True,assistant=self.app,workbench=self.work,thread_id=self.shared,
                local_model=LoopbackMobileTextProvider('synthetic',port,enabled=True,timeout_seconds=12),
                cert_file=self.cert,key_file=self.key,verify_private_directory=lambda _:True,
                loopback_attachment_batch=LoopbackAttachmentBatch(task,1),confirm_loopback_attachments=True))
            original_emit=host._server._emit
            boot_scopes=[]
            seen=[]
            lock=Lock()
            from mobile_first_party_attachment_protocol import ATTACHMENT_BOOTSTRAP_ROUTE as BOOT
            def emit(conn,target,reply,body):
                with lock:
                    seen.append(target)
                    if target==BOOT and reply.status==200:
                        boot_scopes.append(json.loads(reply.body)['view_scope'])
                return original_emit(conn,target,reply,body)
            stack.enter_context(patch.object(host._server,'_emit',emit))
            b=KeyboardPhone(stack,self.cert)
            b.size(375,667)
            b.navigate(host.origin+'/mobile/pair/')
            b.expect("document.querySelector('#invite:not(:disabled)')?.getClientRects().length",'pair ready')
            invitation=host.pairing.new_invitation(confirmed=True)
            b.act("const e=document.querySelector('#invite');e.value="+json.dumps(invitation.secret)+
                  ";e.dispatchEvent(new Event('input',{bubbles:true}));document.querySelector('#claim-action').click()")
            b.expect("document.querySelector('#compare-step:not([hidden])')?.getClientRects().length",'compare')
            comparison=host.pairing.snapshot().comparison
            self.assertTrue(host.pairing.approve(comparison,comparison.code))
            b.activate('#redeem-action')
            b.expect("document.querySelector('#connection-title')?.textContent==='未获得续聊权限'","no default grant")
            phone,=host.pairing.snapshot().phones
            self.assertTrue(host.allow_status_for_thread(phone,confirmed=True))
            owner=host.attachment_controls
            self.assertTrue(owner.grant(phone,confirmed=True))
            b.activate('#connection-action')
            b.expect("document.querySelector('#attachment-choose').getClientRects().length",'first upload grant visible')

            b.defer_picker=True
            b.activate('#attachment-choose')
            deadline=monotonic()+2
            while b.held_chooser is None and monotonic()<deadline:
                b.spin(.03)
            self.assertTrue(b.held_chooser,'native chooser opened')
            # Observe the actual grant refresh, not merely owner-side state.
            b.act("window.refreshPaints=0;window.returnedFiles=0;"
                  "new MutationObserver(()=>refreshPaints++).observe(document.querySelector('#attachment-count'),"
                  "{childList:true});document.addEventListener('change',ev=>{"
                  "if(ev.target.id==='attachment-picker')returnedFiles++},true)")
            b.expect("window.refreshPaints===0&&window.returnedFiles===0",'before refresh')
            with lock:
                before=len(boot_scopes)
                prior=boot_scopes[-1]
            if replace:
                self.assertTrue(owner.revoke(phone,confirmed=True))
                self.assertTrue(owner.grant(phone,confirmed=True))
            b.act("window.dispatchEvent(new Event('focus'))")
            deadline=monotonic()+3
            while monotonic()<deadline:
                b.spin(.04)
                with lock:
                    if len(boot_scopes)>before:
                        break
            with lock:
                self.assertGreater(len(boot_scopes),before)
                self.assertEqual(boot_scopes[-1]!=prior,replace)
            # Real page has painted the refresh while the native chooser remains open.
            b.expect("window.refreshPaints>0",'refreshed grant actually painted')
            self.assertTrue(b.held_chooser)
            if replace:
                # A second refresh of the new grant normally updates the
                # empty card's status. Delayed selection must still explain
                # the discarded original, not silently ignore it.
                b.act("window.refreshPaints=0;window.dispatchEvent(new Event('focus'))")
                b.expect("window.refreshPaints>0",'new grant repainted before return')
            b.finish_picker([first])
            b.expect("window.returnedFiles===1",'original native selection returned')
            selector="document.querySelector('#attachment-files')"
            upload="document.querySelector('#attachment-upload')"
            self.assertEqual(self.counts(task),(0,0,1,0))
            with lock:
                self.assertEqual(seen.count(UPLOAD),0)
            if replace:
                b.expect(f"!{selector}.children.length && {upload}.hidden && "+
                         "document.querySelector('#attachment-choose').getClientRects().length && "+
                         "document.querySelector('#attachment-status').textContent.includes('上次打开的选择未加入')",
                         'old chooser selected into revised grant or lacked explanation' )
                b.defer_picker=False
                b.pick([next_file])
                wanted=next_file
            else:
                wanted=first
            b.expect(f"{selector}.textContent==="+json.dumps(wanted.name)+f" && !{upload}.hidden",
                     'current authorized original still selectable')
            b.activate('#attachment-upload')
            b.expect("document.querySelector('#attachment-status').textContent.includes('电脑已收齐')",
                     'explicit current original accepted')
            deadline=monotonic()+6
            while self.counts(task)!=(1,1,1,1) and monotonic()<deadline:
                b.spin(.03)
            self.assertEqual(self.counts(task),(1,1,1,1))
            with self.work.lock:
                result=self.work.db.execute("SELECT filename,content FROM files WHERE batch_id=?",(task,)).fetchall()
            self.assertEqual([tuple(r) for r in result],[(wanted.name,wanted.read_bytes())])
            with lock:
                self.assertEqual((seen.count(UPLOAD),seen.count(READ),seen.count(SEND_ROUTE)),(1,0,0))
            self.assertEqual(self.app.history(self.shared),[])
            self.assertEqual(model(),())

    def test_changed_grant_discards_late_native_choice(self):
        self.exercise(True)

    def test_same_grant_keeps_native_choice(self):
        self.exercise(False)


if __name__=='__main__':
    unittest.main()
