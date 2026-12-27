"""A lost create pointer belongs only to its original local service.

Private WebKit, real scoped creation and later decision requests, two
independent SQLite services. The old URL's service dispatch is deliberately
switched by the disposable fixture. No model, real user files or device.
"""
from pathlib import Path
import json
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from assistant_api import AssistantAPI as ServiceAPI
from assistant_desktop import AssistantAPI, BASE
from evidence.browser.check_create_review_receipt_webkit import ReviewCreation
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler
from test_task_alerts import running_httpd


class ReviewPointerOtherScope(TestCase):
    setUp=ReviewCreation.setUp
    prepare=ReviewCreation.prepare
    fill=ReviewCreation.fill
    poll=InlineEvidenceRefresh.poll

    def setup_scope(self,area):
        fields,submit=self.prepare(area)
        prefix="action" if area=="actions" else "draft"
        path=BASE+"/"+area
        committed=[]
        original=Handler.reply
        def lose(handler,status,body,html=False):
            if handler.server is self.srv and handler.command=="POST" and handler.path==path and status==200:
                committed.append(body)
                status,body=503,{"error":"synthetic lost creation receipt"}
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",lose):
            self.b.act("document.querySelector("+json.dumps(submit)+").click()")
            self.b.expect("!!reviewPointers["+json.dumps(area)+"]&&!document.querySelector("+json.dumps(submit)+").disabled&&"
                          "$('notice').textContent.includes('创建未确认')","actual old committed creation pointer missing")
        [original_row]=committed
        old_epoch=self.api.request(BASE)["memory_create_epoch"]
        key=original_row["id"]
        self.b.expect("reviewPointers["+json.dumps(area)+"].id==="+json.dumps(key)+"&&"
                      "reviewPointers["+json.dumps(area)+"].epoch==="+json.dumps(old_epoch),
                      "creation pointer not scoped to old actual service")
        self.assertEqual(self.api.request(BASE)[area],[original_row])
        folder=Path(self.enterContext(TemporaryDirectory()))
        other_service=self.enterContext(running_httpd(folder/"other.sqlite"))
        other=AssistantAPI(other_service.server_port)
        new_epoch=other.request(BASE)["memory_create_epoch"]
        self.assertNotEqual(new_epoch,old_epoch)
        payload={"request_id":key,"epoch":new_epoch,"text":"在新工作区单独创建的合成原文"}
        if area=="actions":payload["title"]="新工作区独立预览"
        current=other.request(path,payload)
        self.assertEqual(current["id"],key)
        self.assertNotEqual(original_row["text"],current["text"])
        if area=="actions":self.assertNotEqual(original_row["destination"],current["destination"])
        self.assertEqual(current["state"],"pending")
        self.b.act("window.confirm=()=>true")
        selector=f'#{area} li[data-{prefix}-id="{key}"]'
        return fields,prefix,path,original_row,current,old_epoch,new_epoch,other_service,other,selector

    def exercise(self,area,*,discard):
        fields,prefix,path,original_row,current,old_epoch,new_epoch,other_service,other,selector=self.setup_scope(area)
        traffic=[];drop=[False]
        handle,reply=ServiceAPI.handle,Handler.reply
        def switched(api,method,route,payload=None):
            if api is self.srv.assistant and (route==BASE or route==path or route.startswith(path+"/")):
                traffic.append((method,route,payload))
                return handle(other_service.assistant,method,route,payload)
            return handle(api,method,route,payload)
        def outage(handler,status,body,html=False):
            if handler.server is self.srv and drop[0] and handler.command=="GET" and handler.path==BASE:
                status,body=503,{"error":"synthetic replacement overview outage"}
            return reply(handler,status,body,html)
        with patch.object(ServiceAPI,"handle",switched),patch.object(Handler,"reply",outage):
            self.poll()
            self.b.expect("state.memory_create_epoch==="+json.dumps(new_epoch)+"&&"
                          "reviewPointers["+json.dumps(area)+"].epoch==="+json.dumps(old_epoch)+"&&"
                          "state["+json.dumps(area)+"].find(r=>r.id==="+json.dumps(current["id"])+").text==="+json.dumps(current["text"]),
                          "actual new workspace's distinct same-ID record not loaded")
            # The old pointer itself can still never read/resume a replacement.
            before=len(traffic)
            self.b.act("$("+json.dumps(prefix+"ReviewCheck")+").click()")
            self.b.spin(.3)
            self.assertEqual(len(traffic),before)
            self.b.expect("$("+json.dumps(prefix+"ReviewStatus")+").textContent.includes('本机服务已变化')",
                          "old receipt check didn't describe workspace mismatch")
            card="document.querySelector("+json.dumps(selector)+")"
            if discard:
                # The replacement record has already been observed. Abandoning
                # a different workspace's receipt is local-only and must not
                # erase that genuine row, even if its next GET fails.
                drop[0]=True
                self.b.act("$("+json.dumps(prefix+"ReviewForget")+").click()")
                self.b.expect("!reviewPointers["+json.dumps(area)+"]&&"
                              "$("+json.dumps(prefix+"ReviewPending")+").hidden&&"
                              +card+"?.textContent.includes("+json.dumps(current["text"])+")&&"+
                              card+"?.querySelectorAll('button').length===2",
                              "discarding the other service's pointer erased the already-observed current record")
                self.b.spin(.5)
                self.assertFalse(any(m=="POST" for m,_,_ in traffic))
                self.assertEqual(other.request(BASE)[area],[current])
            else:
                self.b.expect(card+"?.textContent.includes("+json.dumps(current["text"])+")&&"+
                              card+"?.querySelectorAll('button').length===2&&"
                              "!"+card+"?.textContent.includes('创建回执待核对')",
                              "a different workspace's old receipt pointer masked a legitimate current card")
                # Current row is independently reviewed, not an approval from
                # the old creation. Reject current file write (no artifact),
                # or approve the current draft for local review only.
                label="拒绝写入" if area=="actions" else "批准"
                self.b.act("[..."+card+".querySelectorAll('button')].find(b=>b.textContent==="+json.dumps(label)+").click()")
                final="rejected" if area=="actions" else "approved"
                self.b.expect("state["+json.dumps(area)+"].find(r=>r.id==="+json.dumps(current["id"])+").state==="+json.dumps(final)+"&&"
                              "!!reviewPointers["+json.dumps(area)+"]",
                              "new workspace's explicit decision was blocked or cleared the unrelated old pointer")
                actual=[p for m,_,p in traffic if m=="POST"]
                expected={"id":current["id"],"approve":area!="actions","epoch":new_epoch}
                if area=="actions":expected["binding"]=current["binding"]
                self.assertEqual(actual,[expected])
                self.assertEqual(other.request(BASE)[area][0]["state"],final)
        self.assertEqual(self.api.request(BASE)[area],[original_row])
        if area=="actions":
            self.assertFalse(Path(original_row["destination"]).exists())
            self.assertFalse(Path(current["destination"]).exists())

    def test_current_new_workspace_draft_can_be_independently_approved(self):
        self.exercise("drafts",discard=False)

    def test_current_new_workspace_file_preview_can_be_independently_rejected(self):
        self.exercise("actions",discard=False)

    def test_discard_old_action_pointer_never_erase_current_row_during_failed_list_read(self):
        self.exercise("actions",discard=True)

    def test_discard_old_draft_pointer_never_erase_current_row_during_failed_list_read(self):
        self.exercise("drafts",discard=True)

    def test_same_service_and_legacy_unknown_scope_stay_conservative(self):
        _,prefix,path,row,_,old_epoch,_,_,_,selector=self.setup_scope("drafts")
        card="document.querySelector("+json.dumps(selector)+")"
        self.poll()
        self.b.expect("reviewPointers.drafts.epoch==="+json.dumps(old_epoch)+"&&"+
                      card+"?.textContent.includes('创建回执待核对')&&!"+card+"?.querySelector('button')",
                      "same-service unverified creation became an approval")
        key="dottttt.review-create.drafts.v1"
        self.b.act("(()=>{const item=JSON.parse(sessionStorage.getItem("+json.dumps(key)+"));"
                   "delete item.epoch;sessionStorage.setItem("+json.dumps(key)+",JSON.stringify(item))})()")
        self.b.expect("!Object.hasOwn(JSON.parse(sessionStorage.getItem("+json.dumps(key)+")),'epoch')","legacy pointer fixture not prepared")
        requests=[]
        original=ServiceAPI.handle
        def observe(api,method,route,payload=None):
            if api is self.srv.assistant and (method=="POST" or route.startswith(path+"/")):
                requests.append((method,route))
            return original(api,method,route,payload)
        with patch.object(ServiceAPI,"handle",observe):
            self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant")
            self.b.expect("state.ready&&!!reviewPointers.drafts&&!Object.hasOwn(reviewPointers.drafts,'epoch')&&"+
                          card+"?.textContent.includes('创建回执待核对')&&!"+card+"?.querySelector('button')",
                          "legacy unknown scope improperly admitted an approval")
            self.b.act("$('draftReviewCheck').click()")
            self.b.expect("$('draftReviewStatus').textContent.includes('旧核对编号缺少服务身份')",
                          "unknown scope did not explain the conservative gate")
            self.assertEqual(requests,[])
        self.assertEqual(self.api.request(BASE)["drafts"],[row])


if __name__=="__main__":
    private_display()
    main(module=__name__,defaultTest="ReviewPointerOtherScope",verbosity=2)
