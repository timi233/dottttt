"""Same three synthetic Word originals via real private WebKit/HTTP/SQLite.

Normal gate and intentionally held second receipt; not installed Edge evidence.
No model, no download. Observe actual original five-second UI gate.
"""
from base64 import b64encode
import json
from hashlib import sha256
from threading import Event
from time import monotonic
from unittest import TestCase
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit as _Harness
from evidence.browser.word_upload_observation import DOM
from evidence.office.docx_fixture import QUERY, document
from server import Handler


class WordUploadGateWebKit(TestCase):
    setUp = _Harness.setUp
    held = _Harness.held

    def scenario(self, *, hold):
        origin = f"http://127.0.0.1:{self.srv.server_port}"
        self.b.navigate(origin + "/")
        self.b.expect("typeof el==='function'&&el('new')&&!el('new').disabled", "workbench page ready")
        self.b.act("el('new').click();el('prompt').value=" + json.dumps(QUERY) +
                   ";el('count').value='3';el('create').click()")
        self.b.expect("el('counts').textContent==='已就绪 0 / 3'&&!el('picker').disabled", "actual task creation")
        task, = self.api.request("/api/tasks")["tasks"]
        key = task["batch_id"]
        files = [document("编号：北", "负责人：北组"),
                 document("编号：南", "", "负责人：南组"),
                 document("编号：复核", "", "负责人：南组")]
        payloads = [b64encode(blob).decode() for blob in files]
        response, release = Event(), Event()
        previous = Handler.reply
        replies = []
        def reply(handler, status, body, html=False):
            if handler.server is self.srv and handler.command=="POST" and handler.path=="/api/tasks/"+key+"/files":
                replies.append((status,body["ready"],body["state"], [r["sha256"] for r in body["files"]]))
                if hold and len(replies)==2:
                    response.set()
                    if not release.wait(18):
                        raise AssertionError("controlled second receipt not released")
            return previous(handler,status,body,html)

        with patch.object(Handler, "reply", reply):
            try:
                self.b.act("""
                  const dt=new DataTransfer();
                  for(const encoded of """ + json.dumps(payloads) + """){
                    dt.items.add(new File([Uint8Array.from(atob(encoded),b=>b.charCodeAt(0))],
                     '交接.docx',{type:'application/vnd.openxmlformats-officedocument.wordprocessingml.document'}));
                  }
                  el('picker').files=dt.files;el('picker').dispatchEvent(new Event('change',{bubbles:true}));
                  window.gate={start:performance.now(), complete:null, sample:null};
                  const sample=()=>{if(el('state').textContent==='已完成'&&gate.complete===null)
                    gate.complete=performance.now()-gate.start};
                  new MutationObserver(sample).observe(el('state'),{characterData:true,childList:true,subtree:true});
                  setTimeout(()=>{gate.sample=(""" + DOM + """)(""" + json.dumps(key) + """)},5000);
                  el('upload').click();
                """)
                if hold:
                    self.held(response)
                    self.b.expect("gate.sample?.state==='collecting'&&gate.sample?.selected&&"
                                  "gate.sample?.ready===0&&gate.sample?.expected===3&&gate.sample?.picked===3&&"
                                  "gate.sample?.notice==='submitting'&&gate.sample?.position===2&&gate.sample?.total===3&&"
                                  "gate.sample?.upload_disabled&&gate.complete===null",
                                  "held genuine second receipt should yield collecting at five seconds")
                    self.assertEqual([r[:3] for r in replies],[(200,1,"collecting"),(200,2,"collecting")])
                    release.set()
                self.b.expect("gate.complete!==null&&el('hint').textContent==='原文字段核对 · 未调用模型'&&"
                              "el('counts').textContent==='已就绪 3 / 3'&&el('picker').files.length===0",
                              "three actual original receipts and completed offline result")
                if not hold:
                    self.b.expect("gate.complete<=5000", "original five-second deadline")
            finally:
                release.set()
        self.assertEqual([r[:2] for r in replies], [(200,1),(200,2),(200,3)])
        self.assertEqual(replies[-1][3], [sha256(blob).hexdigest() for blob in files])
        result=self.api.request("/api/tasks/"+key)
        self.assertEqual(result["state"],"complete")
        self.assertEqual(result["result"]["mode"],"literal-fields")
        self.assertEqual(len(result["result"]["files"]),3)
        self.assertEqual(len({r["event_id"] for r in result["files"]}),3)

    def test_ordinary_three_same_name_word_upload_five_second_gate(self):
        self.scenario(hold=False)

    def test_held_second_real_receipt_has_identical_collecting_symptom_at_gate(self):
        self.scenario(hold=True)
