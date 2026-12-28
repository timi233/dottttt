"""Actual source-only native Tk owner + WebKit registered TLS single-turn pilot.

One private X11 display, TLS host and SQLite service. Only generated fixture
certificates and a fixed local HTTP stub; no inference, phone, LAN or install.
"""
from contextlib import ExitStack, closing
from ctypes import CDLL, byref, c_char_p, c_int, c_ulong, c_void_p
import json
import os
import sqlite3
import subprocess
import sys
from threading import Lock, Thread, current_thread, main_thread
from time import monotonic, time
import unittest
from unittest.mock import patch
from uuid import uuid4

from evidence.mobile.test_enrolled_readiness_presenter_webkit import EnrolledPhone, map_host
from evidence.mobile.run_webkit_relay_draft import bind
from mobile_enrolled_pairing import ENROLLED_BOOTSTRAP_ROUTE, CONFIRM_ROUTE
from mobile_enrolled_text import SEND_ROUTE, REPLY_ROUTE, EnrolledTextPermission, open_enrolled_text_channel
from mobile_loopback_text_provider import LoopbackMobileTextProvider, _SYSTEM
from mobile_native_enrolled_desktop import attach_enrolled_desktop_trial, open_enrolled_desktop_pilot
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE
import test_mobile_native_enrolled_desktop as native
import test_mobile_enrolled_text as text_fixture

PROMPT="仅本轮源码试点的手机消息：济南 🌿"


