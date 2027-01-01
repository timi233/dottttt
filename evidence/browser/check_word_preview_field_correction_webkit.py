"""Correct a whole paragraph copied from the ordinary verified Word preview."""
import json
from ctypes import CDLL, c_char_p, c_void_p
from unittest import TestCase, main
from unittest.mock import patch

from desktop import LocalAPI
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind
from test_docx_evidence import document, item
from test_word_check_reuse import wait_complete


class PreviewFieldCorrection(TestCase):
    setUp = InlineEvidenceRefresh.setUp
    observe = InlineEvidenceRefresh.observe

    def test_copy_preview_paragraph_then_refine_without_querying_the_generated_number(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        api = LocalAPI(self.srv.server_port)
        batch = api.create("两个库区的布局要怎么设计？", 2)["batch_id"]
        field = "展架 𠮷-7"
        paragraphs = [field+"　：东厅：一层", field+": 西厅：二层"]
        for i, paragraph in enumerate(paragraphs, 1):
            api.request(api.path(batch)+"/files", item("库区.docx", document("说明",paragraph), i))
        source = wait_complete(api, batch)
        self.assertEqual(source["result"]["mode"], "attachment-withheld")
        b = self.b
        edit = bind(CDLL("libwebkit2gtk-4.1.so.0"), "webkit_web_view_execute_editing_command",
                    None, c_void_p, c_char_p)
        b.navigate(f"http://127.0.0.1:{self.srv.server_port}/#task={batch}")
        b.expect("!el('wordCheck').hidden&&!busy&&el('sources').children.length===2","Word retry unavailable")
        with self.observe() as traffic:
            # A number followed by prose isn't itself a suggested key. Nor
            # may two copied paragraphs or an unsupported field be flattened.
            for text in ("正文第 2 段：只有备注", "正文第 2 段：键!：值",
                         "正文第 2 段：地点：东厅\n正文第 3 段：地点：西厅"):
                b.act("el('wordCheckField').value="+json.dumps(text)+";"
                      "el('wordCheckField').dispatchEvent(new Event('input'))")
                b.expect("el('wordCheckSubmit').disabled&&el('wordCheckUseLabel').hidden&&"
                         "el('wordCheckField').value==="+json.dumps(text),"unsafe partial key offered")
            # A real source may literally use the number-like label. Typing
            # that full name (no pasted separator) must remain possible.
            b.act("el('wordCheckField').value='正文第 2 段';el('wordCheckField').dispatchEvent(new Event('input'))")
            b.expect("!el('wordCheckSubmit').disabled&&el('wordCheckUseLabel').hidden","literal label blocked")
            b.act("el('wordCheckField').value='';el('wordCheckField').dispatchEvent(new Event('input'))")
            b.act("el('sources').children[0].querySelector('button').click()")
            shown = "正文第 2 段："+paragraphs[0]
            b.expect("!el('sourceBody').hidden&&el('sourceBody').textContent.endsWith("+json.dumps(shown)+")",
                     "real original paragraph projection unavailable")
            b.act("const body=el('sourceBody'),node=body.firstChild,range=document.createRange();body.focus();"
                  "range.setStart(node,node.textContent.indexOf('正文第 2 段：'));range.setEnd(node,node.length);"
                  "getSelection().removeAllRanges();getSelection().addRange(range)")
            b.expect("getSelection().toString()==="+json.dumps(shown),"selection doesn't include its shown label")
            edit(b.view, b"Copy")
            b.spin(.05)
            b.act("el('sourceClose').click();el('wordCheckField').focus()")
            b.expect("document.activeElement===el('wordCheckField')","field did not take focus")
            edit(b.view, b"Paste")
            b.expect("el('wordCheckField').value==="+json.dumps(shown), "real WebKit paste changed original")
            b.expect("el('wordCheckSubmit').disabled&&!el('wordCheckUseLabel').hidden&&"
                     "el('wordCheckUseLabel').textContent.includes("+json.dumps("「"+field+"」")+")",
                     "suggested the display paragraph number as a field instead of the literal field")
            b.act("el('wordCheckUseLabel').click()")
            b.expect("el('wordCheckField').value==="+json.dumps(field)+
                     "&&!el('wordCheckSubmit').disabled&&document.activeElement===el('wordCheckField')",
                     "local edit changed field spelling or submitted")
            posts = lambda: [(p,s) for m,p,s in traffic if m=="POST"]
            self.assertEqual(posts(), [(api.path(batch)+"/sources/0", 200)])
            self.assertEqual(len(api.tasks()),1)
            b.act("el('wordCheckSubmit').click()")
            b.expect("!busy&&!el('result').hidden&&el('result').textContent.includes('东厅：一层')&&"
                     "el('result').textContent.includes('西厅：二层')","explicit retry did not return both values")
            self.assertEqual(posts(), [(api.path(batch)+"/sources/0",200),(api.path(batch)+"/word-check",200)])
        child, = [task for task in api.tasks() if task["batch_id"]!=batch]
        self.assertEqual(child["instruction"], "逐份查 Word 原文字段：「"+field+"」")
        self.assertEqual([entry["quote"] for entry in child["result"]["word_citations"]["sources"]], paragraphs)
        self.assertEqual(api.task(batch),source)
        model.assert_not_called()


if __name__=="__main__":
    private_display()
    main(verbosity=2,defaultTest="PreviewFieldCorrection")
