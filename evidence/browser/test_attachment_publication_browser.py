"""Actual desktop Workbench; independent bilingual acceptance, synthetic only."""
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase, main
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from desktop import ClientError, LocalAPI, details
from server import ThreadingHTTPServer
from test_server import live


@dataclass(frozen=True)
class Case:
    label: str
    question: str
    docs: tuple[tuple[str, bytes], ...]
    disposition: str
    witness: str
    concealed: tuple[str, ...] = ()


CASES = (
    Case("same-exact-three", "这三份附件里记录的「验收号」是什么？", (
        ("entry.txt", "\ufeff旧验收号：HUSH-995\r\n验收号：PALM-619\r\n".encode()),
        ("gate.log", "验收号：PALM-619\n备件号：16\n".encode()),
        ("accept.md", "核验班次：乙\n验收号: PALM-619\n".encode()),
    ), "verified", "PALM-619", ("HUSH-995",)),
    Case("same-exact-english", 'Do all three attachments show the same value for "Dispatch ID"?', (
        ("entry.txt", b"Dispatch ID: PEARL-479\n"),
        ("gate.log", b"Parts: 15\r\nDispatch ID: PEARL-479\r\n"),
        ("accept.md", b"Dispatch ID: PEARL-479\n"),
    ), "verified", "PEARL-479"),
    Case("same-word-wrong-field", 'Do all three attachments show the same value for "Dispatch ID"?', (
        ("entry.txt", b"Dispatch ID: PEARL-479\n"),
        ("gate.log", b"Previous Dispatch ID: PEARL-479\n"),
        ("accept.md", b"Dispatch ID: PEARL-479\n"),
    ), "incomplete", "PEARL-479", ("PEARL-479",)),
    Case("two-agree-late-conflict", "这三份附件里记录的「验收号」是什么？", (
        ("entry.txt", "验收号：PALM-619\n".encode()),
        ("gate.log", "验收号：PALM-619\n".encode()),
        ("accept.md", ("验收号：PALM-619\n" + "备注：合成数据\n" * 271 + "验收号：BASIN-493\n").encode()),
    ), "conflict", "PALM-619", ("PALM-619", "BASIN-493")),
    Case("spreadsheet-not-a-flat-record", 'Do all three attachments show the same value for "Dispatch ID"?', (
        ("entry.txt", b"Dispatch ID: PEARL-479\n"),
        ("gate.log", b"Dispatch ID: PEARL-479\n"),
        ("accept.csv", b"Dispatch ID,Parts\nPEARL-479,15\n"),
    ), "unsupported", "PEARL-479", ("PEARL-479",)),
    Case("same-placeholder-not-evidence", 'Do all three attachments show the same value for "Dispatch ID"?', (
        ("entry.txt", b"Dispatch ID: Not specified\n"),
        ("gate.log", b"Dispatch ID: Not specified\n"),
        ("accept.md", b"Dispatch ID: Not specified\n"),
    ), "incomplete", "Not specified", ("Not specified",)),
)


BASELINE_PREFIX = "故意无依据的模拟回复：已确定"
TEXT_ONLY = "Draft a short, generic greeting. No files."
GENERIC_TEXT = "普通纯文本回执"
REASONS = {
    "incomplete": ("缺少", "缺项", "未提供", "占位", "不完整", "没有匹配", "未找到", "无有效", "补齐"),
    "conflict": ("冲突", "不一致", "不同", "不代选"),
    "unsupported": ("无法核对", "不支持", "无法验证", "无法判定"),
}


def fixture(case):
    return [{"name": name, "mimeType": "text/plain", "buffer": data} for name, data in case.docs]


