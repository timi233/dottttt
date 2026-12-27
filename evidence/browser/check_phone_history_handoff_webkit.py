"""Ordinary Web handoff is local guidance, never a browser owner control.

Synthetic Linux WebKit + actual ordinary loopback HTTP/SQLite. No phone
host, pairing, grant, model, or real device is configured by these tests.
"""
from contextlib import contextmanager
from unittest import TestSuite, TextTestRunner
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit
from server import Handler


class PhoneHistoryHandoffWebKit(DashboardPollWebKit):
    def poll(self):
        self.b.act("window.done=false;window.testPoll().then(()=>window.done=true)")
        self.b.expect("window.done", "real overview not settled")

    def seed(self):
        title = "同名 <b>不是标签</b> 项目"
        ids = []
        for text in ("合成旧原文甲", "合成旧原文乙"):
            ident = self.api.request(BASE+"/threads", {"title": title})["id"]
            self.api.request(BASE+"/threads/"+ident, {"text": text})
            ids.append(ident)
        self.poll()
        self.b.expect("state.threads.length===2", "catalogue not loaded")
        return ids

    def select(self, ident, text):
        self.b.act(f"document.querySelector('#threads [data-thread-id=\"{ident}\"]').click()")
        self.b.expect(f"active==='{ident}'&&document.querySelector('#messages .human p')?.textContent==='{text}'",
                      "did not open selected chat")

    @contextmanager
    def browser_traffic(self):
        hits = []
        old = Handler.reply
        def observe(handler, status, body, html=False):
            if handler.server is self.srv and "WebKit" in handler.headers.get("User-Agent", ""):
                hits.append((handler.command, handler.path))
            return old(handler, status, body, html)
        with patch.object(Handler, "reply", observe):
            yield hits

    def open(self, ident):
        self.b.act("document.querySelector('#phoneHandoff summary').focus()")
        self.b.expect("document.activeElement.matches('#phoneHandoff summary')", "guide not keyboard reachable")
        keypress(self.b, 0xff0d)
        self.b.expect("document.querySelector('#phoneHandoff').open&&"
                      f"document.querySelector('#phoneHandoffId').textContent==='{ident}'",
                      "explicit open did not identify exact selected thread")

    def test_narrow_keyboard_handoff_no_reads_writes_or_draft_transfer(self):
        first, second = self.seed()
        self.select(first, "合成旧原文甲")
        self.b.act("const p=document.querySelector('#prompt');p.value='留在网页的合成草稿';p.dispatchEvent(new Event('input'));")
        with self.browser_traffic() as hits:
            self.open(first)
            self.b.expect("document.querySelector('#phoneHandoffTitle').textContent==='同名 <b>不是标签</b> 项目'&&"
                          "!document.querySelector('#phoneHandoffTitle b')&&!document.querySelector('#phoneHandoff').textContent.includes('合成旧原文')&&"
                          "!document.querySelector('#phoneHandoff').textContent.includes('合成草稿')&&"
                          "!document.querySelector('#phoneHandoff').querySelector('form,button,a,input')&&"
                          "document.querySelector('#prompt').value==='留在网页的合成草稿'&&"
                          "document.querySelector('#phoneHandoff').textContent.includes('2 分钟')&&"
                          "document.querySelector('#phoneHandoff').textContent.includes('当前启动不能共享')&&"
                          "document.documentElement.scrollWidth<=innerWidth&&"
                          "document.querySelector('#phoneHandoff summary').getBoundingClientRect().height>=44",
                          "narrow local handoff content, inert title, scope, fallback, or target layout wrong")
            keypress(self.b, 0xff0d)
            self.b.expect("!document.querySelector('#phoneHandoff').open&&!document.querySelector('#phoneHandoffId').textContent&&"
                          "document.activeElement.matches('#phoneHandoff summary')", "collapsing lost focus or kept old reference")
            self.open(first)
            self.assertEqual(hits, [], "merely reading instructions contacted the service")
        self.select(second, "合成旧原文乙")
        self.b.expect("!document.querySelector('#phoneHandoff').open&&!document.querySelector('#phoneHandoffId').textContent&&"
                      "!document.querySelector('#prompt').value", "old handoff or draft transferred to same-name thread")
        self.open(second)
        self.select(first, "合成旧原文甲")
        self.b.expect("!document.querySelector('#phoneHandoff').open&&"
                      "document.querySelector('#prompt').value==='留在网页的合成草稿'", "return lost local draft")
        self.assertEqual(self.turns, [])
        for ident, value in ((first,"合成旧原文甲"), (second,"合成旧原文乙")):
            self.assertEqual([row["text"] for row in self.api.request(BASE+"/threads/"+ident)["messages"]
                              if row["role"]=="user"], [value])

    def test_handoff_has_actionable_status_prerequisite_and_distinct_enrolled_limits(self):
        first, _ = self.seed()
        self.select(first, "合成旧原文甲")
        with self.browser_traffic() as hits:
            self.open(first)
            self.b.expect("typeof document.querySelector('#phoneDirectSteps')==='object'&&"
                          "document.querySelector('#phoneDirectSteps li:first-child')?.textContent.includes('共享当前对话状态')&&"
                          "document.querySelector('#phoneDirectSteps li:first-child')?.textContent.includes('不会共享文字')&&"
                          "document.querySelector('#phoneDirectSteps li:nth-child(2)')?.textContent.includes('允许查看这段文字')&&"
                          "document.querySelector('#phoneDirectScope')?.textContent.includes('本机测试')&&"
                          "document.querySelector('#phoneDirectScope')?.textContent.includes('不是实体手机入口')&&"
                          "document.querySelector('#phonePilotScope')?.textContent.includes('共享手机连接状态')&&"
                          "document.querySelector('#phonePilotScope')?.textContent.includes('连接状态已共享')&&"
                          "document.querySelector('#phonePilotScope')?.textContent.includes('手机仍不能查看历史文字')&&"
                          "document.querySelector('#phonePilotScope')?.textContent.includes('仅本机预览')&&"
                          "document.querySelector('#phoneSetupScope')?.textContent.includes('当前启动不能共享')&&"
                          "document.querySelector('#phoneHandoffTail')?.textContent===" + repr(first[-8:]) + "&&"
                          "!document.querySelector('#phoneHandoffConflict')?.hidden&&"
                          "document.querySelector('#phoneHandoffConflict')?.textContent.includes('不要选择其他会话')&&"
                          "document.documentElement.scrollWidth<=innerWidth",
                          "missing status-sharing prerequisite, test-vs-pilot distinction, or same-name caution")
            self.assertEqual(hits, [], "guide must not discover native mode, devices or mutate permissions")

    def test_direct_enrolled_handoff_does_not_turn_setup_or_metadata_into_history_readiness(self):
        first, _ = self.seed()
        self.select(first, "合成旧原文甲")
        self.b.act("document.querySelector('#prompt').value='本机暂存的草稿';"
                   "document.querySelector('#prompt').dispatchEvent(new Event('input'));")
        with self.browser_traffic() as hits:
            self.open(first)
            self.b.expect("document.querySelector('#phoneSetupScope')?.textContent.includes('检查本机工作区')&&"
                          "document.querySelector('#phoneSetupScope')?.textContent.includes('不需要证书或模型')&&"
                          "document.querySelector('#phoneSetupScope')?.textContent.includes('尚不能连接手机')&&"
                          "document.querySelector('#phoneNetworkScope')?.textContent.includes('源码候选')&&"
                          "document.querySelector('#phoneNetworkScope')?.textContent.includes('实际私网可达')&&"
                          "document.querySelector('#phoneNetworkScope')?.textContent.includes('手机信任证书')&&"
                          "document.querySelector('#phoneNetworkScope')?.textContent.includes('真机仍未验收')&&"
                          "document.querySelector('#phonePilotScope')?.textContent.includes('只有此项状态权限')&&"
                          "document.querySelector('#phonePilotScope')?.textContent.includes('仅本机预览')&&"
                          "document.querySelector('#phoneEnrolledDirectScope')?.textContent.includes('源码试点')&&"
                          "document.querySelector('#phoneEnrolledDirectScope')?.textContent.includes('不是实体手机入口')&&"
                          "document.querySelector('#phoneEnrolledDirectSteps li:first-child')?.textContent.includes('仅共享连接状态')&&"
                          "document.querySelector('#phoneEnrolledDirectSteps li:nth-child(2)')?.textContent.includes('手机文字记录阅览（直接连接试点）')&&"
                          "document.querySelector('#phoneEnrolledDirectSteps li:nth-child(2)')?.textContent.includes('核对并允许阅读固定文字')&&"
                          "document.querySelector('#phoneEnrolledDirectSteps li:nth-child(2)')?.textContent.includes('允许读取这段文字')&&"
                          "document.querySelector('#phoneEnrolledDirectSteps li:nth-child(3)')?.textContent.includes('查看最近对话')&&"
                          "document.querySelector('#phoneEnrolledDirectSteps li:nth-child(3)')?.textContent.includes('撤回只读共享')&&"
                          "!document.querySelector('#phoneHandoff').querySelector('form,button,a,input,iframe')&&"
                          "document.querySelector('#prompt').value==='本机暂存的草稿'&&"
                          "document.documentElement.scrollWidth<=innerWidth",
                          "ordinary setup, private-source verification, metadata and direct enrolled pilot conflated")
            self.assertEqual(hits, [], "opening handoff attempted a connection or looked up device/readiness")
            keypress(self.b, 0xff0d)
            self.b.expect("!document.querySelector('#phoneHandoff').open&&"
                          "document.querySelector('#phoneHandoffId').textContent===''&&"
                          "document.activeElement.matches('#phoneHandoff summary')",
                          "handoff collapse retained metadata or stole focus")
            self.assertEqual(hits, [])
        self.assertEqual(self.turns, [])

    def test_direct_enrolled_history_routes_and_reader_not_mounted_on_ordinary_web(self):
        a, _ = self.seed()
        self.select(a, "合成旧原文甲")
        same_origin = [
            ["POST", "/api/mobile/enrolled/history/bootstrap"],
            ["POST", "/api/mobile/enrolled/history/read"],
            ["GET", "/mobile/enrolled/pair/mobile_enrolled_history_reader.mjs"],
        ]
        with self.browser_traffic() as hits:
            self.b.act("window.enrolledAbsent=null;(async()=>{const out=[];for(const [method,path] of "
                       + repr(same_origin) + "){const r=await fetch(path,method==='GET'?{cache:'no-store'}:"
                       "{method:'POST',credentials:'omit',headers:{'Content-Type':'application/json'},body:'{}'});"
                       "out.push([r.status,await r.json()])};window.enrolledAbsent=out})()")
            self.b.expect("Array.isArray(window.enrolledAbsent)&&window.enrolledAbsent.length===3&&"
                          "window.enrolledAbsent.every(([status,body])=>status===404&&"
                          "Object.keys(body).length===1&&body.error==='未找到此接口。')",
                          "ordinary Web origin mounted direct enrolled routes or reader asset")
            self.assertEqual(hits, [tuple(item) for item in same_origin])
        self.assertEqual(self.turns, [])

    def test_open_handoff_warns_for_actual_ascii_nocase_title_collision_not_unrelated_title(self):
        title = "A临时项目"
        first = self.api.request(BASE+"/threads", {"title":title})["id"]
        self.api.request(BASE+"/threads/"+first, {"text":"只留在原会话"})
        self.poll()
        self.select(first, "只留在原会话")
        self.open(first)
        self.b.expect("document.querySelector('#phoneHandoffConflict')?.hidden===true",
                      "unique observed title must not imply a confirmed direct sharing failure")
        # A compatibility-width lookalike is NOT SQLite NOCASE.
        self.api.request(BASE+"/threads", {"title":"Ａ临时项目"})
        self.poll()
        self.b.expect("document.querySelector('#phoneHandoffConflict')?.hidden===true",
                      "local title search normalization was confused with exact native status-share check")
        self.api.request(BASE+"/threads", {"title":"a临时项目"})
        self.b.act("document.querySelector('#prompt').value='保持当前草稿';"
                   "document.querySelector('#prompt').focus();document.querySelector('#prompt').setSelectionRange(2,2);")
        self.poll()
        self.b.expect("document.querySelector('#phoneHandoff').open&&"
                      f"document.querySelector('#phoneHandoffId').textContent==='{first}'&&"
                      "!document.querySelector('#phoneHandoffConflict').hidden&&"
                      "document.activeElement.id==='prompt'&&document.querySelector('#prompt').value==='保持当前草稿'&&"
                      "document.querySelector('#prompt').selectionStart===2",
                      "new real same-title row did not update caution without disturbing the editor")
        self.assertEqual(self.turns, [])

    def test_phone_history_routes_are_not_mounted_on_ordinary_web_origin(self):
        first, _ = self.seed()
        self.select(first, "合成旧原文甲")
        # Send actual minimal, valid JSON from the stock ordinary origin.
        # A named phone route must be absent (404), not merely ungranted.
        routes = ["/api/mobile/history/bootstrap", "/api/mobile/history/read"]
        with self.browser_traffic() as hits:
            self.b.act("window.absent=null;(async()=>{const out=[];for(const path of "
                       + repr(routes) + "){const r=await fetch(path,{method:'POST',credentials:'omit',"
                       "headers:{'Content-Type':'application/json'},body:'{}'});"
                       "out.push([r.status,await r.json()])};window.absent=out})()")
            self.b.expect("Array.isArray(window.absent)&&window.absent.length===2&&"
                          "window.absent.every(([status,body])=>status===404&&"
                          "Object.keys(body).length===1&&body.error==='未找到此接口。')",
                          "ordinary Web origin mounted a phone route or disclosed more than a fixed error")
            self.assertEqual(hits, [("POST", route) for route in routes])
        self.assertEqual(self.turns, [])

    def test_unselected_and_epoch_change_do_not_inherit_open_handoff(self):
        self.b.expect("!active&&document.querySelector('#phoneHandoff').hidden", "guide implied a shareable thread on empty start")
        a, _ = self.seed()
        self.select(a, "合成旧原文甲")
        self.open(a)
        old = self.srv.assistant
        self.srv.assistant = AssistantAPI(old.store, actions=old.actions, file_watch=old.file_watch)
        self.poll()
        self.b.expect(f"active==='{a}'&&!document.querySelector('#phoneHandoff').open&&"
                      "!document.querySelector('#phoneHandoffId').textContent", "stale handoff survived change of service")
        with self.browser_traffic() as hits:
            self.open(a)
            self.assertEqual(hits, [])
        self.assertEqual(self.turns, [])


if __name__ == "__main__":
    private_display()
    suite = TestSuite(PhoneHistoryHandoffWebKit(n) for n in PhoneHistoryHandoffWebKit.__dict__ if n.startswith("test_"))
    raise SystemExit(not TextTestRunner(verbosity=2).run(suite).wasSuccessful())
