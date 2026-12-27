"""Stock native Unix attachment review from the picker through an actual HTTP process.

Fresh synthetic files and a fixed response only. The ordinary local task is
allowed to read the files selected for it; the *separate* model reviewer must
not read their registered bodies until the owner approves that specific batch.
"""
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from weakref import ref

import attachment_model_owner
import unix_launcher
from desktop_local_model_settings import LocalModelPreferences, preview_model_setting
from evidence.desktop import test_ordinary_memory_native as native
from evidence.office.docx_fixture import document, para
from test_xlsx_intake import packed, parts, sheet

Q = "Which shelf marker is supported by both the signed note and the register?"
MODEL = "owned-mixed-fixture"
VALUE = "Copper 51"


def line(n):
    return {"kind": "text_line", "line": n}


def paragraph(n):
    return {"kind": "word_paragraph", "paragraph": n}


def cell(name, address):
    return {"kind": "xlsx_cell", "sheet": name, "address": address}


def cell_row(value):
    return f'<row r="19"><c r="G19" t="inlineStr"><is><t>{value}</t></is></c></row>'


def originals():
    # A blank paragraph still counts, and the same G19 on a different sheet
    # has a different value. Even two files of the same basename are separate.
    return (
        ("refs.txt", b"Index only\nUse the signed records\n",
         [(line(1), "Index only"), (line(2), "Use the signed records")]),
        ("signed.docx", document("Old draft", "Gray 32"),
         [(paragraph(1), "Old draft"), (paragraph(2), "Gray 32")]),
        ("signed.docx", document("Signed note", "", "Confirmed: Copper 51"),
         [(paragraph(1), "Signed note"), (paragraph(3), "Confirmed: Copper 51")]),
        ("register.xlsx", packed(parts(sheet(cell_row("Gray 32")),
                                        secondary=sheet(cell_row(VALUE)))),
         [(cell("项目", "G19"), "Gray 32"), (cell("记录", "G19"), VALUE)]),
    )


def proposed():
    return {"status": "answer", "claims": [{"value": VALUE, "citations": [
        {"slot": 3, "locator": paragraph(3)}, {"slot": 4, "locator": cell("记录", "G19")}]}]}


# Save one complete actual request per line before sending the fixed response.
# The server has no model and can run only on the loopback interface.
_STUB = """
from http.server import BaseHTTPRequestHandler, HTTPServer
import json, sys
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def do_POST(self):
        n = int(self.headers["Content-Length"])
        if not 0 < n <= 256*1024:
            self.send_error(400)
            return
        raw = self.rfile.read(n)
        with open(sys.argv[1], "ab") as log:
            log.write(json.dumps([self.path, raw.hex()]).encode("ascii") + b"\\n")
        with open(sys.argv[2], "rb") as response:
            body = response.read()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
with HTTPServer(("127.0.0.1", 0), Handler) as server:
    print(server.server_port, flush=True)
    server.serve_forever()
"""


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY")
                     and os.getenv("DOT_TEST_REVIEW_PARENT_NETNS_FD"),
                     "private Linux X11 and isolated network required")
