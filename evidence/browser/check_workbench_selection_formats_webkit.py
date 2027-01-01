"""A bad suffix late in a multi-file pick must not leave a partial durable batch."""
from base64 import b64encode
from contextlib import closing
import json
from hashlib import sha256
import sqlite3
from unittest import TestCase, main
from unittest.mock import patch

from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.measure_offline_first_turn_webkit import private_display


class SelectionFormats(TestCase):
    setUp = Harness.setUp
    observe = Harness.observe

    def scenario(self, prior):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no inference")))
        key = self.api.request("/api/tasks", {"instruction": "查原文字段：标记", "expected": None if prior else 3})["batch_id"]
        path = "/api/tasks/" + key
        original = ("已收到.txt", "标记：已有")
        if prior:
            self.api.request(path+"/files", {"filename":original[0], "event_id":"existing",
                                             "data":b64encode(original[1].encode()).decode()})
        self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/#task={key}")
        self.b.expect("!el('add').hidden&&selected==="+json.dumps(key), "collecting record unavailable")
        self.b.act("""window.reads=0;const real=File.prototype.arrayBuffer;
            File.prototype.arrayBuffer=function(){++window.reads;return real.call(this)};
            window.pick=rows=>{const group=new DataTransfer();for(const [name,text] of rows){
                group.items.add(new File([text],name))}el('picker').files=group.files;
                el('picker').dispatchEvent(new Event('change'));el('upload').click()}""")
        good=[("同名.TXT","标记：第一"),("同名.TXT","标记：第二"),("更正.md","标记：第三")]
        with self.observe() as traffic:
            bad=".txt" if prior else "错选.pdf"
            self.b.act("pick("+json.dumps([*good[:2],(bad,"标记：不应上传")])+")")
            self.b.expect("!busy&&!!el('notice').textContent", "bad choice did not settle")
            # Read SQLite independently from the service, not merely the displayed counter.
            def saved():
                with closing(sqlite3.connect(self.srv.workbench.db_path)) as db:
                    return db.execute("SELECT filename,content FROM files WHERE batch_id=? ORDER BY seq",(key,)).fetchall()
            previous=[(original[0],original[1].encode())] if prior else []
            self.assertEqual(saved(),previous,"bad third filename must not commit a prefix")
            self.assertEqual([p for m,p,_ in traffic if m=="POST"], [])
            self.b.expect("reads===0&&el('picker').files.length===3&&el('notice').textContent.includes('第 3')&&"
                          "el('notice').textContent.includes("+json.dumps(bad)+")", "no actionable slot/name before reads")
            self.b.act("pick("+json.dumps(good)+")")
            self.b.expect("!busy&&reads===3&&!el('picker').files.length","corrected full selection not accepted")
            if prior:
                self.b.act("el('start').click()")
            self.b.expect("!busy&&el('state').textContent==='已完成'","all accepted originals did not complete")
            result=self.api.request(path)['result']
            self.assertEqual(result['mode'],'literal-fields')
            expected = previous + [(n,t.encode()) for n,t in good]
            self.assertEqual(saved(), expected)
            self.assertEqual(result['files'], [dict(filename=n, sha256=sha256(b).hexdigest()) for n,b in expected])
            self.assertIn(f'共 {len(expected)} 处',result['text'])
            self.assertIn('无法唯一确定',result['text'])
            self.assertEqual([p for m,p,_ in traffic if m=="POST"],
                             [path+"/files"]*3+([path+"/start"] if prior else []))
        model.assert_not_called()

    def test_fix_whole_pick_after_unsupported_pdf_without_duplicate_or_partial_upload(self):
        self.scenario(False)

    def test_correct_extension_only_name_without_changing_preexisting_manual_batch(self):
        self.scenario(True)


if __name__ == "__main__":
    private_display()
    main(defaultTest="SelectionFormats", verbosity=2)
