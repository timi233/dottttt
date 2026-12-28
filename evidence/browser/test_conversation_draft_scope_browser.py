"""Conversation drafts and unconfirmed requests stay bound to their own thread."""
from http.client import RemoteDisconnected
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
import unittest
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from assistant_desktop import AssistantAPI, BASE, thread_path
from evidence.browser.manual_create_fault import hold_create_reply, observe_manual_create
from evidence.browser.test_keyboard_entry_browser import LostReplyProbe, lose_tracked_turn_reply
from test_proposal_http import request
from test_task_alerts import running_httpd


class ConversationDraftScopeBrowser(unittest.TestCase):
    def setUp(self):
        chrome = os.environ.get("CHROME")
        if not chrome:
            self.skipTest("set CHROME to an installed Chromium")
        tmp = Path(self.enterContext(TemporaryDirectory(prefix="conversation-drafts-")))
        self.service = self.enterContext(running_httpd(tmp / "assistant.sqlite"))
        port = self.service.server_port
        self.api = AssistantAPI(port)
        self.a, self.b = [self.api.request(BASE + "/threads", {"title": label})["id"]
                          for label in ("Synthetic scoped A", "Synthetic scoped B")]
        self.url = f"http://127.0.0.1:{port}"
        driver = self.enterContext(sync_playwright())
        browser = driver.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
        self.addCleanup(browser.close)
        self.page = browser.new_page(viewport={"width": 920, "height": 720})
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.goto(self.url + "/assistant")
        self.select("Synthetic scoped A")
        self.prompt = self.page.locator("#prompt")

    def select(self, title):
        self.page.get_by_role("button", name=title, exact=True).click()
        expect(self.page.locator("#chatTitle")).to_have_text(title)
        expect(self.page.locator("#messages")).not_to_contain_text("读取历史记录")

    def users(self, thread):
        return [m["text"] for m in self.api.request(thread_path(thread))["messages"] if m["role"] == "user"]

    def test_ordinary_drafts_do_not_follow_the_user_to_another_conversation(self):
        self.prompt.fill("Draft for A only  ")
        self.select("Synthetic scoped B")
        expect(self.prompt).to_have_value("")
        self.prompt.fill("Different unfinished draft for B")
        self.select("Synthetic scoped A")
        expect(self.prompt).to_have_value("Draft for A only  ")
        self.select("Synthetic scoped B")
        expect(self.prompt).to_have_value("Different unfinished draft for B")
        self.page.locator("#title").fill("Synthetic new empty conversation")
        # Observe the exact POST at the existing five-second UI assertion.
        # Do not wait twice, log draft content, or issue a diagnostic request.
        target = self.url + BASE + "/threads"
        phases = []
        def record(event, request):
            if request.url == target and request.method == "POST" and len(phases) < 12:
                phases.append(event)
        self.page.on("request", lambda req: record("requested", req))
        self.page.on("response", lambda res: record(f"headers-{res.status}", res.request))
        self.page.on("requestfinished", lambda req: record("finished", req))
        self.page.on("requestfailed", lambda req: record("failed", req))
        self.page.locator("#newForm button").click()
        try:
            expect(self.page.locator("#chatTitle")).to_have_text("Synthetic new empty conversation")
        except AssertionError as exc:
            exc.add_note("New conversation POST phases: " + (", ".join(phases) or "not observed"))
            raise
        expect(self.prompt).to_have_value("")
        self.select("Synthetic scoped B")
        expect(self.prompt).to_have_value("Different unfinished draft for B")
        self.assertEqual(self.users(self.a), [])
        self.assertEqual(self.users(self.b), [])
        self.assertFalse(self.errors)

    def test_explicit_check_adds_other_clients_saved_turn_without_sending_draft(self):
        # No synthetic message DOM or substituted transport: another ordinary
        # HTTP client commits the turn, the installed browser reads its receipt.
        self.prompt.fill("Unsent local draft")
        self.api.request(thread_path(self.a), {"text": "New ordinary message from client two"})
        self.page.locator("#checkHistory").press("Enter")
        expect(self.page.locator("#messages .human p")).to_have_text("New ordinary message from client two")
        expect(self.prompt).to_have_value("Unsent local draft")
        expect(self.page.locator("#checkHistory")).to_be_focused()
        self.assertEqual(self.users(self.a), ["New ordinary message from client two"])
        self.assertEqual(self.users(self.b), [])
        self.assertFalse(self.errors)

    def test_local_title_finder_opens_exact_duplicate_without_sending_draft(self):
        name = "ＡＵＤＩＴ archive Q4"
        older, newer = [self.api.request(BASE + "/threads", {"title": name})["id"] for _ in range(2)]
        self.api.request(thread_path(older), {"text": "Older synthetic conversation"})
        self.api.request(thread_path(newer), {"text": "Newer synthetic conversation"})
        for index in range(12):
            self.api.request(BASE + "/threads", {"title": f"Unrelated synthetic {index}"})
        self.page.reload()
        self.select("Synthetic scoped A")
        self.prompt.fill("Unsent only in original conversation")
        observed = []
        paths = {self.url + thread_path(key) for key in (older, newer)}
        self.page.on("request", lambda request: observed.append((request.method, request.url))
                     if request.method == "POST" or request.url in paths else None)
        query = self.page.locator("#threadFilter")
        query.fill("q4 audit")
        rows = self.page.locator("#threads button")
        expect(rows).to_have_count(2)
        expect(rows.nth(0)).to_have_attribute("data-thread-id", newer)
        expect(rows.nth(1)).to_have_attribute("data-thread-id", older)
        expect(self.page.locator("#thread-detail-" + newer)).to_contain_text(newer[:8])
        expect(self.page.locator("#thread-detail-" + older)).to_contain_text(older[:8])
        expect(self.page.locator("#chatTitle")).to_have_text("Synthetic scoped A")
        expect(self.prompt).to_have_value("Unsent only in original conversation")
        query.press("ArrowDown")
        expect(rows.nth(0)).to_be_focused()
        rows.nth(0).press("ArrowDown")
        expect(rows.nth(1)).to_be_focused()
        self.assertEqual(observed, [])
        rows.nth(1).press("Enter")
        expect(self.page.locator("#messages .human p")).to_have_text("Older synthetic conversation")
        expect(self.prompt).to_be_focused()
        expect(self.prompt).to_have_value("")
        self.assertEqual(observed, [("GET", self.url + thread_path(older))])
        self.page.get_by_role("button", name="清除会话筛选").click()
        self.select("Synthetic scoped A")
        expect(self.prompt).to_have_value("Unsent only in original conversation")
        self.assertEqual(self.users(self.a), [])
        self.assertEqual(self.users(older), ["Older synthetic conversation"])
        self.assertEqual(self.users(newer), ["Newer synthetic conversation"])
        self.assertFalse(self.errors)

    def test_delayed_create_with_lost_receipt(self):
        self.check_uncertain_create('disconnect')

    def test_delayed_create_with_503_after_commit(self):
        self.check_uncertain_create('unavailable')

    def test_created_thread_with_malformed_200_reply(self):
        self.check_uncertain_create('malformed')

    def test_same_named_old_row_is_not_a_create_receipt(self):
        self.check_uncertain_create('old_row')

    def check_uncertain_create(self, outcome):
        self.select("Synthetic scoped B")
        self.prompt.fill("Unsent in B")
        name = "Synthetic scoped A"  # Existing names cannot be used to identify the new row.
        self.page.locator("#title").fill(name)
        button = self.page.locator("#newForm button")
        target = self.url + BASE + "/threads"
        browser_phases = []
        def record(event, request):
            if request.url == target and request.method == "POST" and len(browser_phases) < 12:
                browser_phases.append(event)
        self.page.on("request", lambda req: record("requested", req))
        self.page.on("response", lambda res: record(f"headers-{res.status}", res.request))
        self.page.on("requestfinished", lambda req: record("finished", req))
        self.page.on("requestfailed", lambda req: record("failed", req))
        with observe_manual_create(self.service) as trace, hold_create_reply(
                self.service, name, self.a, outcome) as (release, phases):
            button.click()
            # Keep one five-second budget for *all* checks after the click.
            # Never charge a second APIRequestContext POST to the UI gate.
            deadline = monotonic() + 5
            def remaining_ms():
                left = int((deadline - monotonic()) * 1000)
                self.assertGreater(left, 0, "manual create exceeded the original UI gate")
                return left
            try:
                expect(button).to_have_text("正在新建…", timeout=remaining_ms())
                expect(button).to_be_disabled(timeout=remaining_ms())
                expect(self.page.locator("#notice")).to_contain_text("收到确认后会切换", timeout=remaining_ms())
                expect(self.page.locator("#chatTitle")).to_have_text("Synthetic scoped B", timeout=remaining_ms())
                expect(self.prompt).to_have_value("Unsent in B", timeout=remaining_ms())
                release.set()
                expect(self.page.locator("#notice")).to_contain_text("不要重复创建", timeout=remaining_ms())
            except AssertionError as error:
                error.add_note(f"Manual create socket phases: {phases!r}")
                error.add_note(trace.failure_note(browser_phases))
                raise
            self.assertEqual(phases, ["committed", outcome])
        expect(self.page.get_by_role("button", name=name, exact=True)).to_have_count(2)
        expect(button).to_be_enabled()
        expect(self.page.locator("#title")).to_have_value(name)
        expect(self.page.locator("#chatTitle")).to_have_text("Synthetic scoped B")
        expect(self.prompt).to_have_value("Unsent in B")
        rows = self.api.request(BASE)["threads"]
        self.assertEqual(len(rows), 3)
        self.assertEqual(self.users(self.b), [])
        self.assertFalse(self.errors)

    def test_rejected_create_preserves_source_and_reports_real_400(self):
        self.select("Synthetic scoped B")
        self.prompt.fill("Preserved draft")
        self.page.locator("#title").fill("Keep my proposed title")
        dispatched = []
        def invalid(route):
            # Drive the actual server's input validation beyond the UI maxlength.
            response = route.fetch(post_data={"title": "X" * 161})
            dispatched.append(response.status)
            route.fulfill(response=response)
        self.page.route(self.url + BASE + "/threads", invalid)
        button = self.page.locator("#newForm button")
        button.click()
        expect(self.page.locator("#notice")).to_have_text("title 缺失、为空或过长")
        expect(button).to_be_enabled()
        expect(self.page.locator("#chatTitle")).to_have_text("Synthetic scoped B")
        expect(self.prompt).to_have_value("Preserved draft")
        expect(self.page.locator("#title")).to_have_value("Keep my proposed title")
        self.assertEqual(dispatched, [400])
        self.assertEqual(len(self.api.request(BASE)["threads"]), 2)
        self.assertFalse(self.errors)

    def test_retry_after_other_conversation_turn_keeps_the_original_operation(self):
        original = "Request A was saved before its connection failed"
        unrelated = "A separate message in B"
        path = self.url + thread_path(self.a) + "/turns"
        attempts, failures, reads = [], [], []

        def exact_write(request):
            return request.method == "POST" and request.url == path

        def requested(request):
            if exact_write(request):
                attempts.append(request.post_data_json)

        def failed(request):
            if exact_write(request):
                failures.append(True)

        def first_status_fails(route):
            reads.append(route.request.url)
            route.fulfill(status=503, json={"error": "Synthetic status interruption"})

        self.page.on("request", requested)
        self.page.on("requestfailed", failed)
        self.page.route(path + "/*", first_status_fails)
        probe = LostReplyProbe()
        # There is only one browser POST socket. Lose its exact response
        # after the actual commit, not after a separate Playwright API call.
        with lose_tracked_turn_reply(self.service, self.a, commit=True, probe=probe) as wire:
            self.prompt.fill(original)
            self.page.keyboard.press("Control+Enter")
            try:
                # A passive banner may change. This warning belongs to the
                # current composer and must survive until the exact receipt.
                expect(self.page.locator("#turnReceiptStatus")).to_contain_text("不要重复发送")
                expect(self.page.locator("#checkTurnReceipt")).to_be_enabled()
                expect(self.page.locator("#send")).to_be_enabled()
                expect(self.prompt).to_have_value(original)
            except AssertionError as error:
                error.add_note(f"Original turn POSTs={len(attempts)}, browser failures={len(failures)}, "
                               f"wire phases={[label for label, _ in wire]!r}, status reads={len(reads)}, "
                               f"page errors={len(self.errors)}; {probe.snapshot()}")
                raise
        [first] = attempts
        self.assertEqual(failures, [True])
        self.assertEqual(reads, [path + "/" + first["id"]])
        self.assertEqual([label for label, _ in wire],
                         ["dispatched", "receipt-ready", "socket-close-without-response"])
        self.assertEqual(self.users(self.a), [original])

        self.select("Synthetic scoped B")
        self.prompt.fill(unrelated)
        self.page.keyboard.press("Control+Enter")
        expect(self.page.locator("#messages")).to_contain_text(unrelated)
        expect(self.prompt).to_have_value("")
        self.select("Synthetic scoped A")
        # Even if an older client lost the draft, re-entering it explicitly
        # must not erase the in-memory operation binding for conversation A.
        self.prompt.fill(original)
        self.page.keyboard.press("Control+Enter")
        expect(self.prompt).to_have_value("")
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0], attempts[1])
        self.assertEqual(failures, [True])
        self.assertEqual(reads, [path + "/" + first["id"]])
        expect(self.page.locator("#checkTurnReceipt")).to_be_hidden()
        self.assertEqual(self.users(self.a), [original])
        self.assertEqual(self.users(self.b), [unrelated])
        self.assertFalse(self.errors)


