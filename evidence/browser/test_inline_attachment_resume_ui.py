"""Real Chromium verification of scoped desktop attachment recovery."""
from base64 import b64encode
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from desktop import LocalAPI
from test_task_alerts import running_service


@skipUnless(os.environ.get("CHROME"), "set CHROME in an isolated loopback-only environment")
class InlineAttachmentResumeUi(TestCase):
    def test_recovery_keeps_original_scope_and_reconciles_a_lost_receipt(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        provider = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no model")))
        api = LocalAPI(self.enterContext(running_service(folder / "tasks.sqlite", model=None)))
        origin = f"http://127.0.0.1:{api.port}"
        a = api.request("/api/assistant/threads", {"title": "同名会话"})["id"]
        b = api.request("/api/assistant/threads", {"title": "同名会话"})["id"]
        sources = (
            ("甲.txt", "日期：2025-09-11".encode()),
            ("乙.txt", "日期：2026-02-03".encode()),
            ("丙.log", "Date: 2024-10-18".encode()),
        )
        question = "按日期排列这些附件"
        request_id = "7" * 32
        registration = {"request_id": request_id, "instruction": question, "expected": len(sources), "files": [
            {"filename": name, "sha256": sha256(raw).hexdigest()} for name, raw in sources]}
        ack = api.request(f"/api/assistant/threads/{a}/attachment-batches", registration, source_preview=True)
        batch = ack["batch_id"]
        path = f"/api/tasks/{batch}/files"
        n, raw = sources[0]
        api.request(path, {"event_id": request_id + ":0", "filename": n, "data": b64encode(raw).decode()})

        browser = self.enterContext(sync_playwright()).chromium.launch(
            executable_path=os.environ["CHROME"],
            args=["--no-sandbox", "--no-proxy-server", "--disable-background-networking",
                  "--disable-component-update", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"])
        self.addCleanup(browser.close)
        page = browser.new_page(viewport={"width": 320, "height": 720})
        posts, errors = [], []
        page.on("pageerror", lambda err: errors.append(str(err)))
        drop = True

        def loopback(route):
            nonlocal drop
            req = route.request
            if not req.url.startswith(origin + "/"):
                errors.append(req.url)
                return route.abort()
            if req.method != "POST":
                return route.continue_()
            posts.append((req.url.removeprefix(origin), req.post_data_json))
            if drop and req.url == origin + path:
                drop = False
                response = route.fetch()
                self.assertEqual(response.status, 200)
                return route.abort("failed")
            return route.continue_()

        page.route("**/*", loopback)
        page.goto(origin + "/assistant")
        node = page.locator
        card = node(f'[data-inline-batch="{batch}"]')
        open_resume = card.locator("[data-continue-batch]")
        picker = node("#chatResumeAdd")
        submit = node("#chatResumeSubmit")

        def select(tid):
            thread = node(f'#threads [data-thread-id="{tid}"]')
            thread.click()
            expect(thread).to_have_attribute("aria-current", "true")

        def pick(name, data):
            with page.expect_file_chooser() as event:
                picker.click()
            event.value.set_files(dict(name=name, mimeType="text/plain", buffer=data))

        select(a)
        expect(card).to_contain_text("本机已保存 1 / 3 份")
        expect(node("#chatResumeFiles")).to_be_hidden()
        expect(open_resume).to_be_enabled()
        open_resume.click()
        expect(node("#chatResumeInstruction")).to_have_text(question)
        expect(node("#chatResumeMissing li")).to_have_count(2)
        expect(submit).to_be_disabled()
        pick(sources[2][0], sources[2][1])
        expect(node("#chatResumeMissing li").nth(1)).to_contain_text("已核对")
        expect(node("#chatResumeMissing li").first).to_contain_text("待选择")
        expect(submit).to_be_disabled()
        pick("乙.txt", b"not original")
        expect(node("#chatResumeStatus")).to_contain_text("与尚未核对的原件不一致")
        expect(node("#chatResumeMissing li").nth(1)).to_contain_text("已核对")
        self.assertEqual(posts, [])
        self.assertEqual(api.task(batch)["ready"], 1)

        pick(*sources[1])
        expect(node("#chatResumeMissing li").first).to_contain_text("已核对")
        select(b)
        expect(card).to_have_count(0)
        expect(node("#chatResumeFiles")).to_be_hidden()
        expect(node("#chatResumeInstruction")).to_have_text("")
        expect(node("#chatResumeCount")).to_have_text("")
        select(a)
        open_resume.click()
        expect(node("#chatResumeMissing li").first).to_contain_text("待选择")
        pick(*sources[1])
        pick(*sources[2])
        expect(submit).to_be_enabled()
        self.assertEqual(posts, [])
        for width in (320, 390, 1280):
            page.set_viewport_size({"width": width, "height": 720})
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            if width < 650:
                for action in (submit, node("#chatResumeCancel")):
                    self.assertGreaterEqual(action.bounding_box()["height"], 44)

        submit.click()
        expect(node("#chatResumeStatus")).to_contain_text("暂未确认")
        expect(submit).to_have_text("重试续传")
        self.assertEqual(api.task(batch)["ready"], 2)
        submit.click()
        expect(node("#notice")).to_contain_text("原附件任务已收齐")
        expect(card.locator(".inline-task-result")).to_contain_text("最晚日期 · 2026-02-03")
        self.assertEqual(posts, [
            (path, {"event_id": request_id + f":{i}", "filename": name, "data": b64encode(data).decode()})
            for i, (name, data) in enumerate(sources) if i > 0])
        self.assertEqual(len(api.tasks()), 1)
        self.assertEqual(errors, [])
        provider.assert_not_called()
