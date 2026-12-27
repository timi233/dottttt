"""Source equivalent of the installed EXE gate; never a Windows install claim."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase

from playwright.sync_api import sync_playwright

from assistant_desktop import AssistantAPI, BASE
from evidence.browser.installed_first_offline_flow import exercise, verify_sqlite
from test_task_alerts import running_httpd


class FirstOfflineEdgeCompatibleBrowser(TestCase):
    def test_real_owner_existing_workspace_response_drop_and_exact_read(self):
        chrome = os.environ.get("CHROME")
        if not chrome:
            self.skipTest("set CHROME to an existing Chromium-based browser")
        with TemporaryDirectory(prefix="first-offline-edge-source-") as tmp:
            db = Path(tmp) / "assistant.sqlite"
            with running_httpd(db) as seed:
                existing = AssistantAPI(seed.server_port).request(BASE + "/threads", {"title": "Synthetic previous thread"})["id"]
                AssistantAPI(seed.server_port).chat(existing, "Earlier conversation retained")
            with running_httpd(db) as service, sync_playwright() as pw:
                browser = pw.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
                try:
                    evidence = exercise(browser, service.server_port, existing, label="Source Chromium, not installed Windows")
                finally:
                    browser.close()
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as read:
                verify_sqlite(read, evidence)
