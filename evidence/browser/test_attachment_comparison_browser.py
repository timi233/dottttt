"""Real Chromium: desktop exact comparison examples, originals, and export.

Run with CHROME pointing to an existing browser and PYTHONPATH=. inside a
loopback-only environment. Uses a disposable DB and synthetic files only.
"""
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from test_server import live


EXAMPLES = (
    ("使用中文例句", "这几份附件里的「负责人」和「截止日期」一致吗？哪份缺了？", "负责人", "截止日期"),
    ("使用英文例句", 'Are "Owner" and "Due date" consistent across the attachments?', "Owner", "Due date"),
)


class AttachmentComparisonChromium(TestCase):
    def test_bilingual_template_to_originals_and_export(self):
        executable = os.environ.get("CHROME")
        if not executable:
            self.skipTest("set CHROME to an existing Chromium executable")
        root = Path(self.enterContext(TemporaryDirectory()))
        provider = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no inference permitted")))
        port = self.enterContext(live(root / "synthetic.sqlite", model="synthetic-available"))
        chromium = self.enterContext(sync_playwright()).chromium
        browser = chromium.launch(executable_path=executable, args=[
            "--no-sandbox", "--no-proxy-server", "--disable-background-networking", "--disable-component-update",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
        self.addCleanup(browser.close)
        origin = f"http://127.0.0.1:{port}"
        context = browser.new_context(viewport={"width": 1280, "height": 900}, accept_downloads=True)
        self.addCleanup(context.close)
        page = context.new_page()
        errors, writes, external = [], [], []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def observe(req):
            if not req.url.startswith(origin + "/"):
                external.append(req.url)
            if req.method == "POST":
                writes.append(req.url.removeprefix(origin))

        page.on("request", observe)
        page.goto(origin + "/")
        expect(page.locator("#modeBadge")).to_have_text("本机模型 · synthetic-available")
        prompt = page.get_by_label("任务要求")
        start = page.get_by_role("button", name="创建任务")
        upload = page.get_by_role("button", name="添加所选文件")
        new = page.get_by_role("button", name="＋ 新任务")
        help_summary = page.get_by_text("只想从附件里找原文字段？", exact=True)
        help_summary.click()
        for width in (320, 390, 1280):
            page.set_viewport_size({"width": width, "height": 900})
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth===window.innerWidth"))
        for index, (label, example, owner, date) in enumerate(EXAMPLES):
            with self.subTest(language=label):
                insert = page.get_by_role("button", name=label, exact=True)
                if index:
                    new.click()
                    if not insert.is_visible():
                        help_summary.click()
                prompt.fill("Do not overwrite this work")
                insert.press("Enter")
                expect(prompt).to_have_value("Do not overwrite this work")
                expect(prompt).to_be_focused()
                expect(page.locator("#notice")).to_contain_text("未替换")
                prompt.fill("")
                page.locator("#textOnly").check()
                insert.press("Enter")
                expect(prompt).to_have_value(example)
                expect(prompt).to_be_focused()
                expect(page.locator("#textOnly")).not_to_be_checked()
                expect(page.locator("#countGroup")).to_be_visible()
                self.assertEqual(writes.count("/api/tasks"), index, "inserting must not create a task")

                data = [
                    ("inventory.txt", f"{owner}：ASPEN-512\r\n{date}：2029-03-08"),
                    ("transfer.log", f"Previous owner: JUNIPER-916\n{date}：2029-03-08"),
                    ("review.md", f"{owner}：ASPEN-512\n{date}：2029-09-14"),
                ]
                fixtures = [{"name": name, "mimeType": "text/plain", "buffer": original.encode("utf-8")}
                            for name, original in data]
                page.get_by_label("预计文件数（可选）").fill("3")
                start.click()
                expect(page.locator("#instruction")).to_have_text(example)
                picker = page.get_by_label("选择一份或多份，可分几次添加")
                expect(picker).to_be_enabled()
                picker.set_input_files(fixtures[:2])
                upload.click()
                expect(page.locator("#counts")).to_have_text("已就绪 2 / 3")
                expect(page.locator("#result")).to_be_hidden()
                expect(picker).to_be_enabled()
                picker.set_input_files(fixtures[2:])
                upload.click()
                expect(page.locator("#state")).to_have_text("已完成")
                expect(page.locator("#hint")).to_have_text("原文字段核对 · 未调用模型")
                result = page.locator("#result")
                body = result.text_content()
                self.assertIn(f"{owner}：证据不全，不能判定一致。", body)
                self.assertIn("附件 2 · transfer.log：缺少精确字段", body)
                self.assertIn(f"{date}：原文值有冲突，不代选。", body)
                for i, ((name, original), group) in enumerate(zip(data, (1, 1, 2)), 1):
                    raw = original.encode("utf-8")
                    offset = raw.index(b"\n") + 1
                    self.assertIn(f"附件 {i} · {name} · 第 2 行 · UTF-8 字节 [{offset},{len(raw)})：值组 {group}", body)
                    self.assertIn(f"附件 {i} · {name} · SHA-256：{sha256(raw).hexdigest()}", body)
                for _, original in data:
                    for row in original.splitlines():
                        self.assertNotIn(row, body, "do not surface rejected values as answers")

                page.get_by_text("原始附件（留存 SHA-256）", exact=True).click()
                for name, raw in fixtures_as_pairs(fixtures):
                    expect(page.locator("#sources")).to_contain_text(sha256(raw).hexdigest())
                    page.get_by_role("button", name="查看原文：" + name, exact=True).click()
                    expect(page.locator("#sourceName")).to_have_text(name)
                    expect(page.locator("#sourceStatus")).to_have_text("已核对原始字节的 SHA-256。")
                    self.assertEqual(page.locator("#sourceBody").text_content(), raw.decode("utf-8"))
                    page.get_by_role("button", name="关闭原文", exact=True).click()

                with page.expect_download() as pending:
                    page.get_by_role("link", name="下载结果与来源（Markdown）").click()
                download = pending.value
                self.assertIsNone(download.failure())
                self.assertIn(body, Path(download.path()).read_bytes().decode("utf-8"))
                provider.assert_not_called()
        self.assertEqual(sum(w.endswith("/files") for w in writes), 6)
        self.assertEqual(errors, [])
        self.assertEqual(external, [])
        print(f"PASS Chromium {browser.version}: two language templates, each 3 uploads, missing/ambiguous, "
              "six verified originals, two exact exports, zero model calls.", flush=True)


def fixtures_as_pairs(files):
    return ((file["name"], file["buffer"]) for file in files)


if __name__ == "__main__":
    main()
