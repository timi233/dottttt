"""A proven saved turn stays visible without waiting for a second history read."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
import unittest

from playwright.sync_api import expect, sync_playwright

from assistant_desktop import AssistantAPI, BASE, thread_path
from test_task_alerts import running_httpd
from evidence.browser.reconciled_turn_fault_wire import reconciled_turn_fault


# Passive evidence only. Print no bodies, arbitrary console strings, URLs,
# conversation IDs or draft text; do not read the service/DOM after a failure.
class FirstReceiptTrace:
    labels = {"rcpt-key-prompt", "rcpt-key-other", "rcpt-submit", "rcpt-notice-warning",
              "rcpt-notice-other", "rcpt-notice-empty"}
    script = """addEventListener('keydown', e => {
      if (e.ctrlKey && e.key === 'Enter') console.debug(e.target?.id === 'prompt' ?
        'rcpt-key-prompt' : 'rcpt-key-other');
    }, true);
    addEventListener('submit', e => {
      if (e.target.id === 'sendForm') console.debug('rcpt-submit');
    }, true);
    addEventListener('DOMContentLoaded', () => {
      const notice = document.getElementById('notice');
      if (notice) new MutationObserver(() => {
        const s = notice.textContent;
        console.debug(s.includes('不要重复发送') ? 'rcpt-notice-warning' :
                      s ? 'rcpt-notice-other' : 'rcpt-notice-empty');
      }).observe(notice, {childList:true, characterData:true, subtree:true});
    }, {once:true});"""

    def __init__(self, page, url):
        self.url, self.events, self.start = url, [], None
        page.add_init_script(self.script)
        page.on("console", lambda msg: self.record(msg.text) if msg.text in self.labels else None)
        page.on("request", lambda req: self.network("request", req))
        page.on("response", lambda res: self.network(f"headers-{res.status}", res.request))
        page.on("requestfailed", lambda req: self.network("failed", req))
        page.on("requestfinished", lambda req: self.network("finished", req))

    def record(self, label):
        if self.start is not None and len(self.events) < 32:
            self.events.append(f"{round((monotonic()-self.start)*1000)}ms:{label}")

    def network(self, stage, req):
        if req.method == "POST" and req.url == self.url + "/proposals":
            self.record("preview-" + stage)
        elif req.method == "POST" and req.url == self.url + "/turns":
            self.record("turn-" + stage)
        elif req.method == "GET" and req.url.startswith(self.url + "/turns/"):
            self.record("lookup-" + stage)

    def failure_note(self, wire, warnings):
        return (f"First-receipt boundary: phases={self.events}; "
                f"server tracked-handler entries={len(wire.posts)}, "
                f"verified post-commit drops={len(wire.receipts)}, "
                f"lookup replies reached={len(wire.checks)}, page errors={len(warnings)}")


class ReconciledHistoryBrowser(unittest.TestCase):
    def test_verified_turn_survives_lagging_or_stale_secondary_history(self):
        for stale in (False, True):
            with self.subTest(lagging_history_is_stale=stale):
                self.exercise(stale)

    def test_explicit_receipt_check_can_recover_without_sending_again(self):
        chrome = os.environ.get("CHROME")
        if not chrome:
            self.skipTest("set CHROME to an installed Chromium")
        with TemporaryDirectory(prefix="checked-turn-browser-") as tmp, running_httpd(
                Path(tmp) / "assistant.sqlite") as server, sync_playwright() as driver:
            port = server.server_port
            api = AssistantAPI(port)
            thread = api.request(BASE + "/threads", {"title": "Original synthetic thread"})["id"]
            base = f"http://127.0.0.1:{port}"
            path = thread_path(thread)
            api.request(BASE + "/threads", {"title": "Other synthetic thread"})
            original = "Original message with a lost response"
            later = "A new unsent draft should remain"
            browser = driver.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 390, "height": 680})
            attempts, checks = [], []
            warnings = []
            page.on("pageerror", lambda error: warnings.append(str(error)))
            trace = FirstReceiptTrace(page, base + path)
            page.goto(base + "/assistant")
            page.get_by_role("button", name="Original synthetic thread", exact=True).click()
            expect(page.locator("#chatTitle")).to_have_text("Original synthetic thread")

            def observe(req):
                if req.method == "POST" and req.url == base + path + "/turns":
                    attempts.append(req.post_data_json)
                elif req.method == "GET" and req.url.startswith(base + path + "/turns/"):
                    checks.append(req.url)

            page.on("request", observe)
            try:
                with reconciled_turn_fault(server, thread, explicit=True) as wire:
                    editor = page.locator("#prompt")
                    editor.fill(original)
                    trace.start = monotonic()
                    page.keyboard.press("Control+Enter")
                    try:
                        expect(page.locator("#notice")).to_contain_text("不要重复发送")
                    except AssertionError as error:
                        error.add_note(trace.failure_note(wire, warnings))
                        raise
                    finally:
                        trace.start = None
                    check = page.get_by_role("button", name="核对上一条消息是否已保存", exact=True)
                    expect(check).to_be_enabled()
                    expect(editor).to_have_value(original)
                    check.click()
                    expect(page.locator("#notice")).to_contain_text("还不能确认这条消息是否已保存")
                    expect(check).to_be_enabled()
                    expect(editor).to_have_value(original)
                    with page.expect_request(lambda req: req.method == "GET" and req.url.startswith(
                            base + path + "/turns/")):
                        check.click()
                    expect(check).to_be_disabled()
                    self.assertTrue(wire.held.wait(5), "third real status reply was not held")
                    page.get_by_role("button", name="Other synthetic thread", exact=True).click()
                    expect(check).to_be_hidden()
                    expect(editor).to_have_value("")
                    page.get_by_role("button", name="Original synthetic thread", exact=True).click()
                    # Switching away cancels the old read; a new explicit check can
                    # be made immediately, without waiting for the previous timeout.
                    expect(check).to_be_enabled(timeout=3000)
                    editor.fill(later)
                    check.click()
                    expect(page.locator("#notice")).to_have_text("已核对：这条消息已经保存，无需重发。")
                    expect(page.locator("#messages").get_by_text(original, exact=True)).to_have_count(1)
                    expect(editor).to_have_value(later)
                    expect(check).to_be_hidden()
                    self.assertEqual(len(attempts), 1)
                    self.assertEqual(checks, [base + path + "/turns/" + attempts[0]["id"]] * 4)
                    rows = api.request(path)["messages"]
                    self.assertEqual([row["text"] for row in rows if row["role"] == "user"], [original])
                    self.assertEqual(wire.posts, attempts)
                    self.assertEqual(wire.checks, [path + "/turns/" + attempts[0]["id"]] * 4)
                    saved, = wire.receipts
                    self.assertEqual(saved, {"id":attempts[0]["id"], "message_id": next(
                        row["id"] for row in rows if row["role"]=="user")})
                    self.assertFalse(warnings)
            finally:
                browser.close()

    def exercise(self, stale):
        chrome = os.environ.get("CHROME")
        if not chrome:
            self.skipTest("set CHROME to an installed Chromium")
        with TemporaryDirectory(prefix="saved-turn-browser-") as tmp, running_httpd(
                Path(tmp) / "assistant.sqlite") as server, sync_playwright() as driver:
            port = server.server_port
            api = AssistantAPI(port)
            thread = api.request(BASE + "/threads", {"title": "Locked synthetic scope"})["id"]
            previous = "Earlier confirmed synthetic text"
            api.chat(thread, previous)
            path = thread_path(thread)
            original_history = api.request(path)
            new = "Saved exactly once without its first response"
            base = f"http://127.0.0.1:{port}"
            browser = driver.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 390 if stale else 1200, "height": 720})
            held, sends, checks = [], [], []
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.goto(base + "/assistant")
            expect(page.locator("#messages")).to_contain_text(previous)

            def observe(req):
                if req.method == "POST" and req.url == base + path + "/turns":
                    sends.append(req.post_data_json)
                elif req.method == "GET" and req.url.startswith(base + path + "/turns/"):
                    checks.append(req.url)

            page.on("request", observe)

            def hold_history(route):
                if route.request.method == "GET":
                    held.append(route)
                else:
                    route.continue_()

            page.route(base + path, hold_history)
            try:
                with reconciled_turn_fault(server, thread) as wire:
                    page.locator("#prompt").fill(new)
                    with page.expect_request(lambda req: req.method == "GET" and req.url == base + path):
                        page.keyboard.press("Control+Enter")
                    expect(page.locator("#notice")).to_have_text("已核对：这条消息已经保存，无需重发。")
                    expect(page.locator("#send")).to_be_enabled()
                    expect(page.locator("#prompt")).to_have_value("")
                    expect(page.locator("#messages").get_by_text(previous, exact=True)).to_have_count(1)
                    expect(page.locator("#messages").get_by_text(new, exact=True)).to_have_count(1)
                    self.assertEqual(len(sends), 1)
                    self.assertEqual(checks, [base + path + "/turns/" + sends[0]["id"]])
                    complete = api.request(path)
                    self.assertEqual([m["text"] for m in complete["messages"] if m["role"] == "user"], [previous, new])
                    self.assertEqual(len(held), 1)
                    with page.expect_request_finished(lambda req: req.method == "GET" and req.url == base + path):
                        held.pop(0).fulfill(json=original_history if stale else complete)
                    page.evaluate("() => new Promise(next => requestAnimationFrame(() => requestAnimationFrame(next)))")
                    expect(page.locator("#messages").get_by_text(new, exact=True)).to_have_count(1)
                    self.assertEqual(wire.posts, sends)
                    self.assertEqual(wire.checks, [path + "/turns/" + sends[0]["id"]])
                    self.assertEqual(wire.receipts, [{"id":sends[0]["id"], "message_id":next(
                        row["id"] for row in complete["messages"] if row["role"]=="user" and row["text"]==new)}])
                    self.assertFalse(errors)
            finally:
                for route in held:
                    route.abort()
                browser.close()


if __name__ == "__main__":
    unittest.main()
