"""Exercise the installed, offline Unix workbench with three synthetic local files.

Run directly on a private graphical desktop. No model, external IM, or live
profile. Uses the existing install suite's per-test HOME and owned process.
"""
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from desktop import LocalAPI  # noqa: E402
from evidence.desktop import installed_chat_batch, installed_chronology  # noqa: E402
from evidence.office import installed_xlsx  # noqa: E402
from unix.test_install import InstallerTests, query  # noqa: E402

BASE = "/api/assistant"


class InstalledLocalAcceptance(InstallerTests):
    def test_installed_chronology(self):
        source = self.release_source("isolated source")
        identity = self.source("source-id", root=source)
        self.check(identity)
        self.check(self.source("install", "--expect-source-sha256", identity.stdout.strip(), root=source))
        source.rename(self.work / "source moved before launch")
        for file in ("attachment_chronology.py", "attachment_version_changes.py", "xlsx_intake.py", "xlsx_query.py"):
            self.assertEqual((self.installed_version() / file).read_bytes(), (ROOT / file).read_bytes())
        with self.app(self.db) as port:
            receipt = installed_chronology.collect(port)
            worksheet = installed_xlsx.collect(port)
            pending = installed_chat_batch.collect(port)
        with self.app(self.db) as port:
            installed_chronology.verify_restart(port, receipt)
            installed_xlsx.verify_restart(port, worksheet)
            batch = installed_chat_batch.complete(port, pending)
        with self.app(self.db) as port:
            installed_chat_batch.verify_restart(port, batch)
        before = self.db.read_bytes()
        self.check(self.managed("remove"))
        self.assertEqual(self.db.read_bytes(), before)

    def test_installed_product_workbench(self):
        # Identify the exact installer + allowlisted payload in this checkout.
        # This compares test inputs across stages, not publisher authenticity.
        identity = self.source("source-id")
        self.check(identity)
        source_id = identity.stdout.strip()
        self.assertRegex(source_id, r"^[a-f0-9]{64}$")
        self.check(self.source("install", "--expect-source-sha256", source_id))
        installed = self.doc()
        self.assertEqual(sha256(self.entry.read_bytes()).hexdigest(), installed["manager"])
        self.assertEqual(sha256((self.installed_version() / "payload.json").read_bytes()).hexdigest(),
                         installed["active"])
        receipt = json.dumps({"manager": installed["manager"], "payload": installed["active"], "schema": 1},
                             sort_keys=True, separators=(",", ":")) + "\n"
        self.assertEqual(sha256(receipt.encode("ascii")).hexdigest(), source_id)
        docs = [
            ("handover.txt", "项目：一号\n编号：MINT-883\n归档：已归档\n"),
            ("registry.log", "项目：二号\n负责人：汪晓\n归档：待归档\n"),
            ("cost.txt", "项目：三号\n天数：13\n"),
        ]
        files = []
        for name, body in docs:
            path = self.work / name
            path.write_bytes(body.encode("utf-8"))
            files.append(path)
        with self.app(self.db) as port:
            api = LocalAPI(port)
            self.assertFalse(api.request(BASE)["model_enabled"])
            task = api.create("查原文字段：编号、负责人、天数、归档、费率", 3)["batch_id"]
            for path in files[:2]:
                api.upload(task, path)
            self.assertEqual(api.task(task)["state"], "collecting")
            self.assertEqual(api.request(BASE)["alerts"], [])
        with self.app(self.db) as port:
            api = LocalAPI(port)
            api.upload(task, files[0])
            self.assertEqual(api.task(task)["state"], "collecting")
            self.assertEqual(api.request(BASE)["alerts"], [])
            api.upload(task, files[2])
            end = time.monotonic() + 8
            while time.monotonic() < end and api.task(task)["state"] not in ("complete", "failed"):
                time.sleep(.02)
            row = api.task(task)
            self.assertEqual(row["state"], "complete")
            result = row["result"]
            self.assertEqual(result["mode"], "literal-fields")
            self.assertEqual(len(result["files"]), 3)
            for name, body in docs:
                self.assertIn(name, result["text"])
                self.assertIn(body.splitlines()[1], result["text"])
                self.assertIn(sha256(body.encode()).hexdigest(), result["text"])
            self.assertIn("归档：有多处匹配", result["text"])
            self.assertIn("费率：未找到精确匹配", result["text"])
            url = api.path(task) + "/result.md"
            exported = query(port, url)
            self.assertIn(result["text"].encode(), exported)
            api.upload(task, files[2])
            self.assertEqual(len(api.tasks()), 1)
            notices = api.request(BASE)["alerts"]
            self.assertEqual(len(notices), 1)
            self.assertEqual(notices[0]["task_id"], task)
            self.assertEqual(notices[0]["outcome"], "complete")
        with self.app(self.db) as port:
            api = LocalAPI(port)
            self.assertEqual(api.request(BASE)["alerts"], notices)
            api.request(BASE + "/alerts", {"id": notices[0]["id"], "dismiss": True})
            self.assertEqual(api.request(BASE)["alerts"], [])
            self.assertEqual(query(port, url), exported)
        with self.app(self.db) as port:
            api = LocalAPI(port)
            self.assertEqual(api.request(BASE)["alerts"], [])
            self.assertEqual(query(port, url), exported)
            self.assertEqual(api.task(task)["result"], result)
        self.check(self.managed("status"), detail=installed["active"])
        self.assertEqual(self.doc(), installed)
        before = self.db.read_bytes()
        self.check(self.managed("remove"))
        self.assertFalse(self.program.exists())
        self.assertEqual(self.db.read_bytes(), before)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
        print(json.dumps({
            "source_sha256": source_id, "payload_sha256": installed["active"],
            "app_lifetimes": 4, "uploads": 5, "distinct_sources": 3, "tasks": 1,
            "absent": 1, "ambiguous": 1, "notices": 1, "dismissed_after_restart": True,
            "export_identical_after_restarts": True, "export_sha256": sha256(exported).hexdigest(),
            "uninstall_preserved_db": True, "db_integrity": "ok", "model": False,
            "entry": "installed-offline-unix-desktop-client-http",
        }, sort_keys=True))


if __name__ == "__main__":
    if sys.platform not in ("darwin", "linux") or (sys.platform == "linux" and not os.getenv("DISPLAY")):
        sys.exit("Run on a macOS desktop or on Linux with a private X display.")
    tests = [InstalledLocalAcceptance(name) for name in
             ("test_installed_product_workbench", "test_installed_chronology")]
    outcome = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(tests))
    sys.exit(0 if outcome.wasSuccessful() and not outcome.skipped else 1)
