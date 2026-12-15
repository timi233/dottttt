"""Offline Chromium acceptance for literal field changes by version.

Run with CHROME and DOT_TEST_PARENT_NETNS in a fresh loopback-only Linux namespace:
python -B -m unittest -v evidence.browser.test_attachment_version_changes_browser
"""
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import selectors
from subprocess import PIPE, Popen, TimeoutExpired
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, main

from playwright.sync_api import expect, sync_playwright

from desktop import LocalAPI, details
from evidence.mobile.test_outbound_owner_process_ipc import _isolated


_SERVICE = r"""
from pathlib import Path
import sys
from unittest.mock import patch
from server import ThreadingHTTPServer
from test_server import live

with patch("server.ask_model", side_effect=AssertionError("provider forbidden")) as provider:
    with live(Path(sys.argv[1]), model=sys.argv[2] or None, http_server=ThreadingHTTPServer) as port:
        print(port, flush=True)
        assert sys.stdin.readline() == "stop\n"
    provider.assert_not_called()
"""


@contextmanager
def service(db, model):
    # Two actual service processes reopen the same temporary SQLite file.
    argv = [sys.executable, "-B", "-c", _SERVICE, str(db), model]
    with Popen(argv, stdin=PIPE, stdout=PIPE, stderr=PIPE, text=True) as process:
        try:
            with selectors.DefaultSelector() as ready:
                ready.register(process.stdout, selectors.EVENT_READ)
                if not ready.select(timeout=15):
                    raise AssertionError("local service did not start")
            yield int(process.stdout.readline()), process.pid
        finally:
            try:
                _, stderr = process.communicate("stop\n", timeout=12)
            except TimeoutExpired:
                process.kill()
                process.communicate()
                raise
            if process.returncode:
                raise AssertionError(f"local fixture or provider guard failed:\n{stderr}")


ZH = "按版本比较这三份附件的「负责人」"
EN = 'Compare the changes to "Owner" by version across attachments'
ZH_DOCS = (
    "\ufeff备注：手工验收\r\n版本号：v1.10\r\n负责人：鸢尾\r\n",
    "负责人：香樟\n版本:1.2",
    "Version: 1.9\n负责人：鸢尾\n备注：NONRESULT-APPROVAL-GUESS\n",
)
EN_DOCS = (
    "\ufeffOwner: NEON-22\r\nVersion: V1.9\r\n",
    "Version: 1.2\nOwner: AMBER-84",
    "Version: 1.9\nOwner: NEON-22\nNote: NONRESULT-APPROVAL-GUESS",
)
NAMES = ("交接.txt", "交接.txt", "记录.log")


@dataclass(frozen=True)
class Case:
    question: str
    docs: tuple
    groups: tuple = ()  # hand-labelled (version, exact value, manifest IDs) in version order
    lines: tuple = ()  # (version line, requested field line) in manifest order
    transitions: tuple = ()
    reject: str = ""
    withheld: bool = False
    legacy: str = ""


CASES = (
    Case(ZH, ZH_DOCS, (("1.2", "香樟", (2,)), ("1.9", "鸢尾", (3,)), ("v1.10", "鸢尾", (1,))),
         ((2, 3), (2, 1), (1, 2)), ("变化", "未变")),
    Case(EN, EN_DOCS, (("1.2", "AMBER-84", (2,)), ("V1.9", "NEON-22", (1, 3))),
         ((2, 1), (1, 2), (1, 2)), ("变化",)),
    Case(EN, (EN_DOCS[0], "Version: v1.9\nOwner: NEON-22", EN_DOCS[2]),
         (("V1.9", "NEON-22", (1, 2, 3)),), ((2, 1), (1, 2), (1, 2))),
    Case(EN, EN_DOCS[:2] + ("Version: 1.9\nOwner: TOPAZ-94",), reject="同一版本的原文字段值冲突，不代选。"),
    Case(ZH, ZH_DOCS[:2] + ("Version: 1.9\n旧负责人：忍冬",), reject="「负责人」：精确字段缺失"),
    Case(ZH, ZH_DOCS[:2] + ("发布日期：2026-04-30\n备注：Version: 1.9\n负责人：忍冬",), reject="版本字段：字段缺失"),
    Case(ZH, ZH_DOCS[:2] + ("Version: 1.9-rc\n负责人：忍冬",), reject="版本字段：第 1 行的值为空或格式无效"),
    Case(ZH, ZH_DOCS[:2] + ("Version: 1.9\n负责人：忍冬\n参考说明不是字段行。",), reject="格式不支持"),
    Case(ZH, ZH_DOCS[:2] + ("Version: 1.9\n负责人：忍冬\n" + "Note: padding\n" * 2050
                            + "负责人：刺槐",), reject="「负责人」：第 2 行和第 2053 行的值冲突"),
    Case(EN + " and decide which one to use", EN_DOCS, withheld=True),
    Case("Which version should I deploy?", EN_DOCS, withheld=True),
    Case("哪份才是正式版？", ZH_DOCS, withheld=True),
    Case("按版本号排序", ZH_DOCS, legacy="版本顺序（从低到高）"),
    Case("这三份附件的负责人分别是谁？", ZH_DOCS, legacy="逐份核对「负责人」"),
)
VALUES = ("香樟", "鸢尾", "忍冬", "刺槐", "NEON-22", "AMBER-84", "TOPAZ-94")


