"""Real isolated Chromium and service subprocesses for conversation file batches.

Run with CHROME and DOT_TEST_PARENT_NETNS set in a fresh loopback-only Linux namespace:
python -B -m unittest -v evidence.browser.test_chat_attachment_batches_browser
"""
from base64 import b64encode
from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
from subprocess import DEVNULL, PIPE, Popen, TimeoutExpired
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase, main

from playwright.sync_api import expect, sync_playwright

from desktop import ClientError, LocalAPI
from evidence.mobile.test_outbound_owner_process_ipc import _isolated


SERVICE = r"""
from contextlib import redirect_stdout
from pathlib import Path
import sys
from unittest.mock import patch

from test_task_alerts import running_service

with patch("server.ask_model", side_effect=AssertionError("attachment provider called")) as workbench, \
     patch("assistant_api.AssistantAPI._model_response", side_effect=AssertionError("chat provider called")) as chat:
    with redirect_stdout(sys.stderr):
        with running_service(Path(sys.argv[1]), model=sys.argv[2] or None) as port:
            ready = Path(sys.argv[3])
            staged = ready.with_suffix(".tmp")
            staged.write_text(str(port), encoding="ascii")
            staged.replace(ready)
            assert sys.stdin.readline() == "stop\n"
    workbench.assert_not_called()
    chat.assert_not_called()
"""


@contextmanager
def service(db, model):
    # The installed suite starts in an empty directory without PYTHONPATH.
    # This separate desktop fixture intentionally uses the matching checkout.
    with TemporaryDirectory() as control, Popen(
        [sys.executable, "-B", "-X", "utf8", "-c", SERVICE, str(Path(db).resolve()), model,
         str(Path(control) / "port")],
        cwd=Path(__file__).resolve().parents[2], stdin=PIPE, stdout=DEVNULL, stderr=PIPE, encoding="utf-8",
    ) as child:
        try:
            ready = Path(control) / "port"
            deadline = monotonic() + 15
            while child.poll() is None and monotonic() < deadline:
                if ready.is_file():
                    break
                sleep(0.025)
            else:
                raise AssertionError("local service did not start")
            yield int(ready.read_text(encoding="ascii")), child.pid
        finally:
            try:
                _, stderr = child.communicate("stop\n", timeout=12)
            except TimeoutExpired:
                child.kill()
                child.communicate()
                raise
            if child.returncode:
                raise AssertionError(f"fixture/process provider guard failed:\n{stderr}")


QUESTION = "按日期排列这些附件"
THREAD_A = "合成会话 A"
THREAD_B = "合成会话 B"
FILES = (
    ("同名交接.txt", "\ufeff备注：月份记录\r\n日期：2026-02-03\r\n"),
    ("同名交接.txt", "Date: 2026-02-01\n"),
    ("交接尾篇.log", "备注：仅显示日期字段\n日期：2026-02-02\n"),
)