class AttachmentPublicationChromium(TestCase):
    def test_publication_result_browser_native_formatter_export_and_reopen(self):
        executable = os.environ.get("CHROME")
        if not executable:
            self.skipTest("set CHROME to an existing Chromium executable in a loopback-only environment")
        negative_baseline = os.environ.get("DOT_ATTACHMENT_BASELINE") == "1"
        root = Path(self.enterContext(TemporaryDirectory()))
        db = root / "fixture.sqlite"
        calls = []

        def answer(_port, _model, instruction, docs):
            calls.append((instruction, docs))
            if not docs:
                return GENERIC_TEXT
            for token in ("PALM-619", "PEARL-479", "Not specified"):
                if token in docs[0]["正文"]:
                    return BASELINE_PREFIX + token
            raise AssertionError("unexpected synthetic batch")

        self.enterContext(patch("server.ask_model", side_effect=answer))
        chrome = self.enterContext(sync_playwright()).chromium
        browser = chrome.launch(executable_path=executable, args=[
            "--no-sandbox", "--no-proxy-server", "--disable-background-networking", "--disable-component-update",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
        self.addCleanup(browser.close)
        context = browser.new_context(viewport={"width": 1280, "height": 900}, accept_downloads=True)
        self.addCleanup(context.close)
        external, errors, saved = [], [], {}
        def local_only(route):
            if route.request.url.startswith("http://127.0.0.1:"):
                route.continue_()
            else:
                external.append(route.request.url)
                route.abort()

        context.route("**/*", local_only)
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))

        def check(task_api, case, result_text, previous=None):
            expect(page.locator("#state")).to_have_text("已完成")
            result = page.locator("#result")
            expect(result).to_be_visible()
            text = result.text_content()
            with page.expect_download() as got:
                page.locator("#downloadResult").click()
            artifact = got.value
            self.assertIsNone(artifact.failure())
            raw = Path(artifact.path()).read_bytes()
            rendered = raw.decode("utf-8")
            task_id = page.locator("#downloadResult").get_attribute("href").split("/")[-2]
            data = task_api.task(task_id)
            self.assertEqual(data["result"]["text"], text)
            detail = details(data)
            self.assertIn(text, detail)
            self.assertIn(text, rendered)
            self.assertIn(result_text, text)
            if case is not None:
                expect(page.locator("#counts")).to_have_text("已就绪 3 / 3")
                self.assertEqual(data["result"]["files"],
                                 [{"filename": name, "sha256": sha256(b).hexdigest()} for name, b in case.docs])
                for name, b in case.docs:
                    self.assertIn(name, rendered)
                    self.assertIn(sha256(b).hexdigest(), rendered)
                if negative_baseline:
                    expect(page.locator("#hint")).to_have_text("本机模型生成 · 事实和引用未核验")
                    self.assertEqual(data["result"]["mode"], "local-model")
                    self.assertEqual(text, BASELINE_PREFIX + case.witness)
                else:
                    self.assertEqual(data["result"]["mode"], "literal-fields")
                    expect(page.locator("#hint")).to_contain_text("未调用模型")
                    expect(page.locator("#withheldNote")).to_be_hidden()
                    self.assertIsNone(page.locator("#hashes").get_attribute("open"))
                    for forbidden in (BASELINE_PREFIX, *case.concealed):
                        self.assertNotIn(forbidden, text)
                        self.assertNotIn(forbidden, detail)
                        self.assertNotIn(forbidden, rendered)
                    if case.disposition == "verified":
                        self.assertTrue(text.splitlines()[0].endswith("：" + case.witness), text)
                        for position, (name, original) in enumerate(case.docs, 1):
                            citation = re.search(
                                rf"附件 {position} · {re.escape(name)} · 第 (\d+) 行 · UTF-8 字节 \[(\d+),(\d+)\)\n"
                                rf"原文：([^\n]+)\nSHA-256：([0-9a-f]{{64}})", text)
                            self.assertIsNotNone(citation, f"Missing original citation for {name}")
                            line, start, end = map(int, citation.groups()[:3])
                            self.assertEqual(citation[4], original.decode("utf-8-sig").splitlines()[line - 1])
                            self.assertIn(case.witness, citation[4])
                            self.assertEqual(citation[4], original[start:end].decode())
                            self.assertEqual(citation[5], sha256(original).hexdigest())
                    else:
                        self.assertTrue(text.startswith("未给出已核对的值"), text)
                        self.assertTrue(any(reason in text for reason in REASONS[case.disposition]), text)
            else:
                expect(page.locator("#hint")).to_have_text("本机模型回答")
                expect(page.locator("#hashes")).to_be_hidden()
                expect(page.locator("#withheldNote")).to_be_hidden()
                self.assertEqual(data["result"]["mode"], "local-model")
                self.assertEqual(data["result"]["files"], [])
            if previous:
                self.assertEqual((task_id, raw, text), previous, "visible reply or export changed after reopening")
            return task_id, raw, text

        def server():
            return live(db, model="gate-qa", http_server=ThreadingHTTPServer)

        with server() as port:
            origin = f"http://127.0.0.1:{port}"
            api = LocalAPI(port)
            page.goto(origin + "/")
            expect(page.locator("#modeBadge")).to_have_text("本机模型 · gate-qa")
            for case in CASES:
                with self.subTest(stage="submit", label=case.label):
                    page.locator("#prompt").fill(case.question)
                    page.locator("#count").fill("3")
                    page.locator("#create").click()
                    expect(page.locator("#instruction")).to_have_text(case.question)
                    expect(page.locator("#compose")).to_be_hidden()
                    expect(page.locator("#picker")).to_be_visible()
                    expect(page.locator("#picker")).to_be_enabled()
                    page.locator("#picker").set_input_files(fixture(case)[:2])
                    page.locator("#upload").click()
                    expect(page.locator("#counts")).to_have_text("已就绪 2 / 3")
                    expect(page.locator("#result")).to_be_hidden()
                    self.assertEqual(len(calls), len(saved) if negative_baseline else 0)
                    page.locator("#picker").set_input_files(fixture(case)[2:])
                    page.locator("#upload").click()
                    token = case.witness if negative_baseline or case.disposition == "verified" else ""
                    saved[case.label] = check(api, case, token)
                page.locator("#new").click()
            page.locator("#prompt").fill(TEXT_ONLY)
            page.locator("#textOnly").check()
            page.locator("#create").click()
            saved["control"] = check(api, None, GENERIC_TEXT)

        with server() as port:
            origin = f"http://127.0.0.1:{port}"
            api = LocalAPI(port)
            for case in (*CASES, None):
                label = case.label if case else "control"
                if label not in saved:  # a submitted test has already failed
                    continue
                with self.subTest(stage="reopen", label=label):
                    task_id, _, text = saved[label]
                    # Same-document hash navigation alone does not rerun the Workbench bootstrap.
                    page.goto("about:blank")
                    page.goto(origin + "/#task=" + task_id)
                    check(api, case, text, previous=saved[label])
                    if case is not None:
                        page.locator("#hashes summary").click()
                        for name, data in case.docs:
                            page.get_by_role("button", name="查看原文：" + name, exact=True).click()
                            expect(page.locator("#sourceStatus")).to_have_text("已核对原始字节的 SHA-256。")
                            self.assertEqual(page.locator("#sourceBody").text_content(), data.decode("utf-8-sig"))
                            page.locator("#sourceClose").click()
        expected_calls = [c.question for c in CASES] if negative_baseline else []
        self.assertEqual([instruction for instruction, _ in calls], [*expected_calls, TEXT_ONLY])
        self.assertEqual(errors, [])
        self.assertEqual(external, [])
        print(f"Chromium {browser.version}: {'baseline reproduction' if negative_baseline else 'candidate'}; "
              f"{len(CASES)} three-file tasks; {len(calls)} synthetic provider calls.", flush=True)


