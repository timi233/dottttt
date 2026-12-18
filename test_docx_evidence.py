"""Fictitious OOXML packages: test real read-only Workbench intake and abstention."""
from base64 import b64encode
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch

from desktop import ClientError, LocalAPI
from docx_evidence import DocxError, DocxFields, DocxLimitError, read_docx
from evidence.office.docx_fixture import MAIN_MIME, ML, OR, PR, QUERY, document, para
from literal_fields import requested
from openqa_publication import ATTACHMENT_WITHHELD_MODE, ATTACHMENT_WITHHELD_TEXT
from server import Problem, Workbench, desktop_lookup
from test_task_alerts import running_service

COMPARISON = "这三份 Word 文档的负责人是一致的吗？"
COVERAGE = "这三份 Word 文档中，哪些正文缺少「负责人」字段？"
LONG_PROSE = "交接说明。补充材料中提到「负责人：不应混入」。" + "".join(
    f"第{i:02}项：上午接收同楼层的设备台账，现场已让维护组确认设备位置、核对备用件、记录待改事项。"
    for i in range(1, 25)
)


def item(name, blob, index):
    return {"filename": name, "data": b64encode(blob).decode(), "event_id": str(index)}


def finish(wb, key):
    deadline = monotonic() + 6
    while (row := wb.status(key))["state"] not in ("complete", "failed") and monotonic() < deadline:
        sleep(0.01)
    return row


