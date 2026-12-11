"""Phone-sized real composer + the existing private synthetic continuation bridge.

PYTHONPATH=. CHROME=/path/to/verified/chromium python3 -B evidence/mobile/test_mobile_composer_continuation_tls.py

This composes the existing UI and SEND/REPLY fixture at browser wire fidelity.
Only the empty HTML document and capability provisioning are test-only host
setup. Actual send/read requests use loopback TLS, the existing wire checks and
on-disk SQLite. No production route, browser STATUS proof, real device, remote
model, fixture credentials from HTTP, or real account is involved.
"""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from assistant_store import AssistantStore
from mobile_readonly_protocol import COOKIE_NAME
from server import Workbench
from test_mobile_model_continuation_tls import (
    CSRF_HEADER, DENIED, OPENSSL, PAGE, REPLY, REPLY_PATH, SUBMIT,
    _make_tls_assets, open_model_bridge,
)

ROOT = Path(__file__).resolve().parents[2]
HTML = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>合成续聊验收</title><main id="fixture"></main></html>"""
PROMPT = "从这一段对话继续：下一步先做什么？"
LATE = "这条合成推理会等到撤回授权之后才完成。"
LATE_REPLY = "这条迟到的合成答复不能写入或显示。"
PRIVATE = "其他对话的合成私有正文。"
MOUNT = """async ({source, scope, csrf, reference, header, submit, read}) => {
  const moduleUrl = URL.createObjectURL(new Blob([source], {type:'text/javascript'}));
  let api;
  try { api = await import(moduleUrl); }
  finally { URL.revokeObjectURL(moduleUrl); }
  const composer = api.mountMobileConversationComposer(document.querySelector('#fixture'));
  const capability = Object.freeze(Object.create(null));
  const dispatch = async (path, req) => {
    if (req.capability !== capability) return {status:'denied'};
    const response = await fetch(path, {
      method:'POST', mode:'same-origin', credentials:'same-origin',
      redirect:'error', cache:'no-store', signal:req.signal,
      headers:{'Content-Type':'application/json', [header]:csrf},
      body: JSON.stringify({thread_id:scope, operation_id:req.operationId,
                            prompt:req.text, consent_reference:reference}),
    });
    if (response.status !== 200 && response.status !== 403) throw Error('wrong fixture response');
    return await response.json();
  };
  // This is a test host, not a revocation notification channel. A real 403
  // must move the actual component to revoked and scrub its visible data.
  window.activateSyntheticComposer = () => composer.connect({
    enabled:true, capability, transport:{
      isPaired: cap => cap === capability,
      subscribeRevocation: () => () => {},
      submit: req => dispatch(submit, req),
      readReply: req => dispatch(read, req),
    },
  });
}"""


class MobileComposerContinuationTLS(unittest.TestCase):
    def test_touch_submits_same_conversation_and_revocation_drops_late_reply(self):
        chrome = os.environ.get("CHROME")
        self.assertTrue(chrome and Path(chrome).is_file(), "CHROME must name verified local Chromium")
        self.assertTrue(OPENSSL, "OpenSSL is required for the disposable fixture")
        directory = Path(self.enterContext(TemporaryDirectory(prefix="dot-composer-continuation-")))
        cert, key, pin = _make_tls_assets(directory)
        db = directory / "fixture.sqlite"
        data = AssistantStore(db)
        self.addCleanup(data.close)
        workbench = Workbench(db)
        self.addCleanup(workbench.close)
        thread = data.new_thread("已授权的合成对话")["id"]
        other = data.new_thread("未授权的合成对话")["id"]
        data.append(other, "user", PRIVATE)
        playwright = self.enterContext(sync_playwright())
        browser = playwright.chromium.launch(executable_path=chrome, args=[
            "--disable-background-networking", "--disable-quic",
            f"--ignore-certificate-errors-spki-list={pin}",
        ])
        self.addCleanup(browser.close)
        with open_model_bridge(cert, key, data, workbench) as wire:
            # Existing in-process owner-only synthetic capability. The TLS
            # route provides neither a grant bootstrap nor raw credentials.
            device = wire.pair(thread, grant_model=True)
            self.assertIsNotNone(device.consent_reference)
            context = browser.new_context(viewport={"width": 390, "height": 844},
                                          is_mobile=True, has_touch=True, service_workers="block")
            self.addCleanup(context.close)
            context.add_cookies([{"name": COOKIE_NAME, "value": device.session_secret,
                                  "domain": "127.0.0.1", "path": "/", "httpOnly": True,
                                  "secure": True, "sameSite": "Strict"}])
            page = context.new_page()
            doc = wire.origin + PAGE + "/composer"
            page.route(doc, lambda route: route.fulfill(status=200,
                content_type="text/html; charset=utf-8", body=HTML))
            page.goto(doc, wait_until="domcontentloaded")
            self.assertTrue(page.evaluate("isSecureContext"))
            page.add_style_tag(content="body{margin:0}\n" +
                               (ROOT / "mobile_conversation_composer.css").read_text(encoding="utf-8"))
            page.evaluate(MOUNT, {
                "source": (ROOT / "mobile_conversation_composer.mjs").read_text(encoding="utf-8"),
                "scope": thread, "csrf": device.csrf_secret, "reference": device.consent_reference,
                "header": CSRF_HEADER, "submit": SUBMIT, "read": REPLY_PATH,
            })
            composer = page.locator(".mc-shell")
            text = page.get_by_role("textbox", name="想接着说点什么？")
            send = page.get_by_role("button", name="发送", exact=True)
            reply = page.locator("[data-el=reply]")
            question = page.locator("[data-el=question]")
            phase = page.locator("[data-el=state]")
            expect(text).to_be_disabled()
            expect(phase).to_have_text("尚未连接")
            self.assertEqual(wire.provider_calls, 0)
            self.assertTrue(page.evaluate("activateSyntheticComposer()"))
            expect(text).to_be_enabled()
            text.fill(PROMPT)
            with page.expect_response(wire.origin + REPLY_PATH, timeout=10000) as got:
                send.tap()
            self.assertEqual(got.value.status, 200)
            self.assertEqual(got.value.json(), {"text": REPLY})
            expect(phase).to_have_text("已收到回复")
            expect(question).to_have_text(PROMPT)
            expect(reply).to_have_text(REPLY)
            self.assertEqual(wire.provider_calls, 1)
            self.assertEqual([(x["role"], x["text"]) for x in data.history(thread)],
                             [("user", PROMPT), ("assistant", REPLY)])
            self.assertEqual([(x["role"], x["text"]) for x in data.history(other)],
                             [("user", PRIVATE)])

            # Hold an actual second browser send in inference without holding
            # the authorization lock. Revoke from the native fixture owner,
            # then let the provider return. The server, not JS, must deny it.
            entered, release = Event(), Event()
            base_provider = wire._provider
            def delayed_provider(ctx):
                base_provider(ctx)
                if ctx.history[0]["text"] != LATE:
                    raise AssertionError("the wrong question reached the second call")
                entered.set()
                if not release.wait(timeout=8):
                    raise AssertionError("late provider did not get its bounded release")
                return LATE_REPLY

            page.get_by_role("button", name="继续提问").tap()
            text.fill(LATE)
            with patch.object(wire, "_provider", delayed_provider):
                with page.expect_response(wire.origin + SUBMIT, timeout=12000) as denied:
                    try:
                        send.tap()
                        self.assertTrue(entered.wait(timeout=5), "the actual provider was not reached")
                        expect(phase).to_have_text("正在提交")
                        self.assertTrue(wire.revoke_model(device))
                    finally:
                        release.set()
                self.assertEqual(denied.value.status, 403)
                self.assertEqual(denied.value.json(), DENIED)
            expect(composer).to_have_attribute("data-phase", "revoked")
            expect(text).to_be_disabled()
            expect(text).to_have_value("")
            expect(question).to_have_text("")
            expect(reply).to_have_text("")
            expect(send).to_be_disabled()
            self.assertEqual(wire.provider_calls, 2)
            self.assertEqual([(x["role"], x["text"]) for x in data.history(thread)],
                             [("user", PROMPT), ("assistant", REPLY), ("user", LATE)])
            self.assertEqual([(x["role"], x["text"]) for x in data.history(other)],
                             [("user", PRIVATE)])
            self.assertTrue(page.evaluate("document.cookie === '' && !localStorage.length && !sessionStorage.length"))
            context.close()


if __name__ == "__main__":
    unittest.main()
