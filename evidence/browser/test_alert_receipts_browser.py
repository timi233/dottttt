"""CHROME=/existing/chromium PYTHONPATH=. python -B evidence/browser/test_alert_receipts_browser.py

Only isolated loopback guest sessions and synthetic offline tasks.
"""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main

from playwright.sync_api import expect, sync_playwright

from assistant_desktop import AssistantAPI, BASE
import test_task_alerts as fixtures
from evidence.browser.test_proactive_crash_browser import browser_tab


class AlertReceipts(TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.port = self.enterContext(fixtures.running_service(folder / "alerts.sqlite"))
        self.api = fixtures.TaskAlertsTests()
        self.first = self.complete()
        self.second = self.complete()
        pw = self.enterContext(sync_playwright())
        browser = pw.chromium.launch(executable_path=os.environ["CHROME"], args=[
            "--no-sandbox", "--no-proxy-server", "--disable-background-networking",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
        self.addCleanup(browser.close)
        self.browser = browser
        self.page, origin = self.enterContext(browser_tab(browser, self.port))
        self.feed = origin + BASE
        self.writes = []
        self.page.on("request", lambda req: self.writes.append(req.post_data_json)
                     if req.url == self.feed + "/alerts" and req.method == "POST" else None)
        self.page.goto(origin + "/assistant")
        expect(self.page.locator("#alertCount")).to_have_text("(2)")

    def complete(self):
        key = self.api.new_task(self.port, label="合成同名任务")
        self.api.upload(self.port, key)
        self.api.outcome(self.port, key, "complete")
        return key

    def card(self, key):
        return self.page.locator("#alerts li").filter(has=self.page.locator(f'a[href="/#task={key}"]'))

    def mark(self, key):
        return self.card(key).get_by_role("button", name="标为已读", exact=True)

    def test_ack_survives_late_snapshot_and_failed_refresh(self):
        page = self.page
        page.set_viewport_size({"width": 320, "height": 650})
        held = []

        def snapshot(route):
            # Capture an actual pre-click response. The next GET cannot reach the UI.
            if not held:
                held.append((route, route.fetch(timeout=4000, max_redirects=0)))
            else:
                route.abort("aborted")

        page.route(self.feed, snapshot)
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        with page.expect_event("requestfailed", predicate=lambda req: req.url == self.feed, timeout=5000):
            self.mark(self.first).click()
        self.assertEqual([r["task_id"] for r in self.api.alerts(self.port)], [self.second])
        self.assertEqual(len(held[0][1].json()["alerts"]), 2)
        with page.expect_request_finished(lambda r: r.url == self.feed):
            held[0][0].fulfill(response=held[0][1])
        expect(page.locator("#alertCount")).to_have_text("(1)", timeout=1500)
        expect(page.locator("#notice")).to_contain_text("通知已标记为已读。")
        expect(self.card(self.first)).to_have_count(0)
        expect(self.card(self.second)).to_be_visible()
        self.assertEqual(self.writes, [{"id": "task:" + self.first, "dismiss": True,
                                       "epoch": AssistantAPI(self.port).request(BASE)["memory_create_epoch"]}])

    def test_keyboard_target_survives_new_alert_without_selecting_a_different_one(self):
        page = self.page
        target = self.mark(self.first)
        target.focus()
        node = target.element_handle()
        third = self.complete()
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        expect(page.locator("#alertCount")).to_have_text("(3)")
        self.assertTrue(node.evaluate("e => e === document.activeElement"))
        page.keyboard.press("Enter")
        expect(page.locator("#alertCount")).to_have_text("(2)")
        expect(page.locator("#alertPanel summary")).to_be_focused()
        page.keyboard.press("Enter")
        self.assertEqual({r["task_id"] for r in self.api.alerts(self.port)}, {self.second, third})
        self.assertEqual(self.writes, [{"id": "task:" + self.first, "dismiss": True,
                                       "epoch": AssistantAPI(self.port).request(BASE)["memory_create_epoch"]}])

    def test_malformed_receipt_does_not_mark_or_repeat(self):
        page = self.page
        page.route(self.feed + "/alerts", lambda route: route.fulfill(json={"ok": False}))
        with page.expect_request_finished(lambda req: req.url == self.feed, timeout=5000):
            self.mark(self.first).click()
        expect(page.locator("#notice")).to_have_text("已读操作未确认。这条通知仍在未读列表中。", timeout=1500)
        expect(page.locator("#alertCount")).to_have_text("(2)")
        expect(self.card(self.first)).to_be_visible()
        self.assertEqual(len(self.api.alerts(self.port)), 2)
        self.assertEqual(self.writes, [{"id": "task:" + self.first, "dismiss": True,
                                       "epoch": AssistantAPI(self.port).request(BASE)["memory_create_epoch"]}])


    def schedule_pair(self):
        client = AssistantAPI(self.port)
        rows = [client.request(BASE + "/reminders", {
            "text": "合成同名提醒", "due_at": f"2099-06-0{day}T10:00:00Z",
        }) for day in (1, 2)]
        self.page.evaluate("() => refresh()")
        self.page.locator("#reminderPanel summary").click()
        cards = self.page.locator("#reminders li")
        expect(cards.get_by_role("button", name="撤回提醒", exact=True)).to_have_count(2)
        return client, rows, cards

    def test_cancelled_reminder_survives_late_snapshot_and_failed_followup_read(self):
        page = self.page
        client, (first, second), cards = self.schedule_pair()
        held, writes = [], []
        page.once("dialog", lambda dialog: dialog.accept())
        page.on("request", lambda req: writes.append(req.post_data_json)
                if req.url == self.feed + "/reminders" and req.method == "POST" else None)

        def snapshot(route):
            if not held:
                held.append((route, route.fetch(timeout=4000, max_redirects=0)))
            else:
                route.abort("aborted")

        page.route(self.feed, snapshot)
        # Confirm a real pre-click read reached the server, but not the page.
        with page.expect_request(lambda req: req.url == self.feed):
            page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        with page.expect_event("requestfailed", predicate=lambda req: req.url == self.feed, timeout=5000):
            cards.nth(0).get_by_role("button", name="撤回提醒", exact=True).click()
        self.assertEqual([row["state"] for row in held[0][1].json()["reminders"]], ["scheduled", "scheduled"])
        with page.expect_request_finished(lambda req: req.url == self.feed):
            held[0][0].fulfill(response=held[0][1])
        expect(cards.nth(0)).to_contain_text("已取消", timeout=1500)
        expect(cards.nth(0).get_by_role("button", name="撤回提醒", exact=True)).to_have_count(0)
        expect(cards.nth(1)).to_contain_text("已计划")
        expect(page.locator("#notice")).to_contain_text("提醒已撤回。")
        saved = client.request(BASE)
        self.assertEqual({row["id"]: row["state"] for row in saved["reminders"]},
                         {first["id"]: "cancelled", second["id"]: "scheduled"})
        self.assertEqual(writes, [{"id": first["id"], "cancel": True,
                                   "epoch": client.request(BASE)["memory_create_epoch"]}])
        self.assertEqual({row["task_id"] for row in saved["alerts"]}, {self.first, self.second})

    def test_cancel_receipt_for_other_reminder_cannot_claim_success(self):
        page = self.page
        client, (first, second), cards = self.schedule_pair()
        posts = []
        page.once("dialog", lambda dialog: dialog.accept())

        def wrong_receipt(route):
            posts.append(route.request.post_data_json)
            route.fulfill(json={**second, "state": "cancelled"})

        page.route(self.feed + "/reminders", wrong_receipt)
        with page.expect_request_finished(lambda req: req.url == self.feed, timeout=5000):
            cards.nth(0).get_by_role("button", name="撤回提醒", exact=True).click()
        expect(page.locator("#notice")).to_contain_text("提醒撤回未确认")
        expect(cards.nth(0).get_by_role("button", name="仅核对撤回状态", exact=True)).to_have_count(1)
        expect(cards.nth(0).get_by_role("button", name="撤回提醒", exact=True)).to_have_count(0)
        expect(cards.nth(1).get_by_role("button", name="撤回提醒", exact=True)).to_have_count(1)
        self.assertEqual([row["state"] for row in client.request(BASE)["reminders"]], ["scheduled", "scheduled"])
        self.assertEqual(posts, [{"id": first["id"], "cancel": True,
                                   "epoch": client.request(BASE)["memory_create_epoch"]}])

    def check_create_with_new_draft(self, follow):
        page = self.page
        page.set_viewport_size({"width": 390, "height": 760})
        area = "followups" if follow else "reminders"
        form = "#followupForm" if follow else "#remForm"
        page.locator("#followupPanel summary" if follow else "#reminderPanel summary").click()
        text = page.locator("#followText" if follow else "#remText")
        due = page.locator("#followTime" if follow else "#remTime")
        text.fill("首条合成事项")
        if follow:
            page.locator("#followStep").fill("合成下一步")
        due.fill("2099-06-01T10:00")
        posts, stale = [], []

        def list_read(route):
            if not stale:
                stale.append((route, route.fetch(timeout=4000, max_redirects=0)))
            else:
                route.abort("aborted")

        page.route(self.feed, list_read)
        page.route(self.feed + "/" + area, lambda route: posts.append(route))
        with page.expect_request(lambda req: req.url == self.feed):
            page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        # Hold the receipt of a real database write. Editing the next
        # draft must not change what was sent or erase its remaining fields.
        with page.expect_request(lambda req: req.url == self.feed + "/" + area):
            page.locator(form + " button").click()
        self.assertEqual(len(posts), 1)
        receipt = posts[0].fetch(timeout=4000, max_redirects=0)
        created = receipt.json()["followup"] if follow else receipt.json()
        self.assertEqual(created["text"], "首条合成事项")
        if follow:
            linked=receipt.json()["reminder"]
            self.assertEqual((linked["id"],linked["due_at"],linked["created_at"]),
                             (created["reminder_id"],created["due_at"],created["created_at"]))
            page.locator("#followStep").fill("改过的合成下一步")
        else:
            text.fill("第二条合成事项")
        with page.expect_event("requestfailed", predicate=lambda req: req.url == self.feed, timeout=5000):
            posts[0].fulfill(response=receipt)
        with page.expect_request_finished(lambda req: req.url == self.feed):
            stale[0][0].fulfill(response=stale[0][1])
        self.assertFalse(stale[0][1].json()[area])
        self.assertEqual(text.input_value(), "首条合成事项" if follow else "第二条合成事项")
        self.assertEqual(due.input_value(), "2099-06-01T10:00")
        if follow:
            self.assertEqual(page.locator("#followStep").input_value(), "改过的合成下一步")
        expect(page.locator("#" + area + " li")).to_contain_text("首条合成事项", timeout=1500)
        expect(page.locator("#notice")).to_contain_text("跟进已记录。" if follow else "提醒已设定。")
        saved = AssistantAPI(self.port).request(BASE)
        self.assertEqual([row["id"] for row in saved[area]], [created["id"]])
        self.assertEqual(len(saved["reminders"]), 1)
        self.assertEqual(len(posts), 1)

    def test_create_reminder_keeps_second_draft_if_receipt_is_late_and_refresh_fails(self):
        self.check_create_with_new_draft(False)

    def test_create_followup_keeps_edited_step_if_receipt_is_late_and_refresh_fails(self):
        self.check_create_with_new_draft(True)

    def test_followup_unrelated_receipt_preserves_draft_and_does_not_resend(self):
        page = self.page
        page.locator("#followupPanel summary").click()
        page.locator("#followText").fill("合成事项")
        page.locator("#followStep").fill("下一步")
        posts = []

        def wrong(route):
            posts.append(route.request.post_data_json)
            route.fulfill(json={"id": "f" * 32, "state": "open", "text": "合成事项",
                                "next_step": "另一条", "reminder_id": None, "due_at": None,
                                "created_at": "2026-01-01T00:00:00.000000+00:00", "completed_at": None})

        page.route(self.feed + "/followups", wrong)
        page.locator("#followupForm button").click()
        expect(page.locator("#notice")).to_contain_text("跟进保存未确认", timeout=1500)
        self.assertEqual(page.locator("#followStep").input_value(), "下一步")
        self.assertEqual(posts, [{"text": "合成事项", "next_step": "下一步"}])
        self.assertEqual(AssistantAPI(self.port).request(BASE)["followups"], [])

    def test_reminder_draft_round_trip_and_late_receipt_do_not_undo_cancel(self):
        page = self.page
        page.locator("#reminderPanel summary").click()
        text, due = page.locator("#remText"), page.locator("#remTime")
        text.fill("合成待撤回提醒")
        due.fill("2099-06-01T10:00")
        posts = []
        page.route(self.feed + "/reminders", lambda route: posts.append(route))
        with page.expect_request(lambda req: req.url == self.feed + "/reminders"):
            page.locator("#remForm button").click()
        receipt = posts[0].fetch(timeout=4000, max_redirects=0)
        text.fill("已修改")
        text.fill("合成待撤回提醒")
        client = AssistantAPI(self.port)
        client.request(BASE + "/reminders", {"id": receipt.json()["id"], "cancel": True})
        page.evaluate("() => refresh()")
        page.route(self.feed, lambda route: route.abort("aborted"))
        with page.expect_event("requestfailed", predicate=lambda req: req.url == self.feed, timeout=5000):
            posts[0].fulfill(response=receipt)
        expect(text).to_have_value("合成待撤回提醒")
        expect(page.locator("#reminders li")).to_have_count(1)
        expect(page.locator("#reminders li")).to_contain_text("已取消")
        expect(page.locator("#notice")).not_to_contain_text("提醒已设定。")
        self.assertEqual(len(posts), 1)

    def test_reminder_saved_without_receipt_stays_unconfirmed_and_is_not_replayed(self):
        page = self.page
        page.locator("#reminderPanel summary").click()
        page.locator("#remText").fill("未收到回执的提醒")
        page.locator("#remTime").fill("2099-06-01T10:00")
        writes = []

        def drop(route):
            writes.append(route.fetch(timeout=4000, max_redirects=0).json())
            route.abort("connectionfailed")

        page.route(self.feed + "/reminders", drop)
        page.locator("#remForm button").click()
        expect(page.locator("#notice")).to_contain_text("提醒保存未确认")
        expect(page.locator("#remText")).to_have_value("未收到回执的提醒")
        expect(page.locator("#remForm button")).to_be_enabled()
        page.evaluate("() => refresh()")
        card = page.locator("#reminders li")
        expect(card).to_contain_text("创建回执待核对")
        expect(card.get_by_role("button", name="撤回提醒")).to_have_count(0)
        page.locator("#remForm button").click()
        expect(page.locator("#notice")).to_contain_text("先只读核对原创建编号")
        page.locator("#reminderReviewCheck").click()
        expect(card).to_contain_text("未收到回执的提醒")
        expect(page.locator("#reminderReviewPending")).to_be_hidden()
        self.assertEqual(len(writes), 1)
        self.assertEqual([r["id"] for r in AssistantAPI(self.port).request(BASE)["reminders"]],
                         [writes[0]["id"]])

    def test_valid_untimed_followup_clears_only_unchanged_form(self):
        page = self.page
        page.locator("#followupPanel summary").click()
        page.locator("#followText").fill("无时间的合成事项")
        page.locator("#followStep").fill("查进度")
        page.locator("#followupForm button").click()
        expect(page.locator("#notice")).to_contain_text("跟进已记录。")
        expect(page.locator("#followText")).to_have_value("")
        expect(page.locator("#followStep")).to_have_value("")
        expect(page.locator("#followups li")).to_contain_text("查进度")
        self.assertEqual(AssistantAPI(self.port).request(BASE)["reminders"], [])


    def seed_two_followups(self):
        local = AssistantAPI(self.port)
        rows = [local.request(BASE + "/followups", {
            "text": "同名合成跟进", "next_step": "同样的下一步",
            "due_at": f"2020-06-0{day}T10:00:00Z",
        }) for day in (1, 2)]
        self.page.evaluate("() => refresh()")
        self.page.locator("#followupPanel summary").click()
        cards = self.page.locator("#followups li")
        expect(cards.get_by_role("button", name="标为完成")).to_have_count(2)
        return local, rows, cards

    def test_followup_completion_exact_receipt_survives_failed_dashboard_and_late_read(self):
        local, (other, target), cards = self.seed_two_followups()
        page, held, posts = self.page, [], []
        page.set_viewport_size({"width": 390, "height": 760})

        def intercept_dashboard(route):
            if not held:
                held.append((route, route.fetch(timeout=4000, max_redirects=0)))
            else:
                route.abort("aborted")

        page.route(self.feed, intercept_dashboard)
        page.on("request", lambda req: posts.append(req.post_data_json)
                if req.url == self.feed + "/followups" and req.method == "POST" else None)
        with page.expect_request(lambda req: req.url == self.feed):
            page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        page.once("dialog", lambda dialog: dialog.accept())
        with page.expect_event("requestfailed", predicate=lambda req: req.url == self.feed, timeout=5000):
            cards.nth(0).get_by_role("button", name="标为完成", exact=True).click()
        with page.expect_request_finished(lambda req: req.url == self.feed):
            held[0][0].fulfill(response=held[0][1])
        self.assertEqual([r["state"] for r in held[0][1].json()["followups"]], ["open", "open"])
        expect(cards.filter(has_text="已完成")).to_have_count(1, timeout=1500)
        expect(cards.get_by_role("button", name="标为完成", exact=True)).to_have_count(1)
        expect(page.locator("#notice")).to_contain_text("跟进已完成。")
        expect(page.locator("#alertCount")).to_have_text("(3)")  # Two tasks + the other reminder.
        snapshot = local.request(BASE)
        self.assertEqual({r["id"]: r["state"] for r in snapshot["followups"]},
                         {target["id"]: "done", other["id"]: "open"})
        self.assertEqual([r["reminder_id"] for r in snapshot["alerts"] if "reminder_id" in r],
                         [other["reminder_id"]])
        self.assertEqual(posts, [{"id": target["id"], "complete": True,
                                  "epoch": local.request(BASE)["memory_create_epoch"]}])

    def test_followup_uncertain_receipt_only_offers_readback(self):
        local, (other, target), cards = self.seed_two_followups()
        page, posts = self.page, []

        def wrong(route):
            posts.append(route.request.post_data_json)
            route.fulfill(json={**other, "state": "done", "completed_at": other["created_at"]})

        page.route(self.feed + "/followups", wrong)
        page.once("dialog", lambda dialog: dialog.accept())
        cards.nth(0).get_by_role("button", name="标为完成", exact=True).click()
        expect(page.locator("#notice")).to_contain_text("跟进完成未确认", timeout=1500)
        check = cards.nth(0).get_by_role("button", name="核对完成状态", exact=True)
        expect(check).to_be_visible()
        expect(cards.nth(0).get_by_role("button", name="标为完成", exact=True)).to_have_count(0)
        expect(page.locator("#alertCount")).to_have_text("(4)")
        check.click()
        expect(page.locator("#notice")).to_contain_text("这条跟进仍待完成")
        self.assertEqual(posts, [{"id": target["id"], "complete": True,
                                  "epoch": local.request(BASE)["memory_create_epoch"]}])
        self.assertTrue(all(row["state"] == "open" for row in local.request(BASE)["followups"]))

    def test_followup_lost_commit_receipt_reopens_without_reviving_notice(self):
        folder = Path(self.enterContext(TemporaryDirectory())).resolve()
        database = folder / "restart.sqlite"
        writes = []
        with fixtures.running_service(database) as port, browser_tab(self.browser, port) as (page, origin):
            local = AssistantAPI(port)
            target = local.request(BASE + "/followups", {
                "text": "合成下次跟进", "next_step": "检查回执",
                "due_at": "2020-06-01T10:00:00Z",
            })
            [notice] = local.request(BASE)["alerts"]
            self.assertEqual(notice["reminder_id"], target["reminder_id"])
            page.goto(origin + "/assistant")
            expect(page.locator("#alertCount")).to_have_text("(1)")
            page.locator("#followupPanel summary").click()

            def drop(route):
                writes.append(route.request.post_data_json)
                receipt = route.fetch(timeout=4000, max_redirects=0)
                self.assertEqual(receipt.json()["state"], "done")
                route.abort("connectionfailed")

            page.route(origin + BASE + "/followups", drop)
            page.once("dialog", lambda dialog: dialog.accept())
            page.get_by_role("button", name="标为完成", exact=True).click()
            expect(page.locator("#notice")).to_contain_text("跟进完成未确认")
            expect(page.locator("#alertCount")).to_have_text("(1)")
            page.get_by_role("button", name="核对完成状态", exact=True).click()
            expect(page.locator("#notice")).to_contain_text("已核对：跟进已完成。")
            expect(page.locator("#alertCount")).to_have_text("(0)")
            expect(page.get_by_role("button", name="标为完成", exact=True)).to_have_count(0)
            snapshot = local.request(BASE)
            [done] = snapshot["followups"]
            original_epoch=snapshot["memory_create_epoch"]
        with fixtures.running_service(database) as port, browser_tab(self.browser, port) as (page, origin):
            page.on("request", lambda req: writes.append(req.post_data_json) if req.method == "POST" else None)
            page.goto(origin + "/assistant")
            page.locator("#followupPanel summary").click()
            expect(page.locator("#followups li")).to_contain_text("已完成")
            expect(page.locator("#alertCount")).to_have_text("(0)")
            recovered = AssistantAPI(port).request(BASE)
            self.assertEqual(recovered["followups"], [done])
            self.assertEqual(recovered["alerts"], [])
            self.assertEqual(writes, [{"id": target["id"], "complete": True,
                                       "epoch": original_epoch}])



if __name__ == "__main__":
    main()
