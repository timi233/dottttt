"""Run with CHROME and DOT_TEST_PARENT_NETNS in a fresh loopback-only Linux namespace:
python -B -m unittest -v evidence.browser.test_chronology_browser

Synthetic desktop Workbench inputs; no model, mobile transport or device certification.
The order, winners, refusal reasons and witness lines are hand-labelled independently.
"""
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from desktop import LocalAPI, details
from evidence.mobile.test_outbound_owner_process_ipc import _isolated
from server import ThreadingHTTPServer
from test_server import live


# Same names, different bytes; the latest date is NOT the highest version.
NAMES = ("交接.txt", "交接.txt", "记录.log")
DOCS = (
    "\ufeff负责人：松柏\r\n日期：2024-02-29\r\n版本号：v1.10\r\n",
    "Date: 2025-01-01\nVersion: 1.2\n负责人：山茶",
    "负责人：荷花\n备注：DO-NOT-ASSUME-APPROVAL 2099-12-31\n日期：2023-12-31\n版本：1.9\n",
)


@dataclass(frozen=True)
class Case:
    question: str
    kind: str
    docs: tuple = DOCS
    order: tuple = ()  # one-based manifest IDs, not filename or upload timestamps
    lines: tuple = ()  # witness line in each file in MANIFEST order
    summary: tuple = ()
    reason: str = ""  # rejection in last file


CASES = (
    Case("按日期排列这些附件", "日期", DOCS, (3, 1, 2), (2, 1, 3),
         ("2023-12-31：附件 3", "2024-02-29：附件 1", "2025-01-01：附件 2")),
    Case("Which attachment has the highest version?", "版本", DOCS, (2, 3, 1), (3, 2, 4),
         ("1.2：附件 2", "1.9：附件 3", "v1.10：附件 1")),
    Case("哪份附件的日期最晚？", "日期", DOCS[:2] + ("Date: 2025-01-01\nVersion: 5.4",),
         (1, 2, 3), (2, 1, 1), ("2024-02-29：附件 1", "2025-01-01：附件 2、附件 3（并列）")),
    Case("Sort attachments by date", "拒绝", DOCS[:2] + ("Date: 2025-02-29",), reason="第 1 行的值为空或格式无效"),
    Case("按日期排序", "拒绝", DOCS[:2] + ("备注：Date: 2099-12-31\n截止日期：2026-01-01",), reason="字段缺失"),
    Case("按日期排序", "拒绝", DOCS[:2] + ("Date: 2024-01-01\n" + "Note: padding\n" * 2050
                                         + "Date: 2026-01-01",), reason="第 1 行和第 2052 行的值冲突"),
    Case("按版本号排序", "拒绝", DOCS[:2] + ("版本：1.12\n版本号：1.13",), reason="第 1 行和第 2 行的值冲突"),
    Case("Compare attachment versions", "拒绝", DOCS[:2] + ("Version: 1.12-rc",), reason="第 1 行的值为空或格式无效"),
    Case("哪份才是正式版？", "不下结论"),
    Case("Which version should I deploy?", "不下结论"),
    Case("请总结这些附件的内容并找出差异", "不下结论"),
    Case("这三份附件的负责人分别是谁？", "逐份"),
)


