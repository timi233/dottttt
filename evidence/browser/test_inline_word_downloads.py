"""Real chat browser: two independent Word results from one sealed batch."""
from hashlib import sha256
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
import unittest
from unittest.mock import patch

from desktop import LocalAPI
from docx_evidence import read_docx
from evidence.browser.inline_word_upload_phases import InlineWordUploadPhases
from evidence.browser.run_inline_word_browser import browser_binary
from record_word_pair import RecordedWordPair, word_pair_save_name
from server import Workbench
from test_task_alerts import running_httpd


THREAD_TITLE = "合成同名会话"
FILENAME = "同名.txt"
ORIGINALS = (
    "负责人：合成甲\n旁注：只在第一份原件".encode(),
    "状态：未登记\n旁注：只在第二份原件".encode(),
    "负责人：合成丙\n旁注：只在第三份原件".encode(),
)
CASE = "test_two_downloads_have_exact_contents_in_only_the_original_chat"


def expected_paragraphs(task):
    digest = sha256(b"workbench-word-pair:v1:" + task.encode("ascii")).hexdigest()
    identity = "原件 3 份；文档配对码：" + " ".join(digest[i:i + 8] for i in range(0, 64, 8))
    first, missing, third = [sha256(data).hexdigest() for data in ORIGINALS]
    return (
        (
            "原文核对报告",
            "逐份核对字段「负责人」。仅报告原文，不推断事实。" + identity,
            "附件 1 · 同名.txt · 第 1 行 · 原文字段值：合成甲",
            f"原件 SHA-256：{first}",
            "附件 2 · 同名.txt：无法确认可引用的值。",
            f"原件 SHA-256：{missing}",
            "附件 3 · 同名.txt · 第 1 行 · 原文字段值：合成丙",
            f"原件 SHA-256：{third}",
        ),
        (
            "待复核清单", "以下仅列「负责人」待人工复核的项，不是新建待办。" + identity,
            "附件 2 · 同名.txt：请补齐原件中的字段。",
            f"原件 SHA-256：{missing}",
        ),
    )


class EarlyWordLinkSnapshot:
    """Hold only the terminal Word commit until one real old link snapshot exists."""

    def __init__(self, case, owner):
        self.first = Event()
        self.terminal = Event()
        self.after_commit = Event()
        self.guard = Lock()
        self.state = None
        actual_links = Workbench.chat_task_links
        actual_settle = Workbench._settle_terminal

        def links(backend, thread):
            snapshot = actual_links(backend, thread)
            if thread != owner:
                return snapshot
            with self.guard:
                old_link = next((row for row in snapshot["tasks"] if row.get("inline") is True
                                 and row["state"] in {"queued", "running"} and "word_pair" not in row), None)
                if self.first.is_set() or old_link is None:
                    return snapshot
                self.state = old_link["state"]
                self.first.set()
            # The captured response is returned untouched, after the real commit.
            if self.terminal.wait(3):
                self.after_commit.set()
            return snapshot

        def settle(backend, task, state, result, error, projection=None):
            is_word = isinstance(projection, RecordedWordPair) and projection.source[3] == owner
            if is_word:
                self.first.wait(3)
            committed = actual_settle(backend, task, state, result, error, projection)
            if is_word and committed:
                self.terminal.set()
            return committed

        case.enterContext(patch.object(Workbench, "chat_task_links", links))
        case.enterContext(patch.object(Workbench, "_settle_terminal", settle))

    def observation(self):
        return (self.state, self.terminal.is_set(), self.after_commit.is_set())


