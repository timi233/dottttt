"""Synthetic desktop Workbench acceptance. Use CHROME in a loopback-only environment.

The oracle is hand-labelled: no product parser, candidate or verifier is used
to derive expected answers. Only the provider boundary is stubbed.
Run: CHROME=/path/to/chromium python -B -m unittest evidence.browser.test_per_file_evidence_browser
This checks exact fields, not open-ended Q&A, native rendering or real devices.
"""
from base64 import b64encode
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase, main
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from desktop import ClientError, LocalAPI, details
from server import ThreadingHTTPServer
from test_server import live


@dataclass(frozen=True)
class Source:
    name: str
    body: str
    expected: str  # a literal value if line is supplied, otherwise a reason
    line: int = 0

    def file(self):
        return dict(name=self.name, mimeType="text/plain", buffer=self.body.encode())

    def witness(self, position, field):
        data = self.body.encode()
        lines = self.body.removeprefix("\ufeff").splitlines(keepends=True)
        quote = lines[self.line - 1].rstrip("\r\n")
        left = len(data) - len("".join(lines[self.line - 1:]).encode())
        right = left + len(quote.encode())
        return (f"附件 {position} · {self.name} · 第 {self.line} 行 · UTF-8 字节 [{left},{right})\n"
                f"{field}：{self.expected}\n原文：{quote}\nSHA-256：{sha256(data).hexdigest()}")


# Both long fixtures exceed the generic provider input budget. Neither
# truncating to the early evidence nor treating a snippet as a file is OK.
PADDING = "Note: DUMMY-NONANSWER-31\n" * 1060
LONG_ID = "IVORY-" + "1234567890" * 7
DISTINCT = (
    Source("交接.txt", "\ufeff原负责人：海棠\r\n负责人：晴岚\r\n", "晴岚", 2),
    Source("交接.txt", "备注：DUMMY-NONANSWER-31\n负责人: 海棠", "海棠", 2),
    Source("验收.log", "负责人：青竹\n负责人：青竹\n", "青竹", 1),
)
SAME = (
    Source("s.txt", "\ufeffOwner: NEON-28\r\n", "NEON-28", 1),
    Source("t.log", "Note: DUMMY-NONANSWER-31\nOwner: NEON-28", "NEON-28", 2),
    Source("u.md", "Owner: NEON-28", "NEON-28", 1),
)
ZH_COUNT = "这三份附件的负责人分别是谁？"
OPEN_QA = "总结这三份记录，判断下一步应该找谁。"
DUMMY = "仅作演示的合成草稿：SAMPLE-UNVERIFIED-72"
CASES = (
    (ZH_COUNT, "负责人", DISTINCT, None),
    ("What is the Owner in each attachment?", "Owner", (
        SAME[0],
        Source("t.log", "Former Owner: NEON-28\nowner: NEON-28\nNotes: Owner: NEON-28", "缺少精确字段"),
        SAME[2],
    ), "evidenceEn"),
    ("每份文件的「地址」是什么？", "地址", (
        Source("a.md", "地址：PINE-107\n" + PADDING + "地址：ORCHID-108", "文件内有冲突"),
        Source("b.csv", "地址,日期\nMAPLE-231,2099-01-01", "格式不支持"),
        Source("c.log", "地址：松岭街 7 号\r\n", "松岭街 7 号", 1),
    ), None),
    ("In each file, what is the Owner?", "Owner", (
        Source("x.log", PADDING + "Owner: " + LONG_ID, LONG_ID, 1061),
        Source("y.txt", "Owner: AMBER-44\r\nOwner: (not specified)", "空值、占位或过长"),
        Source("z.md", "Owner: CORAL-54\nUnstructured note.", "格式不支持"),
    ), None),
    ("每份附件的负责人是谁？", "负责人", (
        Source("甲.txt", "负责人：待确认", "空值、占位或过长"),
        Source("乙.md", "旧负责人：NUT-346", "缺少精确字段"),
        Source("丙.log", "负责人：BAY-107\n负责人：COVE-701", "文件内有冲突"),
    ), "evidenceZh"),
    (ZH_COUNT, "负责人", (
        Source("交接.txt", "负责人：待确认", "空值、占位或过长"),
        Source("交接.txt", "负责人：待确认。", "空值、占位或过长"),
        Source("交接.txt", "负责人：晴岚。", "晴岚。", 1),
    ), None),
    ("这三份附件的负责人都是谁？", "common-conflict", DISTINCT, None),
    ("What is the Owner across all three attachments?", "common", SAME, None),
    (OPEN_QA, "withheld", SAME, None),
)
HIDDEN = ("DUMMY-NONANSWER-31", "PINE-107", "ORCHID-108", "MAPLE-231", "AMBER-44",
          "CORAL-54", "NUT-346", "BAY-107", "COVE-701", "(not specified)", "待确认")


