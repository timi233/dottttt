"""An owner who cannot find a desktop invitation may inspect the phone's help locally.
Run: bash evidence/mobile/run_webkit_relay_draft.sh pair-install-readiness
Only a generated workspace, isolated TLS and actual WebKitGTK; no external device or model.
"""
from contextlib import ExitStack
from ctypes import CDLL, c_uint, c_void_p
import unittest
from unittest.mock import patch

from evidence.mobile import test_matching_originals_webkit as fixture
from evidence.mobile.run_webkit_relay_draft import bind
from evidence.mobile.test_enrolled_native_browser_webkit import Input
from mobile_first_party_host import open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from test_mobile_local_provider_composed import _synthetic_provider


class PairInstallReadiness(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp

    def test_missing_invitation_help_does_not_start_or_modify_pairing(self):
        with ExitStack() as stack:
            port, calls = stack.enter_context(_synthetic_provider(lambda _: 200))
            host = stack.enter_context(open_first_party_mobile_host(
                enabled=True, assistant=self.app, workbench=self.work, thread_id=self.shared,
                cert_file=self.cert, key_file=self.key, verify_private_directory=lambda _: True,
                local_model=LoopbackMobileTextProvider("synthetic",port,enabled=True,timeout_seconds=12)))
            emit, wire = host._server._emit, []
            def observe(conn, route, reply, body):
                wire.append((route,reply.status))
                return emit(conn,route,reply,body)
            stack.enter_context(patch.object(host._server, "_emit", observe))
            b = fixture.TouchWindow(stack,self.cert)
            b.size(320,568)
            b.navigate(host.origin+"/mobile/pair/")
            b.expect("document.querySelector('#invite:not(:disabled)')","pair invite entry")
            ui = Input(stack,b)
            wk=CDLL("libwebkit2gtk-4.1.so.0")
            settings=bind(wk,"webkit_web_view_get_settings",c_void_p,c_void_p)(b.view)
            bind(wk,"webkit_settings_set_default_font_size",None,c_void_p,c_uint)(settings,32)
            b.expect("getComputedStyle(document.documentElement).fontSize==='32px'","large preferred text")
            before = list(wire)
            # A locally typed, intentionally invalid draft. Asking for help must never submit it.
            b.act("document.querySelector('#invite').value='unfinished'")
            ui.phone(".pair-footer summary")
            b.expect("document.querySelector('.pair-footer details').open","expand real pairing help")
            helptext=ui.read("document.querySelector('.pair-footer details').innerText","visible pairing guidance")
            self.assertIn("手机续聊设置检查",helptext,
                "Help told a user with no invitation to generate or clear one, not what their desktop can do.")
            self.assertIn("不能生成",helptext)
            self.assertIn("邀请",helptext)
            b.expect("document.documentElement.scrollWidth<=innerWidth && document.querySelector('#invite').value==='unfinished' && !document.querySelector('#invite').disabled","preserve layout and draft")
            ui.phone(".pair-footer summary")
            b.expect("!document.querySelector('.pair-footer details').open && document.activeElement===document.querySelector('.pair-footer summary')","help closes in place")
            self.assertEqual(wire,before)
            self.assertFalse(host.pairing.snapshot().phones)
            self.assertEqual(self.app.history(self.shared),[])
            self.assertEqual(calls(),())


if __name__ == "__main__":
    unittest.main()