class AttachmentVersionChangesBrowser(TestCase):
    def submit(self, page, case):
        page.locator("#new").click()
        page.locator("#prompt").fill(case.question)
        page.locator("#count").fill("3")
        page.locator("#create").click()
        expect(page.locator("#counts")).to_have_text("已就绪 0 / 3")
        expect(page.locator("#instruction")).to_have_text(case.question)
        picker = page.locator("#picker")
        uploads = [dict(name=name, mimeType="text/plain", buffer=body.encode())
                   for name, body in zip(NAMES, case.docs)]
        expect(picker).to_be_enabled()
        picker.set_input_files(uploads[:2])
        page.locator("#upload").click()
        expect(page.locator("#counts")).to_have_text("已就绪 2 / 3")
        for control in ("#result", "#downloadResult", "#withheldNote", "#hashes"):
            expect(page.locator(control)).to_be_hidden()
        expect(picker).to_be_enabled()
        picker.set_input_files(uploads[2:])
        page.locator("#upload").click()

    def check_answer(self, case, text, digests):
        self.assertNotIn("NONRESULT-APPROVAL-GUESS", text)
        if case.withheld or case.reject:
            if case.withheld:
                self.assertIn("尚不能核实", text)
            else:
                self.assertTrue(text.startswith("未给出版本变化"), text)
                self.assertIn(case.reject, text)
                self.assertIn(digests[2], text)
                self.assertIn("附件 3 · 记录.log", text)
                if case.reject.startswith("同一版本"):
                    self.assertIn(digests[0], text)
                    self.assertIn("附件 1 · 交接.txt", text)
                    self.assertEqual(text.count("版本依据："), 2)
                    self.assertEqual(text.count("字段依据："), 2)
            for token in (*VALUES, "原文：", "字段版本对照 ·"):
                self.assertNotIn(token, text)
            return
        if case.legacy:
            self.assertTrue(text.startswith(case.legacy), text)
            return
        field = "Owner" if case.question == EN else "负责人"
        self.assertTrue(text.startswith(f"字段版本对照 · 「{field}」"), text)
        intro, transitions, rules, *originals = text.split("\n\n")
        names = lambda ids: "、".join(f"附件 {item}" for item in ids) + ("（同版同值）" if len(ids) > 1 else "")
        snapshots = [f"版本 {version} · {names(ids)}：{value}" for version, value, ids in case.groups]
        self.assertEqual(intro.splitlines()[1:], snapshots)
        versions = [version for version, _, _ in case.groups]
        if case.transitions:
            self.assertEqual(transitions.splitlines(), ["相邻可核对版本", *(
                f"{older} → {newer}：{label}" for older, newer, label
                in zip(versions, versions[1:], case.transitions, strict=False))])
        else:
            self.assertEqual(transitions, "只有一个不同版本，没有跨版本变化可比。")
        self.assertIn("不判断哪份有效或应以哪份为准", rules)
        evidence = []
        for _, _, ids in case.groups:
            for n in ids:
                body, lines, digest = case.docs[n - 1], case.lines[n - 1], digests[n - 1]
                raw, rows = body.encode(), []
                for title, line in zip(("版本依据", "字段依据"), lines, strict=True):
                    quote = body.removeprefix("\ufeff").splitlines()[line - 1]
                    raw_quote = quote.encode()
                    left = raw.index(raw_quote)
                    right = left + len(raw_quote)
                    witness = f"附件 {n} · {NAMES[n - 1]} · 第 {line} 行 · UTF-8 字节 [{left},{right})"
                    rows.append(f"{title}：{witness}\n原文：{quote}\nSHA-256：{digest}")
                evidence.append("\n".join(rows))
        self.assertEqual(originals, evidence)

    def check_result(self, page, api, case):
        expect(page.locator("#state")).to_have_text("已完成", timeout=15000)
        expect(page.locator("#counts")).to_have_text("已就绪 3 / 3")
        expect(page.locator("#instruction")).to_have_text(case.question)
        download = page.locator("#downloadResult")
        key = download.get_attribute("href").split("/")[-2]
        row = api.task(key)
        result = row["result"]
        self.assertEqual(result["mode"], "attachment-withheld" if case.withheld else "literal-fields")
        digests = [sha256(body.encode()).hexdigest() for body in case.docs]
        self.assertEqual(result["files"], [dict(filename=name, sha256=digest)
                                           for name, digest in zip(NAMES, digests)])
        self.assertEqual(page.locator("#sources li span").all_text_contents(),
                         [f"{name} · {digest}" for name, digest in zip(NAMES, digests)])
        expect(page.locator("#result")).to_be_visible(visible=not case.withheld)
        expect(page.locator("#withheldNote")).to_be_visible(visible=case.withheld)
        expect(page.locator("#draftNote")).to_be_hidden()
        label = "附件问答 · 未给出结论" if case.withheld else "原文字段核对 · 未调用模型"
        expect(page.locator("#hint")).to_have_text(label)
        text = page.locator("#withheldNote" if case.withheld else "#result").text_content()
        self.assertEqual(text, result["text"])
        self.check_answer(case, text, digests)
        with page.expect_download() as event:
            download.click()
        self.assertIsNone(event.value.failure())
        raw = Path(event.value.path()).read_bytes()
        for rendered in (raw.decode(), details(row)):
            self.assertIn(label, rendered)
            self.assertIn(text, rendered)
            self.assertNotIn("NONRESULT-APPROVAL-GUESS", rendered)
            for digest in digests:
                self.assertIn(digest, rendered)
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
        return key, text, raw

    def test_literal_changes_and_originals_across_service_restart(self):
        if not os.environ.get("CHROME"):
            self.skipTest("provide CHROME in a loopback-only namespace")
        self.assertTrue(_isolated(), "fresh loopback-only namespace required")
        db = Path(self.enterContext(TemporaryDirectory())) / "version-changes.sqlite"
        chromium = self.enterContext(sync_playwright()).chromium
        browser = chromium.launch(executable_path=os.environ["CHROME"], args=[
            "--no-sandbox", "--no-proxy-server", "--disable-background-networking", "--disable-component-update",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
        self.addCleanup(browser.close)
        context = browser.new_context(accept_downloads=True)
        self.addCleanup(context.close)
        page = context.new_page()
        errors, external, reads, expected_reads, pids, saved = [], [], [], [], [], {}
        page.on("pageerror", lambda error: errors.append(str(error)))

        def restrict(route):
            request = route.request
            if not request.url.startswith(origin + "/"):
                external.append(request.url)
                return route.abort()
            if "/sources/" in request.url:
                reads.append((request.method, request.url))
            route.continue_()

        context.route("**/*", restrict)
        for model in ("synthetic", ""):
            with service(db, model) as (port, pid):
                pids.append(pid)
                api, origin = LocalAPI(port), f"http://127.0.0.1:{port}"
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
                            self.assertEqual(reads, expected_reads)
                            if not case.withheld:
                                page.locator("#hashes summary").click()
                            for i in (2, 0, 1):
                                title = f"附件 {i + 1} · {NAMES[i]}"
                                page.get_by_role("button", name="查看原文：" + title, exact=True).click()
                                expect(page.locator("#sourceStatus")).to_have_text("已核对原始字节的 SHA-256。")
                                expect(page.locator("#sourceName")).to_have_text(title)
                                self.assertEqual(page.locator("#sourceBody").text_content(),
                                                 case.docs[i].removeprefix("\ufeff"))
                                expected_reads.append(("POST", f"{origin}/api/tasks/{key}/sources/{i}"))
                                self.assertEqual(reads, expected_reads)
                                page.locator("#sourceClose").click()
                                expect(page.locator("#sourceBody")).to_have_text("")
                self.assertEqual(len(api.tasks()), len(CASES))
                page.goto("about:blank")
        self.assertNotEqual(*pids)
        self.assertEqual((errors, external), ([], []))
        self.assertEqual(len(reads), 3 * len(saved))
        if len(saved) == len(CASES):
            print(f"Chromium {browser.version}: {len(saved)} three-file results, two service processes, "
                  f"{len(reads)} exact original reads, no provider.", flush=True)


if __name__ == "__main__":
    main()