class InlineWordDownloads(unittest.TestCase):
    def test_two_downloads_have_exact_contents_in_only_the_original_chat(self):
        executable = browser_binary(os.environ.get("CHROME"))
        from playwright.sync_api import expect, sync_playwright

        db = Path(self.enterContext(TemporaryDirectory())) / "inline-word-downloads.sqlite"
        provider = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no model")))
        service = self.enterContext(running_httpd(db, model=None))
        api = LocalAPI(service.server_port)
        route_prefix = "/api/assistant/threads"
        thread, other = [api.request(route_prefix, {"title": THREAD_TITLE})["id"] for _ in range(2)]
        self.assertNotEqual(thread, other)
        origin = f"http://127.0.0.1:{api.port}"
        browser = self.enterContext(sync_playwright()).chromium.launch(
            executable_path=str(executable), args=[
                "--no-sandbox", "--no-proxy-server", "--disable-background-networking",
                "--disable-component-update", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
            ])
        self.addCleanup(browser.close)
        context = browser.new_context(accept_downloads=True, service_workers="block",
                                      viewport={"width": 390, "height": 790})
        self.addCleanup(context.close)
        page = context.new_page()
        unexpected = []

        def loopback_only(route):
            if not route.request.url.startswith(origin + "/"):
                unexpected.append("external request")
                return route.abort()
            return route.continue_()

        sends = []
        phases = InlineWordUploadPhases(origin)
        self.enterContext(phases.observe_upload(service.workbench))
        for name, handler in (("request", phases.request), ("requestfinished", phases.finished),
                              ("requestfailed", phases.failed)):
            page.on(name, handler)
            self.addCleanup(page.remove_listener, name, handler)

        def observe_reply(response):
            if response.request.method == "POST" and response.url.startswith(origin + "/"):
                path = response.url[len(origin):]
                if path == f"{route_prefix}/{thread}/attachment-batches":
                    sends.append(("register", response.status))
                elif re.fullmatch(r"/api/tasks/[a-f0-9]{32}/files", path):
                    sends.append(("upload", response.status))

        page.on("response", observe_reply)
        page.route("**/*", loopback_only)
        page.on("pageerror", lambda _: unexpected.append("page error"))
        page.goto(origin + "/assistant")

        def select(identifier):
            button = page.locator(f'#threads [data-thread-id="{identifier}"]')
            expect(button).to_have_text(THREAD_TITLE)
            button.click()
            expect(button).to_have_attribute("aria-current", "true")

        def links(identifier):
            return api.request(f"{route_prefix}/{identifier}/task-links")["tasks"]

        select(thread)
        add = page.get_by_role("button", name="添加附件", exact=True)
        for data in ORIGINALS:
            # Select in three explicit batches: all OS-visible names are identical.
            with page.expect_file_chooser() as chooser:
                add.click()
            chooser.value.set_files([{"name": FILENAME, "mimeType": "text/plain", "buffer": data}])
        expect(page.locator("#chatFiles li")).to_have_count(3)
        self.assertEqual(links(thread), [])
        early = EarlyWordLinkSnapshot(self, thread)
        page.locator("#prompt").fill("生成两份 Word：核对「负责人」")
        page.get_by_role("button", name="发送附件任务", exact=True).click()

        card = page.locator("[data-inline-batch]")
        expect(card).to_have_count(1)
        task = card.get_attribute("data-inline-batch")
        self.assertRegex(task or "", r"^[a-f0-9]{32}$")
        titles = ("原文核对报告", "待复核清单")
        downloads = card.locator('a[download]')
        try:
            expect(downloads.first).to_be_visible()
        except AssertionError as failure:
            failure.add_note(phases.report(task))
            failure.add_note(f"Word race stages: HTTP={sends}; preterminal/commit/returned={early.observation()}")
            raise
        state, committed, returned_after_commit = early.observation()
        self.assertIn(state, {"queued", "running"})
        self.assertTrue(committed and returned_after_commit, "old snapshot did not cross the real Word commit")
        self.assertEqual(sends, [("register", 201), ("upload", 200), ("upload", 200), ("upload", 200)])
        expect(downloads).to_have_count(2)
        self.assertEqual(links(thread), [{"task_id": task, "state": "complete", "inline": True, "word_pair": True}])
        blobs = []
        for slot, title in enumerate(titles, 1):
            path = f"{route_prefix}/{thread}/tasks/{task}/word-results/{slot}.docx?name=pair"
            link = card.get_by_role("link", name=f"下载{title}（Word）", exact=True)
            expect(link).to_have_attribute("href", path)
            with page.expect_download() as event:
                link.click()
            file = event.value
            self.assertEqual(file.url, origin + path)
            self.assertEqual(file.suggested_filename, word_pair_save_name(task, slot))
            with file.path().open("rb") as stream:
                blob = stream.read(128 * 1024 + 1)
            self.assertTrue(0 < len(blob) <= 128 * 1024)
            blobs.append(blob)

        self.assertTrue(blobs[0] != blobs[1], "Word packages must be independent")
        self.assertEqual(tuple(map(read_docx, blobs)), expected_paragraphs(task))
        expect(page).to_have_url(origin + "/assistant")

        select(other)
        expect(card).to_have_count(0)
        self.assertEqual(links(other), [])
        wrong_paths = [f"{route_prefix}/{other}/tasks/{task}/word-results/{slot}.docx?name=pair" for slot in (1, 2)]
        statuses = page.evaluate("""async paths => {
            const results = [];
            for (const path of paths) {
                const response = await fetch(path, {mode: "same-origin", redirect: "error", cache: "no-store"});
                results.push(response.status);
            }
            return results;
        }""", wrong_paths)
        self.assertEqual(statuses, [404, 404])
        select(thread)
        expect(downloads).to_have_count(2)
        self.assertEqual(len(links(thread)), 1)
        self.assertEqual(unexpected, [])
        provider.assert_not_called()


if __name__ == "__main__":
    result = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite([InlineWordDownloads(CASE)]))
    raise SystemExit(0 if (result.wasSuccessful() and result.testsRun == 1
                          and not result.skipped and not result.expectedFailures) else 1)
