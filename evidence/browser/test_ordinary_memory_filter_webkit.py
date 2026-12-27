"""Actual offline WebKitGTK, ordinary HTTP service and disposable SQLite workspace."""
import json
import os
import sys
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from assistant_store import memory_match
from evidence.browser import test_dashboard_poll_receipt_webkit as web

ROUTE = BASE + "/memory"


@unittest.skipUnless(sys.platform == "linux" and os.environ.get("DISPLAY")
                     and os.environ.get("DOT_TEST_PARENT_NETNS"), "private WebKitGTK and loopback required")
class OrdinaryMemoryFilter(unittest.TestCase):
    setUp = web.DashboardPollWebKit.setUp

    def poll(self):
        self.b.act("window.filteredPoll=false;window.testPoll().then(()=>window.filteredPoll=true)")
        self.b.expect("window.filteredPoll===true", "ordinary poll did not settle")

    def open(self):
        self.b.act("document.getElementById('memPanel').open=true")
        self.b.expect("!!document.querySelector('label[for=memFilter]') && "
                      "!!document.getElementById('memFilter')", "untagged notes have no body filter")

    def find(self, text):
        self.b.act("{const input=document.getElementById('memFilter');input.focus();input.value="
                   +json.dumps(text)+";input.dispatchEvent(new Event('input',{bubbles:true}));}")
    def rows(self, ids):
        self.b.expect("JSON.stringify(Array.from(document.querySelectorAll('#memory [data-memory-id]'),"
                      "x=>x.dataset.memoryId))==="+json.dumps(json.dumps(ids,separators=(',',':'))),
                      "rendered memory IDs did not match the current query")

    def test_free_text_never_calls_server_uses_exact_filtered_target_and_is_tab_local(self):
        target = self.api.request(ROUTE, {"text":"合成周末记录：Café / 北馆"})
        neighbor = self.api.request(ROUTE, {"text":"合成周末记录：Café / 南馆"})
        literal = self.api.request(ROUTE, {"text":"记忆[出行]：<b>春季</b> [a.*]"})
        self.poll(); self.open()
        http = []
        old = AssistantAPI.handle
        def handle(service, method, path, payload=None):
            if service is self.srv.assistant:
                http.append((method,path,payload))
            return old(service,method,path,payload)
        with patch.object(AssistantAPI,"handle",handle):
            self.find("  CAFÉ  "); self.rows([neighbor["id"],target["id"]])
            self.b.expect("document.getElementById('memFilterCount').textContent.includes('2 / 3')", "wrong count")
            self.find("[a.*]"); self.rows([literal["id"]])
            self.b.expect("!document.querySelector('#memory li p b')", "markup became active")
            self.find("无此记录"); self.rows([])
            self.b.expect("document.getElementById('memory').textContent.includes('没有匹配')", "no empty result")
            self.b.act("document.getElementById('memFilterClear').click()")
            self.rows([literal["id"],neighbor["id"],target["id"]])
            self.b.expect("document.activeElement.id==='memFilter'", "clear lost keyboard focus")
            self.find("北馆"); self.rows([target["id"]])
            self.assertEqual(http, [], "local filter or clear contacted the service")
            self.b.act("window.confirm=()=>false;document.querySelector('#memory .danger').click()")
            self.b.expect("document.querySelectorAll('#memory li.record').length===1", "cancel removed a record")
            self.assertEqual(http, [])
            self.b.act("window.prompt=()=>'合成改为西馆';document.querySelector('#memory li button').click()")
            self.rows([])
            self.b.expect("document.getElementById('notice').textContent.includes('记忆已更新')", "missing edit receipt")
            writes=[entry for entry in http if entry[0]=='POST']
            self.assertEqual(writes,[("POST",ROUTE,{"id":target["id"],"text":"合成改为西馆",
                "if_match":memory_match(target["id"],target["text"]),
                "epoch":self.srv.assistant._memory_create_epoch})])
        self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant")
        self.b.expect("window.testPoll&&document.querySelector('#send:not(:disabled)')", "reopen failed")
        self.open(); self.b.expect("document.getElementById('memFilter').value===''", "filter persisted")
        self.rows([literal["id"],neighbor["id"],target["id"]])
        self.assertEqual([x["text"] for x in self.api.request(BASE)["memory"]],
                         [literal["text"],neighbor["text"],"合成改为西馆"])

    def test_exact_focus_on_poll_no_transfer_after_external_change_or_removal(self):
        notes=[self.api.request(ROUTE,{"text":"合成完全同名"}) for _ in range(2)]
        self.poll(); self.open(); self.find("同名"); self.rows([r["id"] for r in reversed(notes)])
        self.b.act("window.control=document.querySelectorAll('#memory .danger')[1];window.control.focus()")
        self.b.expect("document.activeElement===window.control","delete control not focused")
        extra=self.api.request(ROUTE,{"text":"合成完全同名"})
        self.poll(); self.rows([extra["id"],notes[1]["id"],notes[0]["id"]])
        self.b.expect("document.activeElement===window.control && window.control.isConnected",
                      "unrelated insertion displaced original keyboard action")
        self.api.request(ROUTE,{"id":notes[0]["id"],"text":"不同名但含有同名",
                                "if_match":memory_match(notes[0]["id"],notes[0]["text"])})
        self.poll()
        self.b.expect("!window.control.isConnected&&document.activeElement.id==='memFilter'",
                      "changed body inherited a destructive keyboard action")
        self.b.act("window.confirm=()=>{window.staleDialog=true;return true};window.control.click()")
        self.b.expect("!window.staleDialog","detached stale action reopened a dialog")
        self.assertEqual(len(self.api.request(BASE)["memory"]),3)
        self.b.act("document.querySelector('#memory .danger').focus()")
        self.api.request(ROUTE,{"id":extra["id"],"delete":True,"if_match":memory_match(extra["id"],extra["text"])})
        self.poll(); self.rows([notes[1]["id"],notes[0]["id"]])
        self.b.expect("document.activeElement.id==='memFilter'","deleted target transferred focus to sibling")

    def test_filtered_out_pending_creation_is_not_evidence_of_deletion(self):
        from server import Handler
        import socket
        current = self.api.request(ROUTE,{"text":"咖啡豆：合成南馆"})
        self.poll(); self.open(); self.find("咖啡豆"); self.rows([current["id"]])
        old = Handler.reply
        created,exact = [],[]
        def reply(handler,status,body,html=False):
            if handler.server is self.srv and status==200:
                if handler.command=="POST" and handler.path==ROUTE+"/once":
                    created.append(body)
                    handler.connection.shutdown(socket.SHUT_RDWR); handler.close_connection=True; return
                if handler.command=="GET" and handler.path.startswith(ROUTE+"/"):
                    exact.append(handler.path)
            return old(handler,status,body,html)
        with patch.object(Handler,"reply",reply):
            self.b.act("document.getElementById('memText').value='合成茶会';"
                       "document.querySelector('#memForm button').click()")
            self.b.expect("document.getElementById('notice').textContent.includes('记忆保存未确认') && "
                          "!document.getElementById('memoryReviewCheck').disabled","unknown create not recoverable")
            self.poll(); self.rows([current["id"]])
            self.assertEqual(len(created),1); self.assertEqual(exact,[])
            self.find("茶会"); self.rows([created[0]["id"]])
            self.b.expect("!document.querySelector('#memory button') && "
                          "document.getElementById('memory').textContent.includes('保存回执待核对')",
                          "filter exposed an edit for an uncertain record")
            self.find("咖啡豆"); self.rows([current["id"]])
            self.b.act("document.getElementById('memoryReviewCheck').click()")
            self.b.expect("document.getElementById('memoryReviewPending').hidden&&"
                          "document.getElementById('notice').textContent.includes('已核对')",
                          "hidden row was treated as absent during exact verification")
            self.rows([current["id"]]); self.assertEqual(exact,[ROUTE+"/"+created[0]["id"]])
            self.assertEqual(len(created),1)
        self.assertEqual([r["id"] for r in self.api.request(BASE)["memory"]],[created[0]["id"],current["id"]])
