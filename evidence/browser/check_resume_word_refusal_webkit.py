"""Actual WebKit same-name Word exact-original refusal and safe resume."""

from base64 import b64encode, b64decode
from contextlib import closing
from hashlib import sha256
import json
import sqlite3
from unittest import TestCase, TestSuite, TextTestRunner
from unittest.mock import patch
from uuid import uuid4

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.check_resume_slots_webkit import ResumeSlotsWebKit as PickerFixture
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler, Workbench
from test_attachment_typed_field import src
from test_docx_evidence import document


MISMATCH = "本次选择的第 1 份：「同名.docx」的内容与尚未核对的原件不一致。"
NOT_ADDED = " 本次 1 份未加入。"
QUESTION = "按版本比较这些附件的「负责人」"


class ResumeWordRefusalWebKit(TestCase):
    setUp = Harness.setUp
    observe = Harness.observe
    poll = Harness.poll
    choose = Harness.choose
    pick = PickerFixture.pick

    def test_exact_word_prefix_wrong_digest_and_duplicate_do_not_adopt_or_post(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        # Fresh ordinary Word paragraphs with the same exact filename but
        # distinct raw bytes, + a real text member. No parser is substituted.
        items = (
            src("同名.docx", document("版本：2.0", "负责人：青竹")),
            src("交接.txt", "版本：2.1\n负责人：云岚".encode()),
            src("同名.docx", document("版本：2.2", "负责人：冬青")),
            src("同名.docx", document("版本：2.3", "负责人：海棠")),
        )
        wrong = src("同名.docx", document("版本：9.8", "负责人：不在原件"))
        self.assertEqual(len({item[2] for item in (*items, wrong)}), 5)
        thread = self.api.request(BASE+"/threads", {"title": "合成正文核对"})["id"]
        rid = uuid4().hex
        pins = [{"filename": n, "sha256": h} for n, _, h in items]
        task = self.api.request(BASE+"/threads/"+thread+"/attachment-batches",
                                {"request_id": rid, "instruction": QUESTION,
                                 "expected": len(items), "files": pins}, source_preview=True)["batch_id"]
        path = "/api/tasks/"+task
        for i, (name, raw, _) in enumerate(items[:2]):
            self.api.request(path+"/files", {"event_id": rid+":"+str(i), "filename": name,
                                            "data": b64encode(raw).decode()})
        before = self.api.request(path)
        self.assertEqual(before["ready"], 2)
        self.assertEqual(before["state"], "collecting")
        # A browser reload sees the exact original collecting record, not a
        # previous in-memory set of File objects.
        self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant")
        button = f"document.querySelector('#threads [data-thread-id=\"{thread}\"]')"
        self.b.expect("state.ready&&"+button, "reloaded actual thread missing")
        self.choose(thread)
        selector = f"document.querySelector('[data-continue-batch=\"{task}\"]')"
        self.b.expect(selector, "original collecting task not visible after reload")
        self.b.act(selector+".click()")
        self.b.expect("!$('chatResumeFiles').hidden&&$('chatResumeCount').textContent.includes('本机已保存 2 / 4')&&"
                      "$('chatResumeCount').textContent.includes('本页已核对 0 份')&&$('chatResumeSubmit').disabled",
                      "exact partially saved original manifest not loaded")
        with self.observe() as traffic:
            for picked, reason in ((items[0], "原清单第 1 份已保存，不必重选。"),
                                   (wrong, "请重选当时提交的原件。")):
                self.pick((picked,))
                rejected = json.dumps(MISMATCH + reason + NOT_ADDED)
                self.b.expect("!resumeDraft.reading&&resumeDraft.parts.length===0&&"
                              "$('chatResumeStatus').textContent==="+rejected+"&&"
                              "$('chatResumeCount').textContent.includes('本页已核对 0 份')&&$('chatResumeSubmit').disabled",
                              "wrong digest or already received same-name prefix was not explicitly refused")
                self.assertFalse([r for r in traffic if r[0]=="POST"])
                self.assertEqual(self.api.request(path), before)
            # Select the last valid same-name original first; it cannot be
            # duplicated to supply the still-missing distinct raw Word slot.
            self.pick((items[3],))
            self.b.expect("!resumeDraft.reading&&resumeDraft.parts.length===1&&resumeDraft.parts[0].slot===3&&"
                          "$('chatResumeSubmit').disabled", "valid later Word slot not matched")
            self.pick((items[3],))
            duplicate = json.dumps(MISMATCH + "原清单第 4 份之前已核对，不必重选。" + NOT_ADDED + "之前核对的 1 份仍保留。")
            self.b.expect("!resumeDraft.reading&&resumeDraft.parts.length===1&&resumeDraft.parts[0].slot===3&&"
                          "$('chatResumeStatus').textContent==="+duplicate+"&&"
                          "$('chatResumeCount').textContent.includes('本页已核对 1 份')&&$('chatResumeSubmit').disabled",
                          "same-name duplicate acquired the missing other Word slot")
            self.assertFalse([r for r in traffic if r[0]=="POST"])
            self.assertEqual(self.api.request(path), before)
            self.pick((items[2],))
            self.b.expect("!resumeDraft.reading&&resumeDraft.parts.map(p=>p.slot).join(',')==='2,3'&&"
                          "!$('chatResumeSubmit').disabled", "exact remaining distinct Word originals not verified")
            self.assertFalse([r for r in traffic if r[0]=="POST"])
            self.assertEqual(self.api.request(path), before)

        uploads = []
        actual_upload = Workbench.upload
        def observe_upload(workbench, key, body):
            if workbench is self.srv.workbench and key == task:
                uploads.append((body["event_id"], body["filename"], sha256(b64decode(body["data"])).hexdigest()))
            return actual_upload(workbench, key, body)
        with patch.object(Workbench, "upload", observe_upload), self.observe() as traffic:
            self.b.act("$('chatResumeSubmit').click()")
            self.b.expect("!sending&&$('chatResumeFiles').hidden&&"
                          "document.querySelector('#linkedTaskList .inline-task-result')?.textContent.includes('负责人')",
                          "explicit exact original Word continuation did not finish")
            self.assertEqual([row for row in traffic if row[0]=="POST"],
                             [("POST", path+"/files", 200)]*2)
        self.assertEqual(uploads, [(rid+":"+str(i), items[i][0], items[i][2]) for i in (2,3)])
        result = self.api.request(path)
        self.assertEqual(result["state"], "complete")
        self.assertEqual(result["result"]["files"], pins)
        with closing(sqlite3.connect(self.srv.workbench.db_path)) as db:
            self.assertEqual(db.execute("SELECT filename,content FROM files WHERE batch_id=? ORDER BY seq",
                                        (task,)).fetchall(), [(n, raw) for n, raw, _ in items])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM outbox WHERE batch_id=?",(task,)).fetchone(), (1,))
        model.assert_not_called()


if __name__ == "__main__":
    private_display()
    raise SystemExit(not TextTestRunner(verbosity=2).run(TestSuite([
        ResumeWordRefusalWebKit("test_exact_word_prefix_wrong_digest_and_duplicate_do_not_adopt_or_post")
    ])).wasSuccessful())