class ChatAttachmentBatchBrowser(TestCase):
    @staticmethod
    def thread_root(thread):
        return f"/api/assistant/threads/{thread}"

    def select(self, page, title):
        page.locator("#threads").get_by_role("button", name=title, exact=True).click()
        expect(page.locator("#chatTitle")).to_have_text(title)

    def links(self, api, thread):
        return api.request(self.thread_root(thread) + "/task-links")["tasks"]

    def assert_other_thread_clear(self, page, api, b):
        self.select(page, THREAD_B)
        self.assertEqual(self.links(api, b), [])
        expect(page.locator("#linkedTaskTray")).to_be_hidden()
        expect(page.locator("#chat")).not_to_contain_text("2026-02-03")
        expect(page.locator("#chat")).not_to_contain_text(QUESTION)
        expect(page.locator("#prompt")).not_to_have_value(QUESTION)
        expect(page.locator("#chatRetryFiles")).to_be_hidden()

    def manifest(self):
        return [dict(filename=name, sha256=sha256(body.encode()).hexdigest()) for name, body in FILES]

    def workbench(self, page, origin, api, key):
        page.goto(origin + "/#task=" + key)
        expect(page.locator("#state")).to_have_text("已完成", timeout=15000)
        expect(page.locator("#instruction")).to_have_text(QUESTION)
        expect(page.locator("#counts")).to_have_text("已就绪 3 / 3")
        row = api.task(key)
        result = page.locator("#result").text_content()
        self.assertEqual(row["result"], dict(mode="literal-fields", text=result, files=self.manifest()))
        self.assertEqual(result.partition("\n\n")[0].splitlines(), [
            "日期顺序（从早到晚） · 已核对全部 3 份附件",
            "2026-02-01：附件 2", "2026-02-02：附件 3", "2026-02-03：附件 1",
            "最晚日期 · 2026-02-03：附件 1",
        ])
        with page.expect_download() as downloaded:
            page.locator("#downloadResult").click()
        self.assertIsNone(downloaded.value.failure())
        markdown = Path(downloaded.value.path()).read_bytes()
        self.assertIn(result.encode(), markdown)
        self.assertNotIn("/api/tasks/", markdown.decode())
        for item in self.manifest():
            self.assertIn(item["sha256"].encode(), markdown)
        page.locator("#hashes summary").click()
        for i, (name, body) in enumerate(FILES):
            title = f"附件 {i + 1} · {name}"
            page.get_by_role("button", name="查看原文：" + title, exact=True).click()
            expect(page.locator("#sourceName")).to_have_text(title)
            expect(page.locator("#sourceStatus")).to_have_text("已核对原始字节的 SHA-256。")
            self.assertEqual(page.locator("#sourceBody").text_content(), body.removeprefix("\ufeff"))
            page.locator("#sourceClose").click()
        return result, markdown

    def assert_inline(self, page, api, a, key):
        self.select(page, THREAD_A)
        row = page.locator(f'#linkedTaskList [data-inline-batch="{key}"]')
        expect(row).to_be_visible(timeout=15000)
        result = row.locator(".inline-task-result")
        expect(result).to_contain_text("最晚日期 · 2026-02-03：附件 1", timeout=15000)
        expected = api.task(key)["result"]["text"]
        self.assertEqual(result.text_content(), expected)
        self.assertEqual(self.links(api, a), [dict(task_id=key, state="complete", inline=True)])
        self.assertTrue(page.url.endswith("/assistant") or "/assistant#" in page.url)
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
        return expected

    def test_one_explicit_batch_with_lost_receipts_and_exact_restart(self):
        if not os.environ.get("CHROME"):
            self.skipTest("provide CHROME in a loopback-only Linux namespace")
        self.assertTrue(_isolated(), "fresh loopback-only namespace required")
        db = Path(self.enterContext(TemporaryDirectory())) / "chat-fixture.sqlite"
        chromium = self.enterContext(sync_playwright()).chromium
        browser = chromium.launch(executable_path=os.environ["CHROME"], args=[
            "--no-sandbox", "--no-proxy-server", "--disable-background-networking", "--disable-component-update",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
        self.addCleanup(browser.close)
        ctx = browser.new_context(accept_downloads=True, viewport={"width": 1280, "height": 780})
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        errors, external, posts, registrations, uploads, denied = [], [], [], [], [], set()
        page.on("pageerror", lambda error: errors.append(str(error)))

        def route_request(route):
            req = route.request
            if not req.url.startswith(origin + "/"):
                external.append(req.url)
                return route.abort()
            if req.method != "POST":
                return route.continue_()
            posts.append(req.url.removeprefix(origin))
            if req.url.endswith("/attachment-batches"):
                kind, log = "register", registrations
            elif req.url.endswith("/files"):
                kind, log = "upload", uploads
            else:
                return route.continue_()
            # Forward exactly once to the real service and read its genuine
            # committed response. Only withhold delivery to the browser.
            reply = route.fetch(max_redirects=0)
            log.append((req.url.removeprefix(origin), req.post_data_json, reply.status, reply.json()))
            if kind not in denied and reply.ok:
                denied.add(kind)
                return route.abort("failed")
            route.fulfill(response=reply)

        ctx.route("**/*", route_request)
        with service(db, "synthetic") as (port, first_pid):
            api, origin = LocalAPI(port), f"http://127.0.0.1:{port}"
            a, b = (api.request("/api/assistant/threads", {"title": title})["id"] for title in (THREAD_A, THREAD_B))
            page.goto(origin + "/assistant")
            self.select(page, THREAD_A)
            expect(page.locator("#chatAddFiles")).to_be_visible()
            for i, (name, body) in enumerate(FILES, 1):
                with page.expect_file_chooser() as chooser:
                    page.locator("#chatAddFiles").click()
                chooser.value.set_files(dict(name=name, mimeType="text/plain", buffer=body.encode()))
                expect(page.locator("#chatFiles li")).to_have_count(i)
                self.assertEqual(posts, [])
                self.assertEqual(api.tasks(), [])
            page.locator("#prompt").fill(QUESTION)
            expect(page.locator("#send")).to_have_text("发送附件任务")
            page.locator("#send").click()
            retry = page.locator("#chatRetryFiles")
            expect(retry).to_be_visible(timeout=15000)

            self.assertEqual(len(registrations), 1)
            reg_path, reg_body, first_status, receipt = registrations[0]
            key, request_id = receipt["batch_id"], reg_body["request_id"]
            self.assertEqual(reg_path, self.thread_root(a) + "/attachment-batches")
            self.assertRegex(request_id, "^[a-f0-9]{32}$")
            self.assertEqual(reg_body, dict(request_id=request_id, instruction=QUESTION, expected=3,
                                           files=self.manifest()))
            self.assertEqual((first_status, receipt["thread_id"]), (201, a))
            self.assertEqual(uploads, [])
            self.assertEqual(api.task(key)["ready"], 0)
            # A partial direct-chat batch is not an ordinary Workbench intake.
            # Verify the legacy view leads the owner back rather than offering
            # a picker that cannot submit the original request's staged files.
            side = ctx.new_page()
            try:
                side.goto(origin + "/#task=" + key)
                expect(side.locator("#hint")).to_contain_text("回到原会话续传")
                expect(side.locator("#add")).to_be_hidden()
            finally:
                side.close()
            self.assert_other_thread_clear(page, api, b)

            self.select(page, THREAD_A)
            expect(retry).to_be_visible()
            with page.expect_event("requestfailed", predicate=lambda req: req.url.endswith("/files"), timeout=15000):
                retry.click()
            expect(retry).to_be_visible(timeout=15000)
            expect(retry).to_be_enabled()
            self.assertEqual(len(uploads), 1)
            self.assertEqual(api.task(key)["ready"], 1)
            before_retry = api.task(key)
            with self.assertRaises(ClientError):
                api.request(f"/api/tasks/{key}/files", dict(
                    event_id=f"{request_id}:0", filename=FILES[0][0],
                    data=b64encode(b"Date: 2026-01-01\n").decode()))
            self.assertEqual(api.task(key), before_retry)
            self.assert_other_thread_clear(page, api, b)
            self.select(page, THREAD_A)
            retry.click()

            inline = self.assert_inline(page, api, a, key)
            self.assert_other_thread_clear(page, api, b)
            self.assertEqual(denied, {"register", "upload"})
            self.assertGreaterEqual(len(registrations), 2)
            for path, body, status, response in registrations[1:]:
                self.assertEqual((path, body, status, response), (reg_path, reg_body, 200, receipt))
            ids = [body["event_id"] for _, body, _, _ in uploads]
            self.assertEqual(ids, [f"{request_id}:{i}" for i in (0, 0, 1, 2)])
            self.assertEqual(uploads[0][:2], uploads[1][:2])
            self.assertTrue(all(path == f"/api/tasks/{key}/files" and status == 200
                                for path, _, status, _ in uploads))
            self.assertEqual([row["batch_id"] for row in api.tasks()], [key])
            self.assertEqual({p for p in posts if not "/sources/" in p},
                             {reg_path, f"/api/tasks/{key}/files"})
            saved = self.workbench(page, origin, api, key)
            self.assertEqual(saved[0], inline)
            page.goto("about:blank")

        before = len(registrations), len(uploads)
        with service(db, "") as (port, final_pid):
            self.assertNotEqual(first_pid, final_pid)
            api, origin = LocalAPI(port), f"http://127.0.0.1:{port}"
            page.set_viewport_size({"width": 390, "height": 780})
            page.goto(origin + "/assistant")
            self.assert_other_thread_clear(page, api, b)
            self.assertEqual(self.assert_inline(page, api, a, key), inline)
            self.assertEqual(self.workbench(page, origin, api, key), saved)
            self.assertEqual([row["batch_id"] for row in api.tasks()], [key])
            page.goto("about:blank")
        self.assertEqual(before, (len(registrations), len(uploads)))
        self.assertEqual(errors, [])
        self.assertEqual(external, [])
        print(f"Chromium {browser.version}: three picks, two committed-but-lost receipts, one batch in A, "
              "originals and export identical across two service processes.", flush=True)


if __name__ == "__main__":
    main()
