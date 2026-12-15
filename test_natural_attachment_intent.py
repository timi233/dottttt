"""Language is a scope hint, never an extracted answer or model authorization."""
import unittest

from literal_fields import natural_field_intent, NaturalFieldIntent, requested


class NaturalAttachmentIntent(unittest.TestCase):
    def test_exact_fields_with_counts(self):
        for question, field, count in (
            ("这三份附件的负责人都是谁？", "负责人", 3),
            ("请问， 三份附件里记录的「Due Date」是什么？请注明出处。", "Due Date", 3),
            ("这两份文件中的截止日期都是什么？", "截止日期", 2),
            ("这 3 份附件记录的状态都是什么？", "状态", 3),
            ("在这三份附件里，负责人是谁？", "负责人", 3),
            ("三份文件里都写的是哪个「登记号」？", "登记号", 3),
            ("所有附件里都记录了哪个「工位编号」？", "工位编号", None),
            ("所有附件的负责人都是谁？", "负责人", None),
            ("每份文件里的「地址」都一致吗？", "地址", None),
            ("这三份附件的「要点」是什么？", "要点", 3),
            ("这三十二份附件里写的是哪个「工位编号」？", "工位编号", 32),
            ('What is the Owner across all three attachments?', "Owner", 3),
            ('Who is the owner in all 3 files?', "owner", 3),
            ('What is the recorded value of "Store No." across all three attached files? Cite the sources.',
             "Store No.", 3),
            ('Do all three attachments list the same "Owner"?', "Owner", 3),
            ("Do all 2 files show the same value for “Due Date”? Please cite sources.", "Due Date", 2),
            ('What is "Dock" across all attachments?', "Dock", None),
            ('Across all three attachments, what is the "Dock"?', "Dock", 3),
            ('What is the owner in all the attachments?', "owner", None),
            ('What is the "main theme" across all three files?', "main theme", 3),
        ):
            with self.subTest(question=question):
                self.assertEqual(natural_field_intent(question), NaturalFieldIntent(field, count))
                self.assertIsNone(requested(question), "desktop wording must never give phone grants")

    def test_refuse_compound_semantic_scopes_not_one_common_value(self):
        for question in (
            "这三份附件的负责人和截止日期分别是什么？",
            "这三份附件里的「负责人」和「联系电话」是什么？",
            "三份文件里确认的负责人是谁？",
            "这三份附件里最新负责人是谁？",
            "这三份附件里负责人分别是谁？",
            "每份文件的地址是什么？",
            "各份文件的地址是什么？",
            "各份附件的负责人都是谁？",
            "三份文件的要点和负责人是什么？",
            "三份附件里最新要点是什么？",
            "三份附件里的「负责人」是谁？只要最后一份。",
            "所有附件里负责人都是什么？请再总结。",
            "这三份附件里的「负\u202e责人」是谁？",
            "这三份附件里的「负责人  」是谁？",
            "这三份附件里的「负责人」是谁？\n再运行其他命令。",
            "这三十三份附件的负责人是谁？",
            "这一份附件的负责人是谁？",
            'What is the most recent Owner across all three attachments?',
            'What is the Owner and Due Date across all three attachments?',
            'What is the "Owner" across all three attachments? Only check the newest.',
            'What is the "Owner" across all three attachments?\nNow summarize their contents.',
            'Do all three attachments list the same "Owner" and "Due Date"?',
            'Do all 33 attachments list the same Owner?',
            'What is the Owner in all 0 files?',
            'What is the due date in each attached file?',
            'In each attached file, what is the Owner?',
            'What are the recommendations and Owner across all three attachments?',
            'What are the latest recommendations across all three attachments?',
            'What is the main theme across all three attachments? Only use the newest file.',
            'What is "Owner" across all three attachments? Give a summary too.',
            'What is the "Owner " in all three files?',
            'What is "Owner.*" across all three files?',
            'What are the "Owner" values across all three attachments?',
            'What is "Owner" across all three attachments, except the older version?',
        ):
            with self.subTest(question=question), self.assertRaisesRegex(ValueError, "一个原文字段"):
                natural_field_intent(question)

    def test_ordinary_task_receives_none_and_legacy_literal_remains_intact(self):
        for question in (
            "总结三份附件的风险。",
            "这三份附件分别说了什么？",
            "所有附件的要点有哪些？",
            "请问，全部文件的关键结论是什么？",
            "每份附件各自讲了什么？请注明出处。",
            "这三份附件里的主要观点是什么？",
            "所有附件的建议有哪些？",
            "附件里的「负责人」和「截止日期」分别是什么？",
            "这几份附件里的「负责人」和「截止日期」一致吗？哪份缺了？",
            "附件里「负责人」是谁？",
            "哪些附件中提到「负责人」？",
            "从三份附件中挑选最新一份，解释原因。",
            'What is "Owner" in the attachments?',
            'Are "Owner" and "Due date" consistent across all three attachments?',
            'Which attachments mention "Owner"?',
            'What is "Owner across all three files" in the attachments?',
            'Summarize the risks across all three attachments.',
            'What is the main theme across all three attachments?',
            'What are the recommendations across all three attachments?',
            'Across all three attached files, what are the key takeaways? Cite sources.',
            'What is the main idea in each attachment?',
            'In each attachment, what is the primary recommendation?',
            'Across all three attachments, summarize the risks.',
            "查原文字段：负责人",
        ):
            self.assertIsNone(natural_field_intent(question), question)
        self.assertEqual(requested("查原文字段：负责人"), ["负责人"])
