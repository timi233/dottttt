"""A real local chat proposal, uncertain receipt, and offline scheduler catch-up."""
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase, main

from playwright.sync_api import expect, sync_playwright

from assistant_desktop import AssistantAPI, BASE
from evidence.browser.test_proactive_crash_browser import browser_tab


ROOT = Path(__file__).resolve().parents[2]
READY = re.compile(rb"^Local Assistant: http://127\.0\.0\.1:([0-9]{1,5})/  \[offline\]\r?$", re.M)
SOURCE = "十分钟后提醒我核对合成申报"
CHECK = "核对提议决定"
APPROVE = "确认创建提醒"
CLOCK = """from datetime import datetime
import sys
import assistant_store, server
original_utc = assistant_store.utc
now = datetime.fromisoformat(sys.argv[2])
assistant_store.utc = lambda current=None: original_utc(now if current is None else current)
server.serve(sys.argv[1], 0)
"""


@contextmanager
def offline_process(folder, lifetime, now=None):
    """The app is listened to over real loopback, with a synthetic test clock only."""
    path = folder / "assistant.sqlite"
    launch = ([str(ROOT / "server.py"), "--db", str(path), "--port", "0"] if now is None
              else ["-c", CLOCK, str(path), now.isoformat()])
    log = folder / f"offline-{lifetime}.log"
    with log.open("wb") as output:
        child = subprocess.Popen([sys.executable, "-B", "-u", *launch], cwd=folder, stdout=output,
                                 stderr=subprocess.STDOUT, env={**os.environ, "HOME": str(folder),
                                                                 "USERPROFILE": str(folder)})
        try:
            deadline = monotonic() + 12
            while child.poll() is None and monotonic() < deadline:
                if match := READY.search(log.read_bytes()):
                    yield int(match[1])
                    return
                sleep(.025)
            raise AssertionError("synthetic offline server did not become ready")
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)


def select(page, thread):
    button = page.locator(f"#threads button[data-thread-id='{thread}']")
    button.click()
    expect(button).to_have_attribute("aria-current", "true")


