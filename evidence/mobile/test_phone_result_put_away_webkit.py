"""A reader can put a long disclosed report away without leaving the draft or resending."""
from contextlib import ExitStack
from ctypes import CDLL, c_uint, c_void_p
from evidence.mobile.run_webkit_relay_draft import bind
from evidence.mobile.test_attachment_result_keyboard_webkit import KeyboardPhone
from evidence.mobile.test_enrolled_native_browser_webkit import Input
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic
import unittest
from unittest.mock import patch

from evidence.mobile import test_matching_originals_webkit as fixture
from mobile_first_party_attachment_protocol import (ATTACHMENT_RESULT_BOOTSTRAP_ROUTE,
                                                     ATTACHMENT_RESULT_READ_ROUTE, ATTACHMENT_UPLOAD_ROUTE)
from mobile_first_party_chat import SEND_ROUTE
from mobile_first_party_host import LoopbackAttachmentBatch, open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider


class PutAwayReader(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp
    counts = fixture.PhoneUX.counts

    def test_dismiss_released_fields_in_place_then_read_only_by_new_explicit_action(self):
        fields = tuple(f"编号{n}" for n in range(1, 9))
        values = tuple("Q" * 66 + str(n) for n in range(1, 9))
        names = ("清单甲.txt", "清单乙.txt")
        task = self.work.new({"instruction": "查原文字段：" + "、".join(fields), "expected": 2})["batch_id"]
        self.work.link_chat_task(self.shared, {"task_id": task})
        with ExitStack() as stack:
            folder = Path(stack.enter_context(TemporaryDirectory()))
            paths = [folder / name for name in names]
            for i, path in enumerate(paths):
                path.write_text("".join(f"{k}：{v}\n" for k,v in zip(fields[i*4:i*4+4], values[i*4:i*4+4])), encoding="utf-8")
            port, model = stack.enter_context(fixture._synthetic_provider(lambda _: 200))
            host = stack.enter_context(open_first_party_mobile_host(
                enabled=True, assistant=self.app, workbench=self.work, thread_id=self.shared,
                local_model=LoopbackMobileTextProvider("synthetic", port, enabled=True),
                cert_file=self.cert, key_file=self.key, verify_private_directory=lambda _: True,
                loopback_attachment_batch=LoopbackAttachmentBatch(task, 2), confirm_loopback_attachments=True))
            seen, lock = [], Lock()
            emit = host._server._emit
            def observe(conn, route, reply, body):
                with lock:
                    seen.append(route)
                return emit(conn, route, reply, body)
            stack.enter_context(patch.object(host._server, "_emit", new=observe))
            b = KeyboardPhone(stack, self.cert)
            ui = Input(stack,b)
            b.size(320, 568)
            b.navigate(host.origin + "/mobile/pair/")
            b.expect("document.querySelector('#invite:not(:disabled)')?.getClientRects().length", "pair form")
            invite = host.pairing.new_invitation(confirmed=True)
            b.act("document.querySelector('#invite').value=" + json.dumps(invite.secret) +
                  ";document.querySelector('#claim-action').click()")
            b.expect("!document.querySelector('#compare-step').hidden", "pair code")
            comp = host.pairing.snapshot().comparison
            self.assertTrue(host.pairing.approve(comp, comp.code))
            b.activate("#redeem-action")
            b.expect("document.querySelector('#connection-title')?.textContent==='未获得续聊权限'", "paired")
            phone, = host.pairing.snapshot().phones
            self.assertTrue(host.allow_status_for_thread(phone, confirmed=True))
            self.assertEqual(host.owner_controls.allow(phone, self.shared, confirmed=True).state, "allowed")
            self.assertTrue(host.attachment_controls.grant(phone, confirmed=True))
            b.activate("#connection-action")
            b.expect("document.querySelector('#attachment-choose').getClientRects().length", "upload available")
            b.pick(paths)
            b.act("window.by=id=>document.getElementById(id);window.d=document.querySelector('[data-el=draft]');"
                  "d.value='对照后继续这段草稿';d.dispatchEvent(new Event('input',{bubbles:true}));d.setSelectionRange(1,4)")
            b.activate("#attachment-upload")
            end = monotonic() + 6
            while self.counts(task) != (2, 1, 1, 1) and monotonic() < end:
                b.spin(.05)
            self.assertEqual(self.counts(task), (2, 1, 1, 1))
            b.expect("by('attachment-status').textContent.includes('电脑已收齐 2 个附件')","actual upload receipt")
            self.assertTrue(host.attachment_controls.grant_result(phone, confirmed=True))
            b.act("dispatchEvent(new Event('focus'))")
            b.expect("document.querySelector('#attachment-open-result').getClientRects().length", "separate consent")
            b.activate("#attachment-open-result")
            b.expect("by('attachment-result-fields').children.length===8","all eight literal fields disclosed")
            wk=CDLL("libwebkit2gtk-4.1.so.0")
            settings=bind(wk,"webkit_web_view_get_settings",c_void_p,c_void_p)(b.view)
            bind(wk,"webkit_settings_set_default_font_size",None,c_void_p,c_uint)(settings,32)
            def counts():
                with lock:
                    return tuple(seen.count(r) for r in (ATTACHMENT_UPLOAD_ROUTE, ATTACHMENT_RESULT_READ_ROUTE, SEND_ROUTE))
            def select_all():
                ctrl, a = ui.keysym(ui.d, 0xffe3), ui.keysym(ui.d, ord("a"))
                for code, down in ((ctrl,1), (a,1), (a,0), (ctrl,0)):
                    self.assertTrue(ui.key(ui.d,code,down,0))
                ui.sync(ui.d,0); b.spin(.12)
            def escape():
                code = ui.keysym(ui.d, 0xff1b)
                self.assertTrue(ui.key(ui.d, code, 1, 0) and ui.key(ui.d, code, 0, 0))
                ui.sync(ui.d, 0); b.spin(.12)
            for round_no,width in enumerate((320,390,320),1):
                b.size(width,568)
                b.expect(f"innerWidth==={width} && getComputedStyle(document.documentElement).fontSize==='32px'","actual 200% type")
                b.expect("by('attachment-result-fields').getBoundingClientRect().height>innerHeight*2&&"
                         "by('attachment-result-fields').lastElementChild.querySelector('p').textContent==="+json.dumps(values[-1]),
                         "large disclosed sheet with exact eighth field")
                layout = ui.read("Math.round(by('attachment-result-fields').getBoundingClientRect().height)", "field sheet height")
                self.assertGreater(layout, 568*2)
                self.assertEqual(counts(),(2,round_no,0))
                visible = ui.read("[...by('attachment-result').querySelectorAll('button')].filter(e=>e.getClientRects().length).map(e=>e.innerText)",
                                  "actions on the large open result")
                self.assertIn("收起结果",visible,"long open result cannot be put away locally without leaving the conversation")
                b.act("by('attachment-result-title').focus()")
                if round_no<=2:
                    # Following "查看结果" the keyboard starts on this heading.
                    # Ctrl+A should select the report rows, not the rest of chat.
                    select_all()
                    selection=ui.read("""(()=>{
                        const e=by('attachment-result-fields'), s=getSelection();
                        if(s.rangeCount!==1)return [false,false];
                        const r=s.getRangeAt(0);
                        return [e.contains(r.commonAncestorContainer),r.cloneContents().textContent===e.textContent]
                    })()""","range after real Select All at the disclosed report")
                    self.assertEqual(selection,[True,True],f"{width}px: Select All leaked out of the report")
                    b.expect("d.value==='对照后继续这段草稿'&&d.selectionStart===1&&d.selectionEnd===4",
                             "selecting fields must not rewrite or select the draft")
                    b.act("d.focus()")
                    select_all()
                    b.expect("d.selectionStart===0&&d.selectionEnd===d.value.length",
                             "native editor Select All still works")
                    b.act("d.setSelectionRange(1,4);by('attachment-result-title').focus()")
                    self.assertEqual(counts(),(2,round_no,0))
                b.tab()
                b.expect("document.activeElement===by('attachment-close-result')&&"
                         "by('attachment-close-result').getBoundingClientRect().height>=44&&"
                         "document.documentElement.scrollWidth<=innerWidth","one Tab reaches a full-sized local dismissal")
                if round_no==1: b.enter()
                elif round_no==2: b.activate("#attachment-close-result")
                else:
                    # A keyboard reader can put away a several-screen report directly
                    # from its heading. The same key in the editor belongs to editing.
                    b.act("d.focus();d.setSelectionRange(1,4)")
                    escape()
                    b.expect("!by('attachment-result-fields').hidden&&document.activeElement===d&&d.selectionStart===1&&d.selectionEnd===4",
                             "editor Escape must not put away the report")
                    b.act("by('attachment-result-title').focus()")
                    for flags in ("{isComposing:true}", "{ctrlKey:true}", "{shiftKey:true}", "{altKey:true}", "{metaKey:true}"):
                        b.act("by('attachment-result-title').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true,..."+flags+"}))")
                    b.expect("!by('attachment-result-fields').hidden", "modified and composing Escape do not dismiss")
                    escape()
                    self.assertTrue(ui.read("by('attachment-result-fields').hidden", "report after physical Escape"),
                                    "Escape at the result heading leaves the long report exposed")
                b.expect("by('attachment-result-fields').hidden&&!by('attachment-result-fields').childElementCount&&"
                         "!by('attachment-result-guide').getClientRects().length&&"
                         "document.activeElement===by('attachment-open-result')&&"
                         "d.value==='对照后继续这段草稿'&&d.selectionStart===1&&d.selectionEnd===4",
                         "result removed, explicit read focused, original chat draft and selection retained")
                b.spin(.15)
                self.assertEqual(counts(),(2,round_no,0))
                if round_no<3:
                    # A live same-grant refresh may restore the explicit read
                    # action, but it must never fetch or redisplay old values.
                    with lock:
                        boot_before = seen.count(ATTACHMENT_RESULT_BOOTSTRAP_ROUTE)
                    b.act("dispatchEvent(new Event('focus'))")
                    end = monotonic() + 5
                    while monotonic() < end:
                        with lock:
                            if seen.count(ATTACHMENT_RESULT_BOOTSTRAP_ROUTE) > boot_before:
                                break
                        b.spin(.05)
                    with lock:
                        self.assertGreater(seen.count(ATTACHMENT_RESULT_BOOTSTRAP_ROUTE), boot_before)
                    b.spin(.15)
                    b.expect("!by('attachment-result-fields').childElementCount&&by('attachment-result-fields').hidden&&"
                             "document.activeElement===by('attachment-open-result')","refresh does not reopen the dismissed sheet")
                    self.assertEqual(counts(),(2,round_no,0))
                    b.enter()
                    b.expect("by('attachment-result-fields').children.length===8","next explicit read only")
            self.assertEqual(model(), ())
            self.assertEqual(self.app.history(self.shared), [])


if __name__ == "__main__":
    unittest.main()
