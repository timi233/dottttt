"""Unsent Word field refinements belong to the exact source task, in this tab only."""
from unittest import TestCase, main
from unittest.mock import patch

from desktop import LocalAPI
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.measure_offline_first_turn_webkit import private_display
from test_docx_evidence import document, item
from test_word_check_reuse import wait_complete



class WordDraftReturn(TestCase):
    setUp = Harness.setUp
    observe = Harness.observe

    def test_same_title_sources_do_not_lose_or_exchange_unsubmitted_field_names(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline")))
        api = LocalAPI(self.srv.server_port)
        base = f"http://127.0.0.1:{self.srv.server_port}/"
        def seed(values):
            tid = api.create("哪一种装裱方式最合适？", 2)["batch_id"]
            for i, value in enumerate(values, 1):
                api.request(api.path(tid) + "/files", item(f"样本-{i}.docx",
                            document("画框备选", "框材：" + value, "衬布：麻布"), i))
            result = wait_complete(api, tid)
            self.assertEqual(result["result"]["mode"], "attachment-withheld")
            self.assertTrue(result["word_check_available"])
            return tid, result
        a, original_a = seed(("松框", "椴框"))
        b, original_b = seed(("竹框", "白木框"))
        def choose(tid):
            self.b.act(f"""document.querySelector('[data-task-id="{tid}"] button').click()""")
            self.b.expect(f"location.hash==='#task={tid}'&&!el('wordCheck').hidden&&!busy",
                          "wrong refinement task selected")
        def type_field(word):
            self.b.act(f"el('wordCheckField').focus();document.execCommand('insertText',false,'{word}')")
            self.b.expect(f"el('wordCheckField').value==='{word}'&&!el('wordCheckSubmit').disabled",
                          "real editable field did not receive draft")
        with self.observe() as navigation:
            self.b.navigate(base + "#task=" + a)
            self.b.expect("!el('wordCheck').hidden", "original field check did not appear")
            type_field("框材")
            choose(b)
            self.b.expect("el('wordCheckField').value===''", "field should be empty")
            type_field("衬布")
            choose(a)
            self.b.expect("el('wordCheckField').value==='框材'",
                             "returning to the first attachment task lost its unsent field")
            self.b.expect("el('wordCheckPreview').innerText.includes('框材')&&!el('wordCheckSubmit').disabled",
                          "restored field is not the live preview")
        self.assertFalse([p for m,p,_ in navigation if m == "POST" or "/sources/" in p])
        self.assertEqual(len(api.tasks()), 2)
        with self.observe() as confirmed:
            self.b.act("el('wordCheckSubmit').click()")
            self.b.expect(f"!el('wordCheckOrigin').hidden&&el('wordCheckOrigin').getAttribute('href')==='#task={a}'"
                          "&&!el('result').hidden&&['松框','椴框'].every(x=>el('result').innerText.includes(x))",
                          "field check did not use exactly A's two originals")
        self.assertEqual([(p,s) for m,p,s in confirmed if m == 'POST'], [(api.path(a) + '/word-check', 200)])
        self.assertEqual(api.task(a),original_a)
        self.assertEqual(api.task(b),original_b)
        children = [t for t in api.tasks() if t['batch_id'] not in {a,b}]
        self.assertEqual([(t['word_check_source'],t['instruction']) for t in children],
                         [(a,'逐份查 Word 原文字段：「框材」')])
        with self.observe() as after:
            choose(a)
            self.b.expect("el('wordCheckField').value===''", "field should be empty")
            choose(b)
            self.b.expect("el('wordCheckField').value==='衬布'", "B lost its draft")
            self.b.navigate(base + "#task=" + b)
            self.b.expect("!el('wordCheck').hidden&&el('wordCheckField').value===''", "field draft survived page exit")
        self.assertFalse([p for m,p,_ in after if m == "POST" or "/sources/" in p])
        model.assert_not_called()

if __name__ == "__main__":
    private_display()
    main(defaultTest="WordDraftReturn",verbosity=2)