class ScopedReplayWire(unittest.TestCase):
    def test_lost_committed_original_has_one_message_after_explicit_replay(self):
        with TemporaryDirectory(prefix="scoped-replay-wire-") as tmp, running_httpd(
                Path(tmp) / "assistant.sqlite") as server:
            port = server.server_port
            api = AssistantAPI(port)
            a, b = [api.request(BASE + "/threads", {"title": "Same synthetic title"})["id"]
                    for _ in range(2)]
            path_a, path_b = thread_path(a) + "/turns", thread_path(b) + "/turns"
            original = {"id": str(uuid4()), "text": "Synthetic original"}
            other = {"id": str(uuid4()), "text": "Synthetic separate conversation"}
            # The same fault window used by the browser causes a real
            # post-commit socket disconnect; it is over before explicit retry.
            with lose_tracked_turn_reply(server, a, commit=True) as wire:
                with self.assertRaises(RemoteDisconnected):
                    request(port, path_a, original)
                self.assertEqual([phase for phase, value in wire],
                                 ["dispatched", "receipt-ready", "socket-close-without-response"])
            receipt = wire[1][1]
            self.assertEqual(receipt["id"], original["id"])
            self.assertEqual(request(port, path_b, other)[0], 200)
            code, resumed = request(port, path_a, original)
            self.assertEqual(code, 200)
            self.assertEqual(resumed["turn"]["id"], original["id"])
            self.assertEqual(resumed["turn"]["user_message"]["id"], receipt["message_id"])
            for thread, payload in ((a, original), (b, other)):
                rows = api.request(thread_path(thread))["messages"]
                self.assertEqual([row["text"] for row in rows if row["role"] == "user"], [payload["text"]])
                self.assertEqual([row["role"] for row in rows], ["user", "assistant"])


if __name__ == "__main__":
    unittest.main()