class ChronologyBrowser(TestCase):
    def submit(self, page, case):
        page.locator("#new").click()
        page.locator("#prompt").fill(case.question)
        page.locator("#count").fill("3")
        page.locator("#create").click()
        # #instruction can still match the hidden prior task during create when
        # two adjacent prompts are identical. Wait for the new empty manifest.
        expect(page.locator("#counts")).to_have_text("已就绪 0 / 3")
        expect(page.locator("#instruction")).to_have_text(case.question)
        picker = page.locator("#picker")
        uploads = [dict(name=name, mimeType="text/plain", buffer=body.encode())
                   for name, body in zip(NAMES, case.docs)]
        for chunk in (uploads[:2], uploads[2:]):
            expect(picker).to_be_enabled()
            picker.set_input_files(chunk)
            page.locator("#upload").click()
            if len(chunk) == 2:
                expect(page.locator("#counts")).to_have_text("已就绪 2 / 3")
                for control in ("#result", "#downloadResult", "#withheldNote", "#hashes"):
                    expect(page.locator(control)).to_be_hidden()
                self.provider.assert_not_called()

    def check_answer(self, case, text):
        self.assertNotIn("2099-12-31", text)
        self.assertNotIn("DO-NOT-ASSUME-APPROVAL", text)
        if case.kind == "不下结论":
            self.assertIn("尚不能核实", text)
            for token in ("2025-01-01", "1.10", "松柏", "日期顺序", "版本顺序"):
                self.assertNotIn(token, text)
        elif case.kind == "逐份":
            self.assertEqual(text.partition("\n\n")[0].splitlines(), [
                "逐份核对「负责人」：3 份中 3 份有可核对的值。", "附件 1：松柏", "附件 2：山茶", "附件 3：荷花"])
        elif case.kind == "拒绝":
            self.assertTrue(text.startswith("未排序"), text)
            third = sha256(case.docs[2].encode()).hexdigest()
            self.assertIn(f"附件 3 · 记录.log：{case.reason}\nSHA-256：{third}", text)
            for token in ("最晚日期", "最高版本", "原文：", "日期顺序", "版本顺序"):
                self.assertNotIn(token, text)
        else:
            title, winner = (("日期顺序（从早到晚）", "最晚日期") if case.kind == "日期"
                             else ("版本顺序（从低到高）", "最高版本"))
            self.assertTrue(text.startswith(title), text)
            lines = text.partition("\n\n")[0].splitlines()
            self.assertEqual(lines[1:-1], list(case.summary))
            self.assertEqual(lines[-1], f"{winner} · {case.summary[-1]}")
            self.assertIn("不判断哪份有效或应以哪份为准", text)
            self.assertEqual(text.count("原文："), 3)
            position = 0
            for n in case.order:
                i = n - 1
                body, line = case.docs[i], case.lines[i]
                quote = body.removeprefix("\ufeff").splitlines()[line - 1]
                raw = body.encode()
                left = raw.index(quote.encode())
                right = left + len(quote.encode())
                for token in (f"附件 {n} · {NAMES[i]} · 第 {line} 行 · UTF-8 字节 [{left},{right})",
                              "原文：" + quote, "SHA-256：" + sha256(raw).hexdigest()):
                    position = text.index(token, position) + len(token)

    def check_result(self, page, api, case):
        # Allow more than two 2.5s UI poll cycles under concurrent CI load.
        expect(page.locator("#state")).to_have_text("已完成", timeout=15000)
        expect(page.locator("#instruction")).to_have_text(case.question)
        expect(page.locator("#counts")).to_have_text("已就绪 3 / 3")
        download = page.locator("#downloadResult")
        key = download.get_attribute("href").split("/")[-2]
        row = api.task(key)
        result = row["result"]
        withheld = case.kind == "不下结论"
        self.assertEqual(result["mode"], "attachment-withheld" if withheld else "literal-fields")
        manifest = [{"filename": name, "sha256": sha256(body.encode()).hexdigest()}
                    for name, body in zip(NAMES, case.docs)]
        self.assertEqual(result["files"], manifest)
        self.assertEqual(page.locator("#sources li span").all_text_contents(),
                         [f"{item['filename']} · {item['sha256']}" for item in manifest])
        expect(page.locator("#result")).to_be_visible(visible=not withheld)
        expect(page.locator("#withheldNote")).to_be_visible(visible=withheld)
        expect(page.locator("#draftNote")).to_be_hidden()
        expect(page.locator("#sourcePreview")).to_be_hidden()
        label = "附件问答 · 未给出结论" if withheld else "原文字段核对 · 未调用模型"
        expect(page.locator("#hint")).to_have_text(label)
        text = page.locator("#withheldNote" if withheld else "#result").text_content()
        self.assertEqual(text, result["text"])
        self.check_answer(case, text)
        with page.expect_download() as event:
            download.click()
        self.assertIsNone(event.value.failure())
        raw = Path(event.value.path()).read_bytes()
        for rendered in (raw.decode(), details(row)):
            self.assertIn(label, rendered)
            self.assertIn(text, rendered)
            self.assertNotIn("DO-NOT-ASSUME-APPROVAL", rendered)
            for file in manifest:
                self.assertIn(file["sha256"], rendered)
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
        self.provider.assert_not_called()
        return key, text, raw

    def test_three_file_scope_rank_refuse_and_reopen(self):
        if not os.environ.get("CHROME"):
            self.skipTest("provide CHROME in a loopback-only namespace")
        self.assertTrue(_isolated(), "fresh loopback-only namespace required")
        self.provider = self.enterContext(patch("server.ask_model", side_effect=AssertionError("provider invoked")))
        db = Path(self.enterContext(TemporaryDirectory())) / "chronology.sqlite"
        chromium = self.enterContext(sync_playwright()).chromium
        browser = chromium.launch(executable_path=os.environ["CHROME"], args=[
            "--no-sandbox", "--no-proxy-server", "--disable-background-networking", "--disable-component-update",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
        self.addCleanup(browser.close)
        context = browser.new_context(accept_downloads=True)
        self.addCleanup(context.close)
        page = context.new_page()
        errors, external, reads, saved = [], [], [], {}
        page.on("pageerror", lambda error: errors.append(str(error)))

        def restrict(route):
            url = route.request.url
            if not url.startswith(origin + "/"):
                external.append(url)
                return route.abort()
            if "/sources/" in url:
                reads.append((route.request.method, url))
            route.continue_()

        context.route("**/*", restrict)
        expected_reads = []
        for model in ("synthetic", None):
            with live(db, model=model, http_server=ThreadingHTTPServer) as port:
                api = LocalAPI(port)
                origin = f"http://127.0.0.1:{port}"
                page.goto(origin + "/")
                expect(page.locator("#modeBadge")).to_have_text("本机模型 · synthetic" if model else "本机 · 离线核对")
                for index, case in enumerate(CASES):
                    with self.subTest(case=index, question=case.question, restart=not model):
                        page.set_viewport_size({"width": (320, 390, 1280)[index % 3], "height": 780})
                        if model:
                            self.submit(page, case)
                            saved[index] = self.check_result(page, api, case)
                        elif index in saved:
                            key = saved[index][0]
                            page.goto("about:blank")
                            page.goto(origin + "/#task=" + key)
                            self.assertEqual(self.check_result(page, api, case), saved[index])
                            if case.kind != "不下结论":
                                page.locator("#hashes summary").click()
                            # Original manifest IDs remain stable, even after ranking two files named alike.
                            for i in (2, 0, 1):
                                self.assertEqual(reads, expected_reads)
                                page.locator("#sources button").nth(i).click()
                                expect(page.locator("#sourceStatus")).to_have_text("已核对原始字节的 SHA-256。")
                                expected_reads.append(("POST", f"{origin}/api/tasks/{key}/sources/{i}"))
                                self.assertEqual(reads, expected_reads)
                                self.assertEqual(page.locator("#sourceBody").text_content(),
                                                 case.docs[i].removeprefix("\ufeff"))
                                page.locator("#sourceClose").click()
                                expect(page.locator("#sourceBody")).to_have_text("")
                        self.assertEqual(reads, expected_reads)
                self.assertEqual(len(api.tasks()), len(CASES))
                page.goto("about:blank")
        self.provider.assert_not_called()
        self.assertEqual((errors, external), ([], []))
        self.assertEqual(len(reads), 3 * len(saved))
        if len(saved) == len(CASES):
            print(f"Chromium {browser.version}: {len(saved)} three-file results reopened, "
                  f"{len(reads)} explicit source reads; no provider call.", flush=True)


if __name__ == "__main__":
    main()
