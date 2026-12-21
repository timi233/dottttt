"""Served Web composer, actual loopback SQLite, synthetic transport loss."""
from pathlib import Path
from shutil import which
from subprocess import run
from tempfile import TemporaryDirectory
from unittest import TestCase

from assistant_desktop import AssistantAPI, BASE
from test_task_alerts import running_service


class SeparateAttachmentWeb(TestCase):
    def test_frozen_batch_and_independent_text_receipts(self):
        node = which("node")
        if not node:
            self.skipTest("Node is needed to execute the served script")
        directory = Path(self.enterContext(TemporaryDirectory(prefix="web-separate-text-")))
        port = self.enterContext(running_service(directory / "synthetic.sqlite"))
        api = AssistantAPI(port)
        ids = [api.request(BASE + "/threads", {"title": "同名会话"})["id"] for _ in range(2)]
        script = Path(__file__).parent / "evidence" / "browser" / "test_separate_attachment_text.cjs"
        result = run([node, str(script), str(port), *ids], timeout=40, capture_output=True, text=True,
                     encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("3 saved turns", result.stdout)
