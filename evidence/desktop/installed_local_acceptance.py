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
from openqa_publication import ATTACHMENT_WITHHELD_LABEL, ATTACHMENT_WITHHELD_MODE, ATTACHMENT_WITHHELD_TEXT  # noqa: E402
from test_docx_evidence import QUERY as DOCX_QUERY, document as synthetic_docx  # noqa: E402
from unix.test_install import InstallerTests, command, query  # noqa: E402

BASE = "/api/assistant"


class InstalledLocalAcceptance(InstallerTests):
    def test_installed_bad_word_selection_preserves_active_mixed_draft_and_prior_task(self):
        self.check(self.source("install"))
        package = self.installed_version()
        for name in ("assistant_desktop.py", "server.py", "docx_evidence.py"):
            self.assertEqual((package / name).read_bytes(), (ROOT / name).read_bytes())
        source_bytes = {
            "previous": ("已有记录.txt", "负责人：原任务无改动\n".encode()),
            "staged": ("已选.txt", "负责人：合成 TXT 一\n".encode()),
            "word": ("兼容.docx", synthetic_docx("交接", "负责人：合成 Word 二")),
            "text": ("另选.txt", "负责人：合成 TXT 三\n".encode()),
        }
        source_bytes["bad"] = ("损坏.docx", source_bytes["word"][1][:-5])
        params = {"question": DOCX_QUERY}
        for key, (filename, blob) in source_bytes.items():
            path = self.work / filename
            path.write_bytes(blob)
            params[key] = str(path)

        request = installed_chronology.request
        with self.app(self.db) as port:
            driver = ("import runpy, sys; sys.path.insert(0, sys.argv[1]); "
                      "del sys.argv[:2]; runpy.run_path(sys.argv[0], run_name='__main__')")
            tested = command((sys.executable, "-IB", "-c", driver, package,
                              ROOT / "evidence/desktop/installed_mixed_selection_driver.py",
                              port, json.dumps(params)), self.home, timeout=55)
            self.check(tested)
            self.assertEqual(tested.stderr, "")
            info = json.loads(tested.stdout)
            task_path = "/api/tasks/" + info["task"]
            row = request(port, task_path)
            self.assertEqual((row["ready"], row["state"]), (3, "complete"))
            seal = [dict(filename=source_bytes[k][0], sha256=sha256(source_bytes[k][1]).hexdigest())
                    for k in ("staged", "word", "text")]
            self.assertEqual(row["result"]["files"], seal)
            self.assertIn("未给出 Word 字段结果", row["result"]["text"])
            self.assertIn("不从混合格式里只挑一部分", row["result"]["text"])
            self.assertNotIn("原文段落：", row["result"]["text"])
            for i, phrase in enumerate(("负责人：合成 TXT 一", "负责人：合成 Word 二", "负责人：合成 TXT 三")):
                self.assertIn(phrase, request(port, task_path + f"/sources/{i}", {})["text"])
            self.assertEqual(len(request(port, BASE)["alerts"]), 2)
        with closing(sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True)) as db:
            self.assertEqual(db.execute("SELECT event_id, content FROM files WHERE batch_id=? ORDER BY seq",
                                        (info["task"],)).fetchall(),
                             [(f"{info['request']}:{i}", source_bytes[key][1])
                              for i, key in enumerate(("staged", "word", "text"))])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM workbench_chat_batch_requests").fetchone(), (2,))

    def native_resume_driver(self, package, port, phase, params):
        driver = ("import runpy, sys; sys.path.insert(0, sys.argv[1]); "
                  "del sys.argv[:2]; runpy.run_path(sys.argv[0], run_name='__main__')")
        result = command((sys.executable, "-IB", "-c", driver, package,
                          ROOT / "evidence/desktop/installed_resume_driver.py",
                          phase, port, json.dumps(params)), self.home, timeout=35)
        self.check(result)
        self.assertEqual(result.stderr, "")
        return json.loads(result.stdout)

    def test_installed_native_word_resume_originals_and_open_question_abstention(self):
        if not __debug__:
            self.fail("installed Word resume evidence requires assertions")
        self.check(self.source("install"))
        package = self.installed_version()
        for name in ("assistant_desktop.py", "desktop.py", "server.py", "docx_evidence.py"):
            self.assertEqual((package / name).read_bytes(), (ROOT / name).read_bytes())
        request = installed_chronology.request
        fixture = installed_chat_batch
        for name, question, mode in (
                ("exact", DOCX_QUERY, "literal-fields"),
                ("open", "总结三份 Word 的风险并建议由谁负责", ATTACHMENT_WITHHELD_MODE)):
            with self.subTest(case=name):
                profile = self.data / (name + ".sqlite")
                old, new = self.work / (name + "-old"), self.work / (name + "-new")
                filename = "同名交接.docx"
                originals = tuple(f"负责人：SYNTHETIC-{name}-{i}" for i in range(1, 4))
                raw = tuple(synthetic_docx("交接资料", paragraph) for paragraph in originals)
                manifest = tuple(dict(filename=filename, sha256=sha256(blob).hexdigest()) for blob in raw)
                picked = [old / str(i) / filename for i in range(3)]
                for path, blob in zip(picked, raw):
                    path.parent.mkdir(parents=True)
                    path.write_bytes(blob)
                with self.app(profile) as port:
                    self.assertIs(request(port, BASE)["model_enabled"], False)
                    info = self.native_resume_driver(package, port, "start", {
                        "question": question, "paths": [str(path) for path in picked]})
                    pending = fixture.Pending(info["thread"], info["other"], info["task"], info["request"], manifest)
                    before = request(port, pending.task)
                    self.assertEqual((before["state"], before["ready"], before["result"]), ("collecting", 1, None))
                    self.assertEqual(fixture.alerts(port, pending), [])
                    request(port, pending.task + "/sources/0", {}, status=409)
                # Both subprocesses have exited. Only the first BLOB may be
                # durable; the next window must read two newly selected files.
                with closing(sqlite3.connect(profile.as_uri() + "?mode=ro", uri=True)) as db:
                    self.assertEqual(db.execute("SELECT event_id, content FROM files ORDER BY seq").fetchall(),
                                     [(pending.request_id + ":0", raw[0])])
                reselected = [new / str(i) / filename for i in (1, 2)]
                for previous, chosen in zip(picked[1:], reselected):
                    chosen.parent.mkdir(parents=True)
                    previous.rename(chosen)
                old.rename(self.work / (name + "-previous-selection-moved"))
                with self.app(profile) as port:
                    self.assertIs(request(port, BASE)["model_enabled"], False)
                    route = f"{BASE}/threads/{pending.thread}/attachment-batches"
                    self.assertEqual(request(port, route)["batches"], [{
                        "request_id": pending.request_id, "task_id": pending.task_id,
                        "instruction": question, "files": list(manifest), "received": 1}])
                    self.assertEqual(self.native_resume_driver(package, port, "resume", info | {
                        "paths": [str(path) for path in reselected]
                    }), {"uploads": 2, "registration": 0})
                    deadline = time.monotonic() + 8
                    while (row := request(port, pending.task))["state"] not in ("complete", "failed"):
                        if time.monotonic() >= deadline:
                            self.fail("a resumed installed Word task did not finish")
                        time.sleep(.02)
                    self.assertEqual((row["state"], row["ready"]), ("complete", 3))
                    result = row["result"]
                    self.assertEqual((result["mode"], result["files"]), (mode, list(manifest)))
                    self.assertEqual(request(port, route), {"batches": []})
                    export = request(port, pending.task + "/result.md")
                    self.assertIn(result["text"].encode(), export)
                    if mode == ATTACHMENT_WITHHELD_MODE:
                        self.assertEqual(result["text"], ATTACHMENT_WITHHELD_TEXT)
                        self.assertIn(ATTACHMENT_WITHHELD_LABEL.encode(), export)
                        for original in originals:
                            self.assertNotIn(original.encode(), export)
                    else:
                        for i, paragraph in enumerate(originals, 1):
                            self.assertIn(f"附件 {i} · {filename} · word/document.xml · 正文第 2 段\n"
                                          f"原文段落：{paragraph}", result["text"])
                    notice, = fixture.alerts(port, pending)
                    self.assertEqual(notice["outcome"], "complete")
                with self.app(profile) as port:
                    fixture.links(port, pending, "complete")
                    self.assertIs(request(port, BASE)["model_enabled"], False)
                    self.assertEqual(self.native_resume_driver(package, port, "source", info),
                                     {"opened_original_task": pending.task_id})
                    self.assertEqual(request(port, pending.task)["result"], result)
                    self.assertEqual(request(port, pending.task + "/result.md"), export)
                    self.assertEqual(fixture.alerts(port, pending), [notice])
                    for i, paragraph in enumerate(originals):
                        self.assertEqual(request(port, pending.task + f"/sources/{i}", {}), {
                            "kind": "docx", "text": "正文第 1 段：交接资料\n\n正文第 2 段：" + paragraph,
                            "word_locator": {"task_id": pending.task_id, "attachment": i + 1,
                                             "sha256": sha256(raw[i]).hexdigest(), "paragraph_count": 2},
                        })
                with closing(sqlite3.connect(profile.as_uri() + "?mode=ro", uri=True)) as db:
                    self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
                    self.assertEqual(db.execute("SELECT id, outcome FROM workbench_tasks").fetchall(),
                                     [(pending.task_id, "complete")])
                    self.assertEqual(db.execute("SELECT event_id, content FROM files ORDER BY seq").fetchall(),
                                     [(f"{pending.request_id}:{i}", blob) for i, blob in enumerate(raw)])

    def test_closed_client_reselects_remaining_files_after_real_installed_restart(self):
        if not __debug__:
            self.fail("installed resume evidence requires assertions")
        self.check(self.source("install"))
        package = self.installed_version()
        for name in ("assistant_desktop.py", "desktop.py", "server.py", "assistant_web.html"):
            self.assertEqual((package / name).read_bytes(), (ROOT / name).read_bytes())

        fixture = installed_chat_batch
        old, new = self.work / "previous window's selection", self.work / "new window's selection"
        old.mkdir()
        new.mkdir()
        for name, content in fixture.FILES:
            (old / name).write_bytes(content.encode())
        manifest = tuple({"filename": name, "sha256": sha256(body.encode()).hexdigest()}
                         for name, body in fixture.FILES)

        with self.app(self.db) as port:
            info = self.native_resume_driver(package, port, "start", {
                "question": fixture.QUESTION, "paths": [str(old / name) for name, _ in fixture.FILES]})
            pending = fixture.Pending(info["thread"], info["other"], info["task"], info["request"], manifest)
            self.assertEqual(fixture.alerts(port, pending), [])
        # Both Tk client and owning launcher processes have exited. None of the
        # unadded file bytes were persisted (only confirmed original and frozen manifest).
        with closing(sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute("SELECT event_id, content FROM files WHERE batch_id=? ORDER BY seq",
                              (pending.task_id,)).fetchall()
            self.assertEqual(rows, [(pending.request_id + ":0", fixture.FILES[0][1].encode())])
            self.assertEqual(db.execute(
                "SELECT manifest FROM workbench_chat_batch_requests WHERE request_id=?", (pending.request_id,)
            ).fetchall(), [(json.dumps(manifest, ensure_ascii=False, separators=(",", ":")),)])
        for name, content in fixture.FILES[1:]:
            self.assertNotIn(content.encode(), self.db.read_bytes())
            (old / name).rename(new / name)
        old.rename(self.work / "previous location is gone")

        with self.app(self.db) as port:
            request = installed_chronology.request
            route = f"{BASE}/threads/{pending.thread}/attachment-batches"
            metadata, = request(port, route)["batches"]
            self.assertEqual(metadata, {"request_id": pending.request_id, "task_id": pending.task_id,
                                        "instruction": fixture.QUESTION, "files": list(manifest), "received": 1})
            self.assertEqual(request(port, f"{BASE}/threads/{pending.other}/attachment-batches"), {"batches": []})
            self.assertEqual(self.native_resume_driver(package, port, "resume", info | {
                "paths": [str(new / name) for name, _ in fixture.FILES[1:]]
            }), {"uploads": 2, "registration": 0})
            deadline = time.monotonic() + 8
            while (row := request(port, pending.task))["state"] not in ("complete", "failed"):
                if time.monotonic() >= deadline:
                    self.fail("a resumed installed task did not finish")
                time.sleep(.02)
            self.assertEqual(row["state"], "complete")
            self.assertEqual(row["result"]["files"], list(manifest))
            self.assertEqual(request(port, route), {"batches": []})
            self.assertEqual([item["task_id"] for item in request(
                port, f"{BASE}/threads/{pending.thread}/task-links")["tasks"]], [pending.task_id])
            result = row["result"]
            self.assertEqual(result["mode"], "literal-fields")
            for (_, body), proof in zip(fixture.FILES, manifest):
                self.assertIn(body.splitlines()[1], result["text"])
                self.assertIn(proof["sha256"], result["text"])
            export = request(port, pending.task + "/result.md")
            self.assertIn(result["text"].encode(), export)
            notice, = fixture.alerts(port, pending)
            self.assertEqual(notice["outcome"], "complete")

        with self.app(self.db) as port:
            fixture.links(port, pending, "complete")
            self.assertEqual(request(port, pending.task)["result"], result)
            self.assertEqual(request(port, pending.task + "/result.md"), export)
            self.assertEqual(fixture.alerts(port, pending), [notice])
            for index, (_, body) in enumerate(fixture.FILES):
                self.assertEqual(request(port, pending.task + f"/sources/{index}", {}), {"text": body})
        with closing(sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertEqual(db.execute("SELECT id, outcome FROM workbench_tasks").fetchall(),
                             [(pending.task_id, "complete")])
            self.assertEqual(db.execute("SELECT event_id FROM files ORDER BY seq").fetchall(),
                             [(f"{pending.request_id}:{i}",) for i in range(3)])
        before = self.db.read_bytes()
        self.check(self.managed("remove"))
        self.assertFalse(self.program.exists())
        self.assertEqual(self.db.read_bytes(), before)
        print("Installed chat resume: previous client exited, original selection moved, "
              "new Tk process sent only missing files; single retained result and export SHA-256 "
              + sha256(export).hexdigest())

    def test_installed_chronology(self):
        source = self.release_source("isolated source")
        identity = self.source("source-id", root=source)
        self.check(identity)
        self.check(self.source("install", "--expect-source-sha256", identity.stdout.strip(), root=source))
        source.rename(self.work / "source moved before launch")
        for file in ("attachment_chronology.py", "attachment_version_changes.py", "attachment_row_witness.py",
                     "xlsx_intake.py", "xlsx_query.py"):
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
             ("test_installed_product_workbench", "test_installed_chronology",
              "test_closed_client_reselects_remaining_files_after_real_installed_restart")]
    outcome = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(tests))
    sys.exit(0 if outcome.wasSuccessful() and not outcome.skipped else 1)
