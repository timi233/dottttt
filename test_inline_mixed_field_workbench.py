"""Ordinary inline Workbench: bounded, exact original mixed-field evidence."""
from base64 import b64encode
from contextlib import closing
from pathlib import Path
import json
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4
from assistant_store import AssistantStore
from server import Workbench, Problem
from test_attachment_typed_field import txt, word, book, cols, typed_row

KEY = "封签编号"
VAL = "Orchid-317"
QUESTION = f"这三份附件的「{KEY}」是什么？"


class InlineMixedField(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.path = Path(folder)/"local.sqlite"
        store = self.enterContext(closing(AssistantStore(str(self.path))))
        self.thread = store.new_thread("原始会话")["id"]
        self.other = store.new_thread("原始会话")["id"]
        self.enterContext(patch("server.ask_model", side_effect=AssertionError("never call model")))
        self.enterContext(patch("attachment_model_owner.originals",
                                 side_effect=AssertionError("no native model consent path")))
        self.wb = self.enterContext(closing(Workbench(self.path)))
        self.inputs = (
            txt(f"仓区：南库\n{KEY}：{VAL}"),
            word("工位：水台",f"{KEY}：{VAL}"),
            book(cols(3,"备选编号",VAL),typed_row(5,"库存","n","12.5"),
                 cols(6,KEY,VAL),typed_row(9,"有效","b","1")),
        )

    def send(self, inputs=None, q=QUESTION, *, linked=True):
        rows = self.inputs if inputs is None else inputs
        rid = uuid4().hex
        if linked:
            files = [{"filename":n,"sha256":h} for n,_,h in rows]
            _, receipt = self.wb.new_chat_batch(self.thread, {
                "request_id":rid,"instruction":q,"expected":len(rows),"files":files})
            key = receipt["batch_id"]
        else:
            key = self.wb.new({"instruction":q,"expected":len(rows)})["batch_id"]
            self.wb.link_chat_task(self.thread,{"task_id":key})
        for i, (name, raw, _) in enumerate(rows):
            self.wb.upload(key, {"event_id":f"{rid}:{i}","filename":name,
                                 "data":b64encode(raw).decode("ascii")})
        limit = monotonic()+4
        while monotonic()<limit:
            status = self.wb.status(key)
            if status["state"] in ("complete", "failed"):
                self.assertEqual(status["state"],"complete",status["error"])
                return key,status["result"]
            sleep(.01)
        self.fail("worker did not reach terminal state")

    def verify_agree(self, result):
        self.assertEqual(result["mode"],"literal-fields")
        self.assertEqual(set(result),{"mode","files","text"})
        text = result["text"]
        for proof in (f'3 份原件均记录为 "{VAL}"',
                      '附件 1 · "盘点.txt" · 第 2 行',
                      '附件 2 · "交接.docx" · 正文第 2 段',
                      '附件 3 · "清单.xlsx" · 工作表 "项目"，字段 A6 / 值 B6',
                      "未调用模型", "不判断实际情况"):
            self.assertIn(proof,text)
        for unrelated in ("南库","水台","B3","12.5","B9"):
            self.assertNotIn(unrelated,text)

    def test_actual_originals_public_status_export_and_restart(self):
        key,result = self.send()
        self.verify_agree(result)
        markdown = self.wb.export_result(key)
        self.assertIn(result["text"].encode(),markdown)
        self.assertNotIn(b"typed_inline_field",markdown)
        self.wb.close()
        # Cold restart and identical literal answer, no new model, task,
        # message or alert. The original receipt remains exact.
        self.wb = self.enterContext(closing(Workbench(self.path)))
        self.assertEqual(self.wb.status(key)["result"],result)
        self.assertEqual(self.wb.export_result(key),markdown)

    def test_difference_missing_ambiguity_and_wrong_typed_value(self):
        a,b,c=self.inputs
        key,result=self.send((a,b,book(cols(6,KEY,"Rose-427"))))
        self.assertEqual(result["mode"],"literal-fields")
        self.assertIn("未选择其中任何一份",result["text"])
        self.assertIn('"Rose-427"',result["text"])
        self.assertEqual(result["text"].count(f'"{VAL}"'),2)
        for replacement, phrase in ((word("备用编号："+VAL),"未找到"),
                                    (word(KEY+"："+VAL,KEY+"："+VAL),"出现 2 次"),
                                    (word(KEY+"："),"值为空")):
            key,result=self.send((a,replacement,c))
            self.assertEqual(result["mode"],"literal-fields")
            self.assertIn("附件 2",result["text"])
            self.assertIn(phrase,result["text"])
            self.assertIn("未调用模型",result["text"])
            self.assertNotIn(VAL,result["text"])
            self.assertIn(result["text"].encode(),self.wb.export_result(key))
        # A Boolean/number should not fabricate equality with text, and
        # cannot escape the ordinary mixed-field safety boundary.
        for typ in ("b","n"):
            key,result=self.send((a,b,book(typed_row(6,KEY,typ,"1"))))
            self.assertEqual(result["mode"],"attachment-withheld")
            self.assertNotIn(VAL,result["text"])

    def test_generic_office_manual_association_and_count_mismatch(self):
        for kw in ({"linked":False},{"q":"请解读附件，猜测真实的封签编号。"}):
            _,result=self.send(**kw)
            self.assertEqual(result["mode"],"attachment-withheld")
            self.assertNotIn(VAL,result["text"])
        with self.assertRaises(Problem) as err:
            self.send(self.inputs[:2])
        self.assertEqual(err.exception.status,400)

    def test_saved_typed_answer_fails_closed_on_source_registration_or_result_tamper(self):
        for variant in ("blob","scope","event","registration","manifest","outbox","question","marker","body","link"):
            with self.subTest(variant=variant):
                key,result=self.send()
                self.verify_agree(result)
                with closing(sqlite3.connect(self.path)) as db:
                    if variant=="blob":
                        # Same physical length with unchanged metadata digest.
                        db.execute("UPDATE files SET content=? WHERE batch_id=? AND filename=?",
                            (self.inputs[0][1].replace(b'Orchid',b'Aspens'),key,self.inputs[0][0]))
                    elif variant=="scope":
                        db.execute("UPDATE files SET scope='[]' WHERE batch_id=? AND filename=?",(key,self.inputs[0][0]))
                    elif variant=="event":
                        db.execute("UPDATE files SET event_id='wrong:0' WHERE batch_id=? AND filename=?",(key,self.inputs[0][0]))
                    elif variant=="registration":
                        db.execute("DELETE FROM workbench_chat_batch_requests WHERE batch_id=?",(key,))
                    elif variant=="manifest":
                        db.execute("UPDATE workbench_chat_batch_requests SET manifest='[]' WHERE batch_id=?",(key,))
                    elif variant=="outbox":
                        db.execute("UPDATE outbox SET payload='{}' WHERE batch_id=?",(key,))
                    elif variant=="question":
                        db.execute("UPDATE batches SET instruction=? WHERE id=?",
                                   ('What is "Other key" across all three attachments?',key))
                    elif variant in ("marker","body"):
                        saved=json.loads(db.execute("SELECT result FROM workbench_tasks WHERE id=?",(key,)).fetchone()[0])
                        if variant=="marker":
                            del saved["typed_inline_field"]
                        else:
                            saved["text"]="wrong private value"
                        db.execute("UPDATE workbench_tasks SET result=? WHERE id=?",(json.dumps(saved),key))
                    else:
                        # Match both independently stored links but not the
                        # exact original review/result scope.
                        db.execute("UPDATE workbench_chat_batch_requests SET assistant_thread_id=? WHERE batch_id=?",(self.other,key))
                        db.execute("UPDATE workbench_chat_task_links SET assistant_thread_id=? WHERE task_id=?",(self.other,key))
                    db.commit()
                s=self.wb.status(key)
                self.assertEqual(s["state"],"failed")
                self.assertIsNone(s["result"])
                with self.assertRaises(Problem) as err:
                    self.wb.export_result(key)
                self.assertEqual(err.exception.status,409)