class OfflineProposalDelivery(TestCase):
    def test_malformed_immediate_receipt_requires_exact_readback(self):
        folder = Path(self.enterContext(TemporaryDirectory())).resolve()
        pw = self.enterContext(sync_playwright())
        browser = pw.chromium.launch(executable_path=os.environ["CHROME"], args=[
            "--no-sandbox", "--no-proxy-server", "--disable-background-networking",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
        self.addCleanup(browser.close)

        with offline_process(folder, 1) as port, browser_tab(browser, port) as (page, origin):
            local = AssistantAPI(port)
            thread = local.request(BASE + "/threads", {"title": "合成回执会话"})["id"]
            path = BASE + "/threads/" + thread + "/proposals"
            page.add_init_script("localStorage.setItem('dottttt.assistant.proposal.fixed-offset.v1','+08:00')")
            page.goto(origin + "/assistant")
            select(page, thread)
            page.locator("#prompt").fill(SOURCE)
            page.locator("#send").click()
            approve = page.get_by_role("button", name=APPROVE, exact=True)
            expect(approve).to_be_visible()
            attempted, reads = [], []

            def malformed_receipt(route):
                if route.request.method == "POST":
                    attempted.append(route.request.post_data_json)
                    response = route.fetch(timeout=5000, max_redirects=0)
                    self.assertEqual(response.status, 200)
                    edited = response.json()
                    # Leave the original proposal and declared decision intact.
                    # Only the claimed target shape is wrong.
                    edited["proposal"]["receipt"]["reminder_id"] = "0" * 32
                    self.assertNotEqual(edited["proposal"]["receipt"]["target_id"], "0" * 32)
                    route.fulfill(json=edited)
                else:
                    reads.append(route)  # No passive read may rescue the immediate false proof.

            page.route(origin + path, malformed_receipt)
            try:
                approve.click()
                check = page.get_by_role("button", name=CHECK, exact=True)
                expect(check).to_be_visible(timeout=1500)
                expect(approve).to_have_count(0)
                expect(page.locator("#proposalList")).not_to_contain_text("回执已保存")
                self.assertEqual(len(attempted), 1)
            finally:
                page.unroute(origin + path, malformed_receipt)
                for route in reads:
                    route.abort()
            [committed] = local.request(path)["proposals"]
            [reminder] = local.request(BASE)["reminders"]
            self.assertEqual(reminder["id"], committed["receipt"]["target_id"])
            for _ in range(50):
                local.request(path, {"text": SOURCE, "timezone":"+08:00"})
            self.assertNotIn(committed["id"], [r["id"] for r in local.request(path)["proposals"]])
            check.click()
            expect(page.locator("#proposalList")).to_contain_text("已创建提醒 · 回执已保存")
            self.assertEqual(local.request(BASE)["reminders"], [reminder])
            self.assertEqual(len(attempted), 1)

    def test_uncertain_decisions_only_read_then_same_caption_reminders_catch_up_once(self):
        folder = Path(self.enterContext(TemporaryDirectory())).resolve()
        pw = self.enterContext(sync_playwright())
        browser = pw.chromium.launch(executable_path=os.environ["CHROME"], args=[
            "--no-sandbox", "--no-proxy-server", "--disable-background-networking",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
        self.addCleanup(browser.close)

        with offline_process(folder, 1) as port, browser_tab(browser, port) as (page, origin):
            local = AssistantAPI(port)
            a, b = (local.request(BASE + "/threads", {"title": f"合成审批会话 {x}"})["id"] for x in ("甲", "乙"))
            draft = local.request(BASE + "/actions", {"title": "合成未批准交付稿", "text": "合成内容，不能自行写盘。"})
            paths = {thread: BASE + "/threads/" + thread + "/proposals" for thread in (a, b)}
            page.add_init_script("localStorage.setItem('dottttt.assistant.proposal.fixed-offset.v1','+08:00')")
            page.goto(origin + "/assistant")
            expect(page.locator("#send")).to_be_enabled()
            attempts, blocked_reads = [], []

            def decide_first(route):
                body = route.request.post_data_json if route.request.method == "POST" else None
                if body and body.get("decision") == "approve":
                    attempts.append((a, body))
                    self.assertEqual(route.fetch(timeout=5000, max_redirects=0).status, 200)
                    route.abort()
                elif route.request.method == "GET" and attempts:
                    # Force the committed operation's first browser proof to
                    # arrive only via a separate explicit check.
                    blocked_reads.append(route)
                else:
                    route.continue_()

            def decide_second(route):
                body = route.request.post_data_json if route.request.method == "POST" else None
                if body and body.get("decision") == "approve":
                    attempts.append((b, body))
                    if sum(thread == b for thread, _ in attempts) == 1:
                        route.abort()  # No request accepted by the service.
                        return
                route.continue_()

            page.route(origin + paths[a], decide_first)
            page.route(origin + paths[b], decide_second)
            compose = page.locator("#prompt")
            select(page, a)
            compose.fill(SOURCE)
            page.locator("#send").click()
            page.get_by_role("button", name=APPROVE, exact=True).click()
            try:
                check = page.get_by_role("button", name=CHECK, exact=True)
                expect(check).to_be_visible(timeout=1500)
                expect(page.get_by_role("button", name=APPROVE, exact=True)).to_have_count(0)
                self.assertEqual(len(attempts), 1)
            finally:
                page.unroute(origin + paths[a], decide_first)
                for route in blocked_reads:
                    route.abort()

            # Switching, a passive dashboard refresh, and another draft do not
            # clear the pending decision or allow the original write again.
            select(page, b)
            compose.fill("合成未发送的第二会话草稿")
            page.evaluate("() => refresh()")
            select(page, a)
            expect(check).to_be_visible()
            expect(page.get_by_role("button", name=APPROVE, exact=True)).to_have_count(0)
            check.click()
            expect(page.locator("#proposalList")).to_contain_text("已创建提醒 · 回执已保存")
            self.assertEqual(len(attempts), 1)
            [saved_a] = local.request(paths[a])["proposals"]

            select(page, b)
            expect(compose).to_have_value("合成未发送的第二会话草稿")
            compose.fill(SOURCE)
            page.locator("#send").click()
            page.get_by_role("button", name=APPROVE, exact=True).click()
            expect(check).to_be_visible()
            self.assertEqual(len(attempts), 2)
            self.assertEqual(len(local.request(BASE)["reminders"]), 1)
            expect(page.locator("#proposalList")).not_to_contain_text("回执已保存")

            def edited_proof(route):
                response = route.fetch(timeout=5000, max_redirects=0)
                row = response.json()["proposal"]
                row["payload"]["text"] = "另一份不匹配的提议"
                route.fulfill(json={"proposal": row})

            page.route(origin + paths[b] + "/" + attempts[-1][1]["id"], edited_proof, times=1)
            check.click()
            expect(page.locator("#notice")).to_contain_text("仍未能核对原提议")
            expect(page.get_by_role("button", name=APPROVE, exact=True)).to_have_count(0)
            self.assertEqual(len(attempts), 2)
            check.click()
            expect(page.locator("#notice")).to_contain_text("仍待确认")
            self.assertEqual(len(attempts), 2)
            page.get_by_role("button", name=APPROVE, exact=True).click()
            expect(page.locator("#proposalList")).to_contain_text("已创建提醒 · 回执已保存")
            [saved_b] = local.request(paths[b])["proposals"]
            ids = {saved_a["receipt"]["reminder_id"], saved_b["receipt"]["reminder_id"]}
            self.assertEqual(len(ids), 2)
            self.assertEqual(len(attempts), 3)
            self.assertEqual(attempts[1], attempts[2])  # User explicitly confirms after a GET, not a replay.
            self.assertEqual({r["id"] for r in local.request(BASE)["reminders"]}, ids)
            self.assertEqual(local.request(BASE)["alerts"], [])
            self.assertEqual(local.request(BASE)["actions"], [draft])
            self.assertFalse(any((folder / "assistant.sqlite.artifacts").rglob("*.md")))

        due = max(datetime.fromisoformat(row["payload"]["due_at"]) for row in (saved_a, saved_b))
        now = due + timedelta(seconds=1)
        with offline_process(folder, 2, now=now) as port, browser_tab(browser, port) as (page, origin):
            # Wait only on the real background scheduler's on-disk state,
            # not a dashboard GET that itself would tick due reminders.
            deadline = monotonic() + 5
            with closing(sqlite3.connect(folder / "assistant.sqlite")) as db:
                while True:
                    count = db.execute("SELECT COUNT(*) FROM assistant_alerts").fetchone()[0]
                    if count == 2 or monotonic() >= deadline:
                        break
                    sleep(.025)
                self.assertEqual(count, 2)
            page.goto(origin + "/assistant")
            expect(page.locator("#alertCount")).to_have_text("(2)")
            local = AssistantAPI(port)
            alerts = local.request(BASE)["alerts"]
            self.assertEqual({r["reminder_id"] for r in alerts}, ids)
            left = saved_a["receipt"]["reminder_id"]
            right = saved_b["receipt"]["reminder_id"]
            i = next(i for i, row in enumerate(alerts) if row["reminder_id"] == left)
            card = page.locator("#alerts li").nth(i)
            writes = []
            page.on("request", lambda req: writes.append(req.post_data_json) if req.method == "POST" else None)
            card.get_by_role("button", name="回到原对话", exact=True).click()
            expect(page.locator(f'#messages [data-message-id="{saved_a["message_id"]}"]')).to_be_focused()
            self.assertEqual(writes, [])
            card.get_by_role("button", name="标为已读", exact=True).click()
            expect(page.locator("#alertCount")).to_have_text("(1)")
            self.assertEqual(writes, [{"id": alerts[i]["id"], "dismiss": True,
                                       "epoch": local.request(BASE)["memory_create_epoch"]}])
            self.assertEqual([r["reminder_id"] for r in local.request(BASE)["alerts"]], [right])
            self.assertEqual(local.request(BASE)["actions"], [draft])

        with offline_process(folder, 3, now=now + timedelta(minutes=1)) as port:
            local = AssistantAPI(port)
            self.assertEqual([r["reminder_id"] for r in local.request(BASE)["alerts"]], [right])
            self.assertEqual(local.request(BASE)["actions"], [draft])
            self.assertFalse(any((folder / "assistant.sqlite.artifacts").rglob("*.md")))


if __name__ == "__main__":
    main()
