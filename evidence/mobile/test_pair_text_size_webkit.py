"""The phone's first screen must honor larger text without splitting the six digits.
Run: bash evidence/mobile/run_webkit_relay_draft.sh pair-text-size
Private WebKitGTK, synthetic pairing, no device or model.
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
from mobile_readonly_protocol import CLAIM_ROUTE
from test_mobile_local_provider_composed import _synthetic_provider


class PairTextSize(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp

    def test_invite_and_six_digit_comparison_at_preferred_text_size(self):
        with ExitStack() as stack:
            port, calls = stack.enter_context(_synthetic_provider(lambda _: 200))
            host = stack.enter_context(open_first_party_mobile_host(enabled=True,
                assistant=self.app, workbench=self.work, thread_id=self.shared,
                cert_file=self.cert, key_file=self.key, verify_private_directory=lambda _: True,
                local_model=LoopbackMobileTextProvider("synthetic",port,enabled=True,timeout_seconds=12)))
            emit, wire = host._server._emit, []
            def observe(conn, route, reply, body):
                wire.append((route,reply.status))
                return emit(conn,route,reply,body)
            stack.enter_context(patch.object(host._server, "_emit", observe))
            b = fixture.TouchWindow(stack,self.cert)
            wk = CDLL("libwebkit2gtk-4.1.so.0")
            settings = bind(wk,"webkit_web_view_get_settings",c_void_p,c_void_p)(b.view)
            set_size = bind(wk,"webkit_settings_set_default_font_size",None,c_void_p,c_uint)
            b.size(320,568)
            set_size(settings,16)
            b.navigate(host.origin+"/mobile/pair/")
            b.expect("document.querySelector('#invite:not(:disabled)')","pair entry")
            ui = Input(stack,b)
            b.act("window.q=s=>document.querySelector(s);q('#invite').focus()")
            before = list(wire)
            for width,size in ((320,16),(320,32),(390,32)):
                b.size(width,568)
                set_size(settings,size)
                b.expect(f"innerWidth==={width}", "viewport changed")
                actual = ui.read("""[parseFloat(getComputedStyle(q('#invite')).fontSize),
                    parseFloat(getComputedStyle(q("label[for=invite]")).fontSize),
                    document.documentElement.scrollWidth<=innerWidth, document.activeElement.id]""","invitation text geometry")
                self.assertEqual(actual[0],size,f"{width}px: the invitation screen ignored the real browser font setting")
                self.assertAlmostEqual(actual[1],size*.88,places=1)
                self.assertEqual(actual[2:],[True,"invite"])
            self.assertEqual(wire,before)
            offer = host.pairing.new_invitation(confirmed=True)
            b.act("q('#invite').value="+json.dumps(offer.secret)+";q('#claim-action').click()")
            b.expect("!q('#compare-step').hidden && document.activeElement.id==='compare-title'","explicit comparison")
            comparison = host.pairing.snapshot().comparison
            before_compare = list(wire)
            for width,size in ((320,32),(390,32),(320,16)):
                b.size(width,568)
                set_size(settings,size)
                b.expect(f"innerWidth==={width}", "viewport changed")
                result=ui.read("""(()=>{
                    const c=q('#comparison-code'), t=document.createRange();t.selectNodeContents(c);
                    const rects=[...t.getClientRects()], frame=c.getBoundingClientRect();
                    return [c.textContent,rects.length,
                        rects.every(r=>r.left>=frame.left&&r.right<=frame.right),
                        document.documentElement.scrollWidth<=innerWidth,
                        parseFloat(getComputedStyle(c).fontSize),document.activeElement.id]
                })()""","comparison code geometry")
                self.assertEqual(result[:4],[comparison.code,1,True,True],f"{width}px/{size}px: six digits need a single visible line")
                self.assertGreaterEqual(result[4],size*1.65)
                self.assertEqual(result[5],"compare-title")
            self.assertEqual(wire,before_compare)
            self.assertEqual([r for r in wire if r[0]==CLAIM_ROUTE],[(CLAIM_ROUTE,200)])
            self.assertEqual(len(host.pairing.snapshot().phones),0)
            self.assertEqual(self.app.history(self.shared),[])
            self.assertEqual(calls(),())


if __name__ == "__main__":
    unittest.main()
