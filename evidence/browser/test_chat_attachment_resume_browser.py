"""Real Chromium recovery after closing an incomplete chat batch.

Use CHROME and DOT_TEST_PARENT_NETNS in a fresh loopback-only Linux namespace:
python -B -m unittest -v evidence.browser.test_chat_attachment_resume_browser
"""
from base64 import b64encode
from contextlib import contextmanager
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main

from playwright.sync_api import expect, sync_playwright

from desktop import LocalAPI
from evidence.browser import test_chat_attachment_batches_browser as previous
from evidence.mobile.test_outbound_owner_process_ipc import _isolated


QUESTION = previous.QUESTION
FILES = previous.FILES
TITLE = "同名合成会话"


@contextmanager
def client(chromium, width):
    # Launch again each time, rather than reload or create another tab in
    # the previous process. Its staged File objects no longer exist.
    browser = chromium.launch(executable_path=os.environ["CHROME"], args=[
        "--no-sandbox", "--no-proxy-server", "--disable-background-networking", "--disable-component-update",
        "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
    ])
    try:
        context = browser.new_context(accept_downloads=True, viewport={"width": width, "height": 780})
        try:
            yield context, context.new_page()
        finally:
            context.close()
    finally:
        browser.close()


class ChatAttachmentResumeBrowser(TestCase):
    manifest = previous.ChatAttachmentBatchBrowser.manifest
    workbench = previous.ChatAttachmentBatchBrowser.workbench

    @staticmethod
    def base(thread):
        return f"/api/assistant/threads/{thread}"

    def select(self, page, api, thread):
        # Titles intentionally collide. The server-provided order identifies
        # the real destination; exact history request proves the active ID.
        threads = api.request("/api/assistant")["threads"]
        slot = [row["id"] for row in threads].index(thread)
        buttons = page.locator("#threads").get_by_role("button", name=TITLE, exact=True)
        expect(buttons).to_have_count(2)
        button = buttons.nth(slot)
        with page.expect_response(lambda res: res.request.method == "GET"
                                  and res.url.endswith(self.base(thread))) as history:
            button.click()
        self.assertEqual(history.value.status, 200)
        expect(buttons.nth(slot)).to_have_attribute("aria-current", "true")
        expect(buttons.nth(1 - slot)).to_have_attribute("aria-current", "false")

    @staticmethod
    def choose(page, control, files):
        with page.expect_file_chooser() as chooser:
            page.locator(control).click()
        chooser.value.set_files([dict(name=name, mimeType="text/plain", buffer=text.encode())
                                 for name, text in files])

    def card(self, page, key):
        return page.locator(f'#linkedTaskList [data-inline-batch="{key}"]')

    def registry(self, api, thread):
        return api.request(self.base(thread) + "/attachment-batches")["batches"]

    def no_browser_file_storage(self, page):
        storage = page.evaluate("""async () => ({
            local: Object.fromEntries(Object.entries(localStorage)),
            session: Object.fromEntries(Object.entries(sessionStorage)),
            databases: await indexedDB.databases(),
            caches: await caches.keys()
        })""")
        self.assertEqual((storage["databases"], storage["caches"]), ([], []))
        public = json.dumps(storage, ensure_ascii=False)
        for _, body in FILES:
            self.assertNotIn(b64encode(body.encode()).decode(), public)
            for line in body.removeprefix("\ufeff").splitlines():
                self.assertNotIn(line, public)

    def other_thread(self, page, api, thread, key):
        self.select(page, api, thread)
        self.assertEqual(self.registry(api, thread), [])
        self.assertEqual(api.request(self.base(thread) + "/task-links")["tasks"], [])
        expect(self.card(page, key)).to_have_count(0)
        expect(page.locator("#linkedTaskTray")).to_be_hidden()
        expect(page.locator("#chatResumeFiles")).to_be_hidden()
        expect(page.locator("#chat")).not_to_contain_text(QUESTION, use_inner_text=True)

    def inline(self, page, api, thread, key):
        self.select(page, api, thread)
        result = self.card(page, key).locator(".inline-task-result")
        expect(result).to_contain_text("最晚日期 · 2026-02-03：附件 1", timeout=15000)
        self.assertEqual(result.text_content(), api.task(key)["result"]["text"])
        self.assertEqual(self.registry(api, thread), [])
        self.assertEqual([row["batch_id"] for row in api.tasks()], [key])
        self.assertEqual(api.task(key)["ready"], 3)
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        return result.text_content()

    def test_partial_batch_reopens_only_in_original_thread(self):
        self.recover(stale=False)

    def test_stale_tab_does_not_write_after_other_tab_advances_prefix(self):
        self.recover(stale=True)

    def recover(self, *, stale):
        if not os.environ.get("CHROME"):
            self.skipTest("provide installed Chromium in a fresh loopback-only Linux namespace")
        self.assertTrue(_isolated(), "fresh loopback-only namespace required")
        # Keep the Playwright driver but recycle the actual Chromium process.
        chromium = self.enterContext(sync_playwright()).chromium
        db = Path(self.enterContext(TemporaryDirectory())) / "resume.sqlite"
        posts, external, page_errors, process_ids = [], [], [], []
        interrupt = ":1"
        receipts = []

        def route_request(route):
            req = route.request
            if not req.url.startswith(origin + "/"):
                external.append(req.url)
                return route.abort()
            if req.method == "POST":
                path, payload = req.url.removeprefix(origin), req.post_data_json
                posts.append((path, payload))
                if path.endswith("/attachment-batches") or path.endswith("/files"):
                    if path.endswith("/files") and interrupt and payload["event_id"].endswith(interrupt):
                        # Legitimate client interruption, before the second
                        # request is delivered. The first already committed.
                        return route.abort("failed")
                    reply = route.fetch(max_redirects=0)
                    receipts.append((path, reply.status, reply.json()))
                    return route.fulfill(response=reply)
            route.continue_()

        def open_chat(context, page):
            context.route("**/*", route_request)
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.goto(origin + "/assistant")

        with previous.service(db, "synthetic") as (port, pid), client(chromium, 1280) as (context, page):
            process_ids.append(pid)
            api, origin = LocalAPI(port), f"http://127.0.0.1:{port}"
            a, b = (api.request("/api/assistant/threads", {"title": TITLE})["id"] for _ in range(2))
            open_chat(context, page)
            self.select(page, api, a)
            self.choose(page, "#chatAddFiles", FILES)
            expect(page.locator("#chatFiles li")).to_have_count(3)
            self.assertEqual(posts, [])
            self.assertEqual(api.tasks(), [])
            page.locator("#prompt").fill(QUESTION)
            with page.expect_event("requestfailed", predicate=lambda req: req.url.endswith("/files"), timeout=15000):
                page.locator("#send").click()
            expect(page.locator("#chatRetryFiles")).to_be_enabled()
            self.assertEqual(len(receipts), 2)
            path, code, registered = receipts[0]
            key, request_id = registered["batch_id"], registered["request_id"]
            self.assertEqual((path, code, registered["thread_id"]), (self.base(a) + "/attachment-batches", 201, a))
            self.assertEqual(posts[0][1], dict(request_id=request_id, instruction=QUESTION, expected=3,
                                              files=self.manifest()))
            self.assertEqual([body["event_id"] for _, body in posts[1:]],
                             [f"{request_id}:0", f"{request_id}:1"])
            pending = api.task(key)
            self.assertEqual((pending["state"], pending["ready"], pending["result"]), ("collecting", 1, None))
            self.assertEqual(pending["files"][0]["sha256"], self.manifest()[0]["sha256"])
            self.no_browser_file_storage(page)
            page.evaluate("sessionStorage.setItem('synthetic-profile-proof', 'first client')")
            old_posts = list(posts)
            old_receipt_count = len(receipts)

        interrupt = None
        with previous.service(db, "") as (port, pid), client(chromium, 390) as (context, page):
            process_ids.append(pid)
            api, origin = LocalAPI(port), f"http://127.0.0.1:{port}"
            open_chat(context, page)
            self.no_browser_file_storage(page)
            self.assertIsNone(page.evaluate("sessionStorage.getItem('synthetic-profile-proof')"))
            self.other_thread(page, api, b, key)
            self.select(page, api, a)
            self.assertEqual(self.registry(api, a), [dict(request_id=request_id, task_id=key,
                                                         instruction=QUESTION, files=self.manifest(), received=1)])
            self.assertEqual(api.task(key), pending)
            resume = self.card(page, key).locator("[data-continue-batch]")
            expect(resume).to_be_visible()
            expect(page.locator("#chatResumeFiles")).to_be_hidden()
            expect(page.locator("#chatFiles li")).to_have_count(0)
            expect(page.locator("#prompt")).to_have_value("")
            self.assertEqual(posts, old_posts)
            resume.click()

            expect(page.locator("#chatResumeFiles")).to_be_visible()
            expect(page.locator("#chatResumeInstruction")).to_have_text(QUESTION)
            expect(page.locator("#chatResumeCount")).to_contain_text("本机已保存 1 / 3")
            submit = page.locator("#chatResumeSubmit")
            expect(submit).to_be_disabled()
            # The name matches the outstanding slot, but its bytes don't.
            self.choose(page, "#chatResumeAdd", ((FILES[1][0], "Date: 2026-03-01\n"),))
            expect(page.locator("#chatResumeStatus")).to_have_text(
                f"本次选择的第 1 份：「{FILES[1][0]}」的内容与尚未核对的原件不一致。"
                "请重选当时提交的原件。 本次 1 份未加入。")
            expect(page.locator("#chatResumeCount")).to_have_text("本机已保存 1 / 3 份 · 本页已核对 0 份")
            expect(page.locator("#chatResumeMissing li")).to_have_text(
                [f"第 {i} 份 · {name} · 待选择" for i, (name, _) in enumerate(FILES[1:], 2)])
            expect(submit).to_be_disabled()
            self.assertEqual(posts, old_posts)
            self.assertEqual(api.task(key), pending)

            self.choose(page, "#chatResumeAdd", (FILES[1],))
            expect(page.locator("#chatResumeCount")).to_contain_text("本页已核对 1 份")
            expect(submit).to_be_disabled()
            self.choose(page, "#chatResumeAdd", (FILES[2],))
            expect(submit).to_be_enabled()
            self.assertEqual(posts, old_posts)
            self.no_browser_file_storage(page)
            expected_uploads = [
                (f"/api/tasks/{key}/files", dict(event_id=f"{request_id}:{i}", filename=name,
                                                data=b64encode(text.encode()).decode()))
                for i, (name, text) in enumerate(FILES[1:], 1)
            ]
            if stale:
                # Another real tab confirms the same prefix, gets slot 1
                # committed, and disconnects before sending slot 2.
                interrupt = ":2"
                other = context.new_page()
                other.on("pageerror", lambda error: page_errors.append(str(error)))
                try:
                    other.goto(origin + "/assistant")
                    self.select(other, api, a)
                    self.card(other, key).locator("[data-continue-batch]").click()
                    self.choose(other, "#chatResumeAdd", FILES[1:])
                    expect(other.locator("#chatResumeSubmit")).to_be_enabled()
                    with other.expect_event("requestfailed", predicate=lambda req: req.url.endswith("/files"),
                                            timeout=15000):
                        other.locator("#chatResumeSubmit").click()
                    self.assertEqual(posts[len(old_posts):], expected_uploads)
                    self.assertEqual(api.task(key)["ready"], 2)
                    self.assertEqual(self.registry(api, a)[0]["received"], 2)
                finally:
                    other.close()
                    interrupt = None
                submit.click()
                expect(page.locator("#chatResumeStatus")).to_contain_text("原任务状态已变化")
                expect(submit).to_be_disabled()
                self.assertEqual(posts[len(old_posts):], expected_uploads)
                self.assertEqual(api.task(key)["ready"], 2)
                page.locator("#chatResumeCancel").click()
                expect(page.locator("#chatResumeFiles")).to_be_hidden()
                resume.click()
                expect(page.locator("#chatResumeCount")).to_contain_text("本机已保存 2 / 3")
                self.choose(page, "#chatResumeAdd", (FILES[2],))
                expect(submit).to_be_enabled()
                expected_uploads.append(expected_uploads[-1])
            submit.click()
            inline = self.inline(page, api, a, key)
            self.assertEqual(posts[len(old_posts):], expected_uploads)
            self.assertEqual([status for _, status, _ in receipts[old_receipt_count:]], [200, 200])
            self.other_thread(page, api, b, key)
            saved = self.workbench(page, origin, api, key)
            self.assertEqual(saved[0], inline)

        with previous.service(db, "") as (port, pid), client(chromium, 1280) as (context, page):
            process_ids.append(pid)
            api, origin = LocalAPI(port), f"http://127.0.0.1:{port}"
            open_chat(context, page)
            self.other_thread(page, api, b, key)
            self.assertEqual(self.inline(page, api, a, key), inline)
            self.assertEqual(self.workbench(page, origin, api, key), saved)
        self.assertEqual(len(set(process_ids)), 3)
        self.assertEqual([path for path, _ in posts if not "/sources/" in path],
                         [self.base(a) + "/attachment-batches", *[f"/api/tasks/{key}/files"] * (5 if stale else 4)])
        self.assertEqual((external, page_errors), ([], []))
        print("Chromium: one partial batch across three application/browser lifetimes; "
              "two exact missing sources submitted once, all originals and Markdown verified.", flush=True)


if __name__ == "__main__":
    main()