class Input:
    """Real XTest pointer/key input within this fixture's private display."""
    def __init__(self,stack,b):
        self.b=b
        x,xt,gtk=CDLL("libX11.so.6"),CDLL("libXtst.so.6"),CDLL("libgtk-3.so.0")
        self.d=bind(x,"XOpenDisplay",c_void_p,c_char_p)(None)
        assert self.d
        stack.callback(bind(x,"XCloseDisplay",c_int,c_void_p),self.d)
        self.move=bind(xt,"XTestFakeMotionEvent",c_int,c_void_p,c_int,c_int,c_int,c_ulong)
        self.button=bind(xt,"XTestFakeButtonEvent",c_int,c_void_p,c_int,c_int,c_ulong)
        self.key=bind(xt,"XTestFakeKeyEvent",c_int,c_void_p,c_int,c_int,c_ulong)
        self.keysym=bind(x,"XKeysymToKeycode",c_int,c_void_p,c_ulong)
        self.sync=bind(x,"XSync",c_int,c_void_p,c_int)
        self.present=bind(gtk,"gtk_window_present",None,c_void_p)
        self.position=bind(gtk,"gtk_window_get_position",None,c_void_p,c_void_p,c_void_p)
        self.translate=bind(gtk,"gtk_widget_translate_coordinates",c_int,c_void_p,c_void_p,c_int,c_int,c_void_p,c_void_p)
        bind(gtk,"gtk_window_move",None,c_void_p,c_int,c_int)(b.window,950,80)
        b.spin(.15)

    def click(self,x,y):
        assert self.move(self.d,-1,int(x),int(y),0)
        assert self.button(self.d,1,1,0) and self.button(self.d,1,0,0)
        self.sync(self.d,0)

    def native(self,root,widget,*,pump=True,offset=None):
        name=str(widget)
        tk=root.tk
        assert int(tk.call("winfo","viewable",name))
        tk.call("raise",tk.call("winfo","toplevel",name))
        x,y=(int(tk.call("winfo",f"root{k}",name)) for k in ("x","y"))
        w,h=(int(tk.call("winfo",k,name)) for k in ("width","height"))
        dx,dy=offset or (w//2,h//2)
        self.click(x+dx,y+dy)
        if pump:root.update()

    def digits(self,text):
        for char in text:
            code=self.keysym(self.d,ord(char))
            assert code and self.key(self.d,code,1,0) and self.key(self.d,code,0,0)
        self.sync(self.d,0)

    def read(self,expr,label):
        token="visible:"+uuid4().hex+":"
        b=self.b
        b.act("document.title="+json.dumps(token)+"+JSON.stringify("+expr+")")
        until=monotonic()+2
        while monotonic()<until:
            b.spin(.025)
            value=b._title(b.view)
            if value and value.decode().startswith(token):
                return json.loads(value.decode()[len(token):])
        raise AssertionError(label)

    def phone(self,selector):
        b=self.b
        self.present(b.window)
        b.spin(.08)
        target="document.querySelector("+json.dumps(selector)+")"
        b.act(target+".scrollIntoView({block:'center',inline:'nearest'})")
        b.spin(.08)
        b.expect(f"""(()=>{{const e={target},r=e.getBoundingClientRect();
            return !e.disabled&&!e.hidden&&r.width>0&&r.height>0&&r.left>=0&&r.right<=innerWidth
                &&r.top>=0&&r.bottom<=innerHeight&&e.contains(document.elementFromPoint(
                (r.left+r.right)/2,(r.top+r.bottom)/2));}})()""","actual phone button in viewport")
        dx,dy=self.read(f"(()=>{{const r={target}.getBoundingClientRect();return [(r.left+r.right)/2,(r.top+r.bottom)/2]}})()",
                         "phone click coordinate unavailable")
        x,y,tx,ty=c_int(),c_int(),c_int(),c_int()
        self.position(b.window,byref(x),byref(y))
        assert self.translate(b.view,b.window,0,0,byref(tx),byref(ty))
        self.click(x.value+tx.value+dx,y.value+ty.value+dy)
        b.spin(.12)


def exercise(mode):
    # Do not inherit and rerun unrelated native tests. Borrow the genuine
    # source desktop service setup, roots and cleanup from its fixture.
    existing = mode in ("existing", "next")
    class Harness(native.EnrolledDesktopPilotNative):
        tasks=text_fixture.EnrolledTextKernel.tasks
        def setUp(self):
            if existing:
                # Real ordinary host, including its independent text control.
                # Change only the fixture's initial construction argument.
                actual = native._OwnedService
                with patch.object(native, "_OwnedService",
                                  new=lambda *a, **k: actual(*a, ordinary_text=True, **k)):
                    super().setUp()
            else:
                super().setUp()
        def start(self):
            self.listener_handle=self.open_listener(presenter_confirmed=True,readiness_confirmed=True,
                                                    text_presenter_confirmed=True)
            self.assertIsNotNone(self.listener_handle)
            self.addCleanup(self.listener_handle.close)
        def runTest(self):
            pass

    case=Harness()
    root=app=product=None
    try:
        Harness.setUpClass()
        case.setUp();map_host(case.host)
        # Same visible names, different durable conversation identities.
        with closing(sqlite3.connect(case.app_path)) as db,db:
            db.execute("UPDATE assistant_threads SET title=? WHERE id=?",
                       (case.selected["title"],case.other["id"]))
        case.assistant.append(case.other["id"],"user","另一同名会话的合成原文")
        case.assistant.save_memory("不得进入本轮的合成长期记忆")
        stub=text_fixture._Synthetic();case.addCleanup(stub.close)
        provider=LoopbackMobileTextProvider("fixture-only",stub.server_port,enabled=True,timeout_seconds=4)
        channel=open_enrolled_text_channel(enabled=True,confirmed=True,owner=case.owner,local_model=provider)
        case.assertIsNotNone(channel);case.addCleanup(channel.close)
        root=case.make_root()
        if existing:
            from unix_launcher import _window
            from attachment_model_workbench import NativeProductControls
            from mobile_desktop_phone_setup import DesktopPhoneContext
            app=_window(root,case.service.server.server_port,_owned_service=case.service,_text_service=case.service)
            product=NativeProductControls(app,case.service,case.app_path)
            app._product_attachment_controls=product
            case.service._mount_archive(app)
            initial=case.app_path.lstat()
            app._phone_readiness=lambda tid:DesktopPhoneContext(case.assistant,case.app_path,tid,None,
                "http://127.0.0.1:11434/v1/chat/completions",unix_file_identity=(initial.st_dev,initial.st_ino))
            app.mobile_button.configure(text="手机续聊设置检查")
        else:
            app=open_enrolled_desktop_pilot(enabled=True,root=root,service=case.service,owner=case.owner,
                pairing_listener=case.listener_handle,send_channel=channel)
        root.geometry("900x800+0+0");root.update()
        controls=app._outbound_ui
        case.pump(root,lambda:len(app.thread_rows)==2 and not app.active)
        routes,lock=[],Lock()
        real=case.pairer._reply
        def observe(**request):
            with lock:routes.append((request["raw_target"],json.loads(request["body"])))
            return real(**request)
        def calls():
            with lock:return list(routes)
        with ExitStack() as stack:
            stack.enter_context(patch.object(case.pairer,"_reply",new=observe))
            b=EnrolledPhone(stack,case.assets/"primary.pem",case.host,
                            case.assets/"desktop.pem",case.assets/"desktop.key")
            b.size(320,568)
            driver=Input(stack,b)
            if existing:
                # Start with an actual already-open ordinary chat and native
                # local-only model/attachment controls, not a second window.
                idx=next(i for i,row in enumerate(app.thread_rows) if row["id"]==case.selected["id"])
                app.threads.see(idx);root.update()
                x,y,w,h=app.threads.bbox(idx)
                driver.native(root,app.threads,offset=(x+w//2,y+h//2))
                case.pump(root,lambda:app.chat_id==case.selected["id"] and not app.active)
                driver.native(root,app.compose);app.compose.focus_force();root.update()
                driver.digits("123456");root.update()
                case.assertEqual(app.compose.get("1.0","end-1c"),"123456")
                app.compose.tag_add("sel","1.1","1.4");app.compose.mark_set("insert","1.4")
                ordinary=(app.api,app.threads,app.compose,app.mobile_button,app.chat_id,
                          app._native_text_entry,app._product_attachment_controls,case.service.server,
                          case.assistant,case.workbench)
                case.assertIsNotNone(ordinary[5])
                mobile_before={k:str(app.mobile_button.cget(k)) for k in ("text","state","command")}
                kwargs=dict(enabled=True,confirmed=True,app=app,service=case.service,owner=case.owner,
                            pairing_listener=case.listener_handle,send_channel=channel)
                def unchanged():
                    case.assertEqual(ordinary,(app.api,app.threads,app.compose,app.mobile_button,app.chat_id,
                        app._native_text_entry,app._product_attachment_controls,case.service.server,
                        case.assistant,case.workbench))
                    case.assertEqual(app.compose.get("1.0","end-1c"),"123456")
                    case.assertEqual(app.threads.curselection(),(idx,))
                # Refusal/mount may not connect or execute SQL on the main
                # thread. Background ordinary service operations are not part
                # of this synchronous entry. No inference or request here.
                statements=[]
                def trace(sql):
                    if current_thread() is main_thread():statements.append(sql)
                case.assistant._db.set_trace_callback(trace);case.workbench.db.set_trace_callback(trace)
                def attempt(**override):
                    with patch.object(sqlite3,"connect",side_effect=AssertionError("attach opened SQLite")),                         patch.object(native._OwnedService,"__init__",side_effect=AssertionError("attach started service")):
                        return attach_enrolled_desktop_trial(**(kwargs|override))
                def refuses(**override):
                    with case.assertRaises(ValueError):attempt(**override)
                    case.assertIsNone(app._outbound_ui)
                    case.assertEqual({k:str(app.mobile_button.cget(k)) for k in mobile_before},mobile_before)
                    unchanged()
                try:
                    case.assertIsNone(attempt(confirmed=False))
                    refuses(pairing_listener=object());refuses(send_channel=object())
                    proof=app._owned_window_identity
                    app._owned_window_identity=None
                    try:refuses()
                    finally:app._owned_window_identity=proof
                    # A live real setup dialog must not be displaced.
                    driver.native(root,app.mobile_button)
                    readiness=app._readiness_dialog
                    case.assertIsNotNone(readiness)
                    case.assertFalse(readiness.preview.closed)
                    refuses()
                    readiness.close();root.update()
                    case.assertTrue(case.pairer._lock.acquire(False))
                    try:refuses()
                    finally:case.pairer._lock.release()
                    app.compose.focus_force()
                    before_mount=(tuple(str(x) for x in app.compose.tag_ranges("sel")),
                                  str(app.compose.index("insert")),app.root.focus_get())
                    controls=attempt()
                    case.assertEqual(before_mount,(tuple(str(x) for x in app.compose.tag_ranges("sel")),
                                  str(app.compose.index("insert")),app.root.focus_get()))
                    case.assertEqual(statements,[])
                finally:
                    case.assistant._db.set_trace_callback(None);case.workbench.db.set_trace_callback(None)
                root.update()
                unchanged()
                case.assertEqual(str(app.compose.index("insert")),"1.4")
                case.assertIs(app._outbound_ui,controls)
                case.assertEqual(app.mobile_button.cget("text"),"手机与设备（试点）")
                case.assertIsNone(case.owner._grant);case.assertIsNone(channel._permission)
                case.assertEqual(stub.requests,[]);case.assertEqual(calls(),[])
                # A real native pairing popup cannot issue an invitation from
                # a view whose originally captured provenance was replaced.
                driver.native(root,app.mobile_button)
                stale_dialog=controls._pairing_view
                case.pump(root,stale_dialog.winfo_viewable)
                proof=app._owned_window_identity;app._owned_window_identity=None
                try:driver.native(root,stale_dialog._make_invite)
                finally:app._owned_window_identity=proof
                case.assertIsNone(case.pairer._invite)
                case.assertFalse(controls._view_current())
                driver.native(root,controls._detach_button)
                case.assertIsNone(app._outbound_ui);unchanged()
                controls=attempt();root.update();unchanged()
            # Desktop "手机与设备" is visible and opens the actual pairing dialog.
            driver.native(root,app.mobile_button)
            dialog=controls._pairing_view;case.assertIsNotNone(dialog)
            case.pump(root,dialog.winfo_viewable)
            driver.native(root,dialog._make_invite)
            case.pump(root,dialog._address.winfo_viewable)
            address,invite=dialog._pairing_page.get(),dialog._invite_box.get()
            case.assertEqual(address,case.listener_handle.pairing_page())
            case.assertEqual(len(invite),43)
            case.assertEqual(calls(),[])
            b.navigate(address)
            b.expect("document.querySelector('#start:not(:disabled)')?.getClientRects().length","actual reviewed phone page")
            case.assertGreater(b.auths,0)
            b.act("document.querySelector('#invitation').value="+json.dumps(invite))
            driver.phone("#start")
            b.expect("!document.querySelector('#compare').hidden","browser received actual comparison")
            code=driver.read("document.querySelector('#code').textContent","visible phone comparison")
            case.assertEqual(len(code),6);case.assertTrue(code.isdigit())
            case.pump(root,dialog._comparison_frame.winfo_viewable)
            case.assertTrue(dialog._desktop_code.get().endswith(code))
            case.assertIsNone(case.owner.phone())
            driver.native(root,dialog._code_entry)
            # The private display deliberately has no window manager; give
            # this explicitly clicked native entry the OS keyboard focus.
            dialog._code_entry.focus_force();root.update()
            case.assertEqual(str(root.focus_get()),str(dialog._code_entry))
            driver.digits(code);root.update()
            case.assertEqual(dialog._code_entry.get(),code)
            driver.native(root,dialog._approve)
            case.assertIsNone(case.owner.phone())
            driver.phone("#redeem")
            b.expect("!document.querySelector('#enrolled-text').hidden","real completed paired UI")
            case.pump(root,dialog._device.winfo_viewable)
            case.assertIsNotNone(case.owner.phone())
            driver.native(root,dialog._leave)
            case.assertEqual([r for r,_ in calls()],[CLAIM_ROUTE,REDEEM_ROUTE,CONFIRM_ROUTE])
            b.expect("document.querySelector('#text-composer').hidden&&document.querySelector('#text-permit').hidden",
                     "pair alone gives no send")

            # Physically choose one exact Listbox row and confirm scope.
            idx=next(i for i,row in enumerate(app.thread_rows) if row["id"]==case.selected["id"])
            app.threads.see(idx);root.update()
            x,y,w,h=app.threads.bbox(idx)
            if not existing:
                driver.native(root,app.threads,offset=(x+w//2,y+h//2))
            case.pump(root,lambda:app.chat_id==case.selected["id"] and not app.active)
            case.assertEqual({r["title"] for r in app.thread_rows},{case.selected["title"]})
            case.wall[0]=int(time())
            driver.native(root,controls._share_button)
            review=controls._review;case.assertIsNotNone(review)
            case.pump(root,review.window.winfo_viewable)
            case.assertEqual(review._thread_title.cget("text"),"当前会话："+case.selected["title"])
            driver.native(root,review._approve)
            scope=controls._grant;case.assertIsNotNone(scope)
            case.assertEqual(scope.thread,case.selected["id"])
            panel=controls._send
            case.pump(root,panel._allow.winfo_viewable)
            driver.phone("#check-scope")
            b.expect("!document.querySelector('#text-permit').hidden&&!document.querySelector('#text-permit').disabled",
                     "scope only offers separate manual permission check")
            driver.phone("#text-permit")
            b.expect("document.querySelector('#text-status').textContent.includes('没能确认')&&"
                     "document.querySelector('#text-composer').hidden","scope cannot send")

            # Real native X11 messagebox, actual pointer to its Yes control.
            widget=".__tk__messagebox"
            observed=[]
            def accept(attempt=0):
                if (not int(root.tk.call("winfo","exists",widget+".yes"))
                        or not int(root.tk.call("winfo","viewable",widget+".yes"))):
                    if attempt<100:root.after(15,accept,attempt+1)
                    return
                labels=[]
                for child in root.tk.splitlist(root.tk.call("winfo","children",widget)):
                    if root.tk.call("winfo","class",child) in ("Label","TLabel"):
                        labels.append(str(root.tk.call(child,"cget","-text")))
                observed.append((str(root.tk.call("wm","title",widget)),"\n".join(labels),str(root.tk.call("focus"))))
                driver.native(root,widget+".yes",pump=False)
            alarm=root.after(4000,lambda:root.tk.call("destroy",widget) if int(
                root.tk.call("winfo","exists",widget)) else None)
            root.after(25,accept)
            try:driver.native(root,panel._allow)
            finally:root.after_cancel(alarm)
            case.assertEqual(len(observed),1,"real native visible independent grant prompt")
            title,copy,focus=observed[0]
            case.assertEqual(title,"允许从手机发一条新消息？")
            case.assertIn(scope.thread,copy);case.assertIn(case.selected["title"],copy)
            case.assertNotIn(case.other["id"],copy)
            case.assertIn("不会调用工具",copy)
            permit=channel._permission;case.assertIs(type(permit),EnrolledTextPermission)
            case.assertIs(permit.scope,scope)
            b.expect("document.querySelector('#text-composer').hidden","PC confirmation alone doesn't dispatch")
            driver.phone("#text-permit")
            b.expect("!document.querySelector('#text-composer').hidden","exact separate permission received")
            b.act("const e=document.querySelector('#text-draft');e.value="+json.dumps(PROMPT)+
                  ";e.dispatchEvent(new Event('input',{bubbles:true}))")
            b.expect("!document.querySelector('#text-send').disabled","ready one text")
            before=calls()
            if mode=="expiry":
                case.wall[0]=permit.expires
                driver.phone("#text-send")
                b.expect("!document.querySelector('#text-read').hidden","failed admission is not replay")
                case.assertEqual([r for r,_ in calls()[len(before):]],[SEND_ROUTE])
                case.pump(root,lambda:channel._permission is None)
                case.assertEqual(stub.requests,[])
                case.assertEqual(case.tasks(),[])
                case.assertEqual(case.assistant.history(case.selected["id"]),[case.original])
                driver.phone("#check-scope")
                b.expect("document.querySelector('#text-composer').hidden&&!document.querySelector('#text-draft').value",
                         "retired desktop expiry cannot revive draft")
                case.assertEqual(len([r for r,_ in calls() if r==SEND_ROUTE]),1)
                return
            if mode == "worker-refused":
                # An independently controlled, exact pre-start failure, not
                # an explanation of any prior intermittent failure. The
                # real listener, native confirmation and durable admission
                # proceed; only starting the provider worker is refused.
                real_start = Thread.start
                refused=[]
                def start(worker):
                    if worker.name == "dot-enrolled-current-text":
                        refused.append(worker.name)
                        raise RuntimeError("synthetic worker startup unavailable")
                    return real_start(worker)
                with patch.object(Thread,"start",start):
                    driver.phone("#text-send")
                    case.pump(root,lambda:bool(refused) and channel._worker is None)
                case.assertEqual(len(refused),1)
                sent=calls()[-1][1];op=sent["operation_id"]
                expected=[(op,scope.thread,"pending",0,PROMPT)]
                case.assertEqual(case.tasks(),expected)
                case.assertEqual(stub.requests,[])
                case.assertEqual([row["text"] for row in case.assistant.history(scope.thread)],
                                 [case.original["text"],PROMPT])
                case.pump(root,lambda:"额度已使用" in panel._status.get())
                for _ in range(2):
                    b.expect("!document.querySelector('#text-read').hidden&&!document.querySelector('#text-read').disabled&&"
                             "document.querySelector('#text-composer').hidden&&document.querySelector('#text-next').hidden&&"
                             "document.querySelector('#text-answer').hidden&&document.querySelector('#text-send').disabled",
                             "only explicit read remains")
                    b.expect("document.querySelector('#text-status').textContent.includes('请求已登记')&&"
                             "document.querySelector('#text-status').textContent.includes('尚未确认这条消息是否送达')&&"
                             "document.querySelector('#text-status').textContent.includes('电脑原对话')&&"
                             "document.querySelector('#text-status').textContent.includes('勿重发')",
                             "registered request, unconfirmed processing/delivery and computer fallback must be visible")
                    driver.phone("#text-read")
                    b.expect("!document.querySelector('#text-read').disabled","named read completes")
                case.assertEqual(calls()[len(before):],[(SEND_ROUTE,sent),
                    (REPLY_ROUTE,{"operation_id":op}),(REPLY_ROUTE,{"operation_id":op})])
                case.assertEqual(case.tasks(),expected)
                case.assertEqual(stub.requests,[])
                case.assertIsNone(channel._worker)
                return
            driver.phone("#text-send")
            b.expect("!document.querySelector('#text-read').hidden&&!document.querySelector('#text-read').disabled",
                     "one actual send leaves explicit read")
            case.assertEqual([r for r,_ in calls()[len(before):]],[SEND_ROUTE])
            sent=calls()[-1][1];case.assertEqual(sent["text"],PROMPT)
            case.assertTrue(stub.begin.wait(2))
            case.pump(root,lambda:"额度已使用" in panel._status.get())
            case.assertEqual(len(stub.requests),1)
            case.assertEqual(stub.requests[0][1]["messages"],
                             [{"role":"system","content":_SYSTEM},{"role":"user","content":PROMPT}])
            case.assertNotIn("tools",stub.requests[0][1])
            # Asynchronous reply completes in the exact shared owner database;
            # this alone never reads it on the phone.
            stub.finish.set();channel._worker.join(3)
            case.assertFalse(channel._worker.is_alive())
            b.expect("document.querySelector('#text-answer').hidden&&document.querySelector('#text-send').disabled",
                     "result needs a distinct explicit read")
            case.assertEqual([r for r,_ in calls()[len(before):]],[SEND_ROUTE])
            driver.phone("#text-read")
            b.expect("document.querySelector('#text-reply').textContent==="+json.dumps(text_fixture._ANSWER),
                     "exact browser reply following actual native approval")
            case.assertEqual(calls()[len(before):],[(SEND_ROUTE,sent),(REPLY_ROUTE,{"operation_id":sent["operation_id"]}),
                                                    (REPLY_ROUTE,{})])
            selected=case.assistant.history(scope.thread)
            case.assertEqual([row["text"] for row in selected],[case.original["text"],PROMPT,text_fixture._ANSWER])
            case.assertEqual([row["text"] for row in case.assistant.history(case.other["id"])],["另一同名会话的合成原文"])
            exact_turn=[(sent["operation_id"],scope.thread,"complete",1,PROMPT)]
            case.assertEqual(case.tasks(),exact_turn)
            if mode == "next":
                run_next = lambda: driver.phone("#text-next")
                b.expect("document.querySelector('#text-next:not(:disabled)')?.getClientRects().length",
                         "verified reply offers an explicit next turn without repairing")
                routes_before = calls()
                run_next()
                b.expect("document.querySelector('#text-answer').hidden&&document.querySelector('#text-composer').hidden"
                         "&&!document.querySelector('#text-draft').value&&!document.querySelector('#text-reply').textContent"
                         "&&document.querySelector('#text-next').hidden&&document.querySelector('#text-permit').hidden",
                         "next is local cleanup only, no retained text/permit")
                case.assertEqual(calls(), routes_before)
                case.assertEqual(case.tasks(), exact_turn)
                unchanged()
                driver.phone("#check-scope")
                driver.phone("#text-permit")
                b.expect("document.querySelector('#text-status').textContent.includes('没能确认')"
                         "&&document.querySelector('#text-composer').hidden","used grant cannot reopen editor")
                driver.native(root,panel._revoke)
                case.assertIsNone(channel._permission)
                driver.phone("#check-scope")
                driver.phone("#text-permit")
                b.expect("document.querySelector('#text-status').textContent.includes('没能确认')"
                         "&&document.querySelector('#text-composer').hidden","recheck cannot grant second turn")
                before_consent = calls()
                root.after(25,accept)
                alarm=root.after(4000,lambda:root.tk.call("destroy",widget) if int(
                    root.tk.call("winfo","exists",widget)) else None)
                try:driver.native(root,panel._allow)
                finally:root.after_cancel(alarm)
                case.assertEqual(len(observed),2)
                case.assertEqual(observed[1][:2],observed[0][:2])
                next_permit = channel._permission
                case.assertIs(type(next_permit),EnrolledTextPermission)
                case.assertIs(next_permit.scope,scope)
                case.assertNotEqual(next_permit.selector,sent["grant"])
                case.assertEqual(calls(),before_consent)
                driver.phone("#text-permit")
                b.expect("!document.querySelector('#text-composer').hidden&&!document.querySelector('#text-draft').value",
                         "new, blank separately approved editor")
                second = "这次只处理第二条合成文字。"
                b.act("{const el=document.querySelector('#text-draft');el.value="+json.dumps(second)+
                      ";el.dispatchEvent(new Event('input',{bubbles:true}));}")
                before_second = calls()
                driver.phone("#text-send")
                case.pump(root,lambda:len(stub.requests)==2)
                channel._worker.join(3)
                case.assertFalse(channel._worker.is_alive())
                b.expect("!document.querySelector('#text-read').hidden&&document.querySelector('#text-next').hidden",
                         "second reply not yet received")
                sent2 = calls()[-1][1]
                case.assertEqual(sent2["text"],second)
                case.assertEqual(sent2["grant"],next_permit.selector)
                case.assertNotEqual(sent2["operation_id"],sent["operation_id"])
                driver.phone("#text-read")
                b.expect("document.querySelector('#text-reply').textContent==="+json.dumps(text_fixture._ANSWER),
                         "only the separately requested second reply is displayed")
                case.assertEqual(calls()[len(before_second):],[(SEND_ROUTE,sent2),
                    (REPLY_ROUTE,{"operation_id":sent2["operation_id"]}),(REPLY_ROUTE,{})])
                case.assertEqual(case.tasks(),exact_turn+[(sent2["operation_id"],scope.thread,"complete",1,second)])
                case.assertEqual([row["text"] for row in case.assistant.history(scope.thread)],
                                 [case.original["text"],PROMPT,text_fixture._ANSWER,second,text_fixture._ANSWER])
                case.assertEqual(stub.requests[1][1]["messages"],
                                 [{"role":"system","content":_SYSTEM},{"role":"user","content":second}])
                unchanged()
                driver.native(root,controls._detach_button)
                unchanged()
                case.assertIsNone(channel._permission)
                return
            # The ordinary UI has no replay action. Independently challenge
            # the still-live paired browser's exact old operation/selector:
            # actual native admission, not disabled DOM, must refuse it.
            b.act("""window.replayDenied=false;
                fetch('/api/mobile/enrolled/chat/send',{method:'POST',mode:'same-origin',credentials:'same-origin',
                  cache:'no-store',redirect:'error',referrerPolicy:'strict-origin',
                  headers:{'Content-Type':'application/json','x-dot-mobile-enrolled-text':'v1'},body:"""+
                  json.dumps(json.dumps(sent,separators=(",",":")))+
                  """}).then(r=>{replayDenied=r.status!==200},()=>{replayDenied=true});""")
            b.expect("replayDenied","native one-use fence rejects exact replay from same paired browser")
            case.assertEqual(calls()[-1],(SEND_ROUTE,sent))
            case.assertEqual(case.tasks(),exact_turn)
            case.assertEqual(len(stub.requests),1)
            if existing:
                # This actual explicit button retires only the view's scope
                # and SEND permit; the existing app backend/draft stay alive.
                driver.native(root,controls._detach_button)
                case.assertIsNone(app._outbound_ui)
                case.assertIsNone(case.owner._grant)
                case.assertIsNotNone(case.owner.phone())
                case.assertTrue(case.service.worker.is_alive());case.assertTrue(root.winfo_viewable())
                unchanged()
                case.assertEqual({k:str(app.mobile_button.cget(k)) for k in mobile_before},mobile_before)
            else:
                driver.native(root,panel._revoke)
            case.assertIsNone(channel._permission)
            # No instant revoke push promised: the next explicitly requested
            # status/read is fail-closed and cannot replay this or a new SEND.
            driver.phone("#check-scope")
            b.expect("!document.querySelector('#text-reply').textContent&&"
                     "document.querySelector('#text-send').disabled","manual recheck retired prior body")
            if existing:
                b.act("""window.detachedDenied=false;
                    fetch('/api/mobile/enrolled/chat/reply',{method:'POST',mode:'same-origin',credentials:'same-origin',
                      cache:'no-store',redirect:'error',referrerPolicy:'strict-origin',
                      headers:{'Content-Type':'application/json','x-dot-mobile-enrolled-text':'v1'},body:"""+
                      json.dumps(json.dumps({"operation_id":sent["operation_id"]},separators=(",",":")))+
                      """}).then(r=>{detachedDenied=r.status!==200},()=>{detachedDenied=true});""")
                b.expect("detachedDenied&&document.querySelector('#text-answer').hidden",
                         "detached view cannot recover old reply")
            else:
                driver.phone("#text-read")
                b.expect("document.querySelector('#text-answer').hidden&&"
                         "document.querySelector('#text-status').textContent.includes('暂时无法查看')",
                         "native revoke cannot recover old reply")
            case.assertEqual(calls()[-1],(REPLY_ROUTE,{"operation_id":sent["operation_id"]}))
            case.assertEqual(len([r for r,_ in calls() if r==SEND_ROUTE]),2)
            case.assertEqual(case.tasks(),exact_turn)
            case.assertEqual(len(stub.requests),1)
            case.assertEqual(case.assistant.history(scope.thread),selected)
            if existing:
                # A genuine pre-existing owner share must not be adopted by
                # another view (setup only, no phone access or SEND here).
                previous=case.owner.review(case.owner.phone(),scope.thread)
                old_grant=case.owner.grant(previous,confirmed=True)
                case.assertIsNotNone(old_grant)
                try:refuses()
                finally:case.owner.revoke(old_grant,confirmed=True)
                driver.native(root,app.mobile_button)
                case.assertIsNotNone(app._readiness_dialog)
                case.assertFalse(app._readiness_dialog.preview.closed)
                app._readiness_dialog.close();root.update()
                unchanged()
    finally:
        if existing:
            if product is not None:product.close()
            if app is not None:case.service.close_text()
        if root is not None:case.clean(root,app)
        root=app=None
        case.assertTrue(case.doCleanups(),"owned fixture cleanup failed")
        Harness.doClassCleanups()
        case.assertFalse(Harness.tearDown_exceptions,"TLS fixture cleanup failed")


class NativeBrowser(unittest.TestCase):
    def scenario(self,mode):
        result=subprocess.run([sys.executable,"-sB","-m","evidence.mobile.test_enrolled_native_browser_webkit","--fixture",mode],
                              capture_output=True,text=True,timeout=60)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr[-3500:])

    def test_worker_start_refused_pending_has_safe_explicit_read_and_desktop_fallback(self):
        self.scenario("worker-refused")

    def test_two_separately_approved_existing_window_turns(self):
        self.scenario("next")

    def test_actual_native_to_browser_one_turn_and_revoke(self):
        self.scenario("positive")

    def test_native_expiry_refuses_browser_send(self):
        self.scenario("expiry")

    def test_existing_ordinary_window_attaches_pairing_send_and_detaches_without_losing_draft(self):
        self.scenario("existing")


if __name__=="__main__":
    if len(sys.argv)==3 and sys.argv[1]=="--fixture":
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        exercise(sys.argv[2])
    else:
        unittest.main()
