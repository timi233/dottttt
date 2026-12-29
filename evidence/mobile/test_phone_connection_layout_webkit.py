"""Read the existing phone connection notice beside its ordinary controls at large type.

Disposable WebKitGTK, a narrow viewport, a synthetic pairing, no handset or inference.
Run: bash evidence/mobile/run_webkit_relay_draft.sh phone-connection-layout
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


class ConnectionLayout(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp

    def test_reading_connection_notice_at_large_text(self):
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
            ui = Input(stack,b)
            before = list(wire)
            b.act("document.querySelector('#connection-action').focus()")
            def layout(width, size):
                b.size(width,568)
                font_size(settings,size)
                b.expect(f"getComputedStyle(document.documentElement).fontSize==='{size}px'", "actual font size")
                return ui.read("""(()=>{
                    const rect = q => document.querySelector(q).getBoundingClientRect();
                    const range = document.createRange();
                    range.selectNodeContents(document.querySelector('#connection-title'));
                    const actions = ['#connection-action','#connection-pair'].map(rect);
                    return {
                        titleLines: range.getClientRects().length,
                        statusWidth: rect('#connection-status').width,
                        detailHeight: rect('#connection-detail').height,
                        actionsBelow: rect('.fp-connection-actions').top >= rect('#connection-status').bottom,
                        targetsFit: actions.every(r => r.left >= 0 && r.right <= innerWidth && r.height >= 44),
                        fits: document.documentElement.scrollWidth <= innerWidth
                    }
                })()""","connection layout")
            normal = layout(320,16)
            self.assertEqual(normal['titleLines'],1)
            self.assertFalse(normal['actionsBelow'], "retain the compact side-by-side layout at normal text size")
            for width in (320,390):
                with self.subTest(width=width):
                    geometry = layout(width,32)
                    print(f"Actual 200% WebKit {width}px: {geometry}",flush=True)
                    self.assertEqual(geometry['titleLines'],1,
                        "The short connection status should not fragment beside secondary controls "
                        "when its text fits easily across the card.")
                    self.assertTrue(geometry['actionsBelow'] and geometry['targetsFit'] and geometry['fits'])
                    b.expect("document.activeElement.id==='connection-action'&&"
                             "document.querySelector('[data-el=draft]').disabled&&"
                             "document.querySelector('#connection-title').textContent==='未获得续聊权限'",
                             "layout must not change the current control or enable a draft")
            self.assertEqual(wire,before)
            self.assertEqual(self.app.history(self.shared),[])
            self.assertEqual(calls(),())


if __name__ == "__main__":
    unittest.main()
