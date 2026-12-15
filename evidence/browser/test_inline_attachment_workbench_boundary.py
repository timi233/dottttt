"""The Workbench is read-only for a collecting batch opened from a chat."""
from base64 import b64encode
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from desktop import LocalAPI
from evidence.browser.test_chat_attachment_batches_browser import service
from evidence.mobile.test_outbound_owner_process_ipc import _isolated


class WorkbenchBoundary(TestCase):
    def test_original_chat_is_the_only_resume_surface(self):
        chrome = os.environ.get("CHROME")
        if not chrome:
            self.skipTest("provide CHROME in a loopback-only namespace")
        self.assertTrue(_isolated(), "fresh loopback-only namespace required")
        db = Path(self.enterContext(TemporaryDirectory())) / "draft.sqlite"
        browser = self.enterContext(sync_playwright()).chromium.launch(executable_path=chrome, args=[
            "--no-sandbox", "--no-proxy-server", "--disable-background-networking",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
        self.addCleanup(browser.close)
        for lifetime in range(2):
            with service(db, "") as (port, _pid):
                api = LocalAPI(port)
                if lifetime == 0:
                    owner = api.request("/api/assistant/threads", {"title": "交接"})["id"]
                    instructions = "每份附件的负责人是谁？"
                    sid = uuid4().hex
                    bodies = [b"Owner: Finch\n", b"Owner: Wren\n", b"Owner: Swift\n"]
                    names = ["登记一.txt", "待收原件二.txt", "待收原件三.txt"]
                    manifest = [{"filename": name, "sha256": sha256(body).hexdigest()}
                                for name, body in zip(names, bodies)]
                    batch = api.request(f"/api/assistant/threads/{owner}/attachment-batches", {
                        "request_id": sid, "instruction": instructions, "expected": 3, "files": manifest,
                    }, source_preview=True)["batch_id"]
                    api.request(f"/api/tasks/{batch}/files", {
                        "event_id": sid + ":0", "filename": names[0], "data": b64encode(bodies[0]).decode(),
                    }, source_preview=True)
                origin = f"http://127.0.0.1:{port}"
                page = browser.new_page()
                self.addCleanup(page.close)
                writes = []
                page.on("request", lambda req: writes.append(req.url) if req.method != "GET" else None)
                page.goto(origin + "/#task=" + batch)
                expect(page.locator("#counts")).to_have_text("已就绪 1 / 3")
                expect(page.locator("#hint")).to_have_text(
                    "请回到原会话续传这批附件。关过窗口的话，只需重新选择还没收齐的原件。")
                expect(page.locator("#add")).to_be_hidden()
                expect(page.locator("#start")).to_be_disabled()
                expect(page.locator("#files")).to_have_text(names[0])
                task = api.task(batch)
                self.assertIs(task["inline_collecting"], True)
                self.assertEqual(task["ready"], 1)
                evidence = json.dumps(task, ensure_ascii=False)
                for private in (names[1], names[2], manifest[1]["sha256"], manifest[2]["sha256"]):
                    self.assertNotIn(private, evidence, "Workbench shouldn't serve the unreceived manifest")
                    self.assertNotIn(private, page.locator("body").inner_text())
                self.assertEqual(writes, [])


if __name__ == "__main__":
    main()