class ProductAttachmentMixedOrdinaryUnix(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix="native-mixed-attachment-")
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        self.db = self.folder / "assistant.sqlite"
        self.log = self.folder / "private-fixture-wire.log"
        self.log.touch()
        self.raw = json.dumps(proposed(), ensure_ascii=False, separators=(",", ":"))
        response = {"model": MODEL, "choices": [{"finish_reason": "stop",
                    "message": {"role": "assistant", "content": self.raw}}]}
        self.response = self.folder / "artificial-response.json"
        self.response.write_text(json.dumps(response), encoding="utf-8")
        child = subprocess.Popen([sys.executable, "-BS", "-c", _STUB, str(self.log), str(self.response)],
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        def stop_child():
            child.terminate()
            child.wait(timeout=3)
            child.stdout.close()
        self.addCleanup(stop_child)
        self.port = int(child.stdout.readline().strip())
        self.configure("json")
        self.fixture = native.OrdinaryMemoryNative()
        self.approved, self.reads = False, []
        orig = attachment_model_owner.originals
        def record_read(wb, rec):
            self.reads.append((self.approved, rec.task))
            return orig(wb, rec)
        self.enterContext(patch.object(attachment_model_owner, "originals", new=record_read))
        def no_general_chat(*args, **kwargs):
            self.fail("ordinary chat must stay offline")
        self.general = self.enterContext(patch("server.ask_model", side_effect=no_general_chat))
        self.chat = self.enterContext(patch("assistant_api.AssistantAPI._model_response", side_effect=no_general_chat))
        self.task = self.thread = self.ordinary_result = None
        self.question, self.ordinary_mode = Q, None

    def configure(self, mode):
        self.mode = mode
        prefs = LocalModelPreferences(self.folder)
        setting = preview_model_setting(enabled=True, name=MODEL, port=str(self.port), assistant_port=0,
                                        attachment_review_mode=mode)
        prefs.save(setting, checked=prefs.load(), confirmed=True)

    def posts(self):
        return [(p, bytes.fromhex(body)) for p, body in
                (json.loads(row) for row in self.log.read_bytes().splitlines())]

    def stage_files(self, items):
        self.files = items
        result = []
        for index, (name, raw, _) in enumerate(items, 1):
            place = self.folder / f"synthetic-file-{index}"
            place.mkdir()
            path = place / name
            path.write_bytes(raw)
            result.append(str(path))
        self.paths = tuple(result)

    def drive(self, *stages):
        # Keep only the index, not the app/widgets, across native event polls.
        pos = 0
        def tick(app):
            nonlocal pos
            if not app.snapshot or app.active:
                return False
            self.assertFalse(app.snapshot["model_enabled"])
            if stages[pos](app):
                pos += 1
            return pos == len(stages)
        roots = []
        real = unix_launcher._window
        def observe(root, port, **kw):
            roots.append(ref(root))
            return real(root, port, **kw)
        with patch.object(unix_launcher, "_window", new=observe):
            self.fixture.run_app(self.db, tick)
        self.assertEqual(pos, len(stages))
        self.assertEqual(len(roots), 1)
        self.assertIsNone(roots[0](), "Tk interpreter must retire on its owner thread")
        self.general.assert_not_called()
        self.chat.assert_not_called()

    def new(self, app):
        with patch("tkinter.simpledialog.askstring", new=lambda *a, **kw: "合成核对会话"):
            app.new_button.invoke()
        return True

    def attach(self, app):
        if not app.chat_id:
            return False
        self.thread = app.chat_id
        with patch("tkinter.filedialog.askopenfilenames", new=lambda *a, **kw: self.paths):
            app.attach_button.invoke()
        return True

    def send_task(self, app):
        self.assertEqual(app.attachment_list.size(), len(self.files))
        app.compose.insert("1.0", self.question)
        app.send_button.invoke()
        return True

    def history(self, app):
        rows = app.attachment_history_rows
        if not rows or rows[0][1] != "complete":
            return False
        self.assertEqual(len(rows), 1)
        if self.task is None:
            self.task = rows[0][0]
        self.assertEqual(rows, ((self.task, "complete"),))
        current = app.api.task(self.task)["result"]
        # No general Office answer; the optional separate review must not
        # overwrite either the exact offline field result or withheld result.
        has_office = any(name.endswith((".docx", ".xlsx")) for name, _, _ in self.files)
        self.assertEqual(current["mode"], self.ordinary_mode or ("attachment-withheld" if has_office else "offline"))
        if self.ordinary_result is None:
            self.ordinary_result = current
        self.assertEqual(current, self.ordinary_result)
        if not app.attachment_history_open:
            app.attachment_history_button.invoke()
        return True

    def open_card(self, app):
        entry = app._product_attachment_entry
        if not entry.button.winfo_viewable():
            return False
        entry.button.invoke()
        return True

    def preconsent(self, app):
        entry = app._product_attachment_entry
        if entry.dialog is None or not entry.allow_button.winfo_ismapped():
            return False
        self.assertEqual(entry.dialog.title(), "让本机模型核对附件")
        text = entry.reader.get("1.0", "end-1c")
        self.assertIn(self.question, text)
        self.assertIn(MODEL, text)
        self.assertIn("本机语法约束" if self.mode == "gbnf" else "JSON", text)
        self.assertIn("不能验证服务内部是否转发", text)
        blocks = [f"{s}. {n}\nSHA-256  {sha256(b).hexdigest()}" for s, (n,b,_) in enumerate(self.files, 1)]
        self.assertIn("\n".join(blocks), text)
        self.assertEqual(text.count("SHA-256"), len(blocks))
        self.assertEqual((self.reads, self.posts(), self.attempts()), ([], [], []))
        return True

    def cancel(self, app):
        if not self.preconsent(app):
            return False
        entry = app._product_attachment_entry
        self.fixture.click(entry.dialog, "关闭")
        self.assertIsNone(entry.dialog)
        self.assertEqual((self.reads, self.posts(), self.attempts()), ([], [], []))
        return True

    def approve(self, app):
        if not self.preconsent(app):
            return False
        self.approved = True
        app._product_attachment_entry.allow_button.invoke()
        return True

    def attempts(self):
        with closing(sqlite3.connect(self.db)) as db:
            if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='native_attachment_model_attempt_v1'").fetchone():
                return []
            return db.execute("SELECT task,status FROM native_attachment_model_attempt_v1").fetchall()

    def check_grouped_source_spans(self, *, typed):
        # Fresh unrelated print-production proof. The same source unit
        # contains TWO selected strings plus an incidental neighboring string.
        # The JSON selects groups in a different order than the originals.
        # No benchmark item, model call, or external endpoint is involved.
        first = "Sample print: V-407 ; Rejected foil: Z-809"
        second = "Registration: Q-516 ; Retained proof: V-407"
        decoy = "Uncited calibration: J-233"
        notes = ("proof.txt", (first+"\n").encode(), [(line(1),first)])
        second_file = (("proof.docx", document(second), [(paragraph(1),second)]) if typed
                       else ("proof.txt", (second+"\n").encode(), [(line(1),second)]))
        self.stage_files((notes,second_file,("uncited.txt",(decoy+"\n").encode(),[(line(1),decoy)])))
        self.question = "请阅读这批合成印刷校样中供人工复核的编号，不要推断哪个版本有效。"
        def ref(slot):
            return ({"slot":slot,"locator":paragraph(1) if slot==2 else line(1)}
                    if typed else {"slot":slot,"line":1})
        proposed = {"status":"conflict","claims":[
            {"value":"Q-516","citations":[ref(2)]},
            {"value":"V-407","citations":[ref(2),ref(1)]}]}
        self.raw = json.dumps(proposed,ensure_ascii=False,separators=(",",":"))
        self.response.write_text(json.dumps({"model":MODEL,"choices":[{"finish_reason":"stop",
            "message":{"role":"assistant","content":self.raw}}]}),encoding="utf-8")
        where1="附件 1 第 1 行"
        where2="附件 2 正文第 1 段" if typed else "附件 2 第 1 行"

        def result(app):
            entry=app._product_attachment_entry
            text=entry.reader.get("1.0","end-1c")
            if "原文片段 · 未形成结论" not in text:
                if "正在本机" not in text:
                    self.fail("synthetic response did not produce checked excerpts: "+text)
                return False
            # Full source units remain individually visible, including the
            # neighboring rejected-foil text, without upgrading it to a
            # separately model-selected literal or semantic finding.
            self.assertIn(where1+"："+first,text)
            self.assertIn(where2+"："+second,text)
            self.assertIn("不能据此作答或判定矛盾",text)
            self.assertIn("未确认",text)
            self.assertIn("模型所选原文字面片段",text)
            groups=("1. 所选文字：Q-516\n   模型所列位置："+where2+"\n"
                    "2. 所选文字：V-407\n   模型所列位置："+where2+"；"+where1)
            self.assertIn(groups,text)
            self.assertLess(text.index(groups),text.index(where1+"："+first))
            self.assertEqual(text.count(where1+"："+first),1)
            self.assertEqual(text.count(where2+"："+second),1)
            self.assertNotIn("所选文字：Z-809",text)
            self.assertNotIn(decoy,text)
            self.assertNotIn(self.raw,text)
            self.assertNotIn("可能有冲突",text)
            self.assertNotIn("原文记录的值为",text)
            self.assertEqual(entry.reader.cget("state"),"disabled")
            self.assertIn("本次核对范围（按获批原件顺序）",text)
            self.assertEqual(self.attempts(),[(self.task,"received")])
            self.assertTrue(self.reads and all(x==(True,self.task) for x in self.reads))
            self.assertEqual(app.api.task(self.task)["result"],self.ordinary_result)
            return True

        self.drive(self.new,self.attach,self.send_task,self.history,self.open_card,self.approve,result)
        (path, body), = self.posts()
        self.assertEqual(path,"/v1/chat/completions")
        logical=json.loads(json.loads(body)["messages"][1]["content"])
        self.assertEqual(logical["question"],self.question)
        self.assertEqual([row["slot"] for row in logical["originals"]],[1,2,3])
        self.assertEqual(len(self.posts()),1)
        self.assertEqual(self.attempts(),[(self.task,"received")])

    def test_mixed_excerpts_keep_literal_selection_and_physical_group_associations(self):
        self.check_grouped_source_spans(typed=True)

    def test_text_excerpts_keep_literal_selection_and_physical_group_associations(self):
        self.check_grouped_source_spans(typed=False)

    def check_rejected_grounding(self, *, typed):
        # Deliberately wrong, fixed response over new synthetic originals.
        # One approved real loopback request, no model invocation. The first
        # case mixes physically valid wrong-field records and a contrary
        # actual field; the second counts one physical span as two claims.
        if typed:
            value="Glaze: Marigold 26 mm ; Spare: Flint 97"
            self.stage_files((("sizes.txt",b"Packing note only\n",[]),
                              ("sizes.docx",document(value),[]),
                              ("sizes.xlsx",packed(parts(sheet(cell_row("Flint 97")))),[])))
            self.question="Which selected measurements can be checked against the records?"
            ref={"slot":2,"locator":paragraph(1)}
            claims=[{"value":"Marigold 26","citations":[ref]},
                    {"value":"26 mm","citations":[ref]},
                    {"value":"Flint 97","citations":[{"slot":3,"locator":cell("项目","G19")}]}]
            proposal={"status":"conflict","claims":claims}
            forbidden=("Marigold 26","26 mm","Flint 97")
        else:
            records=("Dock seal: Flint 38\nDispatch seal: Pear 19",
                     "Dispatch seal: Pear 19\nDock seal: Flint 38",
                     "Dock seal: Cedar 61")
            self.stage_files(tuple(("seals.txt",(x+"\n").encode(),[]) for x in records))
            self.question='What is "Dock seal" in the attachments?'
            self.ordinary_mode="literal-fields"
            proposal={"status":"answer","claims":[{"value":"Pear 19","citations":[
                {"slot":1,"line":2},{"slot":2,"line":1}]}]}
            forbidden=("Pear 19","Flint 38","Cedar 61")
        inner=json.dumps(proposal,ensure_ascii=False,separators=(",",":"))
        self.response.write_text(json.dumps({"model":MODEL,"choices":[{"finish_reason":"stop",
            "message":{"role":"assistant","content":inner}}]}),encoding="utf-8")

        def visible(app):
            entry=app._product_attachment_entry
            text=entry.reader.get("1.0","end-1c")
            if "正在本机" in text:
                return False
            self.assertEqual(len(self.posts()),1)
            self.assertIn("无法用本次原件核实其依据",text)
            self.assertIn("不会自动重发",text)
            self.assertNotIn("原文片段 · 未形成结论",text)
            self.assertNotIn("逐份核对的原文字段",text)
            for value in (*forbidden,inner):
                self.assertNotIn(value,text)
            self.assertFalse(entry.allow_button.winfo_ismapped())
            self.assertEqual(self.attempts(),[(self.task,"withheld")])
            self.assertEqual(app.api.task(self.task)["result"],self.ordinary_result)
            return True
        self.drive(self.new,self.attach,self.send_task,self.history,self.open_card,self.approve,visible)
        before=self.posts()
        self.assertEqual(len(before),1)
        logical=json.loads(json.loads(before[0][1])["messages"][1]["content"])
        self.assertEqual(logical["question"],self.question)
        self.assertEqual([row["slot"] for row in logical["originals"]],[1,2,3])
        reads=list(self.reads)
        self.assertTrue(reads and all(x==(True,self.task) for x in reads))
        def select(app):
            if app.chat_id!=self.thread:
                app.activate(self.thread)
                return False
            return True
        def prior(app):
            entry=app._product_attachment_entry
            if entry.reader is None:
                return False
            text=entry.reader.get("1.0","end-1c")
            self.assertIn("未形成可核对的结论",text)
            self.assertIn("仅查看状态",text)
            self.assertFalse(entry.allow_button.winfo_ismapped())
            for value in (*forbidden,inner):
                self.assertNotIn(value,text)
            return True
        self.approved=False
        self.drive(select,self.history,self.open_card,prior)
        self.assertEqual(self.posts(),before)
        self.assertEqual(self.reads,reads)
        self.assertEqual(self.attempts(),[(self.task,"withheld")])
        with closing(sqlite3.connect(self.db)) as db:
            self.assertNotIn(inner,"\n".join(db.iterdump()))

    def check_counted_field_owner(self, *, typed, use_spare, grammar=False):
        if grammar:
            self.configure("gbnf")
        # Independent same-value decoys: bytes and candidate token really
        # match in EVERY file, but a spare label is not the requested field.
        key, value = "Primary stencil", "Larch 82"
        self.question = ('What is "Primary stencil" across all three attachments?' if typed
                         else '这三份附件的「Primary stencil」是什么？')
        self.ordinary_mode = "literal-fields"
        text = f"{key}: {value}\nSpare stencil: {value}\n"
        if typed:
            from test_attachment_typed_field import cols
            grid = cols(1, "Field", "Value") + cols(4, key, value) + cols(8, "Spare stencil", value)
            self.stage_files((("kit.txt", text.encode(), []), ("kit.docx", document(*text.splitlines()), []),
                              ("kit.xlsx", packed(parts(sheet(grid))), [])))
            locs = [line(1), paragraph(1), cell("项目", "B8" if use_spare else "B4")]
            refs = [{"slot": i, "locator": loc} for i, loc in enumerate(locs, 1)]
        else:
            self.stage_files(tuple(("kit.txt", (text + f"Tray: {i}\n").encode(), []) for i in range(3)))
            refs = [{"slot": i, "line": 2 if use_spare and i == 3 else 1} for i in range(1, 4)]
        inner = json.dumps({"status": "answer", "claims": [{"value": value, "citations": refs}]})
        self.response.write_text(json.dumps({"model": MODEL, "choices": [{"finish_reason": "stop",
            "message": {"role": "assistant", "content": inner}}]}), encoding="utf-8")

        def visible(app):
            entry = app._product_attachment_entry
            text = entry.reader.get("1.0", "end-1c")
            if "正在本机" in text:
                return False
            if use_spare:
                self.assertIn("无法用本次原件核实其依据", text)
                self.assertNotIn(value, text)
            else:
                self.assertIn(f"原文记录的值为「{value}」", text)
                self.assertIn(f"3 份原件的字段「{key}」", text)
            self.assertNotIn(inner, text)
            self.assertFalse(entry.allow_button.winfo_ismapped())
            self.assertEqual(app.api.task(self.task)["result"], self.ordinary_result)
            if typed:
                # The ordinary exact offline result is independently grounded
                # even when the separate model card cites the spare cell.
                for evidence in ('3 份原件均记录为', value, '第 1 行',
                                 '正文第 1 段','字段 A4 / 值 B4','未调用模型'):
                    self.assertIn(evidence, self.ordinary_result["text"])
                self.assertNotIn("B8", self.ordinary_result["text"])
            return True
        self.drive(self.new, self.attach, self.send_task, self.history, self.open_card, self.approve, visible)
        self.assertEqual(len(self.posts()), 1)
        self.assertEqual(self.attempts(), [(self.task, "withheld" if use_spare else "received")])
        if grammar:
            wire = json.loads(self.posts()[0][1])
            rules = dict(r.split(" ::= ", 1) for r in wire["grammar"].splitlines())
            for slot, kind in enumerate(("text_line", "word_paragraph", "xlsx_cell"), 1):
                self.assertIn(kind, rules[f"common-slot-{slot}"])
            self.assertNotIn("Primary stencil", wire["grammar"])
            self.assertNotIn(value, wire["grammar"])

    def test_common_field_gbnf_mixed_positional_witnesses_accepted(self):
        self.check_counted_field_owner(typed=True, use_spare=False, grammar=True)

    def check_print_stock_contract(self, *, split):
        # New stockroom records. Model output is an inert fixed fixture and
        # the fake peer can deliberately ignore the requested grammar.
        self.configure("gbnf")
        key, value = "Card stock", "Kite-68"
        self.question = 'What is "Card stock" across all three attachments?'
        self.ordinary_mode = "literal-fields"
        self.stage_files(tuple(("card.txt", (f"Tray: {i}\n{key}: {value}\n").encode(), [])
                               for i in range(1, 4)))
        refs = [{"slot": i, "line": 2} for i in range(1, 4)]
        claims = ([{"value": value, "citations": [ref]} for ref in refs] if split
                  else [{"value": value, "citations": refs}])
        content = json.dumps({"status": "answer", "claims": claims})
        self.response.write_text(json.dumps({"model": MODEL, "choices": [{"finish_reason": "stop",
            "message": {"role": "assistant", "content": content}}]}), encoding="utf-8")

        def visible(app):
            entry = app._product_attachment_entry
            text = entry.reader.get("1.0", "end-1c")
            if "正在本机" in text:
                return False
            if split:
                self.assertIn("无法用本次原件核实其依据", text)
                self.assertNotIn(value, text)
                self.assertIn("不会自动重发", text)
            else:
                self.assertIn(f"3 份原件的字段「{key}」", text)
                self.assertIn(f"原文记录的值为「{value}」", text)
                for slot in (1, 2, 3):
                    self.assertIn(f"附件 {slot} 第 2 行", text)
            self.assertNotIn(content, text)
            self.assertEqual(app.api.task(self.task)["result"], self.ordinary_result)
            return True

        self.drive(self.new, self.attach, self.send_task, self.history, self.open_card, self.approve, visible)
        (path, body), = self.posts()
        wire = json.loads(body)
        self.assertEqual(path, "/v1/chat/completions")
        self.assertIn("One claim per distinct value", wire["messages"][0]["content"])
        self.assertIn('common-slot-1 "," common-slot-2 "," common-slot-3', wire["grammar"])
        self.assertEqual(self.attempts(), [(self.task, "withheld" if split else "received")])

    def test_common_field_gbnf_complete_same_value_is_one_checked_claim(self):
        self.check_print_stock_contract(split=False)

    def test_common_field_gbnf_peer_splitting_one_value_still_withheld(self):
        self.check_print_stock_contract(split=True)

    def test_natural_counted_text_rejects_right_value_from_wrong_label(self):
        self.check_counted_field_owner(typed=False, use_spare=True)

    def test_natural_counted_mixed_rejects_right_value_from_wrong_cell(self):
        self.check_counted_field_owner(typed=True, use_spare=True)

    def test_natural_counted_mixed_accepts_complete_exact_field_evidence(self):
        self.check_counted_field_owner(typed=True, use_spare=False)

    def test_exact_text_field_rejects_wrong_entity_and_incomplete_source_set(self):
        self.check_rejected_grounding(typed=False)

    def test_mixed_reply_does_not_duplicate_overlapping_physical_claims(self):
        self.check_rejected_grounding(typed=True)

    def test_mixed_batch_through_native_click_real_post_and_same_thread_restart(self):
        self.check_mixed()

    def test_internal_tab_in_admitted_mixed_question_preserves_exact_wire_and_receipt(self):
        self.question = "核对签字记录：\t货架编号？"
        self.check_mixed()

    def test_explicit_mixed_grammar_through_native_click_and_restart_without_resend(self):
        self.configure("gbnf")
        self.check_mixed()

    def test_result_keeps_exact_original_scope_with_same_long_names(self):
        files = tuple(("reference-" + "long-" * 16 + ".docx" if name == "signed.docx" else name, raw, units)
                      for name, raw, units in originals())
        self.check_mixed(files=files, audit_layout=True)

    def check_scope_layout(self, app, source_map):
        from evidence.desktop.check_native_long_proposal_layout import press, pump
        from evidence.browser.measure_offline_first_turn_webkit import private_display
        entry = app._product_attachment_entry
        reader, dialog = entry.reader, entry.dialog
        initial = reader.get("1.0", "end-1c")
        self.assertIn(source_map, initial)
        self.assertEqual(reader.cget("state"), "disabled")
        # Inspect actual text ranges without replacing source text or invoking
        # the backend. The private runner can also exercise genuine XTest keys.
        try:
            private_display()
            keyboard = True
        except (RuntimeError, ValueError):
            keyboard = False
        targets = []
        for slot, (name, raw, _) in enumerate(self.files, 1):
            heading = f"附件 {slot}：{name}"
            start = reader.search(heading, "1.0", exact=True)
            digest = reader.search(sha256(raw).hexdigest(), "1.0", exact=True)
            self.assertTrue(start and digest)
            targets.extend((start, reader.index(f"{start}+{len(heading)-1}c"), digest,
                            reader.index(f"{digest}+63c")))
        for width, height in ((320, 310), (600, 460)):
            dialog.geometry(f"{width}x{height}")
            pump(app.root)
            self.assertEqual((dialog.winfo_width(), dialog.winfo_height()), (width, height))
            self.assertEqual(reader.get("1.0", "end-1c"), initial)
            close, = [w for w in entry.allow_button.master.winfo_children() if w.cget("text") == "关闭"]
            self.assertTrue(close.winfo_viewable())
            self.assertFalse(entry.allow_button.winfo_ismapped())
            left = close.winfo_rootx() - dialog.winfo_rootx()
            top = close.winfo_rooty() - dialog.winfo_rooty()
            self.assertGreaterEqual(left, 0)
            self.assertGreaterEqual(top, 0)
            self.assertLessEqual(left + close.winfo_width(), width)
            self.assertLessEqual(top + close.winfo_height(), height)
            if keyboard:
                # Mimic the absent window manager in the authenticated private
                # fixture only (same pattern as native-long-proposal). The
                # product never forces focus; actual keyboard events then
                # exercise the visible read-only widget and Close tab stop.
                self.assertTrue(dialog.winfo_viewable())
                dialog.focus_force()
                reader.focus_set()
                reader.yview_moveto(0)
                pump(app.root)
                self.assertIs(dialog.focus_get(), reader)
                self.assertLess(reader.yview()[1], 1)
                seen = set()
                for _ in range(40):
                    seen.update(i for i in targets if reader.dlineinfo(i) is not None)
                    if seen == set(targets):
                        break
                    press(app.root, 0xff56)  # X11 Next / PageDown
                self.assertEqual(seen, set(targets))
                # Some Tk themes leave a few pixels of final padding after
                # PageDown; Ctrl+End reaches the exact terminal footer.
                press(app.root, 0xffe3, 0xff57)
                self.assertIsNotNone(reader.dlineinfo("end-2c"))
                press(app.root, ord("x"))
                self.assertEqual(reader.get("1.0", "end-1c"), initial)
                press(app.root, 0xff09)  # Tab advances from the read-only text
                self.assertIs(dialog.focus_get(), close)
            else:
                # Other explicitly isolated desktop test runners may not use
                # the exact Xorg fixture. Still prove actual wrapped layout
                # and scroll access; no XTest connection to another display.
                for index in targets:
                    reader.see(index)
                    reader.update_idletasks()
                    self.assertIsNotNone(reader.dlineinfo(index))

    def check_mixed(self, *, files=None, audit_layout=False):
        self.stage_files(originals() if files is None else files)
        def result(app):
            entry = app._product_attachment_entry
            text = entry.reader.get("1.0", "end-1c")
            if "原文片段 · 未形成结论" not in text:
                if "正在本机" not in text:
                    # Terminal error is not a transport outage in this fixture.
                    self.assertEqual(len(self.posts()), 1)
                    logical = json.loads(json.loads(self.posts()[0][1])["messages"][1]["content"])
                    self.assertEqual(logical["question"], self.question)
                    self.assertEqual(self.attempts(), [(self.task, "withheld")])
                    self.fail("no grounded typed result: " + text)
                return False
            self.assertNotIn("模型建议", text)
            self.assertNotIn("可能有冲突", text)
            self.assertIn(VALUE, text)
            self.assertIn("附件 3 正文第 3 段", text)
            self.assertIn("附件 4 工作表「记录」单元格 G19", text)
            self.assertNotIn("Gray 32", text)
            self.assertNotIn(self.raw, text)
            # The original registration order is part of a useful citation.
            # Both Word files have the same name; the ordinal and full SHA
            # remain inspectable while the one-shot result is still open.
            marker = "本次核对范围（按获批原件顺序）"
            self.assertIn(marker, text)
            self.assertIn("未引用的原件不代表没有相关证据", text)
            self.assertIn("本次问题（原文）\n" + self.question, text)
            source_map = "\n".join(f"附件 {i}：{name}\nSHA-256  {sha256(raw).hexdigest()}"
                                   for i, (name, raw, _) in enumerate(self.files, 1))
            self.assertIn(source_map, text)
            self.assertGreater(text.index(marker), text.index("附件 4 工作表「记录」单元格 G19"))
            if audit_layout:
                self.check_scope_layout(app, source_map)
            self.assertTrue(self.reads)
            self.assertTrue(all(x == (True, self.task) for x in self.reads))
            self.assertEqual(self.attempts(), [(self.task, "received")])
            self.assertEqual(app.api.task(self.task)["result"], self.ordinary_result)
            return True
        def switch_off(app):
            # Leave the result through the stock new-chat action, not a direct
            # backend revoke. The scope and excerpts must disappear together.
            with patch("tkinter.simpledialog.askstring", new=lambda *a, **kw: "另一合成会话"):
                app.new_button.invoke()
            return True
        def isolated(app):
            if not app.chat_id or app.chat_id == self.thread:
                return False
            entry = app._product_attachment_entry
            self.assertIsNone(entry.dialog)
            self.assertIsNone(entry.reader)
            self.assertIsNone(entry.snap)
            self.assertIsNone(entry.out)
            text = app.attachment_card.get("1.0", "end-1c")
            self.assertNotIn("本次核对范围（按获批原件顺序）", text)
            self.assertNotIn(self.question, text)
            for name, raw, _ in self.files:
                self.assertNotIn(name, text)
                self.assertNotIn(sha256(raw).hexdigest(), text)
            self.assertEqual(len(self.posts()), 1)
            return True
        tail = (switch_off, isolated) if audit_layout else ()
        self.drive(self.new, self.attach, self.send_task, self.history, self.open_card, self.cancel,
                   self.open_card, self.approve, result, *tail)
        (path, body), = self.posts()
        self.assertEqual(path, "/v1/chat/completions")
        http = json.loads(body)
        self.assertEqual(http["model"], MODEL)
        self.assertEqual([m["role"] for m in http["messages"]], ["system", "user"])
        keys = {"model", "temperature", "max_tokens", "stream", "messages"}
        if self.mode == "gbnf":
            keys.add("grammar")
            # No silent fallback to JSON-only or TXT-only rules. The explicitly
            # requested grammar binds syntax to physical slot/format, not source prose.
            grammar = http["grammar"]
            self.assertIn("citation ::= cite-txt | cite-docx | cite-xlsx", grammar)
            for fmt, slots, kind in (("txt", '"1"', "text_line"),
                                     ("docx", '"2" | "3"', "word_paragraph"),
                                     ("xlsx", '"4"', "xlsx_cell")):
                rule, = (v for v in grammar.splitlines() if v.startswith(f"cite-{fmt} ::="))
                self.assertIn("(" + slots + ")", rule)
                self.assertIn(kind, rule)
            for literal in (VALUE, "记录", "项目", "G19", "register.xlsx"):
                self.assertNotIn(literal, grammar)
        self.assertEqual(set(http), keys)
        expected = [{"slot": n, "name": name, "sha256": sha256(data).hexdigest(),
                     "format": name.rsplit(".", 1)[1],
                     "units": [{"locator": p, "text": s,
                                **({"cell_type":"text"} if p["kind"]=="xlsx_cell" else {})} for p,s in units]}
                    for n,(name,data,units) in enumerate(self.files, 1)]
        self.assertEqual(json.loads(http["messages"][1]["content"]),
                         {"dialect": "typed-source-v1", "question": self.question, "originals": expected})
        # Check the whole envelope too, not just the logical user message.
        from base64 import b64encode
        for name, raw, _ in self.files:
            if not name.endswith(".txt"):
                self.assertNotIn(raw, body)
                self.assertNotIn(b64encode(raw), body)
                self.assertNotIn(raw.hex().encode(), body)
        self.assertNotIn(str(self.folder).encode(), body)
        self.assertNotIn(b"[Content_Types].xml", body)
        reads = list(self.reads)
        def select_thread(app):
            if app.chat_id != self.thread:
                app.activate(self.thread)
                return False
            return True
        def status(app):
            entry = app._product_attachment_entry
            if entry.reader is None:
                return False
            text = entry.reader.get("1.0", "end-1c")
            self.assertIn("已收到过这批附件的结果", text)
            self.assertFalse(entry.allow_button.winfo_ismapped())
            self.assertNotIn(VALUE, text)
            self.assertNotIn("原文片段 · 未形成结论", text)
            self.assertNotIn("本次核对范围（按获批原件顺序）", text)
            self.assertNotIn("本次问题（原文）", text)
            return True
        self.approved = False
        self.drive(select_thread, self.history, self.open_card, status)
        self.assertEqual(self.reads, reads)
        self.assertEqual(self.posts(), [(path, body)])
        self.assertEqual(self.attempts(), [(self.task, "received")])
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT task_id,assistant_thread_id FROM workbench_chat_task_links").fetchall(),
                             [(self.task, self.thread)])
            self.assertEqual(db.execute("SELECT filename,digest FROM files ORDER BY seq").fetchall(),
                             [(n, sha256(b).hexdigest()) for n,b,_ in self.files])
            dump = "\n".join(db.iterdump())
            self.assertNotIn(self.raw, dump)
            self.assertNotIn("原文片段 · 未形成结论", dump)
            self.assertNotIn("附件 4 工作表「记录」单元格 G19", dump)
            self.assertNotIn("本次核对范围（按获批原件顺序）", dump)

    def test_ordinary_markdown_sibling_disables_model_action_before_any_body_read(self):
        self.stage_files((originals()[0], ("record.md", b"Ordinary workbench, not reviewer\n", [])))
        def denied(app):
            entry = app._product_attachment_entry
            if not entry.hint.winfo_viewable():
                return False
            self.assertIn("这批附件不符合核对条件", entry.hint.cget("text"))
            self.assertEqual(entry.button.winfo_manager(), "")
            self.assertIsNone(entry.dialog)
            self.assertFalse(app.attachment_read.instate(["disabled"]))
            return True
        self.drive(self.new, self.attach, self.send_task, self.history, denied)
        self.assertEqual((self.reads, self.posts(), self.attempts()), ([], [], []))

    def reject_after_inspection(self, unsupported):
        self.stage_files((originals()[0], unsupported))
        def withheld(app):
            entry = app._product_attachment_entry
            text = entry.reader.get("1.0", "end-1c")
            if "正在本机" in text:
                return False
            self.assertIn("未向模型发送", text)
            self.assertFalse(entry.allow_button.winfo_ismapped())
            self.assertNotIn("原文片段 · 未形成结论", text)
            return True
        self.drive(self.new, self.attach, self.send_task, self.history, self.open_card, self.approve, withheld)
        self.assertEqual(self.reads, [(True, self.task)])
        self.assertEqual((self.posts(), self.attempts()), ([], []))

    def test_unverifiable_word_display_withholds_entire_completed_batch(self):
        # White text is accepted by the ordinary intake but not by the model
        # source policy. This is not a picker error and must not drop a sibling.
        raw = document(body=para("Visible") + '<w:p><w:r><w:rPr><w:color w:val="FFFFFF"/>'
                       '</w:rPr><w:t>Not a verified visible value</w:t></w:r></w:p>')
        self.reject_after_inspection(("layout.docx", raw, []))

    def test_workbook_with_formula_cache_withholds_entire_completed_batch(self):
        raw = packed(parts(sheet(cell_row("Visible") +
                                 '<row r="23"><c r="B23"><f>1+1</f><v>999</v></c></row>')))
        self.reject_after_inspection(("template.xlsx", raw, []))


    def check_receipt_reason(self, mode):
        # Independent invented records, with no truth encoded in the model
        # fixture endpoint. Drive the stock picker, consent, visible Tk card,
        # then restart on a durable receipt without rereading or resending.
        self.stage_files((("bench.txt", b"Calibration record\nGauge label: Delta Oak\n", []),
                          ("route.txt", b"Packing record\nCart label: Indigo Moss\n", [])))
        raw_sentinel = "NOT FROM A SOURCE 609"
        proposal = {
            "invalid": {"status": "missing", "claims": []},
            "withheld": {"status": "answer", "claims": [{"value": raw_sentinel,
                          "citations": [{"slot": 1, "line": 2}]}]},
            "missing": {"status": "missing", "claims": []},
            "excerpts": {"status": "conflict", "claims": [
                {"value": "Delta Oak", "citations": [{"slot": 1, "line": 2}]},
                {"value": "Indigo Moss", "citations": [{"slot": 2, "line": 2}]}]},
        }[mode]
        inner = json.dumps(proposal)
        envelope = {"model": "wrong-label" if mode == "invalid" else MODEL,
                    "choices": [{"finish_reason":"stop", "message": {"role":"assistant","content":inner}}]}
        self.response.write_text(json.dumps(envelope), encoding="utf8")
        reason = {"invalid": "收到了无法识别的回复", "withheld": "无法用本次原件核实其依据",
                  "missing": "未找到足够依据 · 不代表原件中一定没有", "excerpts": "原文片段 · 未形成结论"}[mode]
        prior = {"invalid":"invalid_response", "withheld":"withheld", "missing":"received", "excerpts":"received"}[mode]
        def visible(app):
            entry = app._product_attachment_entry
            text = entry.reader.get("1.0", "end-1c")
            if "正在本机" in text:
                return False
            self.assertEqual(len(self.posts()), 1)
            logical = json.loads(json.loads(self.posts()[0][1])["messages"][1]["content"])
            self.assertEqual(logical["question"], self.question)
            self.assertIn(reason, text)
            self.assertIn("不会自动重发", text)
            if mode == "excerpts":
                self.assertIn("本次核对范围（按获批原件顺序）", text)
            else:
                self.assertNotIn("本次核对范围（按获批原件顺序）", text)
                self.assertNotIn("本次问题（原文）", text)
            self.assertFalse(entry.allow_button.winfo_ismapped())
            for banned in (inner, raw_sentinel, "未能连接", "暂不可用", "模型建议", "可能有冲突"):
                self.assertNotIn(banned, text)
            if mode == "excerpts":
                for allowed in ("Gauge label: Delta Oak","Cart label: Indigo Moss","附件 1 第 2 行","附件 2 第 2 行"):
                    self.assertIn(allowed, text)
            else:
                self.assertIn("对照原件", text)
            return True
        self.drive(self.new,self.attach,self.send_task,self.history,self.open_card,self.approve,visible)
        before = self.posts()
        self.assertEqual(len(before), 1)
        logical = json.loads(json.loads(before[0][1])["messages"][1]["content"])
        self.assertEqual(logical["question"], self.question)
        reads = list(self.reads)
        def select_thread(app):
            if app.chat_id != self.thread:
                app.activate(self.thread)
                return False
            return True
        def status(app):
            entry = app._product_attachment_entry
            if entry.reader is None:
                return False
            text = entry.reader.get("1.0", "end-1c")
            self.assertIn({"invalid":"无法识别","withheld":"未形成可核对的结论",
                           "missing":"不保存或恢复","excerpts":"不保存或恢复"}[mode], text)
            self.assertIn("仅查看状态", text)
            self.assertFalse(entry.allow_button.winfo_ismapped())
            self.assertNotIn(inner, text)
            self.assertNotIn(raw_sentinel, text)
            return True
        self.approved = False
        self.drive(select_thread,self.history,self.open_card,status)
        self.assertEqual(self.reads, reads)
        self.assertEqual(self.posts(), before)
        self.assertEqual(self.attempts(), [(self.task,prior)])
        with closing(sqlite3.connect(self.db)) as db:
            dump = "\n".join(db.iterdump())
            self.assertNotIn(raw_sentinel,dump)
            self.assertNotIn(inner,dump)

    def test_internal_tab_in_admitted_txt_question_preserves_exact_wire_and_receipt(self):
        self.question = "核对这两份原文：\t记录号？"
        self.check_receipt_reason("excerpts")

    def test_received_invalid_envelope_is_not_a_connection_failure(self):
        self.check_receipt_reason("invalid")

    def test_received_bad_source_is_not_a_connection_failure(self):
        self.check_receipt_reason("withheld")

    def test_model_missing_cannot_assert_absence(self):
        self.check_receipt_reason("missing")

    def test_unrelated_fields_do_not_turn_into_conflict_conclusion(self):
        self.check_receipt_reason("excerpts")

    def test_refused_connection_is_not_a_withheld_model_reply(self):
        import socket
        offline = self.enterContext(socket.socket(socket.AF_INET,socket.SOCK_STREAM))
        offline.bind(("127.0.0.1",0))
        self.port = offline.getsockname()[1]
        self.configure("json")
        self.stage_files((("tool.txt", b"Maintenance log\nInspection mark Sable Lime\n", []),))
        def unavailable(app):
            entry = app._product_attachment_entry
            text = entry.reader.get("1.0", "end-1c")
            if "正在本机" in text:
                return False
            self.assertIn("未能连接",text)
            self.assertIn("端口",text)
            self.assertNotIn("收到了",text)
            self.assertFalse(entry.allow_button.winfo_ismapped())
            return True
        self.drive(self.new,self.attach,self.send_task,self.history,self.open_card,self.approve,unavailable)
        self.assertEqual((self.posts(),self.attempts()),([],[]))


    def test_narrow_field_agreement_through_ordinary_owner_card(self):
        self.question, self.ordinary_mode = "查原文字段：点检工位", "literal-fields"
        self.stage_files((("week-a.txt","点检工位：Pine 74\n日期：周一\n".encode(),[]),
                          ("week-b.txt","日期：周二\n点检工位：Pine 74\n".encode(),[])))
        inner = json.dumps({"status":"answer","claims":[{"value":"Pine 74",
                         "citations":[{"slot":1,"line":1},{"slot":2,"line":2}]}]})
        self.response.write_text(json.dumps({"model":MODEL,"choices":[{"finish_reason":"stop",
                        "message":{"role":"assistant","content":inner}}]}),encoding="utf-8")
        def check(app):
            entry = app._product_attachment_entry
            text = entry.reader.get("1.0","end-1c")
            if "正在本机" in text:
                return False
            self.assertIn("逐份核对的原文字段",text)
            self.assertIn("逐份核对了 2 份原件的字段「点检工位」",text)
            self.assertIn("原文记录的值为「Pine 74」",text)
            self.assertIn("不判断记录是否属实",text)
            for label in ("附件 1 第 1 行","附件 2 第 2 行"):
                self.assertIn(label,text)
            self.assertNotIn(inner,text)
            self.assertFalse(entry.allow_button.winfo_ismapped())
            return True
        self.drive(self.new,self.attach,self.send_task,self.history,self.open_card,self.approve,check)
        self.assertEqual(len(self.posts()),1)
        self.assertEqual(self.attempts(),[(self.task,"received")])

    def check_mixed_field_sources(self, *, wrong_cell, key="Kiln mark", value="Fern 47", compact=False):
        # Same batch and identical fully cited value in BOTH Excel rows.
        # Only the value cell belonging to the requested field may qualify.
        from test_attachment_typed_field import cols
        self.question = f'What is "{key}" in the attachments?'
        grid = cols(1, "Field", "Value") + cols(5, key, value) + cols(9, "Reserve", value)
        txt_sep, word_sep = (":", "：") if compact else (": ", ": ")
        self.stage_files((("ledger.txt", f"{key}{txt_sep}{value}\n".encode(), []),
                          ("ledger.docx", document("", f"{key}{word_sep}{value}"), []),
                          ("ledger.xlsx", packed(parts(sheet(grid))), [])))
        refs = [{"slot": 1, "locator": line(1)}, {"slot": 2, "locator": paragraph(2)},
                {"slot": 3, "locator": cell("项目", "B9" if wrong_cell else "B5")}]
        inner = json.dumps({"status":"answer","claims":[{"value":value,"citations":refs}]})
        self.response.write_text(json.dumps({"model":MODEL,"choices":[{"finish_reason":"stop",
                        "message":{"role":"assistant","content":inner}}]}), encoding="utf-8")
        def check(app):
            entry = app._product_attachment_entry
            text = entry.reader.get("1.0","end-1c")
            if "正在本机" in text:
                return False
            self.assertFalse(entry.allow_button.winfo_ismapped())
            self.assertNotIn(inner, text)
            self.assertEqual(app.api.task(self.task)["result"], self.ordinary_result)
            if wrong_cell:
                self.assertIn("无法用本次原件核实其依据", text)
                self.assertNotIn(value, text)
                self.assertNotIn("字段 A5 / 值 B5", text)
            else:
                for piece in ("逐份核对的原文字段", f"3 份原件的字段「{key}」", f"原文记录的值为「{value}」",
                              "附件 1 第 1 行", "附件 2 正文第 2 段", "字段 A5 / 值 B5",
                              "附件 3 工作表「项目」单元格 B5", "不判断记录是否属实"):
                    self.assertIn(piece, text)
                self.assertNotIn("B9", text)
            return True
        self.drive(self.new,self.attach,self.send_task,self.history,self.open_card,self.approve,check)
        self.assertEqual(len(self.posts()), 1)
        self.assertEqual(self.attempts(), [(self.task, "withheld" if wrong_cell else "received")])

    def test_compact_numbered_field_text_word_excel_agree_without_losing_leading_zero(self):
        self.check_mixed_field_sources(wrong_cell=False, key="Folio 7", value="042", compact=True)

    def test_compact_numbered_field_still_rejects_same_text_in_wrong_excel_row(self):
        self.check_mixed_field_sources(wrong_cell=True, key="Folio 7", value="042", compact=True)

    def test_exact_field_mixed_ordinary_owner_card_agreement(self):
        self.check_mixed_field_sources(wrong_cell=False)

    def test_field_value_also_in_label_agrees_in_ordinary_mixed_card(self):
        self.check_mixed_field_sources(wrong_cell=False, key="Cedar seal", value="Cedar")

    def test_field_value_also_in_label_rejects_wrong_cell_in_ordinary_mixed_card(self):
        self.check_mixed_field_sources(wrong_cell=True, key="Cedar seal", value="Cedar")

    def test_exact_field_mixed_ordinary_rejects_same_value_wrong_cell(self):
        self.check_mixed_field_sources(wrong_cell=True)

    def check_typed_cell_original_kinds(self, *, mixed_claim):
        # All four cells contain the same stored character; their original
        # XLSX types are different (and column positions are not inferred).
        self.question = "Show the exact source fragments in the inspection sheets."
        body = ('<row r="3"><c r="B3" t="b"><v>1</v></c>'
                '<c r="C3"><v>1</v></c>'
                '<c r="D3" t="inlineStr"><is><t>1</t></is></c>'
                '<c r="E3" t="b"><v>0</v></c></row>')
        self.stage_files((("journal.txt",b"Inspection sheet\n",[]),
                          ("certificate.docx",document("Inspection record"),[]),
                          ("measurements.xlsx",packed(parts(sheet(body))),[])))
        refs = [{"slot":3,"locator":cell("项目",addr)} for addr in ("B3","C3","D3")]
        claims = [{"value":"1","citations":refs if mixed_claim else refs[:1]}]
        inner = json.dumps({"status":"answer","claims":claims})
        self.response.write_text(json.dumps({"model":MODEL,"choices":[{"finish_reason":"stop",
                        "message":{"role":"assistant","content":inner}}]}), encoding="utf-8")

        def check(app):
            entry = app._product_attachment_entry
            text = entry.reader.get("1.0","end-1c")
            if "正在本机" in text:
                return False
            self.assertEqual(app.api.task(self.task)["result"], self.ordinary_result)
            if mixed_claim:
                self.assertIn("无法用本次原件核实其依据",text)
                self.assertNotIn("所选文字：1",text)
                self.assertNotIn("单元格 B3",text)
            else:
                self.assertIn("原文片段 · 未形成结论",text)
                self.assertIn("附件 3 工作表「项目」单元格 B3：1",text)
                self.assertIn("原始单元格类型：布尔值（1 = TRUE）",text)
                self.assertNotIn("单元格 C3",text)
                self.assertNotIn("单元格 E3",text)
            return True
        self.drive(self.new,self.attach,self.send_task,self.history,self.open_card,self.approve,check)
        self.assertEqual(len(self.posts()),1)
        posted = json.loads(json.loads(self.posts()[0][1])["messages"][1]["content"])
        self.assertEqual(posted["originals"][2]["units"], [
            {"locator":cell("项目",address),"text":literal,"cell_type":kind}
            for address,literal,kind in (("B3","1","boolean"),("C3","1","number"),
                                         ("D3","1","text"),("E3","0","boolean"))])
        self.assertEqual(self.attempts(),[(self.task,"withheld" if mixed_claim else "received")])
        self.assertTrue(self.reads and all(r==(True,self.task) for r in self.reads))

    def test_excel_boolean_encoding_identified_in_ordinary_owner_review(self):
        self.check_typed_cell_original_kinds(mixed_claim=False)

    def test_excel_boolean_number_and_text_not_grouped_as_one_candidate(self):
        self.check_typed_cell_original_kinds(mixed_claim=True)

    def check_offline_field_action(self, mode):
        # Three new originals, including two different formats sharing one stem.
        # Use the real ordinary stock app/SQLite and retain a loopback trap for
        # any (forbidden) model POST. Either missing config or explicitly off.
        from threading import Event
        from attachment_typed_field import check_typed_field
        prefs = LocalModelPreferences(self.folder)
        prefs.save(None, checked=prefs.load(), confirmed=True)
        def c(col, r, value):
            return f'<c r="{col}{r}" t="inlineStr"><is><t>{value}</t></is></c>'
        table = ('<row r="1">'+c('A',1,'字段')+c('B',1,'值')+'</row><row r="2">'
                 +c('A',2,'交接编号')+c('B',2,'Hazel-63')+'</row>')
        if mode == "typed-sibling":
            from test_attachment_typed_field import typed_row
            table += typed_row(5, "点验数量", "n", "932.4") + typed_row(8, "启用", "b", "1")
        if mode == "diagnostic":
            # The complete stored task has an incomplete exact field, not a
            # fabricated agreement. On-demand inspection should show how to
            # correct it without persisting new prose or showing any value.
            self.question = '这三份附件的「交接编号」是什么？'
            self.ordinary_mode = "literal-fields"
            table = table.replace("交接编号", "备用编号")
            word_raw = document("原交接编号：Hazel-63", "交接编号：Cypress-83",
                                "地区：水桥", "交接编号：Spruce-96")
        elif mode == "word-table":
            from test_word_table_offline_field import stock_table
            word_raw = stock_table((("字段","值"),("地区","水桥"),("交接编号","Hazel-63")))
        else:
            word_raw = document("交接编号：Hazel-63" if mode != "missing" else "地区：水桥")
        txt = ("备注：月末\n交接编号：Hazel-63\n".encode() if mode != "windows-text" else
               "\ufeff备注：月末\r\n\r\n交接编号：Hazel-63\r\n".encode())
        self.stage_files((("交接.txt", txt, []),
                          ("交接.docx", word_raw, []),
                          ("工作表.xlsx", packed(parts(sheet(table))), [])))
        release, running = Event(), Event()
        if mode == "stale":
            def wait_field(*args, **kw):
                running.set()
                if not release.wait(3):
                    raise RuntimeError("controlled pause exceeded")
                return check_typed_field(*args, **kw)
            self.enterContext(patch("attachment_typed_field.check_typed_field",new=wait_field))
            self.addCleanup(release.set)

        def field(app, action):
            entry = app._product_attachment_entry
            if not entry.field_button.winfo_viewable():
                return False
            # Drive the actual modal field input rather than invoking a backend.
            witness = []
            def respond():
                dlg, = [v for v in app.root.winfo_children()
                        if v.winfo_class()=="Toplevel" and v.title()=="逐份核对原文字段"]
                witness.append((dlg.winfo_width(),dlg.winfo_height()))
                if action == "cancel":
                    self.fixture.click(dlg,"取消")
                    return
                dlg.field.insert(0,"交接编号" if action != "invalid" else "哪份比较新？")
                if mode == "corrupt" and action == "check":
                    # Digest pinned, length unchanged; never return the old field
                    # or accept a new value found by unchecked raw SQL/path access.
                    with closing(sqlite3.connect(self.db)) as db:
                        raw, = db.execute("SELECT content FROM files WHERE filename='交接.txt'").fetchone()
                        db.execute("UPDATE files SET content=? WHERE filename='交接.txt'",
                                   (raw.replace(b"Hazel-63",b"Hazel-91"),))
                        db.commit()
                self.fixture.click(dlg,"只在本机核对")
            app.root.after(50, respond)
            entry.field_button.invoke()
            self.assertEqual(len(witness),1)
            self.assertGreater(witness[0][0],80)
            self.assertLessEqual(witness[0][0],app.root.winfo_screenwidth())
            self.assertFalse(entry.dialog)
            if action in ("cancel","invalid"):
                self.assertEqual(self.reads,[])
                self.assertEqual(self.posts(),[])
            return True

        def result(app):
            text = app.attachment_card.get("1.0","end-1c")
            if mode == "stale":
                if not running.is_set():
                    return False
                app.toggle_attachment_history()
                release.set()
                self.assertFalse(app.attachment_history_open)
                self.assertNotIn("Hazel-63",app.attachment_card.get("1.0","end-1c"))
            elif mode=="corrupt":
                self.assertIn("暂无法核实",text)
                self.assertNotIn("Hazel-",text)
            else:
                if "本机原文字段核对 · 未调用模型" not in text:
                    return False
                if mode == "diagnostic":
                    self.assertIn("不显示部分值",text)
                    positions = ('附件 1 · "交接.txt" · 第 2 行',
                                 '附件 2 · "交接.docx"：字段出现 2 次',
                                 '正文第 2 段', '正文第 4 段',
                                 '附件 3 · "工作表.xlsx"：在受支持的字段记录中未找到')
                    for piece in positions:
                        self.assertIn(piece,text)
                    offsets = [text.index(piece) for piece in positions]
                    self.assertEqual(offsets, sorted(offsets))
                    for piece in ("Hazel-63", "Cypress-83", "Spruce-96", "水桥",
                                  "正文第 1 段", "正文第 3 段", "字段 A2 / 值 B2"):
                        self.assertNotIn(piece,text)
                    # The canonical stored report and its integrity receipt
                    # cannot be silently upgraded by on-demand inspection.
                    self.assertEqual(self.ordinary_result["text"],
                        '未完成整批字段核对，不显示部分值。\n'
                        '附件 2 · "交接.docx"：字段出现 2 次，未选择其中一条。\n'
                        '附件 3 · "工作表.xlsx"：在受支持的字段记录中未找到这个完整字段名。\n'
                        '原文核对未调用模型。')
                elif mode=="missing":
                    self.assertIn("不显示部分值",text)
                    self.assertNotIn("Hazel-63",text)
                    self.assertIn("附件 2",text)
                else:
                    word_location = ("正文第 1 张表，第 3 行（字段第 1 列 / 值第 2 列）"
                                     if mode == "word-table" else "正文第 1 段")
                    line = "第 3 行" if mode == "windows-text" else "第 2 行"
                    for needle in ("3 份原件均记录为", "Hazel-63",line,word_location,"字段 A2 / 值 B2"):
                        self.assertIn(needle,text)
                    self.assertNotIn("月末",text)
                    if mode == "typed-sibling":
                        self.assertNotIn("932.4", text)
                        self.assertNotIn("点验数量", text)
                    self.assertIn("不判断实际情况",text)
                    app.toggle_attachment_history()
                    self.assertNotIn("Hazel-63",app.attachment_card.get("1.0","end-1c"))
            self.assertEqual(self.posts(),[])
            self.assertEqual(self.attempts(),[])
            self.assertEqual(app.api.task(self.task)["result"],self.ordinary_result)
            return True

        def reopen_empty(app):
            if mode != "stale":
                return True
            if not app.attachment_history_open:
                app.toggle_attachment_history()
            self.assertNotIn("Hazel-63",app.attachment_card.get("1.0","end-1c"))
            return True

        def task_setup(app):
            # Fingerprints/metadata may be inspected to show the field action;
            # the first-party protected reader is never called before submit.
            if not app._product_attachment_entry.field_button.winfo_viewable():
                return False
            self.assertEqual(self.reads,[])
            return True

        def pick_table_alone(app):
            if not app.chat_id:
                return False
            with patch("tkinter.filedialog.askopenfilenames",return_value=(self.paths[1],)):
                app.attach_button.invoke()
            return True

        def reject_pure(app):
            self.assertEqual(app.attachment_list.size(),1)
            app.compose.insert("1.0",self.question)
            app.send_button.invoke()
            self.assertIn("未提交任务",app.status.get())
            self.assertEqual(app.api.tasks(),[])
            app.compose.delete("1.0","end")
            app.attachment_list.selection_set(0)
            app.attachment_list.event_generate("<<ListboxSelect>>")
            app.update_controls()
            app.attachment_remove.invoke()
            self.assertEqual(app.attachment_list.size(),0)
            return True

        before=(pick_table_alone,reject_pure) if mode=="word-table" else ()
        self.drive(self.new,*before,self.attach,self.send_task,self.history,task_setup,
                   lambda app:field(app,"cancel"),lambda app:field(app,"invalid"),
                   lambda app:field(app,"check"),result,reopen_empty)
        self.assertEqual(self.reads,[(False,self.task)])
        self.assertEqual((self.posts(),self.attempts()),([],[]))
        if mode == "diagnostic":
            # Verify the ordinary result still has the same sealed bytes
            # after a cold start. The richer inspection is not replayed.
            def activate(app):
                if app.chat_id != self.thread:
                    app.activate(self.thread)
                    return False
                return True
            def no_replay(app):
                if not app._product_attachment_entry.field_button.winfo_viewable():
                    return False
                self.assertNotIn("本机原文字段核对", app.attachment_card.get("1.0","end-1c"))
                self.assertEqual(self.reads,[(False,self.task)])
                return True
            self.drive(activate,self.history,no_replay,lambda app:field(app,"check"),result)
            self.assertEqual(self.reads,[(False,self.task)]*2)
        with closing(sqlite3.connect(self.db)) as db:
            if mode == "windows-text":
                self.assertEqual(db.execute("SELECT content, digest FROM files WHERE filename='交接.txt'").fetchone(),
                                 (txt, sha256(txt).hexdigest()))
            dump="\n".join(db.iterdump())
            self.assertNotIn("本机原文字段核对",dump)
            self.assertNotIn("原件均记录为",dump)

    def test_local_field_action_fresh_mixed_result_without_model(self):
        self.check_offline_field_action("good")

    def test_offline_field_action_with_windows_bom_crlf_source(self):
        self.check_offline_field_action("windows-text")

    def test_offline_field_action_with_unrelated_typed_workbook_records(self):
        self.check_offline_field_action("typed-sibling")

    def test_local_field_action_default_word_table_without_model(self):
        from test_word_table_offline_field import DOCX_AVAILABLE
        if not DOCX_AVAILABLE:
            self.skipTest("pinned python-docx writer unavailable")
        self.check_offline_field_action("word-table")

    def test_local_field_action_missing_word_never_exposes_sibling_values(self):
        self.check_offline_field_action("missing")

    def test_offline_field_action_incomplete_mixed_batch_has_actionable_locations(self):
        self.check_offline_field_action("diagnostic")

    def test_local_field_action_changed_bytes_rejected(self):
        self.check_offline_field_action("corrupt")

    def test_local_field_action_late_result_does_not_reappear(self):
        self.check_offline_field_action("stale")

    def check_workbooks_alone(self, n, mode):
        from test_attachment_typed_field import cols, typed_row
        from tkinter import Text
        prefs = LocalModelPreferences(self.folder)
        prefs.save(None, checked=prefs.load(), confirmed=True)
        head = cols(1,"Field","Value")
        field = "转运台编号"
        value = "Atlas-407"
        sources=[]
        for index in range(n):
            label = "备用编号" if mode == "missing" and index == n-1 else field
            val = "Coral-208" if mode == "different" and index == n-1 else value
            if mode == "typed-different":
                field_value = "1"
                table = head + (typed_row(index+3, field, ("n", "b")[index], field_value)
                                if index < 2 else cols(index+3, field, field_value))
            else:
                table = head + cols(index+3, label, val)
            other = head + cols(22,field,val) if mode == "duplicate" and index == n-1 else None
            body = packed(parts(sheet(table), secondary=sheet(other) if other else None))
            # Eight physical receipts may share one basename; never collapse
            # them or present the first workbook as the whole batch.
            sources.append(("交接表.xlsx",body,[]))
        self.stage_files(tuple(sources))

        def local_button(app, action):
            entry = app._product_attachment_entry
            if not entry.field_button.winfo_viewable():
                return False
            self.assertEqual(entry.field_button.cget("text"),"本机比对工作簿字段…")
            seen = []
            def respond():
                dlg, = [x for x in app.root.winfo_children()
                        if x.winfo_class()=="Toplevel" and x.title()=="逐份核对原文字段"]
                def descend(w):
                    for child in w.winfo_children():
                        yield child
                        yield from descend(child)
                labels = [v.cget("text") for v in descend(dlg) if v.winfo_class()=="TLabel"]
                body, = [v for v in descend(dlg) if isinstance(v,Text)]
                seen.append((labels,body.get("1.0","end-1c")))
                if action == "cancel":
                    self.fixture.click(dlg,"取消")
                    return
                dlg.field.insert(0,field)
                self.fixture.click(dlg,"只在本机核对")
            app.root.after(50,respond)
            entry.field_button.invoke()
            self.assertEqual(len(seen),1)
            labels,modal_manifest = seen[0]
            self.assertIn(f"这 {n} 个工作簿","".join(labels))
            self.assertEqual(modal_manifest.splitlines(),[f"{i}. 交接表.xlsx" for i in range(1,n+1)])
            if action == "cancel":
                self.assertEqual(self.reads,[])
            return True

        def result(app):
            text=app.attachment_card.get("1.0","end-1c")
            if "本机原文字段核对 · 未调用模型" not in text:
                return False
            if mode in ("missing","duplicate"):
                self.assertIn("不显示部分值",text)
                self.assertIn(f'附件 {n} · "交接表.xlsx"',text)
                self.assertIn("未找到" if mode=="missing" else "出现 2 次",text)
                self.assertNotIn(value,text)
                if mode == "duplicate":
                    for piece in ('附件 1 · "交接表.xlsx" · 工作表 "项目"，字段 A3 / 值 B3',
                                  '附件 2 · "交接表.xlsx" · 工作表 "项目"，字段 A4 / 值 B4',
                                  '工作表 "项目"，字段 A5 / 值 B5',
                                  '工作表 "记录"，字段 A22 / 值 B22'):
                        self.assertIn(piece,text)
            elif mode == "typed-different":
                self.assertIn("原始类型或字面值不同", text)
                self.assertIn("不判断数值等价", text)
                for i, label in enumerate(("数值（未格式化）", "布尔值（1 = TRUE）", "文本"), 1):
                    self.assertIn(f'附件 {i} · "交接表.xlsx" · 工作表 "项目"，字段 A{i+2} / 值 B{i+2}："1"'
                                  f'〔原始单元格类型：{label}〕', text)
            else:
                self.assertIn(f"{n} 份原件均记录为" if mode=="agreement" else "未选择",text)
                for i in range(n):
                    expected_val = "Coral-208" if mode=="different" and i==n-1 else value
                    self.assertIn(f'附件 {i+1} · "交接表.xlsx" · 工作表 "项目"，字段 A{i+3} / 值 B{i+3}："{expected_val}"',text)
            self.assertEqual(self.posts(),[])
            self.assertEqual(self.attempts(),[])
            self.assertEqual(app.api.task(self.task)["result"],self.ordinary_result)
            return True
        self.drive(self.new,self.attach,self.send_task,self.history,
                   lambda app:local_button(app,"cancel"),lambda app:local_button(app,"check"),result)
        self.assertEqual(self.reads,[(False,self.task)])
        self.assertEqual((self.posts(),self.attempts()),([],[]))

        if mode=="agreement":
            def activate(app):
                if app.chat_id != self.thread:
                    app.activate(self.thread)
                    return False
                return True
            def not_replayed(app):
                entry=app._product_attachment_entry
                if not entry.field_button.winfo_viewable():
                    return False
                self.assertNotIn(value,app.attachment_card.get("1.0","end-1c"))
                self.assertEqual(self.reads,[(False,self.task)])
                self.assertIsNone(entry.dialog)
                return True
            self.drive(activate,self.history,not_replayed,lambda app:local_button(app,"check"),result)
            self.assertEqual(self.reads,[(False,self.task)]*2)
        self.assertEqual((self.posts(),self.attempts()),([],[]))

    def test_workbooks_only_eight_same_names_all_slots_restart_no_replay(self):
        self.check_workbooks_alone(8,"agreement")

    def test_workbooks_only_two_different_values_no_winner(self):
        self.check_workbooks_alone(2,"different")

    def test_workbooks_only_text_boolean_number_distinct_without_model(self):
        self.check_workbooks_alone(3, "typed-different")

    def test_workbooks_only_missing_last_slot_no_partial(self):
        self.check_workbooks_alone(3,"missing")

    def test_workbooks_only_duplicate_on_second_sheet_no_partial(self):
        self.check_workbooks_alone(3,"duplicate")
