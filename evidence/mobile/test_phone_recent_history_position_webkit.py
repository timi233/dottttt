"""Open recent text at its newest row, without moving an active draft.
Real WebKitGTK/loopback HTTP and SQLite, synthetic fixtures only. Not iOS.
"""
from contextlib import ExitStack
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

    def test_open_at_newest_then_keep_older_reading_position(self):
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
            self.assertEqual(wire.count(SEND_ROUTE),0)
            self.assertEqual(model(),())
            self.assertEqual(self.app.history(self.shared),before)


if __name__=='__main__':
    unittest.main()
