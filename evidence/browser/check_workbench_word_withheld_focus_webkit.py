"""A withheld Word receipt leads to its own editable field check, without starting one."""
from unittest import TestCase, main
from unittest.mock import patch

from desktop import LocalAPI
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.measure_offline_first_turn_webkit import private_display
from test_docx_evidence import document, item
from test_word_check_reuse import wait_complete


class WordWithheldFocus(TestCase):
    setUp = Harness.setUp
    observe = Harness.observe

    def test_same_batch_guidance_preserves_draft_then_runs_only_the_requested_field(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline")))
        port = self.srv.server_port
        api = LocalAPI(port)
        tid = api.create("哪一种装裱方式最合适？", 2)["batch_id"]
        for idx, value in enumerate(("松框", "椴框"), 1):
            api.request(api.path(tid) + "/files", item(f"画框样本-{idx}.docx",
                        document("画框备选", "框材：" + value), idx))
        old = wait_complete(api, tid)
        self.assertEqual(old["result"]["mode"], "attachment-withheld")
        self.assertTrue(old["word_check_available"])
        with self.observe() as passive:
            self.b.navigate(f"http://127.0.0.1:{port}/#task={tid}")
            self.b.expect("!el('withheldNote').hidden&&!el('wordCheck').hidden&&el('result').hidden",
                          "real source Word task did not display its withheld result")
            self.b.expect("el('withheldNextStep').hidden&&el('wordWithheldNextStep')&&"
                          "!el('wordWithheldNextStep').hidden",
                          "the result still recommends a new TXT task instead of its own Word field check")
            self.b.act("el('wordCheckField').value='框材';el('wordCheckField').dispatchEvent(new Event('input'));"
                       "el('focusWordCheck').focus();el('focusWordCheck').click()")
            self.b.expect("document.activeElement===el('wordCheckField')&&el('wordCheckField').value==='框材'&&"
                          "el('wordCheckPreview').innerText.includes('框材')&&!el('wordCheckSubmit').disabled&&"
                          f"location.hash==='#task={tid}'&&"
                          "!['松框','椴框'].some(v=>document.body.innerText.includes(v))",
                          "navigating to the refinement changed the draft, current task, or disclosure")
        self.assertFalse([p for m,p,_ in passive if m=="POST" or "/sources/" in p])
        self.assertEqual(len(api.tasks()), 1)
        with self.observe() as confirmed:
            self.b.act("el('wordCheckSubmit').click()")
            self.b.expect("!el('result').hidden&&['松框','椴框'].every(v=>el('result').innerText.includes(v))&&"
                          "el('wordWithheldNextStep').hidden&&!el('wordCheckOrigin').hidden&&"
                          f"el('wordCheckOrigin').getAttribute('href')==='#task={tid}'",
                          "confirmed field check failed to return both original values with a route back")
        self.assertEqual([(p,s) for m,p,s in confirmed if m=="POST"],[(api.path(tid)+"/word-check",200)])
        self.assertEqual(api.task(tid),old)
        model.assert_not_called()


if __name__=="__main__":
    private_display()
    main(defaultTest="WordWithheldFocus",verbosity=2)