class PerFileEvidence(TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "fixture.sqlite"
        self.provider = self.enterContext(patch("server.ask_model", return_value=DUMMY))

    def test_scope_errors_do_not_create_tasks_or_contact_provider(self):
        with live(self.db, model="synthetic", http_server=ThreadingHTTPServer) as port:
            api = LocalAPI(port)
            for prompt, count in ((ZH_COUNT, 0), (ZH_COUNT, 2), (ZH_COUNT, 4),
                                  ("What is the latest Owner in each attachment?", 3),
                                  ("每份附件的「负责人」和「编号」是什么？", 3)):
                with self.subTest(prompt=prompt, count=count), self.assertRaises(ClientError):
                    api.create(prompt, count)
            self.assertEqual(api.tasks(), [])
            self.provider.assert_not_called()

    def submit(self, page, api, question, sources, chip):
        page.locator("#new").click()
        prompt = page.locator("#prompt")
        if chip:
            button = page.locator(f'[data-evidence-example="{chip}"]')
            expect(button).to_be_visible()
            before = len(api.tasks())
            prompt.fill("保留输入")
            button.click()
            expect(prompt).to_have_value("保留输入")
            prompt.fill("")
            page.locator("#textOnly").check()
            button.press("Enter")
            expect(prompt).to_have_value(question)
            expect(page.locator("#textOnly")).not_to_be_checked()
            self.assertEqual(len(api.tasks()), before)
        else:
            prompt.fill(question)
        page.locator("#count").fill("3")
        page.locator("#create").click()
        expect(page.locator("#instruction")).to_have_text(question)
        picker = page.locator("#picker")
        expect(picker).to_be_enabled()
        picker.set_input_files([s.file() for s in sources[:2]])
        page.locator("#upload").click()
        expect(page.locator("#counts")).to_have_text("已就绪 2 / 3")
        expect(page.locator("#result")).to_be_hidden()
        expect(page.locator("#downloadResult")).to_be_hidden()
        self.provider.assert_not_called()  # the draft control is deliberately last
        expect(picker).to_be_enabled()
        picker.set_input_files(sources[2].file())
        page.locator("#upload").click()

    def check(self, page, api, question, kind, sources):
        expect(page.locator("#state")).to_have_text("已完成")
        expect(page.locator("#counts")).to_have_text("已就绪 3 / 3")
        expect(page.locator("#instruction")).to_have_text(question)
        withheld = kind == "withheld"
        expect(page.locator("#result")).to_be_visible(visible=not withheld)
        text = page.locator("#withheldNote" if withheld else "#result").text_content()
        key = page.locator("#downloadResult").get_attribute("href").split("/")[-2]
        row = api.task(key)
        result = row["result"]
        self.assertEqual(text, result["text"])
        self.assertEqual(result["files"], [{"filename": s.name, "sha256": sha256(s.body.encode()).hexdigest()}
                                           for s in sources])
        with page.expect_download() as event:
            page.locator("#downloadResult").click()
        self.assertIsNone(event.value.failure())
        raw = Path(event.value.path()).read_bytes()
        literal_label, withheld_label = "原文字段核对 · 未调用模型", "附件问答 · 未给出结论"
        expect(page.locator("#hint")).to_have_text(withheld_label if withheld else literal_label)
        expect(page.locator("#draftNote")).to_be_hidden()
        expect(page.locator("#withheldNote")).to_be_visible(visible=withheld)
        self.assertEqual(result["mode"], "attachment-withheld" if withheld else "literal-fields")
        for rendered in (details(row), raw.decode()):
            self.assertIn(text, rendered)
            self.assertIn(withheld_label if withheld else literal_label, rendered)
            self.assertNotIn(literal_label if withheld else withheld_label, rendered)
            for item in result["files"]:
                self.assertIn(item["sha256"], rendered)
            for forbidden in (*HIDDEN, DUMMY):
                self.assertNotIn(forbidden, rendered)
        if withheld:
            expect(page.locator("#result")).to_have_text("")
            expect(page.locator("#hashes")).to_have_attribute("open", "")
            expect(page.locator("#sourceHeading")).to_have_text("原始附件（3 份）")
            expect(page.locator("#sourcePreview")).to_be_hidden()
            self.assertTrue(page.evaluate("""
              !!(document.querySelector('#hashes').compareDocumentPosition(
                  document.querySelector('#downloadResult')) & Node.DOCUMENT_POSITION_FOLLOWING)
            """))
            self.assertNotIn(DUMMY, page.locator("#detail").text_content())
            self.assertGreaterEqual(page.locator("#sources button").first.bounding_box()["height"], 44)
        else:
            self.assertIsNone(page.locator("#hashes").get_attribute("open"))
        if withheld:
            self.assertIn("尚不能核实", text)
        elif kind == "common-conflict":
            self.assertTrue(text.startswith("未给出已核对的值"), text)
            for s in sources:
                self.assertNotIn(s.expected, text)
        elif kind == "common":
            self.assertTrue(text.startswith("Owner：NEON-28\n"), text)
            self.assertEqual(text.count("原文：Owner: NEON-28"), 3)
        else:
            count = sum(bool(s.line) for s in sources)
            summary = [f"逐份核对「{kind}」：3 份中 {count} 份有可核对的值。"]
            for i, s in enumerate(sources, 1):
                label = "值较长，见下方原文" if s.expected == LONG_ID else s.expected
                summary.append(f"附件 {i}：{label}")
            self.assertEqual(text.partition("\n\n")[0].splitlines(), summary)
            self.assertEqual(text.count("原文："), count)
            # Check each rejection in its own source block: a missing row
            # should not inherit a token present under the wrong label.
            blocks = [p for p in text.split("\n\n") if p.startswith("附件 ") and "SHA-256：" in p]
            self.assertEqual(len(blocks), len(sources))
            for i, (source, block) in enumerate(zip(sources, blocks), 1):
                if source.line:
                    self.assertIn(source.witness(i, kind), block)
                else:
                    self.assertTrue(block.startswith(f"附件 {i} · {source.name}："), block)
                    self.assertIn(source.expected, block)
                    self.assertIn("SHA-256：" + sha256(source.body.encode()).hexdigest(), block)
                    self.assertNotIn("原文：", block)
                    self.assertNotIn("NEON-28", block, "same token under a different field")
            if kind == "地址":
                self.assertIn("第 1 行和第 1062 行", blocks[0])
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
        return key, text, raw

    def test_copying_a_verified_citation_survives_refresh_of_same_result_only(self):
        if not os.environ.get("CHROME"):
            self.skipTest("set CHROME to a Chromium executable in an isolated loopback-only environment")
        browser = self.enterContext(sync_playwright()).chromium.launch(
            executable_path=os.environ["CHROME"], args=["--no-sandbox", "--no-proxy-server",
                "--disable-background-networking", "--disable-component-update",
                "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"])
        self.addCleanup(browser.close)
        with live(self.db, http_server=ThreadingHTTPServer) as port:
            api, origin = LocalAPI(port), f"http://127.0.0.1:{port}"
            keys = []
            for instance in range(2):
                key = api.create(ZH_COUNT, 3)["batch_id"]
                for i, source in enumerate(DISTINCT):
                    api.request(api.path(key) + "/files", {
                        "event_id": f"copy-{instance}-{i}", "filename": source.name,
                        "data": b64encode(source.body.encode()).decode("ascii"),
                    })
                keys.append(key)
            deadline = monotonic() + 6
            for key in keys:
                while (task := api.task(key))["state"] not in {"complete", "failed"} and monotonic() < deadline:
                    sleep(.02)
                self.assertEqual(task["state"], "complete")
            page = browser.new_page(viewport={"width": 320, "height": 568})
            outside, writes, errors = [], [], []
            changed = None

            def control(route):
                if not route.request.url.startswith(origin + "/"):
                    outside.append(route.request.url)
                    return route.abort()
                if route.request.method != "GET":
                    writes.append(route.request.url)
                    return route.abort()
                if changed is not None and route.request.url == origin + "/api/tasks":
                    response = route.fetch()
                    data = response.json()
                    for task in data["tasks"]:
                        if task["batch_id"] == keys[1]:
                            task["result"] = {**task["result"], **changed}
                    return route.fulfill(response=response, json=data)
                return route.continue_()

            page.route("**/*", control)
            page.on("pageerror", lambda error: errors.append(str(error)))
            try:
                page.goto(origin + "/#task=" + keys[0])
                result = page.locator("#result")
                expect(result).to_contain_text("原文：负责人：晴岚")
                row_text = api.task(keys[0])["result"]["text"]
                self.assertEqual(api.task(keys[1])["result"]["text"], row_text)
                pick = '''quote => {
                  const node = document.querySelector('#result').firstChild;
                  const start = node.data.indexOf(quote);
                  if (start < 0) throw Error('synthetic citation missing');
                  const selection = getSelection();
                  selection.setBaseAndExtent(node, start, node, start + quote.length);
                  window.selectedResultNode = node;
                  return selection.toString();
                }'''
                quote = "原文：负责人：晴岚"
                self.assertEqual(page.evaluate(pick, quote), quote)
                page.evaluate("() => refresh()")  # Same handler as the 2.5-second poll.
                self.assertEqual(page.evaluate("() => getSelection().toString()"), quote)
                self.assertTrue(page.evaluate("() => window.selectedResultNode.isConnected"))
                # Switch via the real task list. Identical rendered text belongs
                # to another task and must not reuse the selected DOM node.
                page.locator(f'[data-task-id="{keys[1]}"] button').press("Enter")
                expect(result).to_have_text(row_text)
                self.assertFalse(page.evaluate("() => window.selectedResultNode.isConnected"))
                self.assertEqual(page.evaluate(pick, quote), quote)
                changed = {"text": row_text.replace("晴岚", "北组")}
                page.evaluate("() => refresh()")
                expect(result).to_contain_text("原文：负责人：北组")
                self.assertFalse(page.evaluate("() => window.selectedResultNode.isConnected"))
                self.assertEqual(page.evaluate(pick, "原文：负责人：北组"), "原文：负责人：北组")
                changed = {"mode": "attachment-withheld"}
                page.evaluate("() => refresh()")
                expect(result).to_be_hidden()
                expect(result).to_be_empty()
                self.assertFalse(page.evaluate("() => window.selectedResultNode.isConnected"))
                self.assertEqual(page.evaluate("() => getSelection().toString()"), "")
                self.assertEqual(api.task(keys[1])["result"]["text"], row_text)
                self.assertEqual((outside, writes, errors), ([], [], []))
            finally:
                page.close()
        self.provider.assert_not_called()

    def test_browser_per_file_and_legacy_results_survive_restart(self):
        if not os.environ.get("CHROME"):
            self.skipTest("set CHROME to a Chromium executable in an isolated loopback-only environment")
        chromium = self.enterContext(sync_playwright()).chromium
        browser = chromium.launch(executable_path=os.environ["CHROME"], args=[
            "--no-sandbox", "--no-proxy-server", "--disable-background-networking", "--disable-component-update",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
        self.addCleanup(browser.close)
        context = browser.new_context(accept_downloads=True)
        self.addCleanup(context.close)
        page = context.new_page()
        errors, external, saved = [], [], {}
        page.on("pageerror", lambda error: errors.append(str(error)))

        def restrict(route):
            if route.request.url.startswith(origin + "/"):
                return route.continue_()
            external.append(route.request.url)
            route.abort()

        context.route("**/*", restrict)
        for model in ("synthetic", None):
            with live(self.db, model=model, http_server=ThreadingHTTPServer) as port:
                api = LocalAPI(port)
                origin = f"http://127.0.0.1:{port}"
                page.goto(origin + "/")
                expect(page.locator("#modeBadge")).to_have_text("本机模型 · synthetic" if model else "本机 · 离线核对")
                for index, (question, kind, sources, chip) in enumerate(CASES):
                    with self.subTest(question=question, restart=not model):
                        page.set_viewport_size({"width": (1280, 320, 390)[index % 3], "height": 780})
                        if model:
                            self.submit(page, api, question, sources, chip)
                            saved[index] = self.check(page, api, question, kind, sources)
                            self.provider.assert_not_called()
                        else:
                            if index not in saved:
                                continue  # the original submission has already failed
                            page.goto("about:blank")
                            page.goto(origin + "/#task=" + saved[index][0])
                            self.assertEqual(self.check(page, api, question, kind, sources), saved[index])
                            if kind != "withheld":
                                page.locator("#hashes summary").click()
                            for i, source in enumerate(sources):
                                page.locator("#sources button").nth(i).click()
                                expect(page.locator("#sourceStatus")).to_have_text("已核对原始字节的 SHA-256。")
                                self.assertEqual(page.locator("#sourceBody").text_content(), source.body.removeprefix("\ufeff"))
                                page.locator("#sourceClose").click()
                self.assertEqual(len(api.tasks()), len(CASES))
                page.goto("about:blank")
        self.provider.assert_not_called()
        self.assertEqual((errors, external), ([], []))
        print(f"Chromium {browser.version}: {len(CASES)} three-file results, all reopened offline, "
              "no model call.", flush=True)


if __name__ == "__main__":
    main()
