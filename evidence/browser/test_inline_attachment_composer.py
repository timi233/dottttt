"""Actual Chromium Workbench-backed chat composer; no device or real provider."""
from base64 import b64decode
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
class InlineAttachmentComposer(TestCase):
    def test_selection_scope_positive_send_and_uncertain_receipt(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        provider = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no model")))
        api = LocalAPI(self.enterContext(running_service(folder / "tasks.sqlite", model=None)))
        origin = f"http://127.0.0.1:{api.port}"
        browser = self.enterContext(sync_playwright()).chromium.launch(
            executable_path=os.environ["CHROME"],
            args=["--no-sandbox", "--no-proxy-server", "--disable-background-networking",
                  "--disable-component-update", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"])
        self.addCleanup(browser.close)
        page = browser.new_page(viewport={"width": 320, "height": 740})
        errors, registers, uploads = [], [], []
        withhold_receipt = True
        page.on("pageerror", lambda error: errors.append(str(error)))

        def route_local(route):
            nonlocal withhold_receipt
            req = route.request
            if not req.url.startswith(origin + "/"):
                errors.append(req.url)
                return route.abort()
            if req.method == "POST":
                if req.url.endswith("/attachment-batches"):
                    registers.append((req.url, req.post_data_json))
                if req.url.endswith("/files") and "/api/tasks/" in req.url:
                    uploads.append((req.url, req.post_data_json))
                    if withhold_receipt:
                        withhold_receipt = False
                        response = route.fetch()
                        self.assertEqual(response.status, 200)
                        doc = response.json()
                        doc["files"][0]["sha256"] = "0" * 64
                        return route.fulfill(status=200, json=doc)
            route.continue_()

        page.route("**/*", route_local)
        page.goto(origin + "/assistant")
        node = page.locator
        prompt, add, send = node("#prompt"), node("#chatAddFiles"), node("#send")
        retry = node("#chatRetryFiles")

        def new_thread(title):
            node("#title").fill(title)
            node("#newForm button").click()
            expect(node("#chatTitle")).to_have_text(title)
            expect(add).to_be_enabled()

        def pick(*files):
            with page.expect_file_chooser() as event:
                add.click()
            event.value.set_files([dict(name=n, mimeType="text/plain", buffer=b) for n, b in files])

        def switch(title):
            page.get_by_role("button", name=title, exact=True).click()
            expect(node("#chatTitle")).to_have_text(title)

        expect(add).to_be_disabled()
        new_thread("附件原会话")
        new_thread("隔离对照")
        switch("附件原会话")
        docs = (
            ("版本1.txt", "版本号：1.2\n负责人：青竹".encode()),
            ("版本2.txt", "版本号：1.10\n负责人：晴岚".encode()),
        )
        sample = "按版本比较这些附件的「负责人」"
        prompt.fill(sample)
        pick(("草稿.pdf", b"invalid"))
        expect(node("#notice")).to_contain_text("本次未添加")
        expect(node("#chatFiles li")).to_have_count(0)
        pick(*((f"too-many-{i}.txt", b"invalid") for i in range(9)))
        expect(node("#notice")).to_contain_text("最多 8 份")
        pick(docs[0])
        pick(docs[1])
        pick(("移除.txt", b"unused"))
        page.get_by_role("button", name="移除附件 3：移除.txt").click()
        expect(node("#chatFiles li")).to_have_count(2)
        expect(send).to_have_text("发送附件任务")
        prompt.press("Control+Enter")
        expect(node("#chatFileStatus")).to_contain_text("确认")
        self.assertEqual(registers, [])
        self.assertEqual(api.tasks(), [])

        for width in (320, 390, 430, 1280):
            page.set_viewport_size({"width": width, "height": 740})
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            if width < 650:
                for target in (add, send, node("#chatFiles button").first):
                    self.assertGreaterEqual(target.bounding_box()["height"], 44)
        page.set_viewport_size({"width": 320, "height": 740})

        switch("隔离对照")
        expect(prompt).to_have_value("")
        expect(node("#chatFiles li")).to_have_count(0)
        prompt.fill("保留在对照会话的普通草稿")
        switch("附件原会话")
        expect(prompt).to_have_value(sample)
        expect(node("#chatFiles li")).to_have_count(2)
        send.click()
        expect(retry).to_be_enabled()
        expect(node("#chatFileStatus")).to_contain_text("未确认收齐")
        expect(prompt).to_have_attribute("readonly", "")
        expect(node("#linkedTaskList")).to_contain_text("附件尚未收齐")
        self.assertEqual(len(registers), 1)
        self.assertEqual(len(uploads), 1)
        self.assertEqual(registers[0][1]["files"], [
            {"filename": n, "sha256": sha256(b).hexdigest()} for n, b in docs])
        batch_id = api.tasks()[0]["batch_id"]
        card = node(f'[data-inline-batch="{batch_id}"]')
        expect(card.locator("a")).to_have_count(0)
        self.assertEqual(api.task(batch_id)["ready"], 1)

        switch("隔离对照")
        expect(prompt).to_have_value("保留在对照会话的普通草稿")
        expect(retry).to_be_hidden()
        expect(card).to_have_count(0)
        self.assertEqual(len(registers), 1)
        switch("附件原会话")
        expect(prompt).to_have_value(sample)
        retry.click()
        expect(node("#notice")).to_contain_text("附件已收齐")
        expect(card.locator(".inline-task-result")).to_contain_text("1.2 → 1.10：变化")
        expect(node("#chatFiles li")).to_have_count(0)
        expect(prompt).to_have_value("")
        self.assertEqual(len(registers), 2)
        self.assertEqual(registers[0], registers[1])
        self.assertEqual(len(uploads), 3)
        self.assertEqual(uploads[0], uploads[1])
        reqid = registers[0][1]["request_id"]
        for index, (url, body) in enumerate(uploads[1:]):
            self.assertTrue(url.endswith(f"/api/tasks/{batch_id}/files"))
            self.assertEqual(body["event_id"], f"{reqid}:{index}")
            self.assertEqual((body["filename"], b64decode(body["data"])), docs[index])

        page.reload()
        expect(card.locator(".inline-task-result")).to_contain_text("1.2 → 1.10：变化")
        expect(card.get_by_role("link", name="原件与导出")).to_have_attribute("href", f"/#task={batch_id}")
        switch("隔离对照")
        expect(card).to_have_count(0)
        self.assertEqual(len(api.tasks()), 1)
        self.assertFalse(page.evaluate("JSON.stringify({...localStorage,...sessionStorage}).includes('版本1.txt')"))
        self.assertEqual(errors, [])
        provider.assert_not_called()

    def test_word_and_text_stay_in_chat_and_resume_the_original_last_word(self):
        from test_docx_evidence import document

        folder = Path(self.enterContext(TemporaryDirectory()))
        provider = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no model")))
        api = LocalAPI(self.enterContext(running_service(folder / "chat.sqlite", model=None)))
        owner = api.request("/api/assistant/threads", {"title": "正文版本核对"})["id"]
        origin = f"http://127.0.0.1:{api.port}"
        browser = self.enterContext(sync_playwright()).chromium.launch(executable_path=os.environ["CHROME"],
            args=["--no-sandbox", "--no-proxy-server", "--disable-background-networking",
                  "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"])
        self.addCleanup(browser.close)
        page = browser.new_page(viewport={"width": 390, "height": 790})
        posts, errors = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        interrupted = False

        def local_only(route):
            nonlocal interrupted
            req = route.request
            if not req.url.startswith(origin + "/"):
                errors.append(req.url)
                return route.abort()
            if req.method == "POST":
                posts.append((req.url, req.post_data_json))
                if req.url.endswith("/files") and req.post_data_json["event_id"].endswith(":2") and not interrupted:
                    interrupted = True
                    return route.abort()
            route.continue_()

        page.route("**/*", local_only)
        page.goto(origin + "/assistant")
        node = page.locator
        node(f'#threads [data-thread-id="{owner}"]').click()
        sources = [
            {"name": "同名.docx", "mimeType": "application/octet-stream", "buffer": document("版本：1.0", "负责人：甲")},
            {"name": "变更.txt", "mimeType": "text/plain", "buffer": "版本：1.1\n负责人：乙".encode()},
            {"name": "同名.docx", "mimeType": "application/octet-stream", "buffer": document("版本：1.2", "负责人：丙")},
        ]

        def pick(button, files):
            with page.expect_file_chooser() as chooser:
                node(button).click()
            chooser.value.set_files(files)

        expect(node("#chatFilePicker")).to_have_attribute("accept", ".txt,.md,.csv,.tsv,.json,.log,.xlsx,.docx")
        pick("#chatAddFiles", [sources[0], {**sources[1], "name": "不支持.docm"}])
        expect(node("#notice")).to_contain_text("本次未添加")
        expect(node("#chatFiles li")).to_have_count(0)
        pick("#chatAddFiles", sources)
        expect(node("#chatFiles li")).to_have_count(3)
        expect(node("#chatFileStatus")).to_contain_text("按版本比较")
        node("#prompt").fill("按版本比较这些附件的「负责人」")
        self.assertEqual(posts, [])
        node("#send").click()
        expect(node("#chatRetryFiles")).to_be_enabled()
        self.assertTrue(interrupted)
        batch = api.tasks()[0]["batch_id"]
        self.assertEqual(api.task(batch)["ready"], 2)
        page.reload()
        card = node(f'[data-inline-batch="{batch}"]')
        card.get_by_role("button", name="继续上传").click()
        expect(node("#chatResumePicker")).to_have_attribute("accept", ".txt,.md,.csv,.tsv,.json,.log,.xlsx,.docx")
        before_rejected_pick = api.task(batch)
        posts_before_rejected_pick = list(posts)
        pick("#chatResumeAdd", [sources[0]])
        expect(node("#chatResumeStatus")).to_have_text(
            "本次选择的第 1 份：「同名.docx」的内容与尚未核对的原件不一致。"
            "原清单第 1 份已保存，不必重选。 本次 1 份未加入。")
        expect(node("#chatResumeCount")).to_have_text("本机已保存 2 / 3 份 · 本页已核对 0 份")
        expect(node("#chatResumeMissing li")).to_have_text(["第 3 份 · 同名.docx · 待选择"])
        expect(node("#chatResumeSubmit")).to_be_disabled()
        self.assertEqual(posts, posts_before_rejected_pick)
        self.assertEqual(api.task(batch), before_rejected_pick)
        pick("#chatResumeAdd", [sources[2]])
        expect(node("#chatResumeMissing li")).to_have_text(["第 3 份 · 同名.docx · 已核对"])
        self.assertEqual(posts, posts_before_rejected_pick)
        node("#chatResumeSubmit").click()
        expect(card.locator(".inline-task-result")).to_contain_text("负责人")
        self.assertEqual(page.url, origin + "/assistant")
        # Resume sends just the interrupted slot, with exactly the same event ID and bytes.
        upload = posts_before_rejected_pick[-1]
        self.assertEqual(upload[0], origin + f"/api/tasks/{batch}/files")
        self.assertEqual(upload[1]["event_id"], posts_before_rejected_pick[0][1]["request_id"] + ":2")
        self.assertEqual((upload[1]["filename"], b64decode(upload[1]["data"])),
                         (sources[2]["name"], sources[2]["buffer"]))
        self.assertEqual(posts[len(posts_before_rejected_pick):], [upload])
        self.assertEqual([f["sha256"] for f in api.task(batch)["result"]["files"]],
                         [sha256(f["buffer"]).hexdigest() for f in sources])
        self.assertEqual(len(api.tasks()), 1)
        self.assertFalse(errors)
        provider.assert_not_called()
