"""A genuine saved inline result must remain readable while another batch updates.

Real WebKit/HTTP/SQLite, isolated display and loopback. The second local client
uses the ordinary attachment receipt API; only synthetic documents and no model.
"""
from base64 import b64encode
from contextlib import ExitStack, closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase, main
from unittest.mock import patch
from uuid import uuid4

from assistant_desktop import AssistantAPI, BASE
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import Browser
from server import Handler
from test_task_alerts import running_httpd


TASKS="/api/tasks"
TITLE="合成同名会话"
QUERY="每份附件的「项目名称」是什么？"
DRAFT="还没有发送的本会话内容"


class InlineResultSibling(TestCase):
    def setUp(self):
        self.stack=self.enterContext(ExitStack())
        folder=Path(self.stack.enter_context(TemporaryDirectory()))
        self.db=folder/"fixture.sqlite"
        self.cert=folder/"leaf.pem"
        subprocess.run(["openssl","req","-new","-x509","-newkey","rsa:2048","-nodes","-days","1",
                        "-subj","/CN=Disposable WebKit","-keyout",str(folder/"key"),"-out",str(self.cert)],
                       stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True,timeout=15)
        self.workbench_model=self.stack.enter_context(patch("server.ask_model",side_effect=AssertionError("no model")))
        self.chat_model=self.stack.enter_context(patch("assistant_api.AssistantAPI._model_response",
                                                      side_effect=AssertionError("no chat model")))
        self.traffic=[]
        self.unavailable=None
        original=Handler.reply

        def observe(handler,status,body,html=False):
            if "WebKit" in handler.headers.get("User-Agent",""):
                self.traffic.append((handler.command,handler.path,status))
                if handler.command=="GET" and handler.path=="/assistant" and html:
                    body=body.replace(b"'use strict';",
                        b"'use strict';const nativeInterval=window.setInterval;window.setInterval=(fn,ms,...args)=>"
                        b"ms===10000?(window.testPoll=()=>fn(...args),0):nativeInterval(fn,ms,...args);",1)
                if handler.command=="GET" and self.unavailable and handler.path==TASKS+"/"+self.unavailable:
                    status,body=503,{"error":"synthetic exact result read unavailable"}
            return original(handler,status,body,html)

        self.stack.enter_context(patch.object(Handler,"reply",observe))

    def register(self,api,thread,label,*,long=False):
        files=[]
        for index in range(3):
            name="同名.txt"
            value=f"{label}{index+1} "+(f"备注{index+1} "*100 if long else "")
            raw=("项目名称："+value+"\n").encode()
            files.append((name,raw,sha256(raw).hexdigest()))
        manifest=[{"filename":name,"sha256":digest} for name,_,digest in files]
        request=uuid4().hex
        task=api.request(BASE+"/threads/"+thread+"/attachment-batches",
                         {"request_id":request,"instruction":QUERY,
                          "files":manifest,"expected":3},source_preview=True)["batch_id"]
        return task,request,files

    def complete(self,api,entry):
        task,rid,files=entry
        for i,(name,raw,_) in enumerate(files):
            api.request(TASKS+"/"+task+"/files",
                         {"event_id":rid+":"+str(i),"filename":name,"data":b64encode(raw).decode()},
                         source_preview=True)
        deadline=monotonic()+8
        while monotonic()<deadline:
            detail=api.request(TASKS+"/"+task)
            if detail["state"] in ("complete","failed"):
                break
            sleep(.025)
        self.assertEqual((detail["state"],detail["result"]["mode"]),("complete","literal-fields"))
        self.assertEqual(detail["result"]["files"],[{"filename":n,"sha256":d} for n,_,d in files])
        return detail["result"]["text"]

    def seed(self,api):
        a,other=[api.request(BASE+"/threads",{"title":TITLE})["id"] for _ in range(2)]
        first=self.register(api,a,"主报告",long=True)
        original=self.complete(api,first)
        decoy=self.register(api,other,"其他会话，不能显示")
        unrelated=self.complete(api,decoy)
        return a,other,first,original,decoy,unrelated

    def open(self,owner,thread):
        b=Browser(owner,self.cert)
        b.navigate(f"http://127.0.0.1:{self.server.server_port}/assistant")
        b.expect("state.ready&&!sending&&!!window.testPoll","real chat document not ready")
        self.choose(b,thread)
        return b

    def choose(self,b,thread):
        b.act(f"document.querySelector('#threads [data-thread-id=\"{thread}\"]').click()")
        b.expect(f"active==='{thread}'&&!sending","exact same-named conversation not selected")

    def result(self,b,task,text):
        selector=f'[data-inline-batch="{task}"] .inline-task-result'
        expr="document.querySelector("+json.dumps(selector)+")"
        b.expect(f"{expr}?.textContent==="+json.dumps(text),"saved exact result not rendered")
        return expr

    def poll(self,b):
        b.act("window.pollSettled=false;window.testPoll().then(()=>window.pollSettled=true)")
        b.expect("window.pollSettled","actual ordinary overview not settled")

    def assert_pristine(self,api,threads,entries):
        for owner in threads:
            self.assertEqual(api.request(BASE+"/threads/"+owner)["messages"],[])
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(set(db.execute("SELECT id FROM workbench_tasks").fetchall()),
                             {(task,) for task,_,_ in entries})
            for task,_,files in entries:
                self.assertEqual(db.execute("SELECT filename,content,digest FROM files WHERE batch_id=? ORDER BY seq",
                                            (task,)).fetchall(),files)
        self.assertEqual([row for row in self.traffic if row[0]=="POST"],[])
        self.workbench_model.assert_not_called();self.chat_model.assert_not_called()

    def test_other_batch_changes_do_not_interrupt_existing_long_result(self):
        self.server=self.stack.enter_context(running_httpd(self.db))
        api=AssistantAPI(self.server.server_port)
        a,other,first,original,decoy,unrelated=self.seed(api)
        b=self.open(self.stack,a)
        selector=self.result(b,first[0],original)
        b.act("$('prompt').value="+json.dumps(DRAFT)+";$('prompt').dispatchEvent(new Event('input'));"
              "window.reading="+selector+";reading.focus();reading.scrollTop=0")
        b.expect("document.activeElement===reading&&reading.scrollHeight>reading.clientHeight",
                 "actual long inline result does not overflow")
        # Exercise the real overflow container's ordinary scroll/selection
        # state (no simulated network result or invented DOM node).
        b.act("reading.scrollTop=reading.scrollHeight-reading.clientHeight")
        b.expect("reading.scrollTop>0","actual inline result has no later scroll position")
        b.act("const selection=window.getSelection(),range=document.createRange(),node=reading.firstChild;"
              "const index=node.data.indexOf('备注3');range.setStart(node,index);range.setEnd(node,index+3);"
              "selection.removeAllRanges();selection.addRange(range);"
              "window.chosen=selection.toString();window.scrollAt=reading.scrollTop;"
              "window.listAt=reading.getBoundingClientRect().top-$('linkedTaskList').getBoundingClientRect().top")
        b.expect("chosen==='备注3'&&scrollAt>0&&document.activeElement===reading",
                 "actual inline reading selection not available")
        # A genuinely new independent batch appears in the same conversation.
        sibling=self.register(api,a,"后续报告")
        sibling_selector=f"document.querySelector('[data-inline-batch=\"{sibling[0]}\"]')"
        self.poll(b)
        b.expect(sibling_selector+"?.textContent.includes('收集中')","new genuine collecting batch not rendered")
        self.assertEqual([row for row in self.traffic if row[0]=="POST"],[])
        b.expect(f"reading==={selector}&&reading.isConnected&&document.activeElement===reading&&"
                 "reading.scrollTop===scrollAt&&getSelection().toString()===chosen&&"
                 "Math.abs(reading.getBoundingClientRect().top-$('linkedTaskList').getBoundingClientRect().top-listAt)<=1&&"
                 "$('prompt').value==="+json.dumps(DRAFT),
                 "another batch appearing destroyed the previously verified long result reading position/selection")
        sibling_text=self.complete(api,sibling);self.poll(b)
        sibling_result=self.result(b,sibling[0],sibling_text)
        b.expect(f"reading==={selector}&&reading.scrollTop===scrollAt&&document.activeElement===reading&&"
                 "getSelection().toString()===chosen&&"
                 "Math.abs(reading.getBoundingClientRect().top-$('linkedTaskList').getBoundingClientRect().top-listAt)<=1",
                 "another batch completion interrupted original result reading")
        # A failed exact revalidation must REMOVE, not retain, the old preview.
        self.unavailable=first[0]
        b.act("window.siblingNode="+sibling_result)
        self.poll(b)
        b.expect(f"!{selector}&&!document.querySelector('#linkedTaskList').textContent.includes('主报告')&&"
                 f"!reading.isConnected&&{sibling_result}===siblingNode&&"
                 "!getSelection().toString().includes('备注3')&&$('prompt').value==="+json.dumps(DRAFT),
                 "failed exact read retained stale proof or interrupted unaffected sibling")
        self.unavailable=None
        self.poll(b);self.result(b,first[0],original)
        b.expect(f"{selector}!==reading","previous revoked DOM proof was revived")
        self.choose(b,other);self.result(b,decoy[0],unrelated)
        b.expect("!"+selector+"&&!$('prompt').value",
                 "same-title other conversation inherited original result or draft")
        b.act("$('prompt').value='其他会话的未发送草稿'")
        self.choose(b,a);self.result(b,first[0],original)
        b.expect("$('prompt').value==="+json.dumps(DRAFT)+"&&!document.querySelector('#linkedTaskList').textContent.includes('其他会话，不能显示')",
                 "return to original conversation lost its draft or leaked other result")
        self.assert_pristine(api,(a,other),(first,sibling,decoy))

    def test_cold_service_reopen_preserves_exact_results_without_replay(self):
        with ExitStack() as owner:
            self.server=owner.enter_context(running_httpd(self.db))
            api=AssistantAPI(self.server.server_port)
            a,other,first,original,decoy,unrelated=self.seed(api)
            b=self.open(owner,a);self.result(b,first[0],original)
            sibling=self.register(api,a,"后续报告")
            sibling_text=self.complete(api,sibling);self.poll(b);self.result(b,sibling[0],sibling_text)
            self.assert_pristine(api,(a,other),(first,sibling,decoy))
        with ExitStack() as owner:
            self.server=owner.enter_context(running_httpd(self.db))
            api=AssistantAPI(self.server.server_port)
            b=self.open(owner,a);self.result(b,first[0],original);self.result(b,sibling[0],sibling_text)
            b.expect("!document.querySelector('#linkedTaskList').textContent.includes('其他会话，不能显示')",
                     "cold reopened original exposed other conversation")
            self.choose(b,other);self.result(b,decoy[0],unrelated)
            b.expect("!document.querySelector('#linkedTaskList').textContent.includes('主报告')",
                     "cold reopened same-title conversation exposed first")
            self.assert_pristine(api,(a,other),(first,sibling,decoy))


if __name__=="__main__":
    private_display()
    main(verbosity=2)
