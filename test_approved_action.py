"""Synthetic local-only acceptance for preview-bound device writes."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from approved_action import MarkdownActions


class ActionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name, "workspace.db")
        sqlite3.connect(self.path).close()
        self.service = self.open()

    def open(self):
        service = MarkdownActions(self.path)
        self.addCleanup(service.close)
        return service

    def proposal(self):
        return self.service.propose("合成报告", "# Sample\r\n\n合成内容  \n")

    def test_preview_decision_and_exact_bytes(self):
        p = self.proposal()
        self.assertFalse(self.service.root.exists())
        self.assertEqual(p["kind"], "write_local_markdown_v1")
        self.assertEqual(p["title"], "合成报告")
        self.assertEqual(Path(p["destination"]).parent, self.service.root)
        self.assertEqual(Path(p["destination"]).suffix, ".md")
        self.assertEqual(p["text"], "# Sample\n\n合成内容  \n")
        self.assertEqual(p["content_sha256"], hashlib.sha256(p["text"].encode()).hexdigest())
        p2 = self.proposal()
        for args in [(p["id"], p2["binding"], True), (p["id"], p["binding"], 1)]:
            with self.assertRaises(ValueError):
                self.service.decide(*args)
        self.assertFalse(self.service.root.exists())
        rejected = self.service.decide(p2["id"], p2["binding"], False)
        self.assertEqual(rejected["state"], "rejected")
        self.assertEqual(self.service.decide(p2["id"], p2["binding"], False), rejected)
        with self.assertRaises(ValueError):
            self.open().decide(p2["id"], p2["binding"], True)
        self.assertFalse(self.service.root.exists())
        r = self.open().decide(p["id"], p["binding"], True)
        self.assertEqual(r["state"], "written")
        self.assertIsNotNone(r["decided_at"])
        self.assertIsNotNone(r["written_at"])
        dest = Path(p["destination"])
        self.assertEqual(dest.read_bytes(), p["text"].encode())
        self.assertEqual(list(self.service.root.iterdir()), [dest])
        self.assertEqual(self.service.decide(p["id"], p["binding"], True), r)
        dest.unlink()
        self.assertEqual(self.service.decide(p["id"], p["binding"], True), r)
        self.assertFalse(dest.exists())

    def test_never_overwrites_or_adopts_same_bytes(self):
        for identical in (False, True):
            p = self.proposal()
            dest = Path(p["destination"])
            dest.parent.mkdir(exist_ok=True)
            old = p["text"].encode() if identical else b"unrelated"
            dest.write_bytes(old)
            with self.assertRaisesRegex(ValueError, "未覆盖"):
                self.service.decide(p["id"], p["binding"], True)
            self.assertEqual(dest.read_bytes(), old)
            self.assertEqual(self.service.list()[0]["state"], "approved")
            self.assertIsNone(self.service.list()[0]["written_at"])
            with self.assertRaisesRegex(ValueError, "未覆盖"):
                self.open().decide(p["id"], p["binding"], True)
            self.assertEqual(dest.read_bytes(), old)

    def test_retry_after_publication_before_receipt_and_concurrent_approval(self):
        service = self.service
        p = self.proposal()
        real = service._publish
        def interrupted(row):
            real(row)
            raise RuntimeError("simulated stop before receipt")
        service._publish = interrupted
        with self.assertRaises(RuntimeError):
            service.decide(p["id"], p["binding"], True)
        self.assertEqual(Path(p["destination"]).read_bytes(), p["text"].encode())
        self.assertEqual(service.list()[0]["state"], "approved")
        one, two = self.open(), self.open()
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(s.decide, p["id"], p["binding"], True) for s in (one, two)]
            a, b = (f.result() for f in futures)
        self.assertEqual(a, b)
        self.assertEqual(a["state"], "written")
        self.assertEqual(list(self.service.root.iterdir()), [Path(p["destination"])])

    def test_refuses_linked_output_directory(self):
        p = self.proposal()
        other = self.path.parent / "other"
        other.mkdir()
        try:
            self.service.root.symlink_to(other, target_is_directory=True)
        except OSError:
            self.skipTest("OS did not permit creating a test directory link")
        with self.assertRaises(ValueError):
            self.service.decide(p["id"], p["binding"], True)
        self.assertEqual(list(other.iterdir()), [])

    def test_rejects_invalid_inputs_and_never_populates_exports_on_read(self):
        for title, body in [("a\nb", "ok"), ("A\u202eB","ok"), ("title"," "),
                            ("title","x\x00"), ("title", "行"*11000)]:
            with self.assertRaises(ValueError):
                self.service.propose(title, body)
        self.assertEqual(self.open().list(), [])
        self.assertFalse(self.service.root.exists())


class HttpTest(unittest.TestCase):
    def test_real_server_restart_and_explicit_action_route(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)/"data.sqlite"
            folder = Path(__file__).resolve().parent
            def start():
                proc = subprocess.Popen([sys.executable, "-u", "server.py", "--db", str(data),
                                         "--port", "0"], cwd=folder,
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                first = proc.stdout.readline()
                if not first.startswith("Local Assistant: http://127.0.0.1:"):
                    proc.terminate(); proc.wait(timeout=5)
                    self.fail("local server failed to start: " + first)
                base = first.partition("http://")[2].partition("/")[0]
                return proc, "http://" + base + "/api/assistant"
            def stop(proc):
                proc.terminate(); proc.wait(timeout=5); proc.stdout.close()
            def req(url, obj=None):
                r = Request(url, data=None if obj is None else json.dumps(obj).encode(),
                            headers={"Content-Type":"application/json"})
                with urlopen(r, timeout=4) as f:
                    return json.load(f)
            server, base = start()
            try:
                bad = {"title":"synthetic", "text":"sample", "destination":str(Path(tmp)/"other.md")}
                with self.assertRaises(HTTPError) as cm:
                    req(base+"/actions", bad)
                self.assertEqual(cm.exception.code, 400)
                cm.exception.close()
                p = req(base+"/actions", {"title":"synthetic", "text":"# Synthetic test\n"})
                self.assertEqual(req(base)["actions"][0], p)
                self.assertFalse(Path(p["destination"]).exists())
            finally:
                stop(server)
            server, base = start()
            try:
                q = req(base)["actions"][0]
                self.assertEqual(q, p)
                r = req(base+"/actions", {"id":q["id"], "binding":q["binding"], "approve":True})
                self.assertEqual(r["state"],"written")
                self.assertEqual(Path(r["destination"]).read_bytes(),b"# Synthetic test\n")
                self.assertFalse((Path(tmp)/"other.md").exists())
            finally:
                stop(server)


if __name__ == "__main__":
    unittest.main()
