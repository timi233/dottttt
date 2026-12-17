"""Real Web client, isolated loopback SQLite, synthetic reminders only.

Run from repository root:
CHROME=/existing/chromium PYTHONPATH=. python -B evidence/browser/test_reminder_conversation_browser.py
"""
from contextlib import closing
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase, main
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from assistant_store import AssistantStore, utc
from evidence.browser.test_ordinary_memory_receipt_browser import ordinary_app
from evidence.browser.test_proactive_crash_browser import browser_tab
from test_proposal_http import local_app, request
from test_thread_reminder_alerts import ROOT, route
import test_thread_reminder_alerts as fixtures

RETURN = "回到原对话"
UNAVAILABLE = "无法确认原对话或原消息，未切换会话。请刷新通知后再试。"


class ReminderConversationBrowser(TestCase):
    def setUp(self):
        self.seed = fixtures.ThreadReminderTests()
        self.addCleanup(self.seed.doCleanups)
        self.seed.setUp()
        # Enough messages after both source messages that scroll/focus of the
        # exact source is observably different from opening the latest reply.
        with closing(AssistantStore(self.seed.db)) as store:
            for thread, marker in ((self.seed.a, "只属于甲"), (self.seed.b, "只属于乙")):
                for i in range(16):
                    store.append(thread, "assistant", f"{marker} · 合成历史第 {i + 1} 条")
        pw = self.enterContext(sync_playwright())
        self.browser = pw.chromium.launch(executable_path=os.environ["CHROME"], args=[
            "--no-sandbox", "--no-proxy-server", "--disable-background-networking",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
        self.addCleanup(self.browser.close)

    def open(self, port, width=1365):
        page, origin = self.enterContext(browser_tab(self.browser, port))
        page.set_viewport_size({"width": width, "height": 850})
        page.goto(origin + "/assistant")
        expect(page.locator("#alertCount")).to_have_text("(3)")
        expect(page.locator("#messages")).to_contain_text("只属于乙")
        return page, origin

    def notices(self, port):
        return request(port, ROOT)[1]["alerts"]

    def card(self, page, port, proposal):
        reminder_id = proposal["receipt"]["reminder_id"]
        index = next(i for i, row in enumerate(self.notices(port))
                     if row["reminder_id"] == reminder_id)
        return page.locator("#alerts li").nth(index)

    def button(self, page, port, proposal):
        return self.card(page, port, proposal).get_by_role("button", name=RETURN, exact=True)

    def assert_focus(self, page, proposal, marker, excluded):
        anchor = page.locator(f'#messages [data-message-id="{proposal["message_id"]}"]')
        expect(anchor).to_be_focused()
        expect(anchor).to_be_in_viewport()
        expect(page.locator("#messages")).to_contain_text(marker)
        expect(page.locator("#messages")).not_to_contain_text(excluded)
        self.assertEqual(page.evaluate("localStorage.getItem('dottttt.assistant.active')"),
                         proposal["thread_id"])

    def test_same_titles_and_reminder_text_keyboard_and_reload_then_restart(self):
        with local_app(self.seed.db) as port:
            page, _ = self.open(port)
            writes = []
            page.on("request", lambda req: writes.append(req.url) if req.method != "GET" else None)
            expect(page.get_by_role("button", name="同名会话", exact=True)).to_have_count(2)
            expect(page.locator("#alerts li")).to_have_count(3)
            expect(page.locator("#alerts li > p")).to_have_text(["核对验收结果"] * 3)
            expect(page.get_by_role("button", name=RETURN, exact=True)).to_have_count(2)
            first = self.button(page, port, self.seed.first)
            first.focus()
            page.keyboard.press("Enter")
            self.assert_focus(page, self.seed.first, "只属于甲", "只属于乙")
            expect(page.locator("#notice")).to_have_text("已回到原对话。通知仍未读。")
            self.assertEqual(len(self.notices(port)), 3)
            page.reload()
            expect(page.locator("#messages")).to_contain_text("只属于甲")
            self.button(page, port, self.seed.first).click()
            self.assert_focus(page, self.seed.first, "只属于甲", "只属于乙")
            self.assertEqual(writes, [])
            before = self.notices(port)
            page.close()
        with local_app(self.seed.db) as port:
            phone_sized, _ = self.open(port, width=320)
            self.assertCountEqual(self.notices(port), before)
            button = self.button(phone_sized, port, self.seed.first)
            self.assertGreaterEqual(button.bounding_box()["height"], 44)
            button.click()
            self.assert_focus(phone_sized, self.seed.first, "只属于甲", "只属于乙")
            self.assertEqual(len(self.notices(port)), 3)
            self.assertTrue(phone_sized.evaluate(
                "document.documentElement.scrollWidth <= innerWidth"))

    def test_deleted_source_in_live_page_never_jumps_or_marks_read(self):
        with local_app(self.seed.db) as port:
            page, _ = self.open(port)
            button = self.button(page, port, self.seed.first)
            expect(button).to_be_visible()
            # An imported database might lose the source; normal writes cannot.
            with closing(sqlite3.connect(self.seed.db, isolation_level=None)) as db:
                db.execute("PRAGMA foreign_keys=OFF")
                db.execute("DELETE FROM assistant_messages WHERE id=?",
                           (self.seed.first["message_id"],))
            writes = []
            page.on("request", lambda req: writes.append(req.url) if req.method != "GET" else None)
            button.click()
            expect(page.locator("#notice")).to_have_text(UNAVAILABLE)
            expect(page.locator("#messages")).to_contain_text("只属于乙")
            expect(page.locator("#messages")).not_to_contain_text("只属于甲")
            page.reload()
            expect(page.get_by_role("button", name=RETURN, exact=True)).to_have_count(1)
            self.assertEqual(len(self.notices(port)), 3)
            self.assertEqual(writes, [])

    def test_dismissed_after_snapshot_never_jumps_or_resends_dismiss(self):
        with local_app(self.seed.db) as port:
            page, _ = self.open(port)
            button = self.button(page, port, self.seed.first)
            expect(button).to_be_visible()
            notice_id = request(port, route(self.seed.a) + "/alerts")[1]["alerts"][0]["id"]
            self.assertEqual(request(port, ROOT + "/alerts", {"id": notice_id, "dismiss": True})[0], 200)
            writes = []
            page.on("request", lambda req: writes.append(req.url) if req.method != "GET" else None)
            button.click()
            expect(page.locator("#notice")).to_have_text(UNAVAILABLE)
            expect(page.locator("#messages")).to_contain_text("只属于乙")
            self.assertEqual(len(self.notices(port)), 2)
            self.assertEqual(writes, [])

    def test_late_binding_after_manual_selection_cannot_change_focus(self):
        with local_app(self.seed.db) as port:
            page, origin = self.open(port)
            held = []
            endpoint = origin + route(self.seed.a) + "/alerts"
            page.route(endpoint, lambda intercept: held.append((intercept, intercept.fetch())))
            with page.expect_request(endpoint):
                self.button(page, port, self.seed.first).click()
            # Re-select the already open B thread during the original A check.
            # Checking only active == B would miss this new navigation intent.
            page.locator("#threads button[aria-current=true]").click()
            expect(page.locator("#prompt")).to_be_focused()
            self.assertEqual(len(held), 1)
            delayed, result = held.pop()
            with page.expect_request_finished(lambda req: req.url == endpoint):
                delayed.fulfill(response=result)
            page.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
            expect(page.locator("#prompt")).to_be_focused()
            expect(page.locator("#messages")).to_contain_text("只属于乙")
            expect(page.locator("#messages")).not_to_contain_text("只属于甲")
            self.assertEqual(len(self.notices(port)), 3)

    def test_due_followup_opens_exact_saved_item_after_offline_restart_without_read_or_send(self):
        work = Path(self.enterContext(TemporaryDirectory())).resolve()
        # Establish the workspace in the ordinary process, then stop the
        # process and close all tabs. Seed scheduled records at a fake prior
        # time; no synthetic tick advances them past their due date.
        with ordinary_app(work, 1) as port:
            owner = request(port, ROOT + "/threads", {"title": "合成草稿所在会话"})[1]
            self.assertEqual(self.notices(port), [])
        earlier = datetime(2001, 6, 1, 9, tzinfo=timezone.utc)
        due = "2001-06-01T10:00:00+00:00"
        with closing(AssistantStore(work / "ordinary.sqlite")) as store, patch(
                "assistant_store.utc", side_effect=lambda value=None: utc(earlier if value is None else value)):
            first, second = [store.new_followup("同名跟进", "相同的下一步", due) for _ in range(2)]
            manual = store.schedule("跟进：同名跟进 · 相同的下一步", due)
            self.assertEqual(store.tick(), [])
            self.assertEqual(store.alerts(), [])

        with ordinary_app(work, 2) as port, browser_tab(self.browser, port) as (page, origin):
            page.set_viewport_size({"width": 390, "height": 800})
            writes = []
            page.on("request", lambda req: writes.append(req.method) if req.method != "GET" else None)
            # The scheduler, not this dashboard GET, catches up on the closed-app interval.
            deadline = monotonic() + 5
            with closing(sqlite3.connect(work / "ordinary.sqlite")) as db:
                while True:
                    count = db.execute("SELECT COUNT(*) FROM assistant_alerts").fetchone()[0]
                    if count == 3 or monotonic() >= deadline:
                        break
                    sleep(.025)
                self.assertEqual(count, 3)
            page.goto(origin + "/assistant")
            expect(page.locator("#alertCount")).to_have_text("(3)")
            expect(page.locator("#chatTitle")).to_have_text("合成草稿所在会话")
            card = page.locator("#alerts li")
            expect(card.locator("p")).to_have_text(["跟进：同名跟进 · 相同的下一步"] * 3)
            expect(card.get_by_role("button", name="查看跟进", exact=True)).to_have_count(2)
            snapshot = self.notices(port)
            self.assertEqual({a["reminder_id"] for a in snapshot}, {manual["id"], first["reminder_id"], second["reminder_id"]})

            def for_item(item):
                index = next(i for i, a in enumerate(snapshot) if a["reminder_id"] == item["reminder_id"])
                return card.nth(index).get_by_role("button", name="查看跟进", exact=True)

            editor = page.locator("#prompt")
            editor.fill("合成未发送草稿")
            target = for_item(first)
            picked = page.locator(f'#followups li[data-followup-id="{first["id"]}"]')
            panel = page.locator("#followupPanel")

            # A malformed duplicate must not resolve to the first matching
            # caption or reminder. A second click with real data can proceed.
            def ambiguous(route_call):
                response = route_call.fetch()
                content = response.json()
                content["followups"].append({**first, "id": "0" * 32})
                route_call.fulfill(json=content)

            page.route(origin + ROOT, ambiguous, times=1)
            target.click()
            expect(page.locator("#notice")).to_contain_text("未打开跟进")
            expect(panel).to_have_js_property("open", False)
            expect(editor).to_have_value("合成未发送草稿")

            # Two clicks with one pending read don't send a second query.
            # Editing or moving focus before its late receipt must not jump.
            held = []
            def hold_read(route_call):
                held.append((route_call, route_call.fetch()))
            page.route(origin + ROOT, hold_read)
            with page.expect_request(origin + ROOT):
                target.click()
            target.click()
            editor.fill("改过的合成未发送草稿")
            editor.focus()
            self.assertEqual(len(held), 1)
            intercepted, before_edit = held.pop()
            with page.expect_request_finished(lambda req: req.url == origin + ROOT):
                intercepted.fulfill(response=before_edit)
            page.unroute(origin + ROOT, hold_read)
            page.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
            expect(panel).to_have_js_property("open", False)
            expect(editor).to_be_focused()
            expect(editor).to_have_value("改过的合成未发送草稿")
            editor.fill("合成未发送草稿")

            target.focus()
            page.keyboard.press("Enter")
            expect(picked).to_be_focused()
            expect(picked).to_be_in_viewport()
            expect(panel).to_have_js_property("open", True)
            expect(editor).to_have_value("合成未发送草稿")
            expect(page.locator("#chatTitle")).to_have_text("合成草稿所在会话")
            self.assertEqual(page.evaluate("localStorage.getItem('dottttt.assistant.active')"), owner["id"])
            self.assertCountEqual(self.notices(port), snapshot)

            # An old browser card cannot open a follow-up someone just completed.
            panel.locator("summary").click()
            self.assertEqual(request(port, ROOT + "/followups", {"id": second["id"], "complete": True})[0], 200)
            for_item(second).click()
            expect(page.locator("#notice")).to_contain_text("未打开跟进")
            expect(panel).to_have_js_property("open", False)
            expect(editor).to_have_value("合成未发送草稿")
            self.assertEqual(writes, [])
            self.assertEqual(request(port, route(owner["id"]))[1]["messages"], [])

        with ordinary_app(work, 3) as port:
            remaining = self.notices(port)
            self.assertCountEqual(remaining, [a for a in snapshot if a["reminder_id"] != second["reminder_id"]])
            self.assertEqual(request(port, route(owner["id"]))[1]["messages"], [])



if __name__ == "__main__":
    main()
