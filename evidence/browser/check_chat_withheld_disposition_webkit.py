"""The first-party chat must distinguish a settled batch from an answered question."""
import json
from unittest import TestCase, main
from unittest.mock import patch

from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.measure_offline_first_turn_webkit import private_display
from test_attachment_typed_field import book, cols, txt, word
from test_word_table_source_preview import WordTableSourcePreview as Batch


class ChatDisposition(TestCase):
    setUp = Harness.setUp
    poll = Harness.poll
    choose = Harness.choose
    observe = Harness.observe
    start = Batch.start
    call = Batch.call

    def test_same_files_same_title_verified_answer_and_withheld_question(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        rows = (txt("负责人：雾杉"), word("负责人：雾杉"), book(cols(5, "负责人", "雾杉")))
        port = self.srv.server_port
        a_path, a, answered = self.start(port, rows, prompt="三份附件的「负责人」都是谁？")
        h_path, h, held = self.start(port, rows, prompt="请说明哪个展台最适合放在展厅入口")
        self.assertEqual([answered["mode"], held["mode"]], ["literal-fields", "attachment-withheld"])
        self.assertNotIn("雾杉", held["text"])
        self.poll()
        with self.observe() as traffic:
            for path, owner, report, label, aria in (
                (h_path, h, held, "未给出结论", "未给出附件结论的说明"),
                (a_path, a, answered, "已完成", "本会话的附件结果"),
                (h_path, h, held, "未给出结论", "未给出附件结论的说明"),
            ):
                self.choose(owner)
                batch = path.rsplit("/", 1)[1]
                card = "document.querySelector(" + json.dumps('[data-inline-batch="' + batch + '"]') + ")"
                out = card + ".querySelector('.inline-task-result')"
                self.b.expect(card + "&&" + out + "?.textContent===" + json.dumps(report["text"]), "exact task not loaded")
                self.b.expect(card + ".querySelector('small').textContent===" + json.dumps(label)
                              + "&&" + out + ".getAttribute('aria-label')===" + json.dumps(aria),
                              "chat marks an unanswered question as complete or names its explanation as the answer")
                if report is held:
                    self.b.expect("!" + card + ".querySelector('[data-inline-xlsx-open],[data-inline-word-open]')",
                                  "withheld task should not imply source proof")
            self.assertFalse(any(m == "POST" for m, _, _ in traffic), traffic)
        model.assert_not_called()


if __name__ == "__main__":
    private_display()
    main(defaultTest="ChatDisposition", verbosity=2)
