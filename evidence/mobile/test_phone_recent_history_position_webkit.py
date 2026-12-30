"""Open recent text at its newest row, without moving an active draft.
Real WebKitGTK/loopback HTTP and SQLite, synthetic fixtures only. Not iOS.
"""
from contextlib import ExitStack, contextmanager
from ctypes import CDLL, c_uint, c_void_p
import json
import unittest
from uuid import uuid4
from unittest.mock import patch

from assistant_api import AssistantAPI, ROOT
from evidence.mobile import test_matching_originals_webkit as fixture
from evidence.mobile.run_webkit_relay_draft import bind
from evidence.mobile.test_attachment_result_keyboard_webkit import KeyboardPhone
from evidence.mobile.test_enrolled_native_browser_webkit import Input
from evidence.mobile.test_recent_history_reader_webkit import BOOT, READ
from mobile_first_party_chat import SEND_ROUTE
from mobile_first_party_host import open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from test_mobile_local_provider_composed import _synthetic_provider


class RecentHistoryPosition(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp

    @contextmanager
    def long_history(self):
        for n in range(3):
            text = f"第{n+1}次合成会话：" + "\n".join(f"{i}，本段约定的位置在门口。" for i in range(15))
            receipt = AssistantAPI(self.app).handle("POST", ROOT+"/threads/"+self.shared+"/turns",
                                                    {"id":str(uuid4()),"text":text})
            self.assertEqual(receipt["turn"]["state"], "complete")
        before = self.app.history(self.shared)
        self.assertEqual(len(before), 6)
        local_text = "继续草稿，还未发送。"
        with ExitStack() as stack:
            port, model = stack.enter_context(_synthetic_provider(lambda _:200))
            host = stack.enter_context(open_first_party_mobile_host(
                enabled=True, assistant=self.app, workbench=self.work, thread_id=self.shared,
                cert_file=self.cert, key_file=self.key, verify_private_directory=lambda _:True,
                enable_history_view=True,
                local_model=LoopbackMobileTextProvider("synthetic",port,enabled=True,timeout_seconds=12)))
            emit, wire = host._server._emit, []
            def observe(conn, route, reply, body):
                wire.append(route)
                return emit(conn,route,reply,body)
            stack.enter_context(patch.object(host._server, "_emit", observe))
            b = KeyboardPhone(stack,self.cert)
            probe = Input(stack,b)
            b.size(320,568); b.navigate(host.origin+'/mobile/pair/')
            b.expect("document.querySelector('#invite:not(:disabled)')", "pair entry")
            invite=host.pairing.new_invitation(confirmed=True)
            b.act("document.querySelector('#invite').value="+json.dumps(invite.secret)+
                  ";document.querySelector('#claim-action').click()")
            b.expect("!document.querySelector('#compare-step').hidden","comparison")
            comp=host.pairing.snapshot().comparison
            self.assertTrue(host.pairing.approve(comp,comp.code))
            b.activate('#redeem-action')
            b.expect("document.querySelector('#connection-title')?.textContent==='未获得续聊权限'", "pair alone")
            phone,=host.pairing.snapshot().phones
            self.assertTrue(host.allow_status_for_thread(phone,confirmed=True))
            self.assertEqual(host.owner_controls.allow(phone,self.shared,confirmed=True).state, "allowed")
            control = host.history_controls
            self.assertTrue(control.grant(phone,confirmed=True,_shown=control.snapshot(phone)))
            b.activate('#connection-action')
            b.expect("document.querySelector('[data-el=draft]:not(:disabled)')","composer")
            wk=CDLL('libwebkit2gtk-4.1.so.0')
            settings=bind(wk,'webkit_web_view_get_settings',c_void_p,c_void_p)(b.view)
            bind(wk,'webkit_settings_set_default_font_size',None,c_void_p,c_uint)(settings,32)
            b.act("window.d=document.querySelector('[data-el=draft]');window.hist=document.querySelector('#history-messages');"
                  "window.action=document.querySelector('#history-action');d.focus();d.value="+json.dumps(local_text)+
                  ";d.dispatchEvent(new Event('input',{bubbles:true}));d.setSelectionRange(2,6);")
            b.expect("getComputedStyle(d).fontSize==='32px'","actual 200% font")
            self.assertEqual(wire.count(READ),0)
            yield b, probe, local_text, wire, before, control, phone
            self.assertEqual(wire.count(SEND_ROUTE),0)
            self.assertEqual(model(),())
            self.assertEqual(self.app.history(self.shared),before)

    def test_open_at_newest_then_keep_older_reading_position(self):
        with self.long_history() as (b, probe, local_text, wire, before, _control, _phone):
            for index,(width,height) in enumerate(((320,568),(390,844))):
                with self.subTest(width=width):
                    b.size(width,height); b.activate('#history-action')
                    b.expect("!hist.hidden&&hist.children.length===6","all six authorized rows actually displayed")
                    try:
                        rows=probe.read("Array.from(hist.querySelectorAll('p'),p=>p.textContent)","chronological rows")
                        self.assertEqual(rows,[entry['text'] for entry in before])
                        scroll=probe.read("[hist.scrollTop,hist.scrollHeight,hist.clientHeight]",'reader offset and extent')
                        top,total,view=scroll
                        self.assertGreater(total,view*4)
                        self.assertLessEqual(total-view-top,2,f"{width}px latest row was {total-view-top}px beyond reader")
                        b.expect("document.activeElement===action","open does not move focus into the transcript")
                        self.assertEqual(wire.count(READ),index+1)
                        # A periodic metadata-only recheck must not pull back to
                        # the newest row after the reader scrolled up deliberately.
                        prev=wire.count(BOOT)
                        b.act("hist.scrollTop=0")
                        b.spin(2.25)
                        self.assertGreater(wire.count(BOOT),prev)
                        b.expect("!hist.hidden&&hist.scrollTop===0&&d.selectionStart===2&&d.selectionEnd===6&&d.value==="+
                                 json.dumps(local_text),"previous reading point and original draft untouched")
                        self.assertEqual(wire.count(READ),index+1)
                    finally:
                        b.activate('#history-action')
                    b.expect("hist.hidden&&!hist.textContent","explicit close clears existing disclosure")

    def test_keyboard_reader_lands_on_reason_but_active_editor_keeps_focus(self):
        with self.long_history() as (b, probe, local_text, wire, _before, control, phone):
            for index,(width,height,editing) in enumerate(((320,568,False),(390,844,False),(390,844,True))):
                with self.subTest(width=width, editing=editing):
                    if index:
                        self.assertTrue(control.grant(phone,confirmed=True,_shown=control.snapshot(phone)))
                    b.size(width,height)
                    b.activate('#history-action')
                    b.expect("!hist.hidden&&hist.children.length===6", "explicitly opened the existing six rows")
                    self.assertEqual(wire.count(READ),index+1)
                    if editing:
                        b.act("d.focus();d.setSelectionRange(2,6)")
                    else:
                        b.tab()
                        b.expect("document.activeElement===hist&&hist.scrollHeight>hist.clientHeight*4",
                                 "keyboard is reading the genuinely long history")
                    before_close=len(wire)
                    self.assertTrue(control.revoke(phone,confirmed=True,_shown=control.snapshot(phone)))
                    b.expect("hist.hidden&&!hist.textContent&&action.getAttribute('aria-expanded')==='false'",
                             "old history closed")
                    active=probe.read("[document.activeElement.tagName,document.activeElement.id,document.activeElement===d]",
                                      "active element after the reader disappeared")
                    if editing:
                        self.assertTrue(active[2],active)
                    else:
                        self.assertEqual(active[:2],["P","history-status"],
                                         f"{width}px: focus after the active reading surface closed was {active}")
                        b.expect("document.activeElement.textContent.includes('未取得有效阅读授权')&&"
                                 "document.activeElement.getBoundingClientRect().bottom>0&&"
                                 "document.activeElement.getBoundingClientRect().top<innerHeight",
                                 "visible explanation, not an implicitly actionable control")
                    self.assertEqual(wire[before_close:],[BOOT], "only the existing metadata check closed the reader")
                    self.assertEqual(wire.count(READ),index+1)
                    b.expect("d.value==="+json.dumps(local_text)+"&&d.selectionStart===2&&d.selectionEnd===6",
                             "draft text and selection untouched")

    def test_local_interruption_does_not_claim_a_desktop_permission_change(self):
        with self.long_history() as (b, probe, local_text, wire, before, _control, _phone):
            b.activate('#history-action')
            b.expect("!hist.hidden&&hist.children.length===6", "explicit first read")
            self.assertEqual(wire.count(READ),1)
            # Hold only delivery of one genuine successful metadata response;
            # allow the existing independent display lease to expire normally.
            b.act("""window.originalFetch=window.fetch;window.fetch=async(...args)=>{
              const r=await originalFetch(...args);
              if(String(args[0]).endsWith('/history/bootstrap')&&r.ok)
                await new Promise(resolve=>window.releaseReview=resolve);
              return r;};d.focus();d.setSelectionRange(2,6,'backward')""")
            b.expect("typeof releaseReview==='function'","one successful live metadata check in flight")
            b.expect("hist.hidden&&!hist.textContent","unconfirmed reader is scrubbed")
            caption=probe.read("document.querySelector('#history-status').textContent","local timeout explanation")
            self.assertIn("未能核对",caption,"a local display timeout is not evidence that the desktop grant changed")
            self.assertNotIn("已变更",caption)
            b.act("window.fetch=originalFetch;releaseReview()")
            b.spin(.3)
            b.expect("hist.hidden&&!hist.textContent&&document.activeElement===d&&"
                     "d.selectionDirection==='backward'&&d.selectionStart===2&&d.selectionEnd===6",
                     "late metadata must not restore the reader or alter the active draft")
            self.assertEqual(wire.count(READ),1)
            b.activate('#history-action')
            b.expect("!hist.hidden&&hist.children.length===6","same grant works only after explicit reopen")
            self.assertEqual(wire.count(READ),2)
            gtk=CDLL('libgtk-3.so.0')
            bind(gtk,'gtk_widget_hide',None,c_void_p)(b.window)
            b.expect("document.hidden&&hist.hidden&&!hist.textContent","actual app switch scrubs the reader")
            bind(gtk,'gtk_widget_show_all',None,c_void_p)(b.window)
            bind(gtk,'gtk_window_present',None,c_void_p)(b.window)
            b.expect("!document.hidden&&document.hasFocus()","return to the same tab")
            caption=probe.read("document.querySelector('#history-status').textContent","return explanation")
            self.assertIn("切到后台",caption)
            self.assertIn("重新",caption)
            b.expect("hist.hidden&&!hist.textContent&&d.value==="+json.dumps(local_text)+
                     "&&d.selectionStart===2&&d.selectionEnd===6&&d.selectionDirection==='backward'",
                     "no redisclosure or damage to the unsent draft")
            self.assertEqual(wire.count(READ),2)
            # A later background on an already closed reader should neither
            # inspect nor claim that currently visible rows were just cleared.
            b.activate('#history-action')
            b.expect("!hist.hidden&&hist.children.length===6","explicit reopen after real app switch")
            self.assertEqual(wire.count(READ),3)
            b.activate('#history-action')
            b.expect("hist.hidden&&!hist.textContent","manual close")
            bind(gtk,'gtk_widget_hide',None,c_void_p)(b.window)
            b.expect("document.hidden","second background")
            bind(gtk,'gtk_widget_show_all',None,c_void_p)(b.window)
            bind(gtk,'gtk_window_present',None,c_void_p)(b.window)
            b.expect("!document.hidden&&document.hasFocus()","second return")
            self.assertNotIn("切到后台",probe.read("document.querySelector('#history-status').textContent","idle reader"))
            self.assertEqual(wire.count(READ),3)


if __name__=='__main__':
    unittest.main()