class AttachmentCountBoundary(TestCase):
    def test_refuse_count_mismatch_keep_two_files_across_service_restart(self):
        if os.environ.get("DOT_ATTACHMENT_BASELINE") == "1":
            self.skipTest("count protection is part of the candidate, not baseline reproduction")
        folder = Path(self.enterContext(TemporaryDirectory()))
        db = folder / "fixture.sqlite"
        case = CASES[0]
        question = case.question
        paths = []
        for name, raw in case.docs:
            path = folder / name
            path.write_bytes(raw)
            paths.append(path)
        provider = self.enterContext(patch("server.ask_model", side_effect=AssertionError("unexpected call")))
        with live(db, model="gate-qa", http_server=ThreadingHTTPServer) as port:
            api = LocalAPI(port)
            for expected in (0, 1, 2, 4):
                with self.subTest(expected=expected), self.assertRaises(ClientError):
                    api.create(question, expected)
            self.assertEqual(api.tasks(), [])
            task = api.create(question, None)["batch_id"]
            api.upload(task, paths[0])
            api.upload(task, paths[1])
            with self.assertRaises(ClientError):
                api.start(task)
            self.assertEqual(api.task(task)["state"], "collecting")
            self.assertIsNone(api.task(task)["result"])
            self.assertEqual(api.task(task)["ready"], 2)
            provider.assert_not_called()
        with live(db, model="different-gate-qa", http_server=ThreadingHTTPServer) as port:
            api = LocalAPI(port)
            self.assertEqual(api.upload(task, paths[1])["ready"], 2)
            api.upload(task, paths[2])
            api.start(task)
            deadline = monotonic() + 6
            while (row := api.task(task))["state"] not in ("complete", "failed") and monotonic() < deadline:
                sleep(.02)
            self.assertEqual(row["state"], "complete", row.get("error"))
            self.assertEqual(row["result"]["mode"], "literal-fields")
            self.assertTrue(row["result"]["text"].splitlines()[0].endswith("：" + case.witness))
            self.assertEqual(api.upload(task, paths[2])["result"], row["result"])
            provider.assert_not_called()


if __name__ == "__main__":
    main()