class TestDocxEvidence(TestCase):
    def test_physical_body_order_split_runs_and_special_entities(self):
        body = para("先读这一段") + "<w:p/>" + (
            '<w:p><w:r><w:rPr><w:b/></w:rPr><w:t>负责人：</w:t></w:r>'
            '<w:r><w:t>甲 &amp; 乙 &lt; 9</w:t></w:r></w:p>'
        )
        self.assertEqual(read_docx(document(body=body)), ("先读这一段", "", "负责人：甲 & 乙 < 9"))

    def test_withhold_unsupported_mixed_layout_and_containers(self):
        tabs = "<w:p><w:r><w:t>负责人：</w:t><w:tab/><w:t>乙</w:t></w:r></w:p>"
        hidden = "<w:p><w:r><w:rPr><w:vanish/></w:rPr><w:t>负责人：乙</w:t></w:r></w:p>"
        deleted = '<w:p><w:del><w:r><w:delText>负责人：乙</w:delText></w:r></w:del></w:p>'
        linked = '<w:p><w:hyperlink r:id="internal"><w:r><w:t>负责人：乙</w:t></w:r></w:hyperlink></w:p>'
        table = "<w:tbl><w:tr><w:tc>" + para("负责人：乙") + "</w:tc></w:tr></w:tbl>"
        field = '<w:p><w:fldSimple w:instr="TEST">' + '<w:r><w:t>负责人：乙</w:t></w:r></w:fldSimple></w:p>'
        alternate = '<mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"/>'
        for content in (tabs, hidden, deleted, linked, table, field, alternate, "<w:altChunk/>",
                        "<w:sectPr><w:headerReference r:id='internal'/></w:sectPr>",
                        "<w:p><w:r><w:drawing/></w:r></w:p>", para("负责人：人\u202e名"),
                        para("负责人：" + "长" * 5500)):
            with self.subTest(content=content[:90]), self.assertRaises(DocxError):
                read_docx(document(body=para("负责人：甲") + content))
        external = (f'<Relationships xmlns="{PR}"><Relationship Id="main" Type="{OR}/officeDocument" '
                    'Target="https://fixture.invalid/document.xml" TargetMode="External"/></Relationships>')
        for package in (b"not a word file",
                        document("负责人：甲", extra=(("word/unknown.xml", "<part/>"),)),
                        document("负责人：甲", rels=external),
                        document("负责人：甲", mime="application/vnd.ms-word.document.macroEnabled.main+xml"),
                        document("负责人：甲") + b"trailing", document("负责人：甲")[:-8]):
            with self.subTest(len=len(package)), self.assertRaises(DocxError):
                read_docx(package)

    def test_query_field_scope_no_phone_and_unverified_original_is_never_partial(self):
        self.assertIsInstance(desktop_lookup(QUERY), DocxFields)
        self.assertIsNone(requested(QUERY))
        self.assertEqual(desktop_lookup("逐份查 Word 原文字段：「项目负责人」").field, "项目负责人")
        for instruction in (QUERY + " 和联系人", QUERY + "？只看最新的一份"):
            with self.assertRaises(ValueError):
                desktop_lookup(instruction)
        one = document("负责人：甲")
        two = document("负责人：乙")
        first = desktop_lookup(QUERY)
        first.admit("任务.docx", one, sha256(one).hexdigest(), 1)
        first.admit("任务.docx", two, "0" * 64, 2)
        self.assertIn("附件 2 原件无法核对", first.report(expected=2))
        self.assertNotIn("负责人：甲", first.report(expected=2))
        self.assertIn("附件清单不完整", first.report(expected=3))

    def test_normal_style_inherits_hidden_text_and_never_becomes_a_literal_answer(self):
        content_type = ('<Override PartName="/word/styles.xml" '
                        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>')
        relation = (f'<Relationships xmlns="{PR}"><Relationship Id="styles" '
                    f'Type="{OR}/styles" Target="styles.xml"/></Relationships>')
        for flag in ("1", "true", "on", "0", "false", "off"):
            for marker in ("<w:rPr><w:b/></w:rPr>", "<w:rPr><w:vanish/></w:rPr>"):
                with self.subTest(flag=flag, marker=marker):
                    styles = (f'<w:styles xmlns:w="{ML}"><w:style w:styleId="Base" w:type="paragraph">{marker}</w:style>'
                              f'<w:style w:styleId="Normal" w:type="paragraph" w:default="{flag}">'
                              '<w:basedOn w:val="Base"/></w:style></w:styles>')
                    data = document("负责人：青松", overrides=content_type,
                                    extra=(("word/_rels/document.xml.rels", relation), ("word/styles.xml", styles)))
                    query = desktop_lookup(COMPARISON, expected=3)
                    for i, blob in enumerate((document("负责人：青松"), data, document("负责人：青松")), 1):
                        query.admit("同名.docx", blob, sha256(blob).hexdigest(), i)
                    text, citations = query.output(expected=3)
                    if flag in ("1", "true", "on") and "vanish" in marker:
                        self.assertIn("附件 2 原件无法核对", text)
                        self.assertNotIn("青松", text)
                        self.assertEqual(citations, [])
                        with self.assertRaises(DocxError):
                            read_docx(data)
                    else:
                        self.assertIn("原文字段值一致", text)
                        self.assertEqual(len(citations), 3)
                        self.assertEqual(read_docx(data), ("负责人：青松",))

    def test_style_struck_word_field_not_published_or_exported_as_agreement(self):
        field = "负责人：合成演练人"
        overrides = ('<Override PartName="/word/styles.xml" '
                     'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>')
        rels = (f'<Relationships xmlns="{PR}"><Relationship Id="styles" '
                f'Type="{OR}/styles" Target="styles.xml"/></Relationships>')

        def styled(marker, applied=True):
            body = ('<w:p><w:pPr><w:pStyle w:val="Chosen"/></w:pPr>'
                    f'<w:r><w:t>{field}</w:t></w:r></w:p>') if applied else para(field)
            styles = (f'<w:styles xmlns:w="{ML}"><w:style w:styleId="Base" w:type="paragraph">'
                      f'<w:rPr>{marker}</w:rPr></w:style><w:style w:styleId="Chosen" w:type="paragraph">'
                      '<w:basedOn w:val="Base"/></w:style></w:styles>')
            return document(body=body, overrides=overrides, extra=(("word/_rels/document.xml.rels", rels),
                                                                    ("word/styles.xml", styles)))

        # An unused template style or a disabled mark is not evidence of a deletion.
        for tag in ("strike", "dstrike"):
            self.assertEqual(read_docx(styled(f"<w:{tag}/>", False)), (field,))
            self.assertEqual(read_docx(styled(f'<w:{tag} w:val="0"/>')), (field,))
        bad = styled("<w:dstrike/>")
        docs = (document("记录一", field), document("记录二", field), document("记录三", field))

        def download(port, path):
            with closing(HTTPConnection("127.0.0.1", port, timeout=6)) as http:
                http.request("GET", path + "/result.md")
                reply = http.getresponse()
                return reply.status, reply.read()

        with TemporaryDirectory() as folder, patch("server.ask_model", side_effect=AssertionError) as ask:
            db = Path(folder) / "word.sqlite"
            with running_service(db) as port:
                api = LocalAPI(port)
                key = api.create(COMPARISON, 3)["batch_id"]
                path = api.path(key)
                for i, doc in enumerate(docs[:2], 1):
                    api.request(path + "/files", item(f"{i}.docx", doc, i))
                with self.assertRaisesRegex(ClientError, "删除线"):
                    api.request(path + "/files", item("3.docx", bad, 3))
                self.assertEqual(download(port, path)[0], 409)
            with running_service(db) as port:
                api = LocalAPI(port)
                row = api.task(key)
                self.assertEqual((row["ready"], row["state"], row["result"]), (2, "collecting", None))
                self.assertEqual(download(port, path)[0], 409)
                api.request(path + "/files", item("3.docx", docs[-1], 3))
                deadline = monotonic() + 6
                while (row := api.task(key))["state"] not in {"complete", "failed"} and monotonic() < deadline:
                    sleep(.01)
                self.assertEqual(row["state"], "complete", row["error"])
                self.assertIn("原文字段值一致", row["result"]["text"])
                self.assertEqual([s["sha256"] for s in row["result"]["word_citations"]["sources"]],
                                 [sha256(doc).hexdigest() for doc in docs])
                status, export = download(port, path)
                self.assertEqual(status, 200)
                self.assertIn(row["result"]["text"].encode(), export)
                self.assertNotIn(sha256(bad).hexdigest().encode(), export)
            with running_service(db) as port:
                self.assertEqual(download(port, path), (200, export))
            ask.assert_not_called()
        with self.assertRaises(DocxError):
            read_docx(styled("<w:strike/>"))

    def test_one_batch_three_word_originals_reopen_workbench_sources_and_export(self):
        docs = (document(LONG_PROSE, "负责人：甲"), document("旧负责人：丙", "备注：负责人：丁"),
                document("负责人：私人内容", "另一段", "负责人：待确认"))
        with TemporaryDirectory() as folder, patch("server.ask_model", side_effect=AssertionError) as provider:
            db = Path(folder) / "bench.db"
            with closing(Workbench(db, model="unused")) as wb:
                with self.assertRaises(Problem):
                    wb.new({"instruction": QUERY, "expected": 0})
                key = wb.new({"instruction": QUERY, "expected": 3})["batch_id"]
                for i, blob in enumerate(docs[:2], 1):
                    row = wb.upload(key, item("同名.docx", blob, i))
                    self.assertEqual(row["state"], "collecting")
                    self.assertIsNone(row["result"])
            with closing(Workbench(db, model="unused")) as wb:
                self.assertEqual(wb.upload(key, item("同名.docx", docs[1], 2))["ready"], 2)
                wb.upload(key, item("同名.docx", docs[2], 3))
                row = finish(wb, key)
                self.assertEqual(row["state"], "complete", row["error"])
                text = row["result"]["text"]
                self.assertIn("附件 1 · 同名.docx · word/document.xml · 正文第 2 段\n原文段落：负责人：甲", text)
                self.assertIn("附件 2 · 同名.docx · 正文段落未找到该精确字段", text)
                self.assertIn("核对正文第 1、3 段", text)
                self.assertNotIn("私人内容", text)
                self.assertNotIn("不应混入", text)
                for blob in docs:
                    self.assertIn(sha256(blob).hexdigest(), text)
                exported = wb.export_result(key)
                self.assertIn(text.encode(), exported)
            with closing(Workbench(db)) as wb:
                self.assertEqual(wb.export_result(key), exported)
                with self.assertRaises(Problem):
                    wb.preview_source(key, 0)
                self.assertIn("正文第 2 段：负责人：甲", wb.preview_desktop_source(key, 0)["text"])
                self.assertIn(LONG_PROSE, wb.preview_desktop_source(key, 0)["text"])
                self.assertEqual(wb.db.execute("SELECT count(*) FROM assistant_task_alerts").fetchone()[0], 1)
            provider.assert_not_called()

    def test_later_large_literal_withholds_entire_batch_and_cites_exact_original(self):
        common = "负责人："
        exact_fit = common + "字" * 650
        exact_fit += "a" * (2048 - len(exact_fit.encode()))
        valid, too_long = document(exact_fit), document("审批", "负责人：短值", exact_fit + "乙")
        self.assertEqual(len(exact_fit.encode()), 2048)
        for blobs in ((valid,), (valid, too_long), (too_long, valid)):
            reader = desktop_lookup(QUERY)
            for i, raw in enumerate(blobs, 1):
                reader.admit("同名.docx", raw, sha256(raw).hexdigest(), i)
            text = reader.report(expected=len(blobs))
            if too_long not in blobs:
                self.assertIn(exact_fit, text)
                continue
            pos = blobs.index(too_long) + 1
            self.assertIn(f"附件 {pos} · 同名.docx · word/document.xml · 正文第 3 段", text)
            self.assertIn("原文超过 2 KiB，不截断或给部分结果", text)
            self.assertIn(sha256(too_long).hexdigest(), text)
            self.assertNotIn("原文段落：", text)
            self.assertNotIn(exact_fit, text)
            self.assertNotIn("短值", text)

    def test_each_word_question_requires_the_exact_field_and_full_scope(self):
        for prompt, label, count in (
                ("这三份 Word 文档的负责人分别是谁？", "负责人", 3),
                ("请问，每份 Word 里的「项目负责人」是谁？请给出出处。", "项目负责人", None),
                ("这几份Word文件的金额各自是多少？", "金额", None),
                ("Who is the Owner in each Word document?", "Owner", None),
                ('What is "Project ID" in each of these three Word files? Cite sources.', "Project ID", 3)):
            with self.subTest(prompt=prompt):
                query = desktop_lookup(prompt)
                self.assertIsInstance(query, DocxFields)
                self.assertEqual((query.field, query.source_count), (label, count))
                self.assertIsNone(requested(prompt))
        for other in ("这三份 Word 的负责人都是谁？",
                      "这三份 Word 文档的负责人是谁？", "每份 Word 的负责人和电话分别是什么？",
                      "每份 Word 的最新负责人是谁？", "每份 Word 的负责人是谁？只看第二份",
                      "每份 Word 的主要观点是什么？", "Who is the current Owner in each Word file?",
                      "Who is the Owner in each Word file? Summarize the rest."):
            with self.subTest(other=other):
                self.assertIsNone(DocxFields.parse(other))
        query = desktop_lookup("这三份 Word 文档的负责人分别是谁？")
        raw = document("负责人：不可部分发布")
        query.admit("合成.docx", raw, sha256(raw).hexdigest(), 1)
        text, references = query.output(expected=1)
        self.assertIn("份数", text)
        self.assertEqual(references, [])
        self.assertNotIn("不可部分发布", text)

    def test_compare_word_question_has_exact_scope_and_no_other_intent(self):
        for question, field, count in (
                (COMPARISON, "负责人", 3),
                ("请问，这些 Word 文件的「项目负责人」相同吗？请给出处。", "项目负责人", None),
                ("两份Word文档的状态是否一致", "状态", 2),
                ('Is "Owner" consistent across all three Word documents? Cite the sources.', "Owner", 3),
                ('Is the "Project ID" the same in these Word files?', "Project ID", None)):
            with self.subTest(question=question):
                query = DocxFields.parse(question)
                self.assertEqual((query.field, query.source_count, query.compare), (field, count, True))
                self.assertIsNone(requested(question))
        for question in ("这些 Word 的负责人一致", "这些 Word 的观点一致吗？",
                         "这三份 Word 的负责人和日期都一致吗？", "这三份 Word 的最新负责人一致吗？",
                         "这三份 Word 的负责人一致吗？只看后一份", "Is the latest Owner the same in these Word files?",
                         "Is the Owner the same in these Word files? Then sum the cost."):
            with self.subTest(question=question):
                self.assertIsNone(DocxFields.parse(question))
        with self.assertRaisesRegex(ValueError, "份数"):
            DocxFields.parse("这一份 Word 文档的负责人一致吗？")

    def test_word_compare_needs_complete_valid_originals_before_batch_result(self):
        cases = (
            ((("甲",), ("甲", "甲"), ("甲",)), "原文字段值一致", (1, 2, 3)),
            ((("Alpha",), ("alpha",), ("Alpha",)), "原文字段值有差异", (1, 2, 3)),
            ((("Ａ",), ("A",), ("A",)), "原文字段值有差异", (1, 2, 3)),
            ((("甲",), ("乙",), ()), "暂不能判断", (1, 2)),
            ((("甲",), ("甲",), ("待核实",)), "暂不能判断", (1, 2)),
            ((("甲",), ("甲",), ("",)), "暂不能判断", (1, 2)),
            ((("甲",), ("甲",), ("不能代选甲", "不能代选乙")), "暂不能判断", (1, 2)),
        )
        for groups, outcome, slots in cases:
            with self.subTest(groups=groups):
                query = desktop_lookup(COMPARISON, expected=3)
                expected = []
                for pos, group in enumerate(groups, 1):
                    lines = ["负责人：" + value for value in group]
                    blob = document("说明", "", *lines)
                    digest = sha256(blob).hexdigest()
                    query.admit("同名.docx", blob, digest, pos)
                    if pos in slots:
                        expected.append({"attachment": pos, "paragraph": 3, "quote": lines[0], "sha256": digest})
                text, citations = query.output(expected=3)
                self.assertIn(outcome, text.splitlines()[0])
                self.assertIn(f"{len(slots)}/3 份可核对", text)
                self.assertEqual(citations, expected)
                if len(slots) < 3:
                    self.assertNotIn("原文字段值一致", text)
                    self.assertNotIn("原文字段值有差异", text)
                    self.assertNotIn("不能代选甲", text)
                    self.assertNotIn("不能代选乙", text)
        good = document("负责人：不可部分发布")
        for name, raw, digest in (("其他.txt", b"a", sha256(b"a").hexdigest()),
                                  ("坏.docx", b"not Word", sha256(b"not Word").hexdigest()),
                                  ("损坏哈希.docx", good, "0" * 64)):
            query = desktop_lookup("这些 Word 的负责人一致吗？")
            query.admit("好.docx", good, sha256(good).hexdigest(), 1)
            query.admit(name, raw, digest, 2)
            text, citations = query.output(expected=2)
            self.assertTrue(text.startswith("未给出 Word 字段结果："))
            self.assertNotIn("不可部分发布", text)
            self.assertEqual(citations, [])
        one = desktop_lookup("这些 Word 的负责人一致吗？")
        one.admit("一.docx", good, sha256(good).hexdigest(), 1)
        text, citations = one.output(expected=1)
        self.assertIn("至少需要两份", text)
        self.assertEqual(citations, [])

    def test_compare_word_http_counts_conflicting_values_and_restart_keeps_sources(self):
        fields = ("负责人：甲", "负责人　：乙", "负责人：甲")
        docs = tuple(document("说明", "", field) for field in fields)
        with TemporaryDirectory() as folder, patch("server.ask_model", side_effect=AssertionError) as ask:
            db = Path(folder) / "compare.sqlite"
            with running_service(db, model="synthetic-not-used") as port:
                api = LocalAPI(port)
                with self.assertRaisesRegex(ClientError, "指定 3 份"):
                    api.create(COMPARISON, 2)
                key = api.create(COMPARISON, None)["batch_id"]
                path = api.path(key)
                for i, doc in enumerate(docs[:2], 1):
                    api.request(path + "/files", item("同名.docx", doc, i))
                with self.assertRaisesRegex(ClientError, "指定 3 份"):
                    api.start(key)
                self.assertEqual(api.task(key)["state"], "collecting")
            with running_service(db, model="synthetic-not-used") as port:
                api = LocalAPI(port)
                api.request(path + "/files", item("同名.docx", docs[-1], 3))
                api.start(key)
                deadline = monotonic() + 6
                while (row := api.task(key))["state"] not in {"complete", "failed"} and monotonic() < deadline:
                    sleep(0.01)
                self.assertEqual(row["state"], "complete", row["error"])
                saved = row["result"]
                self.assertIn("原文字段值有差异", saved["text"].splitlines()[0])
                self.assertEqual(saved["word_citations"], {"task_id": key, "sources": [
                    {"attachment": i, "paragraph": 3, "quote": field, "sha256": sha256(doc).hexdigest()}
                    for i, (field, doc) in enumerate(zip(fields, docs, strict=True), 1)]})
            with running_service(db, model="synthetic-not-used") as port:
                api = LocalAPI(port)
                self.assertEqual(api.task(key)["result"], saved)
                for i, field in enumerate(fields):
                    self.assertIn(f"正文第 3 段：{field}", api.preview_source(key, i))
            ask.assert_not_called()

    def test_word_coverage_is_scoped_to_one_exact_body_field(self):
        for question, expected_field, expected_count in (
                (COVERAGE, "负责人", 3),
                ("哪些 Word 文档的正文没有负责人字段？", "负责人", None),
                ("Which of these three Word documents are missing the Owner field in the main body?",
                 "Owner", 3),
                ('Which Word files lack the "Project ID" field in the body?', "Project ID", None)):
            with self.subTest(question=question):
                query = DocxFields.parse(question)
                self.assertEqual((query.field, query.source_count, query.coverage), (expected_field, expected_count, True))
                self.assertIsNone(requested(question))
                self.assertFalse(query.matches_quote(query.field + ": synthetic value"))
        for question in ("哪些 Word 文档没有负责人字段？", "哪些 Word 文档的正文缺少负责人和工单号字段？",
                         "哪些 Word 文档的正文没有最新负责人字段？",
                         COVERAGE + "然后列出每个人名", COVERAGE + "只看前两份",
                         "Which Word documents lack Owner?", "Which Word files lack the latest Owner field in the body?",
                         'Which Word files lack the "Owner" field in the body? List every owner.'):
            with self.subTest(question=question):
                self.assertIsNone(DocxFields.parse(question))

    def test_word_coverage_withheld_values_and_unassessable_originals(self):
        cases = (
            (document(), "无法判定：未找到可核对的正文内容", ("0 份未找到", "1 份无法判定")),
            (document("", "\u3000", " "), "无法判定：未找到可核对的正文内容", ("0 份未找到", "1 份无法判定")),
            (document("负责人", "私有值"), "正文提及字段名或相似写法", ("0 份未找到", "1 份无法判定")),
            (document("备注：项目负责人为私有值"), "正文提及字段名或相似写法", ("0 份未找到", "1 份无法判定")),
            (document("Owner = private"), "正文提及字段名或相似写法", ("0 份未找到", "1 份无法判定")),
            (document("OWNER: private"), "正文提及字段名或相似写法", ("0 份未找到", "1 份无法判定")),
            (document("有关项目", ""), "已扫描正文第 1–2 段", ("1 份未找到", "0 份无法判定")),
            (document("负责人：私有值"), "字段存在 · word/document.xml · 正文第 1 段", ("0 份未找到", "1 份字段存在，")),
            (document("负责人："), "字段存在，值需核对（有空值或占位）", ("0 份未找到", "1 份字段存在但值需核对")),
            (document("负责人：待核实"), "字段存在，值需核对（有空值或占位）", ("0 份未找到", "1 份字段存在但值需核对")),
            (document("负责人：私有甲", "负责人　：私有乙"), "字段存在，值需核对（值有冲突）", ("0 份未找到", "1 份字段存在但值需核对")),
        )
        for i, (source, result, counts) in enumerate(cases):
            with self.subTest(i=i):
                question = ("Which Word files lack the Owner field in the body?" if i in (4, 5)
                            else "哪些 Word 文档的正文没有负责人字段？")
                q = DocxFields.parse(question)
                digest = sha256(source).hexdigest()
                q.admit("原始.docx", source, digest, 1)
                text, citations = q.output(expected=1)
                self.assertIn(result, text)
                for count in counts:
                    self.assertIn(count, text)
                self.assertIn(digest, text)
                self.assertEqual(citations, [])
                for value in ("私有值", "私有甲", "私有乙", "private", "待核实"):
                    self.assertNotIn(value, text)

        good = document("无指定字段")
        bad = document(body="<w:tbl><w:tr><w:tc>" + para("负责人：私有值") + "</w:tc></w:tr></w:tbl>")
        for name, raw, digest in (("其他.txt", b"a", sha256(b"a").hexdigest()),
                                  ("不支持.docx", bad, sha256(bad).hexdigest()),
                                  ("校验失败.docx", good, "0" * 64)):
            q = DocxFields.parse("哪些 Word 文档的正文没有负责人字段？")
            q.admit("可核对.docx", good, sha256(good).hexdigest(), 1)
            q.admit(name, raw, digest, 2)
            text, citations = q.output(expected=2)
            self.assertTrue(text.startswith("未给出 Word 字段结果："))
            self.assertNotIn("已扫描", text)
            self.assertNotIn(sha256(good).hexdigest(), text)
            self.assertEqual(citations, [])

    def test_word_coverage_over_http_reopen_preserves_originals_no_value_export(self):
        docs = (document("采购编号：合成记录", ""),
                document("说明", "负责人：仅允许显式打开原文"),
                document("负责人", "注：私有解释"))
        with TemporaryDirectory() as folder, patch("server.ask_model", side_effect=AssertionError) as ask:
            db = Path(folder) / "coverage.sqlite"
            with running_service(db, model="unused") as port:
                api = LocalAPI(port)
                with self.assertRaisesRegex(ClientError, "指定 3 份"):
                    api.create(COVERAGE, 2)
                key = api.create(COVERAGE, 3)["batch_id"]
                for i, doc in enumerate(docs, 1):
                    api.request(api.path(key) + "/files", item("同名.docx", doc, i))
                deadline = monotonic() + 6
                while (row := api.task(key))["state"] not in {"complete", "failed"} and monotonic() < deadline:
                    sleep(0.01)
                self.assertEqual(row["state"], "complete", row["error"])
                saved = row["result"]
                self.assertEqual(saved["mode"], "literal-fields")
                self.assertNotIn("word_citations", saved)
                self.assertIn("在可核对的 Word 正文中未找到明确字段：附件 1。", saved["text"])
                self.assertIn("1 份未找到，1 份字段存在，0 份字段存在但值需核对，1 份无法判定", saved["text"])
                self.assertNotIn("显式打开原文", saved["text"])
                self.assertNotIn("私有解释", saved["text"])
                self.assertEqual(saved["files"], [{"filename": "同名.docx", "sha256": sha256(doc).hexdigest()}
                                                for doc in docs])
            with running_service(db) as port:
                api = LocalAPI(port)
                self.assertEqual(api.task(key)["result"], saved)
                self.assertIn("正文第 2 段：负责人：仅允许显式打开原文", api.preview_source(key, 1))
                self.assertIn("正文第 2 段：注：私有解释", api.preview_source(key, 2))
            with closing(Workbench(db)) as wb:
                exported = wb.export_result(key)
                self.assertIn(saved["text"].encode(), exported)
                self.assertNotIn("显式打开原文".encode(), exported)
                self.assertNotIn("私有解释".encode(), exported)
            ask.assert_not_called()

    def test_word_label_padding_cannot_mask_conflicts_or_rewrite_originals(self):
        for spacer in ("\u3000", "\u00a0", "\u202f"):
            padded = f"{spacer}负责人{spacer}：乙"
            for paragraphs in ((padded,), ("负责人：甲", padded), (padded, "负责人：甲")):
                with self.subTest(spacer=ord(spacer), paragraphs=paragraphs):
                    query = desktop_lookup(QUERY)
                    raw = document("负责 人：不属于该字段", *paragraphs)
                    query.admit("合成.docx", raw, sha256(raw).hexdigest(), 1)
                    text, references = query.output(expected=1)
                    if len(paragraphs) == 1:
                        self.assertEqual(references, [{"attachment": 1, "paragraph": 2, "quote": padded,
                                                      "sha256": sha256(raw).hexdigest()}])
                        self.assertTrue(query.matches_quote(padded))
                        self.assertIn("原文段落：" + padded, text)
                    else:
                        self.assertEqual(references, [])
                        self.assertNotIn("原文段落：", text)
                        self.assertIn("核对正文第 2、3 段", text)

    def test_natural_word_count_manual_seal_restart_and_citations(self):
        question = "这三份 Word 文档的负责人分别是谁？"
        docs = (document("说明", "负责人：青松"), document("负责人：松原", "负责人\u3000：晴川"),
                document("备注：负责人：不作答"))
        with TemporaryDirectory() as folder, patch("server.ask_model", side_effect=AssertionError) as ask:
            db = Path(folder) / "word.sqlite"
            with closing(Workbench(db, model="unused")) as wb:
                with self.assertRaises(Problem):
                    wb.new({"instruction": question, "expected": 2})
                key = wb.new({"instruction": question, "expected": None})["batch_id"]
                for n, doc in enumerate(docs[:2], 1):
                    wb.upload(key, item("同名.docx", doc, n))
                with self.assertRaises(Problem):
                    wb.start(key)
                self.assertEqual(wb.status(key)["state"], "collecting")
            with closing(Workbench(db, model="unused")) as wb:
                wb.upload(key, item("同名.docx", docs[2], 3))
                wb.start(key)
                result = finish(wb, key)["result"]
                self.assertEqual(result["mode"], "literal-fields")
                self.assertEqual(result["word_citations"], {"task_id": key, "sources": [{
                    "attachment": 1, "paragraph": 2, "quote": "负责人：青松", "sha256": sha256(docs[0]).hexdigest()}]})
                self.assertIn("核对正文第 1、2 段", result["text"])
                self.assertIn("未找到该精确字段", result["text"])
                for withheld in ("松原", "晴川", "不作答"):
                    self.assertNotIn(withheld, result["text"])
                exported = wb.export_result(key)
                self.assertIn(result["text"].encode(), exported)
            with closing(Workbench(db, model="unused")) as wb:
                self.assertEqual(wb.status(key)["result"], result)
                self.assertEqual(wb.export_result(key), exported)
                self.assertIn("正文第 2 段：负责人：青松", wb.preview_desktop_source(key, 0)["text"])
                self.assertEqual(wb.db.execute("SELECT count(*) FROM assistant_task_alerts").fetchone()[0], 1)
            ask.assert_not_called()

    def test_existing_body_budget_and_precise_upload_error(self):
        at_limit = "字" * 5461 + "a"
        self.assertEqual(len(at_limit.encode()), 16 * 1024)
        self.assertEqual(read_docx(document(*(at_limit,) * 4)), (at_limit,) * 4)
        excessive = document(*(at_limit,) * 4, "a")
        with self.assertRaisesRegex(DocxLimitError, "正文合计超过 64 KiB"):
            read_docx(excessive)
        with self.assertRaisesRegex(DocxLimitError, "正文超过 512 段"):
            read_docx(document(*("a",) * 513))
        with TemporaryDirectory() as folder, closing(Workbench(Path(folder) / "bench.db")) as wb:
            key = wb.new({"instruction": QUERY, "expected": 1})["batch_id"]
            with self.assertRaises(Problem) as rejected:
                wb.upload(key, item("条目.docx", document("前段", at_limit + "a"), 1))
            self.assertEqual(rejected.exception.status, 413)
            self.assertIn("正文第 2 段超过 16 KiB", rejected.exception.text)
            self.assertEqual(wb.status(key)["ready"], 0)

    def test_mixed_and_unclear_prompt_do_not_expose_partial_paragraphs(self):
        with TemporaryDirectory() as folder, patch("server.ask_model", side_effect=AssertionError) as provider:
            db = Path(folder) / "bench.db"
            doc = item("a.docx", document("负责人：需保护"), 1)
            txt = item("b.txt", "负责人：不可部分发布".encode(), 2)
            with closing(Workbench(db, model="unused")) as wb:
                for question, expected, warning, mode in (
                        (QUERY, 2, "混合格式", "literal-fields"),
                        ("请总结这几份文件", 1, ATTACHMENT_WITHHELD_TEXT, ATTACHMENT_WITHHELD_MODE)):
                    key = wb.new({"instruction": question, "expected": expected})["batch_id"]
                    wb.upload(key, doc)
                    if expected == 2:
                        wb.upload(key, txt)
                    row = finish(wb, key)
                    self.assertEqual(row["state"], "complete")
                    self.assertEqual(row["result"]["mode"], mode)
                    text = row["result"]["text"]
                    self.assertIn(warning, text)
                    self.assertNotIn("需保护", text)
                    self.assertNotIn("不可部分发布", text)
                key = wb.new({"instruction": QUERY, "expected": 1})["batch_id"]
                with self.assertRaises(Problem):
                    wb.upload(key, item("伪装.docx", b"plain text", 1))
                self.assertEqual(wb.status(key)["ready"], 0)
            provider.assert_not_called()
