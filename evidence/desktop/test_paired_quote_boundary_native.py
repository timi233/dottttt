"""Actual ordinary native owner review with a fixed HTTP candidate, no model."""
import json
import os
import sys
from unittest import TestCase,skipUnless

from evidence.desktop import test_product_attachment_mixed_ordinary_unix as harness
from test_quoted_label_boundary import material,VALUE,Q,REFS
from test_attachment_typed_projection import reply,claim


@skipUnless(sys.platform=="linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_REVIEW_PARENT_NETNS_FD"),
            "private native Linux fixture only")
class PairedQuoteBoundaryNative(TestCase):
    # Only the existing real picker/owner consent/HTTP harness, not the
    # unrelated inherited tests. This instance has new synthetic data.
    fixture_class=harness.ProductAttachmentMixedOrdinaryUnix
    setUp=fixture_class.setUp
    configure=fixture_class.configure
    posts=fixture_class.posts
    stage_files=fixture_class.stage_files
    drive=fixture_class.drive
    new=fixture_class.new
    attach=fixture_class.attach
    send_task=fixture_class.send_task
    history=fixture_class.history
    open_card=fixture_class.open_card
    preconsent=fixture_class.preconsent
    approve=fixture_class.approve
    attempts=fixture_class.attempts

    def test_actual_authorized_http_candidate_exact_standalone_labels_are_excerpts_only(self):
        self.stage_files(tuple((n,b,[]) for n,b,_ in material()))
        self.question=Q.decode()
        inner=reply(claim(VALUE,*REFS))
        self.response.write_text(json.dumps({"model":harness.MODEL,"choices":[{
            "finish_reason":"stop","message":{"role":"assistant","content":inner}}]}),encoding="utf-8")

        def visible(app):
            entry=app._product_attachment_entry
            if entry.reader is None:return False
            text=entry.reader.get("1.0","end-1c")
            if "正在本机" in text:return False
            self.assertEqual(len(self.posts()),1)
            self.assertIn("原文片段 · 未形成结论",text)
            self.assertIn(VALUE,text)
            for literal in ("«"+VALUE+"»","《"+VALUE+"》","‹"+VALUE+"›"):
                self.assertIn(literal,text)
            self.assertNotIn("逐份核对的原文字段",text)
            self.assertNotIn("原文记录的值为",text)
            self.assertEqual(app.api.task(self.task)["result"],self.ordinary_result)
            self.assertEqual(self.ordinary_result["mode"],"attachment-withheld")
            return True

        self.drive(self.new,self.attach,self.send_task,self.history,self.open_card,self.approve,visible)
        self.assertEqual(self.attempts(),[(self.task,"received")])
        self.assertEqual(len(self.posts()),1)
        reads=list(self.reads)
        self.assertTrue(reads and all(item==(True,self.task) for item in reads))
