"""Verify the first-party composer honours a genuine WebKit font preference change.

Disposable WebKitGTK, a narrow viewport, a synthetic draft, no handset or inference.
Run: bash evidence/mobile/run_webkit_relay_draft.sh phone-preferred-text-size
"""
from contextlib import ExitStack
from ctypes import CDLL, c_uint, c_void_p
import json
import unittest
from unittest.mock import patch

from evidence.mobile import test_matching_originals_webkit as fixture
from evidence.mobile.run_webkit_relay_draft import bind
from evidence.mobile.test_enrolled_native_browser_webkit import Input
from mobile_first_party_host import open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from test_mobile_local_provider_composed import _synthetic_provider


class PreferredTextSize(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp

    def test_large_text_reflows_without_losing_an_unsent_selection(self):
        with ExitStack() as stack:
            port, calls = stack.enter_context(_synthetic_provider(lambda _: 200))
            host = stack.enter_context(open_first_party_mobile_host(
                enabled=True, assistant=self.app, workbench=self.work, thread_id=self.shared,
                cert_file=self.cert, key_file=self.key, verify_private_directory=lambda _: True,
                local_model=LoopbackMobileTextProvider("synthetic",port,enabled=True,timeout_seconds=12)))
            emit, wire = host._server._emit, []
            def observe(conn, route, reply, body):
                wire.append((route, reply.status))
                return emit(conn, route, reply, body)
            stack.enter_context(patch.object(host._server, "_emit", observe))
            b = fixture.TouchWindow(stack,self.cert)
            wk = CDLL("libwebkit2gtk-4.1.so.0")
            settings = bind(wk,"webkit_web_view_get_settings",c_void_p,c_void_p)(b.view)
            font_size = bind(wk,"webkit_settings_set_default_font_size",None,c_void_p,c_uint)
            font_size(settings,16)
            b.size(320,568)
            b.navigate(host.origin+"/mobile/pair/")
            b.expect("document.querySelector('#invite:not(:disabled)')","pair form")
            invite = host.pairing.new_invitation(confirmed=True)
            b.act("document.querySelector('#invite').value="+json.dumps(invite.secret)+
                  ";document.querySelector('#claim-action').click()")
            b.expect("!document.querySelector('#compare-step').hidden","fixture comparison")
            comp = host.pairing.snapshot().comparison
            self.assertTrue(host.pairing.approve(comp,comp.code))
            b.activate("#redeem-action")
            b.expect("document.querySelector('#connection-title')?.textContent==='未获得续聊权限'","no implicit grant")
            device, = host.pairing.snapshot().phones
            self.assertTrue(host.allow_status_for_thread(device,confirmed=True))
            self.assertEqual(host.owner_controls.allow(device,self.shared,confirmed=True).state,"allowed")
            b.activate("#connection-action")
            b.expect("document.querySelector('[data-el=draft]:not(:disabled)')","ordinary composer")
            draft = "明天的计划\n不发送这条草稿。"
            b.act("window.d=document.querySelector('[data-el=draft]');d.value="+json.dumps(draft)+
                  ";d.dispatchEvent(new Event('input',{bubbles:true}));d.focus();d.setSelectionRange(2,5)")
            b.expect("getComputedStyle(d).fontSize==='16px' && !document.querySelector('[data-el=send]').disabled",
                     "normal preference and editable draft")
            for width, height, size in ((320,568,32),(390,844,28),(320,568,16)):
                with self.subTest(width=width,size=size):
                    b.size(width,height)
                    font_size(settings,size)
                    # Read computed sizes, not emulated styles or whole-page zoom.
                    b.expect(f"getComputedStyle(document.documentElement).fontSize==='{size}px'&&"
                             f"getComputedStyle(d).fontSize==='{size}px'&&"
                             f"parseFloat(getComputedStyle(document.querySelector('[data-el=label]')).fontSize)>{size}",
                             f"document, editor and label must inherit the browser's {size}px default")
                    b.expect("""(()=>{
                        const brand=document.querySelector('.mc-name strong'), sub=document.querySelector('.mc-name>span'),
                          badge=document.querySelector('.mc-private'), send=document.querySelector('[data-el=send]');
                        const bounds=n=>{const r=document.createRange();r.selectNodeContents(n);return [...r.getClientRects()]};
                        const labels=[brand,sub,badge].map(bounds);
                        const overlap=(a,b)=>a.left<b.right&&b.left<a.right&&a.top<b.bottom&&b.top<a.bottom;
                        return document.documentElement.scrollWidth<=innerWidth &&
                          [...labels.flat(),...bounds(send)].every(r=>r.left>=0&&r.right<=innerWidth) &&
                          labels.every((list,i)=>labels.slice(i+1).every(other=>list.every(a=>other.every(b=>!overlap(a,b)))));
                    })()""","header labels and send control fit without clipped or overlapping text")
                    b.expect("document.activeElement===d&&d.value==="+json.dumps(draft)+
                             "&&d.selectionStart===2&&d.selectionEnd===5", "exact unsent selection survived")
            # At landscape widths, a fixed 14rem sidebar used to leave only
            # a few characters per line in the editable field at large type.
            ui = Input(stack,b)
            before_layout=list(wire)
            for width,height,size,stacked in ((720,360,32,True),(844,390,32,True),(844,390,16,False)):
                with self.subTest(landscape=width,size=size):
                    b.size(width,height); font_size(settings,size)
                    b.expect(f"innerWidth==={width}&&getComputedStyle(d).fontSize==='{size}px'","actual landscape/type setting")
                    geometry=ui.read("""(()=>{
                        const s=getComputedStyle(d), m=document.querySelector('.mc-main').getBoundingClientRect(),
                          a=document.querySelector('.mc-aside').getBoundingClientRect(),
                          c=document.createElement('canvas').getContext('2d');c.font=s.fontSize+' '+s.fontFamily;
                        return [d.clientWidth-parseFloat(s.paddingLeft)-parseFloat(s.paddingRight),
                          c.measureText('明天上午十点开会').width,a.top>=m.bottom-1,document.documentElement.scrollWidth];
                    })()""","actual editable line, phrase width and panel positions")
                    self.assertGreaterEqual(geometry[0],geometry[1],f"{width}px with {size}px type: one short phrase cannot fit: {geometry}")
                    self.assertEqual(geometry[2],stacked)
                    self.assertLessEqual(geometry[3],width)
                    b.expect("document.activeElement===d&&d.value===" + json.dumps(draft) +
                             "&&d.selectionStart===2&&d.selectionEnd===5&&!document.querySelector('[data-el=send]').disabled",
                             "changing orientation or preferred type leaves the same editable selection")
            self.assertEqual(wire,before_layout)
            # A sighted reader already sees remaining characters. Test the
            # same association at the editor, including a bounded oversize
            # paste. An astral emoji is one scalar despite two UTF-16 units.
            before=list(wire)
            b.act("""window.q=k=>document.querySelector('[data-el='+k+']');
                     window.write=t=>{d.value=t;d.dispatchEvent(new Event('input',{bubbles:true}));d.focus();d.setSelectionRange(2,5)};
                     window.desc=()=>d.getAttribute('aria-describedby').split(/\\s+/)
                      .map(id=>document.getElementById(id)).filter(n=>n&&!n.hidden&&n.getAttribute('aria-hidden')!=='true');
                     window.short='蛙'.repeat(7998)+'🐸';""")
            for width in (320,390):
                b.size(width,568);font_size(settings,32)
                b.expect("innerWidth==="+str(width)+"&&getComputedStyle(d).fontSize==='32px'","actual 200 percent type")
                b.act("write(short)")
                self.assertEqual(ui.read("[q('count').textContent,desc().includes(q('count'))]", "valid remaining budget"),
                                 ["1 字可用", True], "the editor must describe the same remaining count that is visible")
                b.act("write(short+'甲乙丙丁')")
                self.assertTrue(ui.read("desc().some(n=>n.textContent.includes('还需删减 3 字'))", "exact correction"),
                                "a reader must be able to tell how much of the pasted text needs to be removed")
                b.expect("q('count').hidden&&q('send').disabled&&d.value===short+'甲乙丙丁'&&d.selectionStart===2&&d.selectionEnd===5&&"
                         "d.getAttribute('aria-invalid')==='true'&&document.documentElement.scrollWidth<=innerWidth",
                         "valid remaining count is not displayed for an invalid draft; its exact editable text stays intact")
                b.act("write(short+'乙')")
                b.expect("desc().some(n=>n.textContent==='0 字可用')&&!desc().some(n=>n.textContent.includes('还需删减'))&&"
                         "!q('send').disabled&&d.getAttribute('aria-invalid')==='false'&&d.selectionStart===2&&d.selectionEnd===5",
                         "editing back to the limit clears the stale correction without submitting")
                b.act("write('')")
                b.expect("q('count').hidden&&!desc().includes(q('count'))&&q('send').disabled","no stale count on empty draft")
            self.assertEqual(wire,before)
            self.assertEqual(self.app.history(self.shared),[])
            self.assertEqual(calls(),())


if __name__ == "__main__":
    unittest.main()
